"""Profiles: what a corpus's labels look like, and what the pipeline does with them.

A profile is a folder under profiles/ with a profile.json:

    name, description
    wording         text for the prompt slots: where the labels come from (drug_intro, drug_roles, disease_intro,
                    source) and, optionally, drug_form_rule (what counts as a removable drug form; default
                    prompts.LEGACY_FORM_RULE, the organ-on-chip rule)
    inputs          per entity ("drug", "disease"): input file name, the label column ("text"), the column that groups
                    mentions into documents or studies ("group"), optionally a "source" column (diseases: disease_modeled
                    or tumor_origin), and the context columns shown to GPT, each {"column", "max_chars"} for text or
                    {"column", "max_items"} for a JSON list
    vocabularies    optional lists that replace the defaults in normalize/prompts.py: drug_kinds (subset of
                    SUPPORTED_DRUG_KINDS), drug_classes (drug_classes stage), disease_areas (disease_family stage)
    grounding       optional settings:
                      disease_scheme      'facets' (default) or 'condition_type' (the organ-on-chip scheme), see prompts.py
                      disease_ontologies  OLS ontologies searched for every disease label in the facets scheme, in order
                                          of preference (default mondo, hp, efo, go; mesh is also available)
                      reorder_by_kind     facets scheme: move the ontology that suits the label's kind to the front
                                          (MONDO for diseases, HP for phenotypes, GO for processes); default true
                      disease_target      facets scheme: the ontology the profile wants IDs from (e.g. 'mesh'); it
                                          gets more candidate slots, only its exact matches are accepted in code
                                          (other ontologies' matches go to GPT), and the prompt asks for a search
                                          name in its wording; default none
                      drug_sources        extra candidate sources for drug agents: 'mesh' (MeSH descriptors and
                                          supplementary concepts through OLS); default none
                      send_counts         send each label's counts and other spellings (n_records, n_studies,
                                          other_variants) to GPT; they are part of the cache key, so the same label
                                          in another sample is sent again. Default false; the ooc profile sends them
                      group_by            'label' (default): one decision per label; 'label_and_group': one decision
                                          per label within each group (document or study), so context can differ
    stages          optional stages after identity grounding: drug_classes (analysis class per ingredient), oncotree
                    (OncoTree code per cancer label), disease_family (family and disease areas per concept)
    overrides       reviewed corrections file, relative to the profile folder, or null
    default_input, default_output   folders used when run.py gets no --input / --output (relative to the repo)

Identity grounding (registry and ontology IDs) is the same for every profile.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from . import prompts as V
from .common import jl, short
from .prompts import render_prompts

ROOT = Path(__file__).resolve().parent.parent
PROFILES_DIR = ROOT / 'profiles'
STAGES = ('drug_classes', 'oncotree', 'disease_family')
ENTITIES = ('drug', 'disease')
WORDING = ('drug_intro', 'drug_roles', 'disease_intro', 'source')
ONTOLOGY_NAMES = {'mondo': 'MONDO', 'hp': 'HP', 'efo': 'EFO', 'go': 'GO', 'mesh': 'MeSH', 'doid': 'DOID', 'ncit': 'NCIT'}
GROUNDING_DEFAULTS = {'disease_scheme': 'facets', 'disease_ontologies': ['mondo', 'hp', 'efo', 'go'], 'reorder_by_kind': True,
                      'disease_target': None, 'drug_sources': [], 'group_by': 'label', 'send_counts': False}
LEGACY_ONTOLOGY_PREFERENCE = 'Prefer MONDO terms for diseases, UBERON for anatomy, CL for cell types when equally good.'


@dataclass
class Profile:
    name: str
    folder: Path
    description: str
    wording: dict
    inputs: dict
    stages: dict
    vocab: dict
    grounding: dict
    overrides: Path | None
    default_input: Path | None
    default_output: Path | None
    prompts: object = field(repr=False, default=None)

    def column(self, entity, role, default=None):
        return self.inputs[entity].get(role) or default

    def context(self, entity, row):
        """Context shown to GPT for one mention (None when the profile defines no context columns)."""
        spec = self.inputs[entity].get('context') or []
        if not spec:
            return None
        return {c['column']: jl(row.get(c['column']))[:c['max_items']] if 'max_items' in c
                else short(row.get(c['column']), c.get('max_chars', 200)) for c in spec}


def prompt_slots(wording, vocab, grounding):
    """Values for every prompt slot (prompts.SLOTS)."""
    names = [ONTOLOGY_NAMES[o] for o in grounding['disease_ontologies']]
    if grounding['disease_scheme'] == 'condition_type':
        preference = LEGACY_ONTOLOGY_PREFERENCE
    elif grounding['reorder_by_kind']:
        preference = ('When candidates are equally good, prefer MONDO for diseases, HP for signs and symptoms and GO for '
                      f'processes, then this order: {", ".join(names)}.')
    else:
        preference = f'When candidates are equally good, prefer them in this order: {", ".join(names)}.'
    target = grounding['disease_target']
    return {**{k: wording[k] for k in WORDING},
            'drug_form_rule': wording.get('drug_form_rule', V.LEGACY_FORM_RULE),
            'drug_candidate_sources': V.LEGACY_DRUG_SOURCES if 'mesh' not in grounding['drug_sources'] else
                                      V.LEGACY_DRUG_SOURCES.replace(' or NCBI Taxonomy', ', NCBI Taxonomy or MeSH'),
            'disease_search_hint': (V.TARGET_SEARCH_HINTS.get(target, f' Include at least one name in the wording '
                                                                      f'{ONTOLOGY_NAMES[target]} uses.') if target else ''),
            'drug_kinds': str(vocab['drug_kinds']),
            'drug_kind_notes': ''.join(V.DRUG_KIND_NOTES.get(k, '') for k in vocab['drug_kinds']),
            'drug_adjudicate_notes': ''.join(V.DRUG_ADJUDICATE_NOTES[k] for k in ('chemical_class', 'mesh', 'chemical_class+mesh')
                                             if all(x in vocab['drug_kinds'] or x in grounding['drug_sources']
                                                    for x in k.split('+'))),
            'drug_classes': str(vocab['drug_classes']), 'disease_areas': str(vocab['disease_areas']),
            'disease_sources': ', '.join(names[:-1]) + (' and ' if len(names) > 1 else '') + names[-1],
            'ontology_preference': preference}


def load_profile(name_or_path):
    """A profile by name (profiles/<name>/profile.json), folder or JSON file."""
    p = Path(name_or_path)
    if p.suffix == '.json':
        path = p
    elif p.is_dir():
        path = p / 'profile.json'
    else:
        path = PROFILES_DIR / str(name_or_path) / 'profile.json'
    if not path.exists():
        known = sorted(d.name for d in PROFILES_DIR.iterdir() if (d / 'profile.json').exists())
        raise SystemExit(f'profile {name_or_path!r} not found; known profiles: {known}')
    d = json.loads(path.read_text())
    folder = path.parent.resolve()

    unknown = set(d.get('stages', {})) - set(STAGES)
    if unknown:
        raise ValueError(f'{path}: unknown stages {sorted(unknown)}; known: {STAGES}')
    for ent, spec in d.get('inputs', {}).items():
        if ent not in ENTITIES:
            raise ValueError(f'{path}: unknown entity {ent!r} in inputs; known: {ENTITIES}')
        for k in ('file', 'text', 'group'):
            if not spec.get(k):
                raise ValueError(f'{path}: inputs.{ent}.{k} is required')
        for c in spec.get('context', []):
            if 'column' not in c:
                raise ValueError(f'{path}: every inputs.{ent}.context entry needs a "column"')
    missing = [k for k in WORDING if k not in d.get('wording', {})]
    if missing:
        raise ValueError(f'{path}: wording is missing {missing}')
    vocab = {'drug_kinds': V.DRUG_KINDS, 'drug_classes': V.DRUG_CLASSES, 'disease_areas': V.DISEASE_AREAS,
             **d.get('vocabularies', {})}
    bad = [k for k in vocab['drug_kinds'] if k not in V.SUPPORTED_DRUG_KINDS]
    if bad:
        raise ValueError(f'{path}: unsupported drug kinds {bad}; supported: {V.SUPPORTED_DRUG_KINDS}')
    grounding = {**GROUNDING_DEFAULTS, **d.get('grounding', {})}
    checks = {'disease_scheme': ('facets', 'condition_type'), 'group_by': ('label', 'label_and_group')}
    for k, allowed in checks.items():
        if grounding[k] not in allowed:
            raise ValueError(f'{path}: grounding.{k} must be one of {allowed}')
    if grounding['disease_target'] and grounding['disease_target'] not in grounding['disease_ontologies']:
        raise ValueError(f'{path}: grounding.disease_target must be one of disease_ontologies')
    bad = [o for o in grounding['disease_ontologies'] if o not in ONTOLOGY_NAMES]
    bad += [s for s in grounding['drug_sources'] if s not in ('mesh',)]
    if bad or not grounding['disease_ontologies']:
        raise ValueError(f'{path}: unknown or empty ontologies/sources {bad}; known: {sorted(ONTOLOGY_NAMES)}, drug_sources: [mesh]')

    rel = lambda v, base: (base / v).resolve() if v else None
    return Profile(name=d.get('name', folder.name), folder=folder, description=d.get('description', ''),
                   wording=d['wording'], inputs=d.get('inputs', {}),
                   stages={s: bool(d.get('stages', {}).get(s, False)) for s in STAGES},
                   vocab=vocab, grounding=grounding, overrides=rel(d.get('overrides'), folder),
                   default_input=rel(d.get('default_input'), ROOT), default_output=rel(d.get('default_output'), ROOT),
                   prompts=render_prompts(prompt_slots(d['wording'], vocab, grounding)))
