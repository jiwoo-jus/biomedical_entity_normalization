"""Registry-grounded normalization of drug (intervention) and disease labels.

Usage:
    python run.py all            # drugs and diseases
    python run.py drug           # drugs only
    python run.py disease        # diseases only
    python run.py all --input my_input --output my_output

Reads input/drug_mentions.csv and input/disease_mentions.csv, writes the crosswalks and the mention-level tables
to output/. GPT answers and registry responses are cached per item in cache/, so a re-run on the same input
makes no API calls; new labels are sent to GPT-5.4 (Azure endpoint in api_env.yaml).
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from normalize.common import Ctx, read_csv, write_csv
from normalize.diseases import normalize_diseases
from normalize.drugs import normalize_drugs

ROOT = Path(__file__).resolve().parent
DRUG_COLS = ['label_key', 'role', 'relation', 'normalized_intervention', 'ingredient_ids', 'ingredient_names', 'kinds',
             'analysis_classes']
DISEASE_COLS = ['label_key', 'condition_type', 'standard_name', 'qualifiers', 'disease_specific', 'ontology_id',
                'ontology_label', 'match', 'confidence', 'disease_family', 'family_id', 'areas', 'oncotree_code',
                'oncotree_name', 'oncotree_main_type', 'override']


def attach(mentions, res, label_field, cols, prefix_of):
    """Input rows with the normalized columns of their label (matched by the same trivial-variant key)."""
    out = []
    for r in mentions:
        groups = prefix_of(r)
        row = res['labels'].get(groups.key_of(r[label_field]) or '', {})
        out.append({**r, **{f'norm_{c}': row.get(c, '') for c in cols}})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('entity', choices=['all', 'drug', 'disease'])
    ap.add_argument('--input', default=ROOT / 'input', type=Path)
    ap.add_argument('--output', default=ROOT / 'output', type=Path)
    ap.add_argument('--cache', default=ROOT / 'cache', type=Path)
    ap.add_argument('--overrides', default=ROOT / 'config/overrides.json', type=Path)
    ap.add_argument('--workers', type=int, default=6, help='parallel GPT calls')
    a = ap.parse_args(argv)

    ctx = Ctx(ROOT, a.output, a.cache, a.workers, a.overrides)
    summary, overrides = {}, []
    if a.entity in ('all', 'drug'):
        mentions = read_csv(a.input / 'drug_mentions.csv')
        res = normalize_drugs(ctx, mentions)
        overrides += res['overrides']
        write_csv(ctx.out / 'drug_mentions_normalized.csv', attach(mentions, res, 'intervention', DRUG_COLS, lambda r: res['groups']))
        summary['drug'] = {'mentions': len(mentions), 'labels': len(res['labels']), 'ingredients': len(res['ingredients']),
                           'ingredients_with_registry_id': sum(not i.startswith('LOCAL:') for i in res['ingredients'])}
        print(f'  drug done; LLM so far: {ctx.llm.usage["calls"]} calls, ${ctx.llm.cost()}; registry {ctx.reg.stats}', flush=True)
    if a.entity in ('all', 'disease'):
        mentions = read_csv(a.input / 'disease_mentions.csv')
        res = normalize_diseases(ctx, mentions)
        overrides += res['overrides']
        write_csv(ctx.out / 'disease_mentions_normalized.csv',
                  attach(mentions, res, 'label', DISEASE_COLS, lambda r: res['tu'] if r['source'] == 'tumor_origin' else res['dz']))
        labels = res['labels'].values()
        summary['disease'] = {'mentions': len(mentions), 'labels': len(res['labels']),
                              'labels_with_ontology_id': sum(bool(r['ontology_id']) for r in labels),
                              'families': len({r['disease_family'] for r in labels if r['disease_family']})}
        print(f'  disease done; LLM so far: {ctx.llm.usage["calls"]} calls, ${ctx.llm.cost()}; registry {ctx.reg.stats}', flush=True)

    write_csv(ctx.out / 'overrides_applied.csv', overrides, ['entity', 'label', 'before', 'after', 'reason', 'status'])
    write_csv(ctx.out / 'review_queue.csv', ctx.review, ['entity', 'item_key', 'label', 'reason', 'detail'])
    summary['overrides_applied'] = sum(str(o.get('status', '')).startswith('applied') for o in overrides)
    summary['review_queue_items'] = len(ctx.review)
    summary['llm'] = {**ctx.llm.usage, 'reference_cost_usd_new_calls': ctx.llm.cost()}
    summary['registry'] = ctx.reg.stats
    summary['finished_at'] = datetime.now(timezone.utc).isoformat()
    (ctx.out / 'summary.json').write_text(json.dumps(summary, indent=2))
    print(json.dumps({k: v for k, v in summary.items() if k not in ('llm', 'registry')}, indent=1))


if __name__ == '__main__':
    main()
