# Biomedical entity normalization

This pipeline maps free-text biomedical entity labels to registry and ontology identifiers. It covers drugs
(interventions, chemicals) and diseases/conditions. GPT-5.4 only reads labels, proposes search names and picks among
candidates that a public registry actually returned. Every identifier in the output comes from a registry response,
and identifiers that GPT writes itself are rejected in code.

What depends on the corpus is kept in a **profile**: the prompt wording that says where the labels come from, the
input columns, the optional analysis stages and the reviewed corrections. Two profiles ship with it:

| profile | for | stages | corrections |
|---|---|---|---|
| `ooc` (default) | intervention and disease-model labels from 465 organ-on-chip papers; the bundled `input/` and `output/`. Frozen: original prompts, vocabularies and disease scheme | `drug_classes`, `oncotree`, `disease_family` | [profiles/ooc/overrides.json](profiles/ooc/overrides.json) |
| `literature` | chemical and disease mentions from biomedical literature; diseases to MONDO / HP / EFO / GO, drugs to PubChem and other registries, including class concepts | none (identity only) | none |
| `literature_mesh` | the same with MeSH as target vocabulary, for corpora annotated with MeSH | none | none |
| `literature_mesh_context` | `literature_mesh` plus the sentence of each mention as context, one decision per name and document | none | none |

[benchmarks/](benchmarks/README.md) scores the pipeline on public normalization corpora (BC5CDR, NCBI Disease,
BioRED).

## Quick start

```bash
pip install -r requirements.txt          # Python 3.11+; requests, PyYAML, jsonschema
python run.py all                        # organ-on-chip labels: input/ -> output/ (or: run.py drug / run.py disease)
python run.py all --profile literature --input my_input --output my_output
python -m benchmarks run --split dev     # benchmark: prepare, run the pipeline, score
```

Each unique label is sent to GPT-5.4 and looked up in the public registries, so a run needs the Azure OpenAI
settings below and network access. GPT answers and registry responses are cached in `cache/`, so a re-run on the
same labels makes no API calls.

Before the first run, create `api_env.yaml` in this folder (next to `run.py`) with your Azure OpenAI settings:

```yaml
azure_openai_endpoint: "https://<your-resource>.openai.azure.com"   # fill in: your Azure OpenAI resource endpoint
azure_openai_api_key: "<your-api-key>"                              # fill in: a key of that resource
azure_openai_api_version: "2024-10-21"
azure_openai_deployment: "GPT-5.4"      # change only if your GPT-5.4 deployment has another name
```

Fill in the endpoint and the API key. Both are shown in the Azure portal under the resource's **Keys and Endpoint**
page. Each value can also be set as an environment variable of the same name in capitals (`AZURE_OPENAI_ENDPOINT`,
`AZURE_OPENAI_API_KEY`, …), which takes precedence over the file. **Keep this file private and never commit it**,
because the key allows billed calls.

## Folder layout

```
run.py                     entry point: python run.py all|drug|disease [--profile NAME] [--input DIR] [--output DIR]
api_env.yaml               Azure OpenAI settings (private)
requirements.txt
normalize/                 the pipeline (corpus-independent)
  drugs.py                 drug normalization
  diseases.py              disease normalization and the shared ontology grounding
  prompts.py               prompt templates with profile slots, controlled vocabularies
  profiles.py              loads and checks a profile
  common.py                label keys, grouping, CSV helpers, run context
  entity_llm.py            batched GPT calls
  llm_client.py            HTTP transport, JSON-schema validation, one repair round
  ontology_clients.py      clients for PubChem, RxNorm/RxClass, ChEMBL, HGNC, NCBI Taxonomy, OLS, OncoTree
profiles/
  ooc/                     organ-on-chip: profile.json, overrides.json (reviewed corrections),
                           build_inputs.py (rebuilds input/ from the organ-chip project)
  literature/              literature mentions: profile.json
benchmarks/                public benchmark corpora: catalog, readers, ID crosswalks, scoring (see its README)
input/                     organ-on-chip labels: drug_mentions.csv, disease_mentions.csv
output/                    organ-on-chip results (see Output)
```

## Profiles

A profile is a folder under `profiles/` with a `profile.json` ([normalize/profiles.py](normalize/profiles.py)
documents every field). `--profile` also accepts a path to a profile folder or JSON file.

