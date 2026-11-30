"""Build input/drug_mentions.csv and input/disease_mentions.csv from the organ-chip project's step 0 snapshot.

Only needed to regenerate the bundled inputs; the pipeline itself never reads the organ-chip project.

    python tools/build_inputs_from_ooc.py /path/to/organ_chip_analysis_model_merge/inputs

Rows keep the snapshot order (outcomes.csv for drugs, models.csv for diseases) because the first label variant and
the first two contexts of each label follow that order, and they are part of the cached GPT items.
"""
from __future__ import annotations

import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from normalize.common import jl, read_csv, write_csv  # noqa: E402
from normalize.diseases import tumor_label  # noqa: E402

csv.field_size_limit(sys.maxsize)


def main(src):
    src = Path(src)
    outcomes = read_csv(src / 'outcomes.csv')
    drugs = [{'pmid': r['pmid'], 'outcome_id': r['outcome_id'], 'model_id': r['model_id'], 'study_id': r['study_group_id'],
              'intervention': r['intervention'], 'dose': r['dose'], 'readout': r['readout']} for r in outcomes]

    titles = {r['pmid']: r['title'] for r in outcomes}
    model_drugs = defaultdict(Counter)
    for r in outcomes:
        model_drugs[r['pmid'] + ':' + r['model_id']][r['intervention']] += 1
    diseases = []
    for m in read_csv(src / 'models.csv'):
        mk = m['pmid'] + ':' + m['model_id']
        organs = [o['name'] for o in jl(m['organ_components']) if o.get('role') == 'experimental_target']
        ctx = {'pmid': m['pmid'], 'model_id': m['model_id'], 'study_id': m['study_group_id'],
               'organs': json.dumps(organs, ensure_ascii=False),
               'condition': (jl(m['experimental_condition'], {}) or {}).get('description', ''),
               'interventions': json.dumps([d for d, _ in model_drugs[mk].most_common(4)], ensure_ascii=False),
               'title': titles.get(m['pmid'], '')}
        for d in jl(m['diseases_modeled']):
            diseases.append({**ctx, 'source': 'disease_modeled', 'label': d['name'] if isinstance(d, dict) else d})
        for t in jl(m['tumor_origins']):
            diseases.append({**ctx, 'source': 'tumor_origin', 'label': tumor_label(t.get('histology'), t.get('primary_site'))})
    cols = ['pmid', 'model_id', 'study_id', 'source', 'label', 'organs', 'condition', 'interventions', 'title']
    write_csv(ROOT / 'input/drug_mentions.csv', drugs)
    write_csv(ROOT / 'input/disease_mentions.csv', diseases, cols)
    print(f'{len(drugs)} drug mentions, {len(diseases)} disease mentions')


if __name__ == '__main__':
    main(sys.argv[1])
