"""Build pipeline inputs and gold files for benchmark datasets.

Writes into the work folder:
    input/drug_mentions.csv, input/disease_mentions.csv   one row per mention: text, doc_id, mention_id, sentence
                                                         (the columns of the 'literature' profiles; only the
                                                         *_context profile shows the sentence to GPT)
    gold/gold_mentions.csv                               mention_id, dataset, split, doc_id, start, end, mention,
                                                         input_text, mention_type, gold_ids, status
    gold/references.csv                                  published system output on the same mentions, if any

Only the mention text goes into the pipeline input; gold IDs stay in gold/ so they can never reach a prompt.
status is 'scored', 'nil' (no concept exists: abstaining is right) or 'composite' (left out of the input).
"""
from __future__ import annotations

import csv
import json
import random
from pathlib import Path

from normalize.common import pre_key

from .catalog import DATASETS
from .data import member_text
from .formats import READERS, abbreviations, sentence_at

GOLD_FIELDS = ['mention_id', 'dataset', 'split', 'doc_id', 'start', 'end', 'mention', 'input_text', 'mention_type',
               'gold_ids', 'status']


def load_mentions(dataset, split, expand=False):
    """Gold mentions of one dataset split, in file order."""
    d = DATASETS[dataset]
    if split not in d['splits']:
        raise SystemExit(f'{dataset} has no {split!r} split; it has {sorted(d["splits"])}')
    docs, anns = READERS[d['format']](member_text(*d['splits'][split]))
    abbr = {k: abbreviations(t) for k, t in docs.items()} if expand else {}
    out = []
    for a in anns:
        if d.get('types') and a['type'] not in d['types']:
            continue
        composite = a['composite'] or a['type'] in d.get('composite_types', []) or \
            (d.get('multi_id') == 'composite' and len(a['ids']) > 1)
        status = 'composite' if composite else 'nil' if not a['ids'] else 'scored'
        out.append({'mention_id': f'{dataset}:{split}:{len(out) + 1:05d}', 'dataset': dataset, 'split': split,
                    'doc_id': a['doc_id'], 'start': a['start'], 'end': a['end'], 'mention': a['text'],
                    'input_text': abbr.get(a['doc_id'], {}).get(a['text'].strip(), a['text']), 'mention_type': a['type'],
                    'gold_ids': a['ids'], 'status': status,
                    'sentence': sentence_at(docs.get(a['doc_id'], ''), a['start'], a['end'])})
    return out


def reference_rows(dataset, split, gold):
    """Published system output matched to gold mentions by exact span; a gold mention the system missed is
    'detected': False."""
    d = DATASETS[dataset]
    out = []
    for system, src in (d.get('references') or {}).get(split, {}).items():
        _, anns = READERS[d['format']](member_text(*src))
        spans = {}
        for a in anns:
            if not d.get('types') or a['type'] in d['types']:
                spans.setdefault((a['doc_id'], a['start'], a['end']), set()).update(a['ids'])
        for g in gold:
            ids = spans.get((g['doc_id'], g['start'], g['end']))
            out.append({'mention_id': g['mention_id'], 'system': system, 'detected': ids is not None, 'pred_ids': sorted(ids or [])})
    return out


def sample(gold, n, seed):
    """Every mention of n random unique input names per dataset."""
    rng = random.Random(seed)
    keep = set()
    for dataset in dict.fromkeys(g['dataset'] for g in gold):
        keys = sorted({pre_key(g['input_text']) for g in gold if g['dataset'] == dataset and g['status'] != 'composite'})
        keep |= {(dataset, k) for k in rng.sample(keys, min(n, len(keys)))}
    return [g for g in gold if (g['dataset'], pre_key(g['input_text'])) in keep]


def write_csv(path, rows, fields):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w', newline='') as f:
        w = csv.DictWriter(f, fields, extrasaction='ignore')
        w.writeheader()
        for r in rows:
            w.writerow({k: json.dumps(v) if isinstance(v, (list, dict)) else v for k, v in r.items()})


def prepare(datasets, split, workdir, n_sample=0, seed=13, expand=False):
    workdir = Path(workdir)
    gold, refs = [], []
    for ds in datasets:
        rows = load_mentions(ds, split, expand)
        if n_sample:
            rows = sample(rows, n_sample, seed)
        gold += rows
        refs += reference_rows(ds, split, rows)
    runnable = [g for g in gold if g['status'] != 'composite']
    for entity in ('drug', 'disease'):
        rows = [{'text': g['input_text'], 'doc_id': g['doc_id'], 'mention_id': g['mention_id'], 'sentence': g['sentence']}
                for g in runnable if DATASETS[g['dataset']]['entity'] == entity]
        write_csv(workdir / f'input/{entity}_mentions.csv', rows, ['text', 'doc_id', 'mention_id', 'sentence'])
    write_csv(workdir / 'gold/gold_mentions.csv', gold, GOLD_FIELDS)
    write_csv(workdir / 'gold/references.csv', refs, ['mention_id', 'system', 'detected', 'pred_ids'])
    (workdir / 'gold/prepare.json').write_text(json.dumps(
        {'datasets': list(datasets), 'split': split, 'sample': n_sample, 'seed': seed, 'expand_abbreviations': expand}, indent=2))

    print(f'{"dataset":<16} {"split":<6} {"mentions":>8} {"scored":>7} {"nil":>5} {"composite":>9} {"unique names":>13}')
    for ds in datasets:
        rows = [g for g in gold if g['dataset'] == ds]
        cnt = lambda s: sum(g['status'] == s for g in rows)
        uniq = len({pre_key(g['input_text']) for g in rows if g['status'] != 'composite'})
        print(f'{ds:<16} {split:<6} {len(rows):>8} {cnt("scored"):>7} {cnt("nil"):>5} {cnt("composite"):>9} {uniq:>13}')
    if expand:
        print(f'abbreviations expanded: {sum(g["input_text"] != g["mention"] for g in runnable)} of {len(runnable)} mentions')
    return gold
