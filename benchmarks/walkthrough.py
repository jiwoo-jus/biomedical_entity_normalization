"""Write a step-by-step walkthrough of real pipeline calls for a few mentions of a benchmark work folder.

Everything in the walkthrough is copied from the work folder: the input row, the gold IDs, each GPT call's system
prompt, the item sent and the answer (output/llm_requests/), the registry or ontology candidates, the decision and
the score. For each code decision it also says why GPT was or was not needed (the automatic acceptance rules of
normalize/drugs.py drug_auto_accept and normalize/diseases.py ground_ontology).

    python -m benchmarks walkthrough --workdir benchmarks/runs/dev150_context
    python -m benchmarks walkthrough --workdir ... --mentions bc5cdr_chemical:dev:02264,bc5cdr_disease:dev:00002 \\
        --out benchmarks/WALKTHROUGH.md

Without --mentions it picks four examples: a drug and a disease decided in code, and a drug and a disease decided by
GPT, each scored correct if possible. Raw GPT logs exist only for calls made in that work folder's run (cached
answers write no log), so pick mentions from a run that made the calls.
"""
from __future__ import annotations

import csv
import glob
import json
import os
from pathlib import Path

from normalize.common import pre_key
from normalize.diseases import disease_ontologies
from normalize.profiles import ONTOLOGY_NAMES, load_profile

AUTO_DRUG = ('registry_exact_name',)
AUTO_DISEASE = ('ontology_exact_label', 'ontology_exact_synonym')


def read(path):
    with open(path, newline='') as f:
        return list(csv.DictReader(f))


class Run:
    def __init__(self, workdir):
        self.w = Path(workdir)
        out = self.w / 'output'
        self.pm = {r['mention_id']: r for r in read(self.w / 'results/per_mention.csv')}
        self.inp = {r['mention_id']: r for f in ('drug', 'disease') if (self.w / f'input/{f}_mentions.csv').exists()
                    for r in read(self.w / f'input/{f}_mentions.csv')}
        self.drug_m = {r['mention_id']: r for r in read(out / 'drug_mentions_normalized.csv')} \
            if (out / 'drug_mentions_normalized.csv').exists() else {}
        self.dis_m = {r['mention_id']: r for r in read(out / 'disease_mentions_normalized.csv')} \
            if (out / 'disease_mentions_normalized.csv').exists() else {}
        self.decisions = read(out / 'drug_component_decisions.csv') if (out / 'drug_component_decisions.csv').exists() else []
        self.dis_cw = {r['label_key']: r for r in read(out / 'disease_label_crosswalk.csv')} \
            if (out / 'disease_label_crosswalk.csv').exists() else {}
        summary = json.loads((out / 'summary.json').read_text())
        try:
            self.profile = load_profile(summary.get('profile', 'literature'))
        except (SystemExit, ValueError):
            self.profile = None
        self.calls = []
        for d in sorted(glob.glob(str(out / 'llm_requests/*/*'))):
            if not os.path.exists(f'{d}/validated.json'):
                continue
            msgs = json.load(open(f'{d}/request_0.json'))['body']['messages']
            self.calls.append({'dir': d, 'task': Path(d).parent.name, 'system': msgs[0]['content'],
                               'user': msgs[1]['content'], 'answer': json.load(open(f'{d}/validated.json'))})

    def call(self, task, key):
        """(call, item sent, answer, batch size) of the logged call of `task` that contained `key`."""
        for c in self.calls:
            if c['task'] == task and f'"{key}"' in c['user']:
                items = json.loads(c['user'].split('INPUT ITEMS (JSON):\n', 1)[1])
                item = next(i for i in items if i['key'] == key)
                ans = next(x for x in c['answer']['items'] if x['key'] == key)
                return c, item, ans, len(items)
        return None, None, None, 0


# ----------------------------------------------------------------------------- why code did or did not decide
def _names(c):
    return '/'.join(f"'{n}'" for n in c.get('matched_names', []))