| field | what it sets |
|---|---|
| `wording` | text for the prompt slots: `drug_intro` and `drug_roles` (start of the drug parse prompt), `disease_intro` (start of the disease prompt), `source` ("… from organ-on-chip papers"), and optionally `drug_form_rule` (what counts as a removable drug form; the literature profiles keep stereoisomers and esters as their own drugs, the organ-on-chip rule does not) |
| `inputs` | per entity: input file name, label column (`text`), grouping column (`group`, counted as studies), optional `source` column, and the `context` columns shown to GPT (`max_chars` for text, `max_items` for a JSON list) |
| `vocabularies` | lists that replace the defaults: `drug_kinds` (agent kinds; `chemical_class` adds class concepts such as "diuretics"), `drug_classes` (classes of the `drug_classes` stage), `disease_areas` (areas of the `disease_family` stage) |
| `grounding` | `disease_scheme` (`facets` or the organ-on-chip `condition_type`), `disease_ontologies` (searched for every disease label, in order of preference; `mondo`, `hp`, `efo`, `go`, `mesh`, `doid`, `ncit`), `reorder_by_kind`, `disease_target` (the ontology the profile wants IDs from, e.g. `mesh`: it gets more candidates, only its exact matches are accepted in code, and GPT is asked for one search name in its wording), `drug_sources` (`mesh`: MeSH candidates and MeSH IDs for compounds), `group_by` (`label`, or `label_and_group` for one decision per name and document), `send_counts` (send label counts and other spellings to GPT; on only for `ooc`, since they make the same label a new GPT item in every sample) |
| `stages` | optional stages after identity grounding: `drug_classes`, `oncotree`, `disease_family` |
| `overrides` | reviewed corrections file, relative to the profile folder, or `null` |
| `default_input`, `default_output` | folders used without `--input` / `--output` |

To normalize a new corpus, copy `profiles/literature/profile.json` to `profiles/<name>/profile.json`, describe your
labels in `wording`, and point `inputs` at your columns. Different wording gives different prompts and therefore new
GPT answers; the cache keeps each profile's answers apart. The `ooc` profile fills the slots with the original
organ-chip text, so its prompts, cached answers and outputs are unchanged.

## Input

Each entity has one CSV file with one row per mention; the profile names the columns. Extra columns are carried
through to the mention-level output. Labels are grouped by a trivial-variant key (case, Unicode, Greek letters,
punctuation and spacing), so `TNF-α` and `TNF alpha` are normalized once.

**`literature*` profiles:** `drug_mentions.csv` and `disease_mentions.csv`, each with `text` (the mention) and
`doc_id` (any document identifier). `literature_mesh_context` also shows GPT the `sentence` column (the sentence the
mention occurs in); the other two show no context.

**`ooc` profile** (`input/`):

`drug_mentions.csv` (3,920 rows, one per extracted outcome)

| column | required | meaning |
|---|---|---|
| `intervention` | yes | the label as written, e.g. `Acetaminophen (APAP)`, `Trovafloxacin + LPS`, `Vehicle (0.1% DMSO)` |
| `study_id` | yes | any study identifier; used to count studies per label |
| `dose`, `readout` | no | context shown to GPT (first 80 / 60 characters) |
| `pmid`, `outcome_id`, `model_id` | no | carried through |

`disease_mentions.csv` (890 rows, one per disease label of a model)

| column | required | meaning |
|---|---|---|
| `label` | yes | the label as written, e.g. `NASH`, `drug-induced liver injury (DILI)` |
| `source` | yes | `disease_modeled`, or `tumor_origin` for a tumor's histology and site (always treated as cancer; written as `carcinoma (primary site: breast)`) |
| `study_id` | yes | any study identifier |
| `organs` | no | JSON list of the model's target organs, e.g. `["liver"]` |
| `condition` | no | free-text description of the model's condition |
| `interventions` | no | JSON list of the main interventions tested |
| `title` | no | paper title |
| `pmid`, `model_id` | no | carried through |

## What each step does

Steps marked *Stage* run only when the profile turns that stage on; the rest is the same for every profile.

**Drugs** ([normalize/drugs.py](normalize/drugs.py))

1. GPT parses each unique label (or, with `group_by: label_and_group`, each label within a document) into a role
   (`treatment`, `control`, `not_an_intervention`), a relation (`single`, `combination`, `sequential`,
   `alternatives`) and its agents. Each agent gets a kind from the profile's `drug_kinds` (small molecule, protein,
   antibody, microorganism, physical condition, chemical class, …), a US generic standard name, a salt or form
   qualifier, search names, an HGNC symbol for proteins and an organism for microbes.
