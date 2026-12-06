"""Score the pipeline's output for a work folder made by prepare.py.

Each prediction is translated into the dataset's gold ID space (benchmarks/crosswalk.py), and each scored mention
gets one outcome:
  correct        a translated prediction is a gold ID
  wrong          the prediction translates, but to other concepts (broader and narrower concepts count as wrong)
  no_crosswalk   the pipeline gave a registry ID that no route could translate (not necessarily wrong)
  no_prediction  no registry ID (no match, LOCAL:, not a condition)
Mentions without a gold concept (status 'nil') are reported separately: abstaining is right there.

'outcome' uses the strict routes only. 'outcome_lenient' also uses the lenient routes (crosswalk.LENIENT_ROUTES: EBI
OxO and UMLS mappings), which include related, not only equivalent, concepts; it is reported as a second score.

Writes results/per_mention.csv and results/summary.json in the work folder and prints the summary table.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

from normalize.common import jl, pre_key, read_csv, write_csv
from normalize.ontology_clients import Registry

from .catalog import DATASETS
from .crosswalk import ID_SPACES, LENIENT_ROUTES

ROOT = Path(__file__).resolve().parent.parent
OUTCOMES = ['correct', 'wrong', 'no_crosswalk', 'no_prediction']


def load_predictions(out_dir, entity):
    """{mention_id: prediction} from the pipeline's mention-level output for one entity."""
    if entity == 'drug':
        ings = {r['ingredient_id']: r for r in read_csv(out_dir / 'drug_ingredients.csv')}
        preds = {}
        for r in read_csv(out_dir / 'drug_mentions_normalized.csv'):
            ids = [i for i in jl(r.get('norm_ingredient_ids')) if not i.startswith('LOCAL:')]
            preds[r['mention_id']] = {'pred_ids': ids, 'pred_label': ' + '.join(jl(r.get('norm_ingredient_names'))),
                                      'pred_type': r.get('norm_role', ''), 'ingredients': [ings[i] for i in ids if i in ings]}
        return preds
    preds = {}
    for r in read_csv(out_dir / 'disease_mentions_normalized.csv'):
        oid = r.get('norm_ontology_id', '')
        preds[r['mention_id']] = {'pred_ids': [oid] if oid else [], 'pred_label': r.get('norm_ontology_label', ''),
                                  'pred_type': r.get('norm_condition_type') or r.get('norm_kind', '')}
    return preds


def outcome(pred, gold, lenient=False):
    if not pred['pred_ids']:
        return 'no_prediction', []
    mapped = pred['mapped'] if lenient else {k: v - LENIENT_ROUTES for k, v in pred['mapped'].items() if v - LENIENT_ROUTES}
    if not mapped:
        return 'no_crosswalk', []
    hit = sorted(set(mapped) & gold)
    return ('correct', sorted({r for h in hit for r in mapped[h]})) if hit else ('wrong', [])


def tally(rows, key='outcome', weights=None):
    """Counts and scores over scored mentions. With gold mentions as input, recall = accuracy = correct / all;
    precision = correct / mentions with a prediction (no_crosswalk counts as a prediction, so precision is not
    flattered by untranslatable IDs). weights: one per row (default 1), for unique-name scores."""
    weights = weights or [1] * len(rows)
    c = Counter()
    for r, w in zip(rows, weights):
        c[r[key]] += w
    n = sum(weights)
    s = {'mentions': round(n, 2), **{k: round(c.get(k, 0), 2) for k in OUTCOMES}}
    predicted = n - c['no_prediction']
    p = c['correct'] / predicted if predicted else 0.0
    r = c['correct'] / n if n else 0.0
    s['precision'] = round(p, 4)
    s['recall'] = round(r, 4)
    s['f1'] = round(2 * p * r / (p + r), 4) if p + r else 0.0
    s['accuracy'] = round(r, 4) if n else None
    rest = n - c['no_crosswalk']
    s['accuracy_excluding_no_crosswalk'] = round(c['correct'] / rest, 4) if rest else None
    return s


