"""Drug (intervention) normalization.

Per unique intervention label:
  1. GPT-5.4 parses the label into role (treatment / control / not an intervention), relation and agents
     (kind, standard name, search names, gene symbol, organism); no identifiers are proposed.
  2. Each agent is looked up in PubChem (parent compound), RxNorm, ChEBI, ChEMBL, HGNC and NCBI Taxonomy.
  3. Code accepts an agent when every registry hit agrees and the standard name matched; otherwise GPT chooses
     one retrieved candidate or none, with one retry round of new search names for unmatched agents.
  4. Grounded compounds are enriched (RxNorm ingredient, ChEMBL id, max phase, mechanism, ATC levels). With the
     profile's drug_classes stage, GPT then assigns one analysis class from that evidence.
  5. Reviewed corrections from the profile's overrides file are applied (parse fixes, identity decisions, classes).
The profile sets the input columns, the context shown to GPT and the prompt wording (normalize/profiles.py).
"""
from __future__ import annotations

from collections import Counter

from . import prompts as V
from .common import (ADJ_SCHEMA, RETRY_SCHEMA, Groups, apply_label_overrides, check_choice, dedupe, gpt_view, item_id, pmap, pre_key,
                     write_csv)
from .entity_llm import S, arr, enum, nullable, obj


# ============================================================================= DRUGS
def drug_chem_candidates(reg, names):
    """PubChem exact-name hits collapsed to their parent compound (merges salts and hydrates)."""
    out = {}
    for n in dedupe(names)[:6]:
        cids = reg.pubchem_cids(n)
        if not cids:
            continue
        parent = reg.pubchem_parent(cids[0])
        p = reg.pubchem_props(parent) or {}
        c = out.setdefault(f'CID:{parent}', {'id': f'CID:{parent}', 'source': 'PubChem parent compound',
                                             'label': p.get('Title', ''), 'formula': p.get('MolecularFormula', ''),
                                             'inchikey': p.get('InChIKey', ''), 'matched_names': []})
        c['matched_names'].append(n)
    return out


# Kinds whose agents are often not single PubChem compounds; with the profile's 'mesh' drug source they always get MeSH
# candidates, other kinds only when PubChem found nothing.
MESH_KINDS = ('chemical_class', 'protein', 'peptide', 'antibody', 'vaccine', 'nucleic_acid', 'microbial_product',
              'mixture_or_extract', 'other')


