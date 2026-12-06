"""Disease and condition normalization (disease labels and tumor origins).

Per unique label:
  1. GPT-5.4 classifies the condition type (disease, cancer, induced injury, pathological process,
     physiological state, not a condition) and proposes a standard name and search names.
  2. Candidates are retrieved from MONDO, EFO, HP and GO through the EBI Ontology Lookup Service, in an order
     that depends on the condition type. An exact label (or unique exact synonym) match is accepted in code;
     otherwise GPT chooses one retrieved candidate or none, with one retry round of new search names.
  3. oncotree stage: every cancer label also gets an OncoTree code chosen by GPT among OncoTree candidates.
  4. disease_family stage: a family level is chosen by GPT among the concept's own ontology ancestors (checked in
     code), with 1 or 2 disease areas; equivalent families from different ontologies are then consolidated.
  5. Reviewed corrections from the profile's overrides file are applied (family merges, per-label fixes).
Steps 3 and 4 run only when the profile turns them on. The profile also sets the input columns, the context shown to
GPT and the prompt wording (normalize/profiles.py).
"""
from __future__ import annotations

from collections import defaultdict

from . import prompts as V
from .common import (ADJ_SCHEMA, RETRY_SCHEMA, Groups, apply_label_overrides, check_choice, dedupe, gpt_view, item_id, pmap,
                     pre_key, short, write_csv)
from .entity_llm import S, arr, enum, nullable, obj
from .profiles import ONTOLOGY_NAMES


# ============================================================================= ONTOLOGY GROUNDING (shared)
TARGET_SLOTS, TARGET_ROWS, TARGET_NAMES, TARGET_CAP = 10, (5, 10), 6, 24  # search depth for the target ontology