2. Agents are merged across labels by standard name and looked up in PubChem (collapsed to the parent compound,
   so salts and hydrates merge), RxNorm, ChEBI, ChEMBL (antibodies), HGNC (proteins) and NCBI Taxonomy (microbes).
   Chemical classes are looked up as ChEBI classes. With the profile's `mesh` drug source, MeSH descriptors and
   supplementary concepts are candidates too: always for classes, proteins, mixtures and other non-compound kinds,
   and for small molecules when PubChem finds nothing.
3. Code accepts an agent without GPT only in these cases (`drug_auto_accept`; names compared ignoring case):

   | kind | accepted without GPT when |
   |---|---|
   | small molecule, peptide | there is exactly one PubChem candidate, that candidate was found by the standard name itself, and there is at most one RxNorm candidate |
   | protein | there is exactly one HGNC candidate |
   | microorganism, virus | there is exactly one candidate in total |
   | antibody | there is exactly one RxNorm candidate and its name equals the standard name |
   | any other kind (chemical class, mixture, …) | never |

   The rule exists because a search name can pull in an unrelated record. For example, the label "NE" gave the search
   names norepinephrine, noradrenaline and NE, and "NE" also found neon in PubChem and RxNorm. With two PubChem
   candidates the rule does not apply, and GPT chose norepinephrine. In every other case GPT picks one retrieved
   candidate or none. Agents with no match get one retry round of new search names. The automatically accepted
   decisions have method `registry_exact_name`.
4. Each grounded compound is enriched with its RxNorm ingredient (checked to map back to the same PubChem
   compound), ChEMBL ID, max clinical phase, mechanism and ATC levels 1–4, and with the `mesh` drug source its MeSH
   ID (the MeSH record NCBI links to the compound).
5. *Stage `drug_classes`:* GPT assigns one of 31 analysis classes from that evidence (e.g.
   `anticancer: kinase inhibitor`, `analgesic / NSAID`, `toxin or environmental chemical`).
6. Reviewed corrections from the profile's overrides file are applied.

**Diseases** ([normalize/diseases.py](normalize/diseases.py))

1. GPT describes each unique label, in one of two schemes (`grounding.disease_scheme`):
   - `facets` (default): `kind` (`disease`, `phenotype` for signs, symptoms and findings, `process`, `state`,
     `not_a_condition`), `neoplastic` (true/false) and `etiology` (`induced`, `infectious`, `genetic`, `immune`,
     `other` or none). These are independent: a drug-induced cardiomyopathy is a disease, induced, and not neoplastic.
   - `condition_type` (organ-on-chip profile): one class out of `disease`, `cancer`, `induced_injury`,
     `pathological_process`, `physiological_state`, `not_a_condition`.

   GPT also gives a standard name, search names and qualifiers (metastatic, resistant, stage, …), and an inducing
   agent, affected organ, and cancer site and histology where they apply.
2. Candidates come from the EBI Ontology Lookup Service. In the `facets` scheme every label is searched in all of the
   profile's `disease_ontologies`; `kind` only moves the fitting ontology to the front (MONDO for diseases, HP for
   phenotypes, GO for processes) unless `reorder_by_kind` is false. In the `condition_type` scheme the class fixes
   the ontologies (diseases: MONDO, then EFO, then HP; processes: GO first).

   Code then goes through the ontologies in that order and stops at the first one where some candidate's label or
   synonym equals the label or the standard name. Names are compared ignoring case, punctuation, spacing and Greek
   letters. In that ontology, it accepts the candidate without GPT in two cases:
   - exactly one candidate's label matches: method `ontology_exact_label`
   - no label matches and exactly one candidate's synonym matches: method `ontology_exact_synonym`

   If several candidates match there, or no ontology has a match, GPT decides among all candidates, with one retry
   round of new search names.

   A lower-ranked ontology can therefore win when the higher-ranked ones have no exact match: "toxicity" was accepted
   as EFO "toxicity", because MeSH has no concept with that exact name (the drug-related MeSH concept is found under
   "drug toxicity"). A profile with a `disease_target` avoids this: code then accepts exact matches in the target
   ontology only, and every other label goes to GPT, which sees the target's candidates first.
3. *Stage `oncotree`:* each cancer label also gets an OncoTree code, which GPT picks among OncoTree candidates.
4. *Stage `disease_family`:* GPT sets a family for each grounded concept. The family must be the concept itself or
   one of its own ontology ancestors, which code checks (triple-negative breast carcinoma → breast cancer). GPT also
   gives 1–2 disease areas. Families that name the same entity in different ontologies are then merged.