def _list(cs):
    return ', '.join(c['label'] + (f' (found by {_names(c)})' if c.get('matched_names') else '') for c in cs)


def drug_rule(kind, std, cands):
    """Why drug_auto_accept did or did not accept, from the candidates (dicts with id, label, matched_names)."""
    by = lambda p: [c for c in cands if c['id'].startswith(p)]
    chem, rx, hg = by('CID:'), by('RXCUI:'), by('HGNC:')
    if kind in ('small_molecule', 'peptide'):
        if len(chem) != 1:
            return False, (f'{len(chem)} PubChem candidates: {_list(chem)}' if chem else 'no PubChem candidate') + \
                '. The rule needs exactly one.'
        names = [n.lower() for n in chem[0].get('matched_names', [])]
        if names and std.lower() not in names:
            return False, f"the only PubChem candidate, {chem[0]['label']}, was found by {_names(chem[0])}, not by the " \
                          f"standard name '{std}'."
        if len(rx) > 1:
            return False, f'{len(rx)} RxNorm candidates: {_list(rx)}. The rule allows at most one.'
        return True, f"exactly one PubChem candidate ({chem[0]['label']}), found by the standard name '{std}', and " \
                     f"{len(rx)} RxNorm candidate(s)."
    if kind == 'protein':
        return (len(hg) == 1, f'{len(hg)} HGNC candidate(s): {_list(hg)}. The rule needs exactly one.')
    if kind in ('microorganism', 'virus'):
        return (len(cands) == 1, f'{len(cands)} candidate(s) in total. The rule needs exactly one.')
    if kind == 'antibody':
        ok = len(rx) == 1 and rx[0]['label'].lower() == std.lower()
        return ok, f'{len(rx)} RxNorm candidate(s): {_list(rx)}. The rule needs exactly one, named like the standard name.'
    return False, f"kind '{kind}' has no automatic rule, so GPT always decides."


def disease_rule(prof, prop, label, row):
    """Why ground_ontology did or did not accept in code."""
    order = disease_ontologies(prof, prop) if prof else []
    names = ', '.join(ONTOLOGY_NAMES.get(o, o) for o in order) or '(unknown)'
    targets = sorted({prop['standard_name'], label}, key=len)
    said = ' or '.join(f"'{t}'" for t in targets)
    method, oid = row['method'], row['ontology_id']
    if method in AUTO_DISEASE:
        onto = oid.split(':')[0].lower()
        before = [ONTOLOGY_NAMES.get(o, o) for o in order[:order.index(onto)]] if onto in order else []
        what = 'label' if method == 'ontology_exact_label' else 'synonym'
        return (f'Search order: {names}. '
                + (f"{', '.join(before)} had no candidate whose label or synonym equals {said}. " if before else '')
                + f"In {ONTOLOGY_NAMES.get(onto, onto)}, exactly one candidate's {what} equals {said} "
                  f"(ignoring case and punctuation): {oid} \"{row['ontology_label']}\". Code accepted it, so GPT was not asked.")
    return (f'Search order: {names}. No ontology had exactly one candidate whose label or synonym equals {said} '
            f'(ignoring case and punctuation), so GPT chose among all candidates.')