def ontology_candidates(reg, names, ontologies, target=None):
    """Candidates per ontology in priority order, so lower-priority ontologies cannot crowd out the preferred one.
    With a target ontology (profile grounding.disease_target), it is searched with more names and rows and keeps
    TARGET_SLOTS candidates; the other ontologies share the rest."""
    out = {}
    if target in ontologies:
        others = len(ontologies) - 1
        per_onto = {o: TARGET_SLOTS if o == target else max(3, (TARGET_CAP - TARGET_SLOTS) // max(others, 1)) for o in ontologies}
        depth = {o: (TARGET_NAMES, *TARGET_ROWS) if o == target else (4, 3, 6) for o in ontologies}
        cap = TARGET_CAP
    else:
        per = 16 if len(ontologies) == 1 else max(4, 16 // len(ontologies))
        per_onto, depth = dict.fromkeys(ontologies, per), dict.fromkeys(ontologies, (4, 3, 6))
        cap = 16 if len(ontologies) == 1 else 20
    for onto in ontologies:
        got = {}
        n_names, exact_rows, rows = depth[onto]
        for n in dedupe(names)[:n_names]:
            for h in reg.ols_search(n, [onto], rows=exact_rows, exact=True) + reg.ols_search(n, [onto], rows=rows):
                got.setdefault(h['id'], {'id': h['id'], 'label': h['label'], 'synonyms': h['synonyms'][:5], 'definition': short(h['definition'], 140),
                                         '_all_synonyms': h['synonyms']})  # matching uses all synonyms; GPT sees five
        out.update(list(got.items())[:per_onto[onto]])
    return list(out.values())[:cap]


def ground_ontology(ctx, task, terms, what, sources, extra='', target=None):
    """terms: {key: {label, standard_name, search_names, context, ontologies}} -> {key: decision}.

    Exact label (then unique exact synonym) matches are accepted in code; everything else is chosen by GPT
    among retrieved candidates, with one retry round of new search names for unmatched terms. With a target
    ontology, only its exact matches are accepted in code, and all candidates are recorded (otherwise the first 8)."""
    reg, llm = ctx.reg, ctx.llm
    cands, out = {}, {}
    keep = TARGET_CAP if target else 8
    keys = [k for k, t in terms.items() if t['ontologies'] and t['standard_name']]
    found = pmap(lambda k: ontology_candidates(reg, [terms[k]['standard_name'], *terms[k]['search_names']], terms[k]['ontologies'],
                                               target), keys)
    for k, c in zip(keys, found):
        t = terms[k]
        cands[k] = c
        # Ontologies are listed in priority order (e.g. MONDO before EFO/HP): the first ontology with an exact
        # label or synonym match decides, so a phenotype term never displaces an equally named disease term.
        cands[k].sort(key=lambda c: t['ontologies'].index(c['id'].split(':')[0].lower()))
        targets = {pre_key(t['standard_name']), pre_key(t['label'])}
        for onto in ([target] if target in t['ontologies'] else t['ontologies']):
            pool = [c for c in cands[k] if c['id'].lower().startswith(onto + ':')]
            by_label = [c for c in pool if pre_key(c['label']) in targets]
            by_syn = [c for c in pool if any(pre_key(s) in targets for s in c['_all_synonyms'])]
            if len(by_label) == 1:
                out[k] = {'id': by_label[0]['id'], 'label': by_label[0]['label'], 'match': 'exact', 'confidence': 'high', 'method': 'ontology_exact_label'}
            elif not by_label and len(by_syn) == 1:
                out[k] = {'id': by_syn[0]['id'], 'label': by_syn[0]['label'], 'match': 'synonym', 'confidence': 'high', 'method': 'ontology_exact_synonym'}
            if by_label or by_syn:
                break
    system = ctx.prompts.ONTOLOGY_ADJUDICATE.format(what=what, sources=sources, extra=extra)

    def adj_items(keys):
        return [{'key': k, 'label': terms[k]['label'], 'standard_name': terms[k]['standard_name'], 'context': terms[k].get('context'),
                 'candidates': [{f: v for f, v in c.items() if f != '_all_synonyms'} for c in cands[k]]} for k in keys]

    def take(res, method):
        for k, r in res.items():
            if r['chosen_id']:
                lab = next(c['label'] for c in cands[k] if c['id'] == r['chosen_id'])
                out[k] = {'id': r['chosen_id'], 'label': lab, 'match': r['match'], 'confidence': r['confidence'], 'method': method}

    take(llm.run(task + '_adjudicate', V.PROMPT_VERSION, system, adj_items([k for k in cands if k not in out and cands[k]]),
                 ADJ_SCHEMA, batch_size=12, check=check_choice), 'gpt_choice_among_ontology_candidates')
    retry = [{'key': k, 'label': terms[k]['label'], 'standard_name': terms[k]['standard_name'], 'failed_search_names':
              dedupe([terms[k]['standard_name'], *terms[k]['search_names']])} for k in cands if k not in out]
    if retry:
        names = llm.run(task + '_retry_names', V.PROMPT_VERSION, ctx.prompts.ONTOLOGY_RETRY.format(what=what, sources=sources), retry,
                        RETRY_SCHEMA, batch_size=25)
        todo = []
        found = pmap(lambda it: ontology_candidates(reg, names[it['key']]['search_names'], terms[it['key']]['ontologies'], target),
                     retry)
        for it, new in zip(retry, found):
            new = [c for c in new if c['id'] not in {x['id'] for x in cands[it['key']]}]
            if new:
                cands[it['key']] = (cands[it['key']] + new)[:TARGET_CAP if target else 20]
                todo.append(it['key'])
        take(llm.run(task + '_adjudicate_retry', V.PROMPT_VERSION, system, adj_items(todo), ADJ_SCHEMA, batch_size=12,
                     check=check_choice), 'gpt_choice_after_retry_search')
    if target:
        to_target(ctx, task, terms, out, cands, target)
    for k, d in out.items():
        d['candidates'] = [f'{c["id"]} {c["label"]}' for c in cands.get(k, [])][:keep]
    for k in terms:
        if k not in out:
            out[k] = {'id': '', 'label': '', 'match': 'none', 'confidence': '', 'method': 'no_ontology_match' if terms[k]['ontologies'] else 'not_groundable',
                      'candidates': [f'{c["id"]} {c["label"]}' for c in cands.get(k, [])][:keep]}
    return out


def to_target(ctx, task, terms, out, cands, target):
    """Where GPT chose a concept outside the target ontology although target candidates were retrieved, ask which
    target candidate is the same concept; if one is, it replaces the choice, and the first choice is kept as
    first_choice_id."""
    in_target = lambda cid: cid.split(':')[0].lower() == target
    todo = {k: d for k, d in out.items() if d['id'] and not in_target(d['id']) and any(in_target(c['id']) for c in cands.get(k, []))}
    if not todo:
        return
    clean = lambda c: {f: v for f, v in c.items() if f != '_all_synonyms'}
    items = [{'key': k, 'label': terms[k]['label'],
              'chosen': clean(next((c for c in cands[k] if c['id'] == d['id']), {'id': d['id'], 'label': d['label']})),
              'candidates': [clean(c) for c in cands[k] if in_target(c['id'])]} for k, d in todo.items()]
    system = ctx.prompts.TARGET_EQUIVALENT.format(target=ONTOLOGY_NAMES[target])
    res = ctx.llm.run(task + '_target_equivalent', V.PROMPT_VERSION, system, items, ADJ_SCHEMA, batch_size=15, check=check_choice)
    for k, r in res.items():
        if r['chosen_id']:
            d = out[k]
            lab = next(c['label'] for c in cands[k] if c['id'] == r['chosen_id'])
            d.update(first_choice_id=d['id'], first_choice_label=d['label'], id=r['chosen_id'], label=lab,
                     method=d['method'] + '+target_equivalent')


def prefetch_ancestors(reg, ids):
    pmap(lambda i: reg.ols_ancestors(i), sorted({i for i in ids if i}))


def ancestors_of(reg, oid, limit=45):
    if not oid:
        return []
    prefix = oid.split(':')[0]
    skip = {'disease', 'human disease', 'disease or disorder', 'entity', 'continuant', 'anatomical entity', 'material entity'}
    return [f'{a["id"]} {a["label"]}' for a in reg.ols_ancestors(oid) if a['id'].startswith(prefix + ':') and a['label'] not in skip][:limit]


# ============================================================================= DISEASES AND TUMORS
SOURCES = ('disease_modeled', 'tumor_origin')
DISEASE_ONTOLOGIES = {'disease': ['mondo', 'efo', 'hp'], 'cancer': ['mondo'], 'induced_injury': ['mondo', 'efo', 'hp'],
                      'pathological_process': ['go', 'hp', 'efo', 'mondo'], 'physiological_state': ['efo', 'go'], 'not_a_condition': []}


def oncotree_candidates(tree, words, n=10):
    toks = set(pre_key(' '.join(w for w in words if w)).split()) - {'cancer', 'of', 'the', 'and', 'tumor', 'neoplasm'}
    scored = []
    for t in tree:
        tt = set(pre_key(f'{t["name"]} {t["mainType"]} {t["tissue"]}').split())
        s = len(toks & tt) / (len(toks | tt) or 1)
        if toks & tt:
            scored.append((s, t))
    scored.sort(key=lambda x: (-x[0], x[1]['level'], x[1]['code']))
    best = [t for _, t in scored[:n]]
    tissues = [t for t in tree if t['level'] == 1 and t not in best]  # tissue-level fallback nodes, always offered
    return [{'id': t['code'], 'label': t['name'], 'main_type': t['mainType'], 'tissue': t['tissue'], 'level': t['level']} for t in best + tissues]


def tumor_label(histology, primary_site):
    """Label used for a tumor-origin mention when only histology and primary site are known."""
    return f'{histology or "tumor"} (primary site: {primary_site or "not stated"})'


# Facets scheme: the ontology that suits a kind is moved to the front of the profile's list (reorder_by_kind).
KIND_FIRST = {'disease': ['mondo'], 'phenotype': ['hp'], 'process': ['go'], 'state': ['efo', 'go']}
NO_FLAG_TYPES = ('not_a_condition', 'physiological_state', 'state')


def ctype(p):
    """The label's class: condition_type (organ-on-chip scheme) or kind (facets scheme)."""
    return p['condition_type'] if 'condition_type' in p else p['kind']


def neoplastic(p):
    return p['neoplastic'] if 'neoplastic' in p else p['condition_type'] == 'cancer'


def disease_ontologies(prof, p):
    """Ontologies searched for one proposal, in order of preference."""
    if 'condition_type' in p:
        return DISEASE_ONTOLOGIES[p['condition_type']]
    if p['kind'] == 'not_a_condition':
        return []
    base = list(prof.grounding['disease_ontologies'])
    if prof.grounding['reorder_by_kind']:
        first = [o for o in KIND_FIRST.get(p['kind'], []) if o in base]
        base = first + [o for o in base if o not in first]
    return base


def mention_source(prof, r):
    """'disease_modeled' or 'tumor_origin' for one input row; rows without a source column are disease_modeled."""
    col = prof.column('disease', 'source')
    return (r.get(col) if col else '') or 'disease_modeled'


def normalize_diseases(ctx, mentions):
    """mentions: rows of the disease input file, in file order; the profile names the label, group, source and
    context columns. source is 'disease_modeled' (a disease or condition label) or 'tumor_origin' (always treated as
    cancer)."""
    llm, P, prof = ctx.llm, ctx.prompts, ctx.profile
    text_col, group_col = prof.column('disease', 'text'), prof.column('disease', 'group')
    by_group = prof.grounding['group_by'] == 'label_and_group'
    dz, tu = Groups('ds_', by_group), Groups('tu_', by_group)
    for r in mentions:
        src = mention_source(prof, r)
        if src not in SOURCES:
            raise ValueError(f'unknown source {src!r} for label {r[text_col]!r}; use one of {SOURCES}')
        (tu if src == 'tumor_origin' else dz).add(r[text_col], r[group_col], prof.context('disease', r))
    common = dict(standard_name=S(), search_names=arr(S()), qualifiers=arr(S()), inducing_agent=nullable(),
                  affected_organ=nullable(), cancer_primary_site=nullable(), cancer_histology=nullable())
    if prof.grounding['disease_scheme'] == 'facets':
        tumor_note = 'tumor origin (histology and primary site); neoplastic must be true'
        schema = obj(key=S(), kind=enum(V.DISEASE_KINDS), neoplastic=S('boolean'), etiology=enum(V.DISEASE_ETIOLOGIES, null=True),
                     **common)
        system = P.DISEASE_PROPOSE_FACETS
        names = [ONTOLOGY_NAMES[o] for o in prof.grounding['disease_ontologies']]
        sources = ', '.join(names[:-1]) + (' and ' if len(names) > 1 else '') + names[-1]
        extra = ('- For an induced injury or toxicity, a disease or phenotype term for that injury is acceptable.\n'
                 '- For tumor-origin items, choose the cancer concept for that histology at that primary site.')
    else:
        tumor_note = 'tumor origin (histology and primary site); condition_type must be cancer'
        schema = obj(key=S(), condition_type=enum(V.CONDITION_TYPES), **common)
        system = P.DISEASE_PROPOSE
        sources = 'MONDO, EFO, HP and GO'
        extra = ('- For induced injuries, an injury/toxicity phenotype term (EFO/HP) is acceptable when MONDO has none.\n'
                 '- For tumor-origin items, choose the cancer concept for that histology at that primary site.')
    items = dz.items() + [{**it, 'source': tumor_note} for it in tu.items()]

    def check(it, r):
        if it['key'].startswith('tu_') and not neoplastic(r):
            raise ValueError('tumor-origin items must be cancer')

    print(f'Diseases: {len(dz.g)} disease labels, {len(tu.g)} tumor-origin labels')
    prop = llm.run('disease_propose', V.PROMPT_VERSION, system, gpt_view(items, prof.grounding['send_counts']), schema,
                   batch_size=20, check=check)
    terms = {it['key']: {'label': it['label'], 'standard_name': prop[it['key']]['standard_name'], 'search_names': prop[it['key']]['search_names'],
                         'context': it['context'][:1], 'ontologies': disease_ontologies(prof, prop[it['key']])} for it in items}
    target = prof.grounding['disease_target'] if prof.grounding['disease_scheme'] == 'facets' else None
    ground = ground_ontology(ctx, 'disease', terms, 'disease and condition labels', sources, extra=extra, target=target)
    # Optional stages: OncoTree code for every cancer item; family among ontology ancestors and disease areas.
    onc, onc_by_code = assign_oncotree(ctx, items, prop) if prof.stages['oncotree'] else ({}, {})
    hier_items, hier = disease_families(ctx, items, prop, ground) if prof.stages['disease_family'] else ([], {})
    rows = {}
    for it in items:
        g, p = ground[it['key']], prop[it['key']]
        ck = g['id'] or 'none:' + pre_key(p['standard_name'])
        h = hier.get(item_id('dh_', ck)) if ctype(p) != 'not_a_condition' else None
        o = onc.get(it['key']) or {}
        ot = onc_by_code.get(o.get('chosen_id') or '', {})
        rows[it['key']] = {
            'label_key': it['key'], 'source': 'tumor_origin' if it['key'].startswith('tu_') else 'disease_modeled', 'label': it['label'],
            'other_variants': it['other_variants'], 'n_models': it['n_records'], 'n_studies': it['n_studies'],
            **({'condition_type': p['condition_type']} if 'condition_type' in p else
               {'kind': p['kind'], 'neoplastic': p['neoplastic'], 'etiology': p['etiology'] or ''}),
            'standard_name': p['standard_name'], 'qualifiers': p['qualifiers'],
            'inducing_agent': p['inducing_agent'], 'affected_organ': p['affected_organ'],
            'ontology_id': g['id'], 'ontology_label': g['label'], 'match': g['match'], 'confidence': g['confidence'], 'method': g['method'],
            'disease_specific': g['label'] or p['standard_name'] if ctype(p) != 'not_a_condition' else '',
            'family_id': (h or {}).get('family_id', ''), 'disease_family': (h or {}).get('family_name', ''), 'areas': (h or {}).get('areas', []),
            'oncotree_code': o.get('chosen_id') or '', 'oncotree_name': ot.get('name', ''), 'oncotree_main_type': ot.get('mainType', ''),
            'oncotree_tissue': ot.get('tissue', ''), 'cancer_primary_site': p['cancer_primary_site'], 'cancer_histology': p['cancer_histology'],
            'candidates': g['candidates'],
            **({'first_choice_id': g.get('first_choice_id', ''), 'first_choice_label': g.get('first_choice_label', '')}
               if target else {})}
        if ctype(p) not in NO_FLAG_TYPES and not g['id']:
            ctx.flag('disease', it['key'], it['label'], 'no ontology match', f'{ctype(p)}; {p["standard_name"]}')
        elif g['confidence'] == 'low':
            ctx.flag('disease', it['key'], it['label'], 'low-confidence ontology match', f'{g["id"]} {g["label"]}')
    # disease_concepts.csv shows the model's family choices; reviewed merges and label fixes apply to the crosswalk only.
    if prof.stages['disease_family']:
        write_csv(ctx.out / 'disease_concepts.csv', [{**c, 'family_id': hier[c['key']]['family_id'], 'family_name': hier[c['key']]['family_name'],
                                                      'family_before_consolidation': hier[c['key']]['family_name_before_consolidation'],
                                                      'areas': hier[c['key']]['areas']} for c in hier_items])
    overrides = (family_merges(ctx.overrides, rows) if prof.stages['disease_family'] else []) + \
        apply_label_overrides(ctx.overrides, 'disease', rows)
    write_csv(ctx.out / 'disease_label_crosswalk.csv', list(rows.values()))
    return {'dz': dz, 'tu': tu, 'labels': rows, 'overrides': overrides}


def assign_oncotree(ctx, items, prop):
    """oncotree stage: an OncoTree code chosen by GPT among OncoTree candidates, for every cancer item."""
    reg, llm = ctx.reg, ctx.llm
    tree = reg.oncotree()
    onc_items = []
    for it in items:
        p = prop[it['key']]
        if neoplastic(p):
            c = oncotree_candidates(tree, [p['standard_name'], p['cancer_histology'], p['cancer_primary_site'], it['label']])
            if c:
                onc_items.append({'key': it['key'], 'label': it['label'], 'standard_name': p['standard_name'], 'primary_site': p['cancer_primary_site'],
                                  'histology': p['cancer_histology'], 'candidates': c})
    onc = llm.run('tumor_oncotree', V.PROMPT_VERSION, ctx.prompts.ONTOLOGY_ADJUDICATE.format(
        what='tumor types', sources='OncoTree (MSK cancer type classification; tissue -> main type -> subtype)',
        extra='- Choose the most specific OncoTree type the label supports; use a tissue-level node only if histology is not stated.'),
        onc_items, ADJ_SCHEMA, batch_size=15, check=check_choice)
    onc_by_code = {t['code']: t for t in tree}

    return onc, onc_by_code


def disease_families(ctx, items, prop, ground):
    """disease_family stage: family among the concept's ontology ancestors and 1-2 disease areas, seen with the whole
    corpus concept list, then equivalent families from different ontologies consolidated."""
    reg, llm = ctx.reg, ctx.llm
    prefetch_ancestors(reg, [g['id'] for g in ground.values()])
    concepts = {}
    for it in items:
        g, p = ground[it['key']], prop[it['key']]
        if ctype(p) == 'not_a_condition':
            continue
        ck = g['id'] or 'none:' + pre_key(p['standard_name'])
        concepts.setdefault(ck, {'key': item_id('dh_', ck), 'id': g['id'] or 'none', 'label': g['label'] or p['standard_name'],
                                 'condition_type': ctype(p), 'ancestors': ancestors_of(reg, g['id'])})
    corpus = sorted({c['label'] for c in concepts.values()})
    hier_items = list(concepts.values())

    def hcheck(it, r):
        allowed = {it['id']} | {a.split(' ')[0] for a in it['ancestors']}
        if it['id'] == 'none':
            if r['family_id'] != 'none':
                raise ValueError('family_id must be none for concepts without id')
        elif r['family_id'] not in allowed:
            raise ValueError(f'family_id {r["family_id"]} is neither the concept nor one of its ancestors')
        if not 1 <= len(r['areas']) <= 2:
            raise ValueError('give 1 or 2 areas')

    hier = llm.run('disease_hierarchy', V.PROMPT_VERSION, ctx.prompts.DISEASE_HIERARCHY, hier_items,
                   obj(key=S(), family_id=S(), family_name=S(), areas=arr(enum(V.DISEASE_AREAS))), batch_size=30,
                   instruction='CORPUS CONCEPTS: ' + '; '.join(corpus), check=hcheck)
    # Consolidate equivalent families across ontologies; canonical names must come from the family list.
    fams = defaultdict(lambda: {'members': set(), 'types': set(), 'ids': set()})
    for c in hier_items:
        h = hier[c['key']]
        f = fams[h['family_name']]
        f['members'].add(c['label'])
        f['types'].add(c['condition_type'])
        f['ids'].add(h['family_id'])
    fam_names = sorted(fams)
    fam_items = [{'key': item_id('df_', n), 'family': n, 'family_id': sorted(fams[n]['ids'])[0], 'condition_types': sorted(fams[n]['types']),
                  'members': sorted(fams[n]['members'])[:8]} for n in fam_names]

    def fcheck(it, r):
        if r['canonical_family'] not in fams:
            raise ValueError(f'canonical_family "{r["canonical_family"]}" is not in the family list')

    cons = llm.run('disease_family_consolidate', V.PROMPT_VERSION, ctx.prompts.DISEASE_FAMILY_CONSOLIDATE, fam_items,
                   obj(key=S(), canonical_family=S()), batch_size=400, max_output_tokens=30000,
                   instruction='FAMILY LIST: ' + ' | '.join(fam_names), check=fcheck)
    canon = {it['family']: cons[it['key']]['canonical_family'] for it in fam_items}
    canon_id = {n: sorted(fams[n]['ids'])[0] for n in fam_names}
    for c in hier_items:
        h = hier[c['key']]
        h['family_name_before_consolidation'] = h['family_name']
        h['family_name'] = canon[h['family_name']]
        h['family_id'] = canon_id[h['family_name']]
    return hier_items, hier


def family_merges(cfg, rows):
    """Reviewed family merges ('disease_family_merges' in config/overrides.json): one decision re-labels every
    crosswalk row of a family, optionally only rows of one condition type."""
    applied = []
    for m in cfg.get('disease_family_merges', []):
        hit = [r for r in rows.values() if r['disease_family'] == m['from']
               and (not m.get('condition_type') or r.get('condition_type') == m['condition_type'])]
        for r in hit:
            r['disease_family'] = m['to']
            r['override'] = m['reason']
        applied.append({'entity': 'disease', 'label': f'family: {m["from"]}', 'before': {'disease_family': m['from']},
                        'after': {'disease_family': m['to']}, 'reason': m['reason'], 'status': f'applied to {len(hit)} labels' if hit else 'family not found'})
    return applied