def drug_candidates(reg, comp, extra_names=(), sources=()):
    """Registry candidates for one agent. sources: extra sources from the profile ('mesh')."""
    kind, names = comp['kind'], dedupe([comp['standard_name'], *comp['search_names'], *extra_names])
    cands = {}
    if kind == 'chemical_class':
        for n in names[:3]:
            for h in reg.ols_search(n, ['chebi'], rows=4):
                cands.setdefault(h['id'], {'id': h['id'], 'source': 'ChEBI', 'label': h['label'], 'synonyms': h['synonyms'][:4]})
    if kind in ('small_molecule', 'peptide', 'microbial_product', 'mixture_or_extract', 'other'):
        cands.update(drug_chem_candidates(reg, names))
        if not cands and kind in ('small_molecule', 'peptide'):
            sugg = dedupe(s for n in names[:2] for s in reg.pubchem_autocomplete(n))
            cands.update(drug_chem_candidates(reg, sugg[:5]))
        if kind != 'small_molecule' or not cands:
            for n in names[:2]:
                for h in reg.ols_search(n, ['chebi'], rows=4):
                    cands.setdefault(h['id'], {'id': h['id'], 'source': 'ChEBI', 'label': h['label'], 'synonyms': h['synonyms'][:4]})
    if kind in ('antibody', 'protein', 'vaccine', 'small_molecule', 'peptide'):
        for n in names[:4]:
            for rx in reg.rxnorm_rxcui(n)[:2]:
                for ing in reg.rxnorm_ingredients(rx):
                    if ing['tty'] == 'IN':
                        cands.setdefault(f'RXCUI:{ing["rxcui"]}', {'id': f'RXCUI:{ing["rxcui"]}', 'source': 'RxNorm ingredient', 'label': ing['name']})
    if kind == 'antibody':
        for m in reg.chembl_search(comp['standard_name'])[:3]:
            # Antibody-drug conjugates (T-DM1, sacituzumab govitecan) are their own ChEMBL molecules, not the bare antibody.
            if m['chembl_id'] and (m['molecule_type'] or '').lower() in ('antibody', 'antibody drug conjugate'):
                cands.setdefault(f'CHEMBL:{m["chembl_id"]}', {'id': f'CHEMBL:{m["chembl_id"]}', 'source': 'ChEMBL', 'label': m['pref_name'] or ''})
    if kind in ('protein', 'peptide') and comp.get('gene_symbol'):
        for h in reg.hgnc(comp['gene_symbol']):
            cands.setdefault(h['hgnc_id'], {'id': h['hgnc_id'], 'source': f'HGNC ({h["matched_on"]})', 'label': f'{h["symbol"]}: {h["name"]}'})
    if kind in ('microorganism', 'virus') or (kind == 'microbial_product' and not cands and comp.get('organism')):
        t = reg.taxonomy(comp.get('organism') or comp['standard_name'])
        if t:
            cands[f'NCBITaxon:{t["taxid"]}'] = {'id': f'NCBITaxon:{t["taxid"]}', 'source': 'NCBI Taxonomy',
                                                 'label': f'{t["scientific_name"]} ({t["rank"]})'}
    if 'mesh' in sources and (kind in MESH_KINDS or not any(c.startswith('CID:') for c in cands)):
        for n in names[:3]:
            for h in reg.ols_search(n, ['mesh'], rows=4):
                cands.setdefault(h['id'], {'id': h['id'], 'source': 'MeSH', 'label': h['label'], 'synonyms': h['synonyms'][:4]})
    return cands


def mesh_equivalents(ctx, comps, cands, decision, enriched):
    """'mesh' drug source: an agent grounded outside MeSH (PubChem, HGNC, ChEBI, …) with no MeSH ID from PubChem gets
    the MeSH candidate GPT finds to be the same agent, as its mesh_id."""
    todo = {}
    for ck, d in decision.items():
        cid = (d or {}).get('chosen_id') or ''
        mesh = [c for c in cands[ck].values() if c['id'].startswith('MESH:')]
        if cid and not cid.startswith('MESH:') and not enriched[ck].get('mesh_id') and mesh:
            todo[ck] = mesh
    if not todo:
        return
    items = [{'key': ck, 'label': comps[ck]['standard_name'], 'chosen': cands[ck].get(decision[ck]['chosen_id'],
              {'id': decision[ck]['chosen_id']}), 'candidates': mesh} for ck, mesh in todo.items()]
    res = ctx.llm.run('drug_target_equivalent', V.PROMPT_VERSION, ctx.prompts.TARGET_EQUIVALENT.format(target='MeSH'), items,
                      ADJ_SCHEMA, batch_size=15, check=check_choice)
    for ck, r in res.items():
        if r['chosen_id']:
            enriched[ck] = {**enriched[ck], 'mesh_id': r['chosen_id'][5:]}


def primary_mesh(uis):
    """One MeSH UI from those linked to a compound: a descriptor if there is one."""
    return next((u for u in uis if u.startswith('D')), uis[0] if uis else '')


def drug_auto_accept(comp, cands):
    """Accept without GPT only when every registry hit agrees and the standard name itself matched."""
    sn = comp['standard_name'].strip().lower()
    chem = [c for c in cands.values() if c['id'].startswith('CID:')]
    rx = [c for c in cands.values() if c['id'].startswith('RXCUI:')]
    if comp['kind'] in ('small_molecule', 'peptide') and len(chem) == 1 and sn in (n.lower() for n in chem[0]['matched_names']) \
            and len(rx) <= 1:
        return chem[0]['id']
    if comp['kind'] == 'protein':
        hg = [c for c in cands.values() if c['id'].startswith('HGNC:')]
        if len(hg) == 1:  # gene-level identity merges recombinant products and species variants
            return hg[0]['id']
    if comp['kind'] in ('microorganism', 'virus') and len(cands) == 1:
        return next(iter(cands))
    if comp['kind'] == 'antibody' and len(rx) == 1 and rx[0]['label'].lower() == sn:
        return rx[0]['id']
    return None


