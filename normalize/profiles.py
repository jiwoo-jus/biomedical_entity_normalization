"""Profiles: what a corpus's labels look like, and what the pipeline does with them.

A profile is a folder under profiles/ with a profile.json:

    name, description
    wording         text for the prompt slots (prompts.SLOTS): where the labels come from
    inputs          per entity ("drug", "disease"): input file name, the label column ("text"), the column that groups
                    mentions into documents or studies ("group"), optionally a "source" column (diseases: disease_modeled
                    or tumor_origin), and the context columns shown to GPT, each {"column", "max_chars"} for text or
                    {"column", "max_items"} for a JSON list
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

from .common import jl, short
from .prompts import SLOTS, render_prompts

ROOT = Path(__file__).resolve().parent.parent
PROFILES_DIR = ROOT / 'profiles'
STAGES = ('drug_classes', 'oncotree', 'disease_family')
ENTITIES = ('drug', 'disease')


@dataclass
class Profile:
    name: str
    folder: Path
    description: str
    wording: dict
    inputs: dict
    stages: dict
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
    missing = [k for k in SLOTS if k not in d.get('wording', {})]
    if missing:
        raise ValueError(f'{path}: wording is missing {missing}')

    rel = lambda v, base: (base / v).resolve() if v else None
    return Profile(name=d.get('name', folder.name), folder=folder, description=d.get('description', ''),
                   wording=d['wording'], inputs=d.get('inputs', {}),
                   stages={s: bool(d.get('stages', {}).get(s, False)) for s in STAGES},
                   overrides=rel(d.get('overrides'), folder),
                   default_input=rel(d.get('default_input'), ROOT), default_output=rel(d.get('default_output'), ROOT),
                   prompts=render_prompts(d['wording']))