# ----------------------------------------------------------------------------- document
class Writer:
    def __init__(self, run):
        self.run, self.lines, self.shown = run, [], set()

    def w(self, s=''):
        self.lines.append(s)

    def gpt(self, title, task, key):
        c, item, ans, n = self.run.call(task, key)
        self.w(f'\n### {title}\n')
        if not c:
            self.w('No logged GPT call for this item: code decided, or the answer came from the cache.')
            return None, None
        self.w(f'- Log: `{os.path.relpath(c["dir"], self.run.w)}/` (one API call with {n} items; `request_0.json` is '
               'what was sent, `validated.json` the checked answer)')
        if task not in self.shown:
            self.shown.add(task)
            self.w('\n**System prompt** (the same for every call of this task in this run):\n\n```text\n' + c['system'] + '\n```')
        else:
            self.w('\n**System prompt:** shown above for this task.')
        self.w('\n**This item in the user message** (the message lists every item of the batch as JSON after '
               '`INPUT ITEMS (JSON):`):\n\n```json\n' + json.dumps(item, indent=1, ensure_ascii=False) + '\n```')
        self.w('\n**GPT answer for this item:**\n\n```json\n' + json.dumps(ans, indent=1, ensure_ascii=False) + '\n```')
        return item, ans

    def head(self, kind, mid):
        m, i = self.run.pm[mid], self.run.inp[mid]
        self.w(f'\n## {kind} example: "{i["text"]}" (`{mid}`)\n')
        self.w(f'- **Input row:** text = `{i["text"]}`, doc_id = `{i["doc_id"]}`'
               + (f', sentence = "{i["sentence"]}"' if i.get('sentence') else ''))
        self.w(f'- **Gold:** `{m["gold_ids"]}` (from `gold/gold_mentions.csv`, never shown to the pipeline)')

    def score(self, mid):
        m = self.run.pm[mid]
        self.w(f'- **Score** (`results/per_mention.csv`): prediction in the gold ID space = `{m["pred_in_gold_space"]}`, '
               f'outcome = **`{m["outcome"]}`**, routes = `{m["hit_routes"]}`')

    def drug(self, mid):
        run = self.run
        nm = run.drug_m[mid]
        key = nm['norm_label_key']
        self.head('Drug', mid)
        _, ans = self.gpt('Step 1: parse the label into agents (GPT, `drug_propose`)', 'drug_propose', key)
        comps = (ans or {}).get('components') or []
        for comp in comps:
            dec = next((r for r in run.decisions if pre_key(r['standard_name']) == pre_key(comp['standard_name'])), None)
            if not dec:
                continue
            ck = dec['component_key']
            _, adj_item, _, _ = run.call('drug_adjudicate', ck)
            cands = adj_item['candidates'] if adj_item else \
                [{'id': c.split(' ', 1)[0], 'label': c.split(' ', 1)[1] if ' ' in c else ''} for c in json.loads(dec['candidates'] or '[]')]
            self.w(f'\n### Step 2: registry search for "{comp["standard_name"]}" (code)\n')
            self.w(f'Agents with this standard name are merged across labels into component `{ck}` and looked up with the '
                   f'search names {comp["search_names"]}. Candidates:\n\n```text\n'
                   + '\n'.join(f'{c["id"]} {c["label"]}' + (f'   <- found by {_names(c)}' if c.get('matched_names') else '')
                               for c in cands) + '\n```')
            ok, why = drug_rule(dec['kind'], dec['standard_name'], cands)
            self.w(f'\n**Automatic acceptance:** {"accepted" if dec["method"] in AUTO_DRUG else "not accepted"} - {why}')
            if dec['method'] not in AUTO_DRUG:
                self.gpt('Step 3: choose among the candidates (GPT, `drug_adjudicate`)', 'drug_adjudicate', ck)
            self.w('\n### Step 4: result\n')
            self.w(f'- **Decision** (`output/drug_component_decisions.csv`): ingredient_id = `{dec["ingredient_id"]}`, '
                   f'match = `{dec["match"]}`, method = `{dec["method"]}`' + (f', note = "{dec["note"]}"' if dec['note'] else ''))
        self.w(f'- **Mention row** (`output/drug_mentions_normalized.csv`): role = `{nm["norm_role"]}`, '
               f'ingredient_ids = `{nm["norm_ingredient_ids"]}`')
        self.score(mid)

    def disease(self, mid):
        run = self.run
        nm = run.dis_m[mid]
        key = nm['norm_label_key']
        row = run.dis_cw[key]
        self.head('Disease', mid)
        _, prop = self.gpt('Step 1: describe the label (GPT, `disease_propose`)', 'disease_propose', key)
        self.w('\n### Step 2: ontology search (code)\n')
        self.w('Candidates from EBI OLS, as recorded in `output/disease_label_crosswalk.csv` (first 8):\n\n```text\n'
               + '\n'.join(json.loads(row['candidates'] or '[]')) + '\n```')
        if prop:
            self.w(f'\n**Automatic acceptance:** {disease_rule(run.profile, prop, row["label"], row)}')
        if row['method'] not in AUTO_DISEASE:
            self.gpt('Step 3: choose among the candidates (GPT, `disease_adjudicate`)', 'disease_adjudicate', key)
        self.w('\n### Step 4: result\n')
        attrs = ', '.join(f'{k} = `{row[k]}`' for k in ('kind', 'neoplastic', 'etiology', 'condition_type', 'inducing_agent')
                          if row.get(k) not in (None, ''))
        self.w(f'- **Decision** (`output/disease_label_crosswalk.csv`): ontology_id = `{row["ontology_id"]}` '
               f'"{row["ontology_label"]}", match = `{row["match"]}`, method = `{row["method"]}`; {attrs}')
        self.score(mid)