def enrich_compound(reg, cid, names):
    """RxNorm ingredient (verified to map back to the same parent CID), ChEMBL, ATC levels and mechanism."""
    p = reg.pubchem_props(cid) or {}
    info = {'pubchem_cid': cid, 'pubchem_title': p.get('Title', ''), 'inchikey': p.get('InChIKey', ''),
            'rxnorm_rxcui': '', 'rxnorm_name': '', 'chembl_id': '', 'chembl_name': '', 'max_phase': '', 'atc': [], 'mechanisms': []}
    for n in dedupe([*names, p.get('Title', '')])[:4]:
        for rx in reg.rxnorm_rxcui(n)[:2]:
            for ing in reg.rxnorm_ingredients(rx):
                if ing['tty'] != 'IN' or info['rxnorm_rxcui']:
                    continue
                # Same compound if the ingredient name is the standard name, or maps back to the same parent CID. Not the
                # PubChem title: 'Naproxen, (-)-' (R-naproxen) reads as 'naproxen' once punctuation is dropped.
                same_name = pre_key(ing['name']) == pre_key(names[0])
                if same_name or f'CID:{cid}' in drug_chem_candidates(reg, [ing['name']]):
                    info['rxnorm_rxcui'], info['rxnorm_name'] = ing['rxcui'], ing['name']
    if info['inchikey']:
        m = reg.chembl_by_inchikey(info['inchikey'])
        if m:
            info.update(chembl_id=m['chembl_id'], chembl_name=(m['pref_name'] or '').lower(), max_phase=m['max_phase'] or '')
            info['mechanisms'] = dedupe(x['mechanism'] for x in reg.chembl_mechanisms(m['chembl_id']) if x['mechanism'])[:3]
            info['atc'] += [c[:5] for c in m['atc']]
    if info['rxnorm_rxcui']:
        info['atc'] += [a['atc'] for a in reg.rxclass_atc(info['rxnorm_rxcui'])]
    info['atc'] = sorted(set(info['atc']))
    return info


LOCAL_ATC = ('A01', 'D', 'S01', 'S02', 'S03', 'R01', 'R02', 'C05', 'G01')  # topical / local-use groups


def atc_levels(reg, codes):
    """Names for ATC levels 1-4 of the primary code; systemic codes are preferred over topical ones."""
    if not codes:
        return {}
    c = sorted(codes, key=lambda x: (x.startswith(LOCAL_ATC), x))[0]
    return {'atc_l1': reg.atc_name(c[:1]) or '', 'atc_l2': reg.atc_name(c[:3]) or '', 'atc_l3': reg.atc_name(c[:4]) or '',
            'atc_l4': reg.atc_name(c[:5]) or '', 'atc_codes': codes, 'atc_l2_all': dedupe(reg.atc_name(x[:3]) or '' for x in codes)}


def comp_key(c):
    return item_id('dc_', pre_key(c['standard_name']))


def drug_parse_overrides(entries, items, prop):
    """Reviewed parse corrections ('drug_parse_overrides' in the overrides file) for one label.

    Each entry: {"label", "component" (standard name as parsed), "set": {field: value}, "reason"}. Used when the parse
    merged agents that must stay apart (e.g. R-naproxen parsed as naproxen); the GPT answer itself stays in the cache."""
    applied = []
    for e in entries:
        hits = [it for it in items if pre_key(e['label']) in {pre_key(it['label']), *map(pre_key, it.get('other_variants', []))}]
        comps = [c for it in hits for c in prop[it['key']]['components'] if pre_key(c['standard_name']) == pre_key(e['component'])]
        for it in hits:
            p = prop[it['key']]
            prop[it['key']] = {**p, 'components': [{**c, **e['set']} if pre_key(c['standard_name']) == pre_key(e['component']) else c
                                                   for c in p['components']]}
        applied.append({'entity': 'drug', 'label': e['label'], 'before': {'standard_name': e['component']}, 'after': e['set'],
                        'reason': e['reason'], 'status': 'applied' if comps else 'label or component not found'})
    return applied


