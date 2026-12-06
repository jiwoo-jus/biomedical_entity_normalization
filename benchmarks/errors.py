"""Break down the mentions a work folder's pipeline output did not get right, and score it under alternative rules.

Categories (results/per_mention.csv outcome, refined with MeSH tree numbers from the CTD vocabularies):
  wrong: broader / narrower      the prediction is an ancestor / a descendant of the gold concept in MeSH
  wrong: sibling                 prediction and gold share a MeSH parent
  wrong: drug-induced variant    disease sets: the gold concept is a drug- or chemical-induced concept and the
                                 prediction is the general one (a BC5CDR annotation convention)
  wrong: unrelated               no MeSH relation found (MeSH relations across tree branches and OMIM gold IDs are
                                 not seen, so this overcounts)
  no_crosswalk                   the prediction is outside MeSH and could not be translated: not evaluable
  no_prediction: abbreviation    short mention with two or more capitals, no ID returned
  no_prediction: other

Scores (F1):
  A  as scored (no_crosswalk counts as wrong)
  D  A, with the not-evaluable mentions that a review judged to be the same concept counted as correct
     (needs --review, a CSV with dataset, mention, pred_label and judgment = same / narrower / broader / wrong)
  B  not-evaluable mentions left out of the scored set
  C  B, with broader, narrower and drug-induced-variant predictions counted as correct

    python -m benchmarks errors --workdir benchmarks/runs/dev150_context [--review benchmarks/not_evaluable_review.csv]
"""
from __future__ import annotations

import csv
import json
import re
from collections import Counter
from pathlib import Path

from normalize.common import pre_key

from .crosswalk import ctd_rows
from .formats import clean_id

ORDER = ['correct', 'wrong: broader', 'wrong: narrower', 'wrong: sibling', 'wrong: drug-induced variant', 'wrong: unrelated',
         'no_crosswalk', 'no_prediction: abbreviation', 'no_prediction: other']
NEAR = ('wrong: broader', 'wrong: narrower', 'wrong: drug-induced variant')
DRUG_WORDS = re.compile(r'drug|chemical|induced|toxicity|poisoning|adverse', re.I)


def mesh_info():
    info = {}
    for name, idf, namef in (('CTD_diseases.tsv.gz', 'DiseaseID', 'DiseaseName'), ('CTD_chemicals.tsv.gz', 'ChemicalID', 'ChemicalName')):
        for f in ctd_rows(name):
            info[clean_id(f[idf])] = {'name': f[namef], 'trees': [t for t in f.get('TreeNumbers', '').split('|') if t],
                                      'parents': {clean_id(p) for p in f.get('ParentIDs', '').split('|') if p}}
    return info


def relation(info, preds, golds):
    """Closest MeSH relation of any predicted concept to any gold concept, seen from the prediction."""
    rank = ['broader', 'narrower', 'sibling', 'unrelated']
    best = 'unrelated'
    for p in preds:
        for g in golds:
            pi, gi = info.get(p), info.get(g)
            if not pi or not gi:
                continue
            if p in gi['parents'] or any(gt.startswith(pt + '.') for pt in pi['trees'] for gt in gi['trees']):
                r = 'broader'
            elif g in pi['parents'] or any(pt.startswith(gt + '.') for pt in pi['trees'] for gt in gi['trees']):
                r = 'narrower'
            elif ({pt.rsplit('.', 1)[0] for pt in pi['trees'] if '.' in pt} & {gt.rsplit('.', 1)[0] for gt in gi['trees'] if '.' in gt}
                  or pi['parents'] & gi['parents']):
                r = 'sibling'
            else:
                r = 'unrelated'
            best = min(best, r, key=rank.index)
    return best


def category(info, r):
    o = r['outcome']
    if o in ('correct', 'no_crosswalk'):
        return o
    if o == 'no_prediction':
        t = r['input_text'].strip()
        return 'no_prediction: abbreviation' if len(t) <= 6 and re.search(r'[A-Z]{2}', t) else 'no_prediction: other'
    golds, preds = json.loads(r['gold_ids']), json.loads(r['pred_in_gold_space'])
    gnames = ' '.join(info.get(g, {}).get('name', '') for g in golds)
    pnames = ' '.join(info.get(p, {}).get('name', '') for p in preds)
    if r['dataset'].endswith('disease') and DRUG_WORDS.search(gnames) and not DRUG_WORDS.search(pnames):
        return 'wrong: drug-induced variant'
    return f'wrong: {relation(info, preds, golds)}'