def score(workdir, output=None, cache=ROOT / 'cache/http'):
    workdir = Path(workdir)
    out_dir = Path(output) if output else workdir / 'output'
    reg = Registry(cache)
    gold = read_csv(workdir / 'gold/gold_mentions.csv')
    datasets = list(dict.fromkeys(g['dataset'] for g in gold))
    spaces = {s: ID_SPACES[s](reg) for s in {DATASETS[d]['id_space'] for d in datasets}}
    preds_by_entity = {e: load_predictions(out_dir, e) for e in {DATASETS[d]['entity'] for d in datasets}}
    for sp, space in spaces.items():
        space.prepare_gold({i for g in gold if DATASETS[g['dataset']]['id_space'] == sp and g['status'] == 'scored'
                            for i in jl(g['gold_ids'])})

    print('translating predictions into the gold ID spaces ...', flush=True)
    rows = []
    for ds in datasets:
        space = spaces[DATASETS[ds]['id_space']]
        gds = [g for g in gold if g['dataset'] == ds and g['status'] != 'composite']
        preds = {}
        for g in gds:
            p = preds_by_entity[DATASETS[ds]['entity']].get(g['mention_id'])
            if p is None:
                raise SystemExit(f'{g["mention_id"]} is missing from the pipeline output in {out_dir}; '
                                 f'run the pipeline on {workdir / "input"} first')
            preds[g['mention_id']] = p
        space.translate(preds)
        drows = []
        for g in gds:
            p = preds[g['mention_id']]
            gold_ids = jl(g['gold_ids'])
            if g['status'] == 'scored':
                want = space.gold(gold_ids)
                res, routes = outcome(p, want)
                res_l, routes_l = outcome(p, want, lenient=True)
            else:
                res = res_l = 'nil_abstained' if not p['pred_ids'] else 'nil_predicted'
                routes = routes_l = []
            drows.append({'mention_id': g['mention_id'], 'dataset': ds, 'split': g['split'], 'doc_id': g['doc_id'],
                          'mention': g['mention'], 'input_text': g['input_text'], 'status': g['status'], 'gold_ids': gold_ids,
                          'pred_ids': p['pred_ids'], 'pred_label': p['pred_label'], 'pred_type': p['pred_type'],
                          'pred_in_gold_space': sorted(p['mapped']), 'outcome': res, 'hit_routes': routes,
                          'outcome_lenient': res_l, 'hit_routes_lenient': routes_l})
        space.rescue([r for r in drows if r['status'] == 'scored'], preds)
        rows += drows

    # Published reference systems on the same mentions (they also do NER: a missed mention is 'not_detected').
    gold_by = {g['mention_id']: g for g in gold}
    base = defaultdict(list)
    ref_path = workdir / 'gold/references.csv'
    for b in read_csv(ref_path) if ref_path.exists() else []:
        g = gold_by[b['mention_id']]
        if g['status'] != 'scored':
            continue
        space = spaces[DATASETS[g['dataset']]['id_space']]
        pred, want = space.gold(jl(b['pred_ids'])), space.gold(jl(g['gold_ids']))
        res = 'not_detected' if b['detected'] != 'True' else 'no_prediction' if not pred else 'correct' if pred & want else 'wrong'
        base[(g['dataset'], b['system'])].append(res)

    summary = {'note': 'Mention-level accuracy against gold IDs after translating predictions; see benchmarks/score.py.'}
    for ds in datasets:
        dr = [r for r in rows if r['dataset'] == ds]
        scored = [r for r in dr if r['status'] == 'scored']
        # Unique names: each (name, gold) pair counts once. When its mentions got different outcomes (one decision per
        # document with context), each outcome counts with its share of the pair's mentions.
        size = Counter((pre_key(r['input_text']), tuple(sorted(r['gold_ids']))) for r in scored)
        uniq_w = [1 / size[(pre_key(r['input_text']), tuple(sorted(r['gold_ids'])))] for r in scored]
        nil = [r for r in dr if r['status'] == 'nil']
        s = {'split': dr[0]['split'] if dr else '', 'pipeline': tally(scored),
             'pipeline_unique_names': tally(scored, weights=uniq_w),
             'pipeline_lenient': tally(scored, 'outcome_lenient'),
             'hit_routes': dict(Counter('+'.join(r['hit_routes']) for r in scored if r['outcome'] == 'correct')),
             'nil_mentions': {'mentions': len(nil), 'abstained': sum(r['outcome'] == 'nil_abstained' for r in nil)},
             'composite_mentions_excluded': sum(g['dataset'] == ds and g['status'] == 'composite' for g in gold)}
        if DATASETS[ds]['entity'] == 'drug':
            s['predictions_with_several_ingredients'] = sum(len(r['pred_ids']) > 1 for r in scored)
        for (bd, system), res in base.items():
            if bd == ds:
                c = Counter(res)
                det = len(res) - c['not_detected']
                s[f'reference_{system}'] = {'mentions': len(res), 'correct': c['correct'], 'not_detected': c['not_detected'],
                                            'accuracy': round(c['correct'] / len(res), 4),
                                            'accuracy_on_detected': round(c['correct'] / det, 4) if det else None}
        summary[ds] = s

    res_dir = workdir / 'results'
    write_csv(res_dir / 'per_mention.csv', rows)
    (res_dir / 'summary.json').write_text(json.dumps(summary, indent=2))

    print(f'\n{"dataset":<16} {"split":<6} {"n":>6} {"P":>6} {"R=acc":>6} {"F1":>6} {"acc*":>6} {"correct":>7} {"wrong":>6} {"no_xw":>6} {"no_pred":>7} {"F1~":>6}   unique-name F1')
    for ds in datasets:
        s = summary[ds]
        p, u, lp = s['pipeline'], s['pipeline_unique_names'], s['pipeline_lenient']
        if not p['mentions']:
            continue
        print(f'{ds:<16} {s["split"]:<6} {p["mentions"]:>6} {p["precision"]:>6.3f} {p["recall"]:>6.3f} {p["f1"]:>6.3f} '
              f'{p["accuracy_excluding_no_crosswalk"] or 0:>6.3f} {p["correct"]:>7} {p["wrong"]:>6} {p["no_crosswalk"]:>6} '
              f'{p["no_prediction"]:>7} {lp["f1"]:>6.3f}   {u["f1"]:.3f} (n={u["mentions"]:g})')
        for k, v in s.items():
            if k.startswith('reference_'):
                print(f'  {k[10:]} (reference){"":<4} {v["mentions"]:>6}        {v["accuracy"]:>6.3f}   (recall; on detected spans {v["accuracy_on_detected"]})')
    print('P = correct / mentions with a prediction; R = acc = correct / all; '
          'acc* = accuracy leaving out predictions that could not be translated into the gold ID space; '
          'F1~ = F1 with the lenient routes (OxO, UMLS) added')
    print(f'per-mention results: {res_dir / "per_mention.csv"}')
    return summary
