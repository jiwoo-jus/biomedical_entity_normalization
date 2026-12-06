"""Registry-grounded normalization of drug (intervention) and disease labels.

Usage:
    python run.py all                         # drugs and diseases, profile 'ooc' (input/ -> output/)
    python run.py drug                        # drugs only
    python run.py disease                     # diseases only
    python run.py all --profile literature --input my_input --output my_output

A profile (profiles/<name>/profile.json) says where the labels come from (prompt wording), which input columns hold
the label, its group and its context, which optional stages run and which reviewed corrections apply; see
normalize/profiles.py. GPT answers and registry responses are cached per item in cache/, so a re-run on the same
input makes no API calls; new labels are sent to GPT-5.4 (Azure endpoint in api_env.yaml).
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from normalize.common import Ctx, read_csv, write_csv
from normalize.diseases import mention_source, normalize_diseases
from normalize.drugs import normalize_drugs
from normalize.profiles import load_profile

ROOT = Path(__file__).resolve().parent
DRUG_COLS = ['label_key', 'role', 'relation', 'normalized_intervention', 'ingredient_ids', 'ingredient_names', 'kinds',
             'analysis_classes']
DISEASE_COLS = ['label_key', 'condition_type', 'standard_name', 'qualifiers', 'disease_specific', 'ontology_id',
                'ontology_label', 'match', 'confidence', 'disease_family', 'family_id', 'areas', 'oncotree_code',
                'oncotree_name', 'oncotree_main_type', 'override']


def disease_cols(prof):
    """Mention-level disease columns; the facets scheme has kind, neoplastic and etiology instead of condition_type."""
    if prof.grounding['disease_scheme'] == 'condition_type':
        return DISEASE_COLS
    i = DISEASE_COLS.index('condition_type')
    return DISEASE_COLS[:i] + ['kind', 'neoplastic', 'etiology'] + DISEASE_COLS[i + 1:]


def attach(mentions, res, label_field, group_field, cols, prefix_of):
    """Input rows with the normalized columns of their label (matched by the same trivial-variant key)."""
    out = []
    for r in mentions:
        groups = prefix_of(r)
        row = res['labels'].get(groups.key_of(r[label_field], r.get(group_field)) or '', {})
        out.append({**r, **{f'norm_{c}': row.get(c, '') for c in cols}})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('entity', choices=['all', 'drug', 'disease'])
    ap.add_argument('--profile', default='ooc', help='profile name under profiles/, or a profile folder or JSON file')
    ap.add_argument('--input', type=Path, help="input folder (default: the profile's default_input)")
    ap.add_argument('--output', type=Path, help="output folder (default: the profile's default_output)")
    ap.add_argument('--cache', default=ROOT / 'cache', type=Path)
    ap.add_argument('--overrides', type=Path, help="reviewed corrections file (default: the profile's)")
    ap.add_argument('--workers', type=int, default=6, help='parallel GPT calls')
    a = ap.parse_args(argv)

    prof = load_profile(a.profile)
    inp, out = a.input or prof.default_input, a.output or prof.default_output
    if not inp or not out:
        ap.error(f'profile {prof.name!r} has no default input/output folder; give --input and --output')
    entities = ['drug', 'disease'] if a.entity == 'all' else [a.entity]
    for e in entities:
        if e not in prof.inputs:
            ap.error(f'profile {prof.name!r} defines no {e} input')

    ctx = Ctx(ROOT, out, a.cache, a.workers, prof, a.overrides)
    print(f'Profile {prof.name}: stages {[s for s, on in prof.stages.items() if on] or "none"}; '
          f'overrides {ctx.overrides_path or "none"}', flush=True)
    summary, overrides = {}, []
    if 'drug' in entities:
        mentions = read_csv(inp / prof.inputs['drug']['file'])
        res = normalize_drugs(ctx, mentions)
        overrides += res['overrides']
        write_csv(ctx.out / 'drug_mentions_normalized.csv',
                  attach(mentions, res, prof.column('drug', 'text'), prof.column('drug', 'group'), DRUG_COLS, lambda r: res['groups']))
        summary['drug'] = {'mentions': len(mentions), 'labels': len(res['labels']), 'ingredients': len(res['ingredients']),
                           'ingredients_with_registry_id': sum(not i.startswith('LOCAL:') for i in res['ingredients'])}
        print(f'  drug done; LLM so far: {ctx.llm.usage["calls"]} calls, ${ctx.llm.cost()}; registry {ctx.reg.stats}', flush=True)
    if 'disease' in entities:
        mentions = read_csv(inp / prof.inputs['disease']['file'])
        res = normalize_diseases(ctx, mentions)
        overrides += res['overrides']
        write_csv(ctx.out / 'disease_mentions_normalized.csv',
                  attach(mentions, res, prof.column('disease', 'text'), prof.column('disease', 'group'), disease_cols(prof),
                         lambda r: res['tu'] if mention_source(prof, r) == 'tumor_origin' else res['dz']))
        labels = res['labels'].values()
        summary['disease'] = {'mentions': len(mentions), 'labels': len(res['labels']),
                              'labels_with_ontology_id': sum(bool(r['ontology_id']) for r in labels),
                              'families': len({r['disease_family'] for r in labels if r['disease_family']})}
        print(f'  disease done; LLM so far: {ctx.llm.usage["calls"]} calls, ${ctx.llm.cost()}; registry {ctx.reg.stats}', flush=True)

    write_csv(ctx.out / 'overrides_applied.csv', overrides, ['entity', 'label', 'before', 'after', 'reason', 'status'])
    write_csv(ctx.out / 'review_queue.csv', ctx.review, ['entity', 'item_key', 'label', 'reason', 'detail'])
    summary['profile'] = prof.name
    summary['overrides_applied'] = sum(str(o.get('status', '')).startswith('applied') for o in overrides)
    summary['review_queue_items'] = len(ctx.review)
    summary['llm'] = {**ctx.llm.usage, 'reference_cost_usd_new_calls': ctx.llm.cost()}
    summary['registry'] = ctx.reg.stats
    summary['finished_at'] = datetime.now(timezone.utc).isoformat()
    (ctx.out / 'summary.json').write_text(json.dumps(summary, indent=2))
    print(json.dumps({k: v for k, v in summary.items() if k not in ('llm', 'registry')}, indent=1))


if __name__ == '__main__':
    main()
