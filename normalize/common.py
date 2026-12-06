"""Shared helpers: label keys, grouping of raw labels, CSV I/O and the run context."""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .entity_llm import LLMRunner, S, arr, enum, nullable, obj
from .ontology_clients import Registry

csv.field_size_limit(sys.maxsize)
GREEK = {'α': 'alpha', 'β': 'beta', 'γ': 'gamma', 'δ': 'delta', 'κ': 'kappa', 'λ': 'lambda', 'ω': 'omega', 'μ': 'u'}
CONF = ['high', 'medium', 'low']
MATCH = ['exact', 'synonym', 'salt_or_form', 'broader', 'none']


def pre_key(s):
    """Trivial-variant key: case, Unicode, Greek letters, punctuation and spacing only."""
    s = unicodedata.normalize('NFKC', str(s or '')).strip()
    for g, n in GREEK.items():
        s = s.replace(g, n).replace(g.upper(), n)
    s = re.sub(r'[^a-z0-9+]+', ' ', s.lower().replace('®', '').replace('™', ''))
    return re.sub(r'\s+', ' ', s).strip()


def short(s, n=160):
    s = re.sub(r'\s+', ' ', str(s or '')).strip()
    return s if len(s) <= n else s[:n - 1] + '…'


def item_id(prefix, key):
    return prefix + hashlib.sha1(key.encode()).hexdigest()[:10]


def read_csv(path):
    with open(path, newline='') as f:
        return list(csv.DictReader(f))


def write_csv(path, rows, fields=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = fields or list(dict.fromkeys(k for r in rows for k in r))
    with open(path, 'w', newline='') as f:
        w = csv.DictWriter(f, fields, extrasaction='ignore')
        w.writeheader()
        for r in rows:
            w.writerow({k: json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict, set, tuple)) else v
                        for k, v in r.items()})


def jl(v, default=None):
    """Parse a JSON list cell; empty or invalid cells give an empty list."""
    if isinstance(v, (list, dict)):
        return v
    try:
        return json.loads(v) if v not in (None, '') else (default if default is not None else [])
    except (TypeError, json.JSONDecodeError):
        return default if default is not None else []


def pmap(fn, items, workers=12):
    """Parallel map for registry lookups; per-host rate limits are enforced inside Registry."""
    items = list(items)
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(fn, items))


def dedupe(xs):
    return list(dict.fromkeys(x.strip() for x in xs if x and x.strip()))


class Groups:
    """Unique labels (by trivial-variant key) with variants, counts, studies and up to 2 contexts. With by_group, the
    same label in different groups (documents, studies) is kept apart, so each gets its own decision and context."""

    def __init__(self, prefix, by_group=False):
        self.prefix = prefix
        self.by_group = by_group
        self.g = {}

    def _key(self, raw, group):
        k = pre_key(raw)
        return f'{k} @{pre_key(group)}' if k and self.by_group else k

    def add(self, raw, study, context=None):
        k = self._key(raw, study)
        if not k:
            return None
        g = self.g.setdefault(k, {'variants': Counter(), 'studies': set(), 'n': 0, 'contexts': []})
        g['variants'][raw.strip()] += 1
        g['studies'].add(study)
        g['n'] += 1
        if context and len(g['contexts']) < 2 and context not in g['contexts']:
            g['contexts'].append(context)
        return k

    def items(self):
        out = []
        for k, g in sorted(self.g.items()):
            variants = [v for v, _ in g['variants'].most_common()]
            out.append({'key': item_id(self.prefix, k), 'label': variants[0], 'other_variants': variants[1:4],
                        'n_records': g['n'], 'n_studies': len(g['studies']), 'context': g['contexts']})
        return out

    def key_of(self, raw, group=None):
        k = self._key(raw, group)
        return item_id(self.prefix, k) if k else None


COUNT_FIELDS = ('other_variants', 'n_records', 'n_studies')


def gpt_view(items, send_counts):
    """Label items as sent to GPT. Without send_counts the corpus-dependent fields (other spellings and counts) are
    left out, so the same label gets the same GPT item, and the same cached answer, in any sample or corpus."""
    return items if send_counts else [{k: v for k, v in it.items() if k not in COUNT_FIELDS} for it in items]


class Ctx:
    """Run context: profile and its prompts, output folder, registry client, GPT runner, reviewed overrides and the
    review queue. `overrides` replaces the profile's overrides file when given."""

    def __init__(self, root, out, cache, workers, profile, overrides=None):
        self.profile = profile
        self.prompts = profile.prompts
        self.out = Path(out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.reg = Registry(Path(cache) / 'http')
        self.llm = LLMRunner(Path(root) / 'api_env.yaml', Path(cache) / 'llm', self.out / 'llm_requests', workers=workers)
        path = Path(overrides) if overrides else profile.overrides
        self.overrides_path = path if path and path.exists() else None
        self.overrides = json.loads(path.read_text()) if self.overrides_path else {}
        self.review = []  # rows for review_queue.csv

    def flag(self, entity, key, label, reason, detail=''):
        self.review.append({'entity': entity, 'item_key': key, 'label': label, 'reason': reason, 'detail': short(detail, 300)})


def check_choice(item, result, field='chosen_id'):
    ids = {c['id'] for c in item['candidates']}
    if result[field] is not None and result[field] not in ids:
        raise ValueError(f'{field} {result[field]} is not among the candidate ids')
    if result[field] is None and result['match'] != 'none':
        raise ValueError('match must be none when chosen_id is null')
    if result[field] is not None and result['match'] == 'none':
        raise ValueError('match cannot be none when an id is chosen')


ADJ_SCHEMA = obj(key=S(), chosen_id=nullable(), match=enum(MATCH), confidence=enum(CONF), note=S())
RETRY_SCHEMA = obj(key=S(), search_names=arr(S()))


def apply_label_overrides(cfg, entity, labels):
    """Reviewed per-label corrections ('overrides' in the profile's overrides file) for one entity, matched by raw label.

    Each entry: {"entity", "label", "set": {field: value}, "reason"}. The crosswalk row gets the new values and an
    'override' column with the reason."""
    applied = []
    for e in cfg.get('overrides', []):
        if e['entity'] != entity:
            continue
        rows = [r for r in labels.values() if pre_key(r['label']) == pre_key(e['label']) or
                any(pre_key(v) == pre_key(e['label']) for v in r.get('other_variants', []))]
        if not rows:
            applied.append({**e, 'status': 'label not found'})
            continue
        for r in rows:
            before = {k: r.get(k) for k in e['set']}
            r.update(e['set'])
            r['override'] = e['reason']
            applied.append({'entity': e['entity'], 'label': r['label'], 'before': before, 'after': e['set'], 'reason': e['reason'], 'status': 'applied'})
    return applied