5. Reviewed family merges and per-label corrections from the profile's overrides file are applied.

GPT answers are validated against a JSON schema and per-item checks (for example, a chosen ID must be among the
candidates). A failed batch gets one repair round and is then retried item by item.

## Output

Row counts in parentheses are those of the bundled organ-on-chip run.

| file | one row per | key columns |
|---|---|---|
| `drug_label_crosswalk.csv` | unique drug label (1,203) | `role`, `relation`, `normalized_intervention`, `ingredient_ids`, `ingredient_names`, `analysis_classes` |
| `drug_ingredients.csv` | active ingredient (804) | `ingredient_id`, `name`, `kind`, `analysis_class`, `match`, `method`, PubChem/RxNorm/ChEMBL/HGNC/ChEBI/NCBI IDs, ATC levels, `mechanisms`, and `mesh_id` with the `mesh` drug source |
| `drug_component_decisions.csv` | parsed agent (830) | `standard_name`, `forms`, `search_names`, `candidates` offered, chosen `ingredient_id`, `match`, `method`, `note` |
| `drug_mentions_normalized.csv` | input row | input columns plus `norm_*` columns from the crosswalk |
| `disease_label_crosswalk.csv` | unique disease label (267) | `condition_type` (or `kind`, `neoplastic`, `etiology` in the `facets` scheme), `standard_name`, `qualifiers`, `ontology_id`, `ontology_label`, `disease_family`, `areas`, `oncotree_code`, `override` |
| `disease_concepts.csv` | grounded concept (175) | `id`, `label`, `ancestors`, `family_name` as chosen by GPT, before the reviewed merges (only with `disease_family`) |
| `disease_mentions_normalized.csv` | input row | input columns plus `norm_*` columns from the crosswalk |
| `overrides_applied.csv` | reviewed correction | what changed, the reason, and `applied` or `label not found` |
| `review_queue.csv` | flagged label | groundable agents without a registry match, low-confidence matches, conditions without an ontology match |
| `summary.json` | run | profile, counts, GPT calls and tokens, registry requests |

`ingredient_id` is the registry identifier (`CID:2244`, `RXCUI:…`, `HGNC:…`, `CHEBI:…`, `NCBITaxon:…`, `CHEMBL:…`,
`MESH:…`). Disease `ontology_id`s are MONDO, EFO, HP, GO or MeSH (`MESH:D…`) IDs.
`ANTI:HGNC:…` marks an unnamed research antibody grouped by its verified target, and `LOCAL:<name>` marks an agent
with no registry match. `method` records how each decision was made (`registry_exact_name`,
`gpt_choice_among_registry_candidates`, `gpt_choice_after_retry_search`, `reviewed_override`, `ontology_exact_label`, …).
List cells are JSON. Columns filled by a stage that the profile turns off (`analysis_class`, `oncotree_*`,
`disease_family`, `areas`) are empty.

## Benchmarks

`python -m benchmarks run --split dev` builds pipeline inputs from public corpora, runs the pipeline with a
`literature*` profile and scores the returned IDs against the gold IDs after translating them into the gold
vocabulary (MeSH, MEDIC). `python -m benchmarks list` shows the datasets. See [benchmarks/README.md](benchmarks/README.md)
for how scoring works, [benchmarks/RESULTS.md](benchmarks/RESULTS.md) for the current dev results and
[benchmarks/WALKTHROUGH.md](benchmarks/WALKTHROUGH.md) for real prompts, answers and decisions of four example
mentions.

## Reviewed corrections (`profiles/ooc/overrides.json`)

| section | entries | what it does |
|---|---|---|
| `drug_parse_overrides` | 1 | fixes a label's parse before agents are merged (R-naproxen must not merge into naproxen) |
| `drug_decisions` | 10 | replaces GPT's identity decision for an agent with a reviewed registry ID |
| `ingredient_class_overrides` | 5 | sets the analysis class of an ingredient |
| `disease_family_merges` | 25 | relabels every row of one disease family (optionally one condition type) |
| `overrides` | 14 | sets crosswalk fields for one raw disease label |

These entries were reviewed for the organ-on-chip corpus in October 2026. On another corpus, an entry whose label does not occur does nothing and is listed as
`label not found`. Remove or extend entries as needed.