def pick_examples(run):
    """A drug and a disease decided in code and by GPT, preferring correct ones with a logged GPT call."""
    def first(pairs, auto):
        for want in ('correct', None):
            for mid, ok in pairs:
                if ok is auto and (want is None or run.pm[mid]['outcome'] == want):
                    return mid
    drug_pairs = []
    for mid, nm in run.drug_m.items():
        if mid not in run.pm or run.pm[mid]['status'] != 'scored' or not run.call('drug_propose', nm['norm_label_key'])[0]:
            continue
        names = json.loads(nm['norm_ingredient_names'] or '[]')
        dec = next((r for r in run.decisions if names and pre_key(r['standard_name']) == pre_key(names[0])), None)
        if dec:
            drug_pairs.append((mid, dec['method'] in AUTO_DRUG))
    dis_pairs = [(mid, run.dis_cw[nm['norm_label_key']]['method'] in AUTO_DISEASE) for mid, nm in run.dis_m.items()
                 if mid in run.pm and run.pm[mid]['status'] == 'scored' and run.call('disease_propose', nm['norm_label_key'])[0]
                 and run.dis_cw[nm['norm_label_key']]['ontology_id']]
    return [m for m in (first(drug_pairs, True), first(drug_pairs, False), first(dis_pairs, True), first(dis_pairs, False)) if m]


def walkthrough(workdir, mentions=None, out=None):
    run = Run(workdir)
    mentions = mentions or pick_examples(run)
    wr = Writer(run)
    wr.w(f'# Pipeline walkthrough: real calls from `{run.w.name}`\n')
    wr.w(f'Profile `{run.profile.name if run.profile else "?"}`. Everything below is copied from the work folder '
         f'`{run.w}`; nothing is generated again. Paths are relative to that folder, which is a local run folder and '
         f'not part of the repository. Regenerate with `python -m benchmarks walkthrough --workdir <work folder>`.')
    wr.w('\nEach example follows one mention: (1) GPT reads the label, (2) code searches the registries or ontologies, '
         '(3) GPT chooses among the candidates unless an automatic acceptance rule (see the README, "What each step '
         'does") already decided, (4) the decision and its score. "Automatic acceptance" explains for each case why '
         'the rule did or did not apply.')
    for mid in mentions:
        if mid in run.drug_m:
            wr.drug(mid)
        elif mid in run.dis_m:
            wr.disease(mid)
        else:
            raise SystemExit(f'{mid} is not in the pipeline output of {workdir}')
    out = Path(out) if out else run.w / 'WALKTHROUGH.md'
    out.write_text('\n'.join(wr.lines) + '\n')
    print(f'wrote {out} ({len(mentions)} mentions: {", ".join(mentions)})')
    return out