def drug_decision_overrides(entries, comps, cands, decision):
    """Reviewed identity decisions ('drug_decisions' in the overrides file), matched by component standard name.

    Each entry: {"standard_name", "chosen_id", "match", "reason"}, plus "label" when the ID is not among the retrieved
    candidates and optionally "rename" (new standard name). Replaces the GPT decision; the reason goes to the note."""
    applied = []
    for e in entries:
        ck = comp_key(e)
        if ck not in comps:
            applied.append({'entity': 'drug', 'label': e['standard_name'], 'before': {}, 'after': {'chosen_id': e['chosen_id']},
                            'reason': e['reason'], 'status': 'component not found'})
            continue
        if e['chosen_id'] not in cands[ck]:
            if not e.get('label'):
                raise ValueError(f'{e["standard_name"]}: {e["chosen_id"]} is not a retrieved candidate and has no label')
            cands[ck][e['chosen_id']] = {'id': e['chosen_id'], 'source': 'reviewed override', 'label': e['label']}
        before = {k: (decision.get(ck) or {}).get(k) for k in ('chosen_id', 'match', 'method')}
        decision[ck] = {'chosen_id': e['chosen_id'], 'match': e['match'], 'confidence': 'high', 'method': 'reviewed_override', 'note': e['reason']}
        if e.get('rename'):
            comps[ck]['standard_name'] = e['rename']
        applied.append({'entity': 'drug', 'label': e['standard_name'], 'before': before,
                        'after': {'chosen_id': e['chosen_id'], 'match': e['match'], **({'standard_name': e['rename']} if e.get('rename') else {})},
                        'reason': e['reason'], 'status': 'applied'})
    return applied