def merge(c, rename):
    out = Counter()
    for k, v in c.items():
        out[rename.get(k, k)] += v
    return out


def f1(c, credit=(), drop=()):
    n = sum(v for k, v in c.items() if k not in drop)
    correct = sum(v for k, v in c.items() if k == 'correct' or k in credit)
    pred = n - sum(v for k, v in c.items() if k.startswith('no_prediction'))
    p, r = (correct / pred if pred else 0), (correct / n if n else 0)
    return round(2 * p * r / (p + r), 4) if p + r else 0.0


def analyse(workdir, review=None):
    workdir = Path(workdir)
    info = mesh_info()
    rows = [r for r in csv.DictReader(open(workdir / 'results/per_mention.csv')) if r['status'] == 'scored']
    same = set()
    if review:
        for v in csv.DictReader(open(review)):
            if v['judgment'] == 'same':
                same.add((v['dataset'], pre_key(v['mention']), pre_key(v['pred_label'])))
    for r in rows:
        r['category'] = category(info, r)
        if r['category'] == 'no_crosswalk' and (r['dataset'], pre_key(r['input_text']), pre_key(r['pred_label'])) in same:
            r['category'] = 'no_crosswalk: same concept'
    datasets = list(dict.fromkeys(r['dataset'] for r in rows))
    out = {}
    for d in datasets:
        dr = [r for r in rows if r['dataset'] == d]
        size = Counter((pre_key(r['input_text']), r['gold_ids']) for r in dr)
        for unit in ('mentions', 'unique_names'):
            c = Counter()
            for r in dr:
                c[r['category']] += 1 if unit == 'mentions' else 1 / size[(pre_key(r['input_text']), r['gold_ids'])]
            base = merge(c, {'no_crosswalk: same concept': 'no_crosswalk'})
            out.setdefault(d, {})[unit] = {
                'categories': {k: round(base.get(k, 0), 2) for k in ORDER},
                'not_evaluable_same_concept': round(c.get('no_crosswalk: same concept', 0), 2),
                'f1': {'A': f1(base), 'D': f1(merge(c, {'no_crosswalk: same concept': 'correct'})) if review else None,
                       'B': f1(base, drop=('no_crosswalk',)), 'C': f1(base, credit=NEAR, drop=('no_crosswalk',))}}
    (workdir / 'results/errors.json').write_text(json.dumps(out, indent=2))
    with open(workdir / 'results/error_categories.csv', 'w', newline='') as f:
        w = csv.DictWriter(f, ['mention_id', 'dataset', 'input_text', 'gold_ids', 'pred_ids', 'pred_label', 'outcome', 'category'],
                           extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)
    short = lambda d: d.replace('_chemical', '-chem').replace('_disease', '-dis')
    print(f'{"category (mentions)":<32}' + ''.join(f'{short(d):>14}' for d in datasets))
    for k in ORDER:
        print(f'{k:<32}' + ''.join(f'{out[d]["mentions"]["categories"][k]:>14g}' for d in datasets))
    if review:
        print(f'{"  of which same concept":<32}' + ''.join(f'{out[d]["mentions"]["not_evaluable_same_concept"]:>14g}' for d in datasets))
    print(f'\n{"F1 (mentions / unique names)":<32}' + ''.join(f'{short(d):>14}' for d in datasets))
    for k, title in (('A', 'A as scored'), ('D', 'D + same concept correct'), ('B', 'B not evaluable left out'),
                     ('C', 'C B + near misses correct')):
        if k == 'D' and not review:
            continue
        print(f'{title:<32}' + ''.join(f'{out[d]["mentions"]["f1"][k]:>7.3f}/{out[d]["unique_names"]["f1"][k]:.3f}' for d in datasets))
    print(f'\nwrote {workdir / "results/errors.json"} and error_categories.csv')
    return out