def normalize_drugs(ctx, mentions):
    """mentions: rows of the drug input file, in file order; the profile names the label, group and context columns."""
    reg, llm, P, prof = ctx.reg, ctx.llm, ctx.prompts, ctx.profile
    text_col, group_col = prof.column('drug', 'text'), prof.column('drug', 'group')
    groups = Groups('dr_', by_group=prof.grounding['group_by'] == 'label_and_group')
    for r in mentions:
        groups.add(r[text_col], r[group_col], prof.context('drug', r))
    items = groups.items()
    comp_schema = obj(text=S(), kind=enum(prof.vocab['drug_kinds']), standard_name=S(), form_qualifier=nullable(),
                      search_names=arr(S()), gene_symbol=nullable(), organism=nullable())
    schema = obj(key=S(), role=enum(V.DRUG_ROLES), relation=enum(V.DRUG_RELATIONS), components=arr(comp_schema), note=S())

    def check(it, res):
        if res['role'] == 'treatment' and not res['components']:
            raise ValueError('a treatment needs at least one component')
        for c in res['components']:
            if not c['standard_name'].strip():
                raise ValueError('empty standard_name')

    print(f'Drugs: {len(items)} unique labels')
    prop = llm.run('drug_propose', V.PROMPT_VERSION, P.DRUG_PROPOSE, gpt_view(items, prof.grounding['send_counts']), schema,
                   batch_size=25, check=check)
    cfg = ctx.overrides
    overrides = drug_parse_overrides(cfg.get('drug_parse_overrides', []), items, prop)

    # Unique components across labels.
    # Components are merged by standard name; the kind is the majority vote across labels, so one agent is never
    # split by an inconsistent kind.
    comps = {}
    for it in items:
        for c in prop[it['key']]['components']:
            ck = comp_key(c)
            e = comps.setdefault(ck, {'key': ck, 'kinds': Counter(), 'standard_name': c['standard_name'], 'search_names': [],
                                      'gene_symbol': c['gene_symbol'], 'organism': c['organism'], 'texts': Counter(),
                                      'forms': set(), 'n_records': 0})
            e['kinds'][c['kind']] += it['n_records']
            e['gene_symbol'] = e['gene_symbol'] or c['gene_symbol']
            e['organism'] = e['organism'] or c['organism']
            e['search_names'] = dedupe(e['search_names'] + c['search_names'])[:6]
            e['texts'][c['text']] += it['n_records']
            e['n_records'] += it['n_records']
            if c['form_qualifier']:
                e['forms'].add(c['form_qualifier'])
    for e in comps.values():
        e['kind'] = e['kinds'].most_common(1)[0][0]
    print(f'Drugs: {len(comps)} unique components; retrieving registry candidates')
    sources = prof.grounding['drug_sources']
    cands = dict(zip(comps, pmap(lambda c: drug_candidates(reg, c, sources=sources), comps.values())))
    decision = {}
    for ck, c in comps.items():
        auto = drug_auto_accept(c, cands[ck])
        if auto:
            decision[ck] = {'chosen_id': auto, 'match': 'salt_or_form' if c['forms'] else 'exact', 'confidence': 'high',
                            'method': 'registry_exact_name', 'note': ''}

    def adj_item(ck):
        c = comps[ck]
        return {'key': ck, 'texts': [t for t, _ in c['texts'].most_common(3)], 'kind': c['kind'], 'standard_name': c['standard_name'],
                'form_qualifiers': sorted(c['forms']), 'gene_symbol': c['gene_symbol'], 'organism': c['organism'],
                'candidates': list(cands[ck].values())[:12]}

    todo = [adj_item(ck) for ck in comps if ck not in decision and cands[ck]]
    res = llm.run('drug_adjudicate', V.PROMPT_VERSION, P.DRUG_ADJUDICATE, todo, ADJ_SCHEMA, batch_size=15, check=check_choice)
    for ck, r in res.items():
        decision[ck] = {**r, 'method': 'gpt_choice_among_registry_candidates'}
    # Agentic retry: new search names for groundable kinds without a match.
    groundable = {'small_molecule', 'peptide', 'microbial_product', 'antibody', 'protein', 'chemical_class'}
    retry = [{'key': ck, 'texts': [t for t, _ in comps[ck]['texts'].most_common(2)],
              'kind': comps[ck]['kind'], 'standard_name': comps[ck]['standard_name'], 'failed_search_names': comps[ck]['search_names']}
             for ck in comps if comps[ck]['kind'] in groundable and not (decision.get(ck) or {}).get('chosen_id')]
    if retry:
        names = llm.run('drug_retry_names', V.PROMPT_VERSION, P.DRUG_RETRY, retry, RETRY_SCHEMA, batch_size=25)
        todo = []
        found = pmap(lambda it: drug_candidates(reg, comps[it['key']], names[it['key']]['search_names'], sources), retry)
        for it, new in zip(retry, found):
            new = {k: v for k, v in new.items() if k not in cands[it['key']]} or {}
            if new:
                cands[it['key']] = {**cands[it['key']], **new}
                todo.append(adj_item(it['key']))
        res = llm.run('drug_adjudicate_retry', V.PROMPT_VERSION, P.DRUG_ADJUDICATE, todo, ADJ_SCHEMA, batch_size=15, check=check_choice)
        for ck, r in res.items():
            if r['chosen_id']:
                decision[ck] = {**r, 'method': 'gpt_choice_after_retry_search'}
    overrides += drug_decision_overrides(cfg.get('drug_decisions', []), comps, cands, decision)

    # Ingredient identity and enrichment (registry lookups in parallel first).
    def enrich(ck):
        cid = (decision.get(ck) or {}).get('chosen_id') or ''
        if cid.startswith('CID:'):
            e = enrich_compound(reg, int(cid[4:]), [comps[ck]['standard_name'], *comps[ck]['search_names']])
            if 'mesh' in sources:
                e['mesh_id'] = primary_mesh(reg.pubchem_mesh(int(cid[4:])))
            return {**e, **atc_levels(reg, e['atc'])}
        if cid.startswith('RXCUI:'):
            return atc_levels(reg, [a['atc'] for a in reg.rxclass_atc(cid[6:])])
        if cid.startswith('CHEMBL:'):
            m = next((m for m in reg.chembl_search(cands[ck][cid]['label']) if m['chembl_id'] == cid[7:]), None)
            return {'max_phase': m['max_phase'] or '', **atc_levels(reg, sorted({c[:5] for c in m['atc']}))} if m else {}
        return {}
    enriched = dict(zip(comps, pmap(enrich, comps)))
    if 'mesh' in sources:
        mesh_equivalents(ctx, comps, cands, decision, enriched)
    ingredients, comp_ing = {}, {}
    for ck, c in comps.items():
        d = decision.get(ck) or {'chosen_id': None, 'match': 'none', 'confidence': 'low', 'method': 'no_registry_candidate', 'note': ''}
        cid = d['chosen_id']
        info = {'kind': c['kind'], 'match': d['match'], 'confidence': d['confidence'], 'method': d['method']}
        if cid and cid.startswith('CID:'):
            e = enriched[ck]
            ing_id = cid
            name = e['rxnorm_name'] or c['standard_name']
            info.update(e)
        elif cid and cid.startswith('RXCUI:'):
            rx = cid[6:]
            ing_id, name = cid, cands[ck][cid]['label']
            info.update(rxnorm_rxcui=rx, rxnorm_name=name, **enriched[ck])
        elif cid:
            ing_id = cid
            lab = cands[ck][cid]['label']
            name = c['standard_name'] if cid.startswith(('HGNC:', 'CHEBI:')) else lab.split(' (')[0]
            field = {'HGNC': 'hgnc_id', 'CHEBI': 'chebi_id', 'NCBITaxon': 'ncbi_taxon', 'MESH': 'mesh_id'}.get(cid.split(':')[0], 'chembl_id')
            info.update({field: cid.split(':', 1)[1], 'registry_label': lab, **enriched[ck]})
        elif c['kind'] == 'antibody' and c['standard_name'].lower().startswith('anti-') and c['gene_symbol'] \
                and len(target := reg.hgnc(c['gene_symbol'])) == 1:
            # Unnamed research antibodies are grouped by their HGNC-verified target (anti-TfR variants -> anti-TFRC).
            ing_id, name = f'ANTI:{target[0]["hgnc_id"]}', f'anti-{target[0]["symbol"]} antibody'
            info.update(hgnc_id=target[0]['hgnc_id'], registry_label=f'target {target[0]["symbol"]}: {target[0]["name"]}', method='hgnc_target_of_unnamed_antibody')
        else:
            ing_id, name = 'LOCAL:' + pre_key(c['standard_name']).replace(' ', '_'), c['standard_name']
            if c['kind'] in groundable:
                ctx.flag('drug', ck, c['standard_name'], 'no registry match for a groundable agent', f'kind={c["kind"]}; searched {c["search_names"]}')
        if d['confidence'] == 'low' and cid:
            ctx.flag('drug', ck, c['standard_name'], 'low-confidence registry match', f'{cid} {cands[ck].get(cid, {}).get("label", "")}')
        comp_ing[ck] = ing_id
        g = ingredients.setdefault(ing_id, {'ingredient_id': ing_id, 'names': Counter(), 'n_records': 0, 'texts': Counter(), **info})
        g['names'][name.lower() if name.isupper() else name] += c['n_records']
        g['n_records'] += c['n_records']
        g['texts'].update(c['texts'])
    for g in ingredients.values():
        g['name'] = g['names'].most_common(1)[0][0]

    # Optional stage: global analysis class with registry evidence.
    if prof.stages['drug_classes']:
        overrides += classify_ingredients(ctx, ingredients)
    else:
        for g in ingredients.values():
            g['analysis_class'] = ''

    # Per-label crosswalk.
    joiner = {'combination': ' + ', 'sequential': ' → ', 'alternatives': ' | '}
    label_rows = {}
    for it in items:
        p = prop[it['key']]
        ings = [comp_ing[comp_key(c)] for c in p['components']]
        names = [ingredients[i]['name'] for i in ings]
        if p['role'] == 'control':
            norm = 'control'
        elif p['role'] == 'not_an_intervention':
            norm = 'not an intervention'
        else:
            parts = sorted(names) if p['relation'] in ('combination', 'alternatives') else names
            norm = joiner.get(p['relation'], ' + ').join(dict.fromkeys(parts))
        label_rows[it['key']] = {
            'label_key': it['key'], 'label': it['label'], 'other_variants': it['other_variants'], 'n_outcomes': it['n_records'],
            'n_studies': it['n_studies'], 'role': p['role'], 'relation': p['relation'], 'normalized_intervention': norm,
            'ingredient_ids': ings, 'ingredient_names': names, 'kinds': [ingredients[i]['kind'] for i in ings],
            'analysis_classes': [ingredients[i]['analysis_class'] for i in ings], 'note': p['note']}
    ing_rows = []
    for i, g in sorted(ingredients.items(), key=lambda kv: -kv[1]['n_records']):
        ing_rows.append({k: g.get(k, '') for k in ['ingredient_id', 'name', 'kind', 'analysis_class', 'match', 'confidence', 'method',
                                                   'pubchem_cid', 'pubchem_title', 'inchikey', 'rxnorm_rxcui', 'rxnorm_name', 'chembl_id',
                                                   'max_phase', 'atc_codes', 'atc_l1', 'atc_l2', 'atc_l3', 'atc_l4', 'atc_l2_all', 'mechanisms',
                                                   'hgnc_id', 'chebi_id', 'ncbi_taxon', 'registry_label', 'n_records']
                                + (['mesh_id'] if 'mesh' in sources else [])}
                        | {'source_texts': [t for t, _ in g['texts'].most_common(6)]})
    overrides += apply_label_overrides(cfg, 'drug', label_rows)
    write_csv(ctx.out / 'drug_label_crosswalk.csv', list(label_rows.values()))
    write_csv(ctx.out / 'drug_ingredients.csv', ing_rows)
    comp_rows = [{'component_key': ck, 'standard_name': c['standard_name'], 'kind': c['kind'], 'texts': list(c['texts']),
                  'forms': sorted(c['forms']), 'search_names': c['search_names'], 'ingredient_id': comp_ing[ck],
                  'candidates': [f'{x["id"]} {x["label"]}' for x in cands[ck].values()][:8],
                  **{k: (decision.get(ck) or {}).get(k, '') for k in ('match', 'confidence', 'method', 'note')}} for ck, c in comps.items()]
    write_csv(ctx.out / 'drug_component_decisions.csv', comp_rows)
    return {'groups': groups, 'labels': label_rows, 'ingredients': ingredients, 'overrides': overrides}


def classify_ingredients(ctx, ingredients):
    """drug_classes stage: one analysis class per ingredient from its registry evidence, then reviewed classes
    ('ingredient_class_overrides' in the overrides file, matched by ingredient name). Returns the applied overrides."""
    cfg, overrides = ctx.overrides, []
    cls_items = [{'key': item_id('di_', i), 'name': g['name'], 'kind': g['kind'], 'atc': [g.get('atc_l2', ''), g.get('atc_l4', '')] if g.get('atc_codes') else [],
                  'mechanisms': g.get('mechanisms', []), 'max_phase': g.get('max_phase', ''), 'examples': [t for t, _ in g['texts'].most_common(2)]}
                 for i, g in ingredients.items()]
    cls = ctx.llm.run('drug_classify', V.PROMPT_VERSION, ctx.prompts.DRUG_CLASSIFY, cls_items,
                      obj(key=S(), analysis_class=enum(ctx.profile.vocab['drug_classes'])), batch_size=40)
    for i, g in ingredients.items():
        g['analysis_class'] = cls[item_id('di_', i)]['analysis_class']
    for e in cfg.get('ingredient_class_overrides', []):
        hit = [g for g in ingredients.values() if pre_key(g['name']) == pre_key(e['name'])]
        if e['analysis_class'] not in ctx.profile.vocab['drug_classes']:
            raise ValueError(f'unknown analysis class {e["analysis_class"]!r} for {e["name"]}')
        for g in hit:
            overrides.append({'entity': 'drug', 'label': g['name'], 'before': {'analysis_class': g['analysis_class']},
                              'after': {'analysis_class': e['analysis_class']}, 'reason': e['reason'], 'status': 'applied'})
            g['analysis_class'] = e['analysis_class']
        if not hit:
            overrides.append({'entity': 'drug', 'label': e['name'], 'before': {}, 'after': {'analysis_class': e['analysis_class']},
                              'reason': e['reason'], 'status': 'ingredient not found'})
    return overrides
