# Biomedical entity normalization

This pipeline maps free-text biomedical entity labels to registry and ontology identifiers. It currently covers drugs
(interventions) and diseases/conditions. GPT-5.4 only reads labels, proposes search names and picks among candidates that a public registry
actually returned. Every identifier in the output comes from a registry response, and identifiers that GPT
writes itself are rejected in code.

It was built for 465 organ-on-chip papers. The bundled `input/` holds that corpus's labels and `output/` holds
the matching results.

## Quick start

```bash
pip install -r requirements.txt          # Python 3.11+; requests, PyYAML, jsonschema
python run.py all                        # or: python run.py drug / python run.py disease
```

Each unique label is sent to GPT-5.4 and looked up in the public registries, so a run needs the Azure OpenAI
settings below and network access. To run your own labels, replace the two files in `input/`, or point to another
folder with `python run.py all --input my_input --output my_output`.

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
run.py                     entry point
api_env.yaml               Azure OpenAI settings (private)
requirements.txt
normalize/
  drugs.py                 drug normalization
  diseases.py              disease normalization and the shared ontology grounding
  prompts.py               every GPT prompt and controlled vocabulary
  common.py                label keys, grouping, CSV helpers, run context
  entity_llm.py            batched GPT calls
  llm_client.py            HTTP transport, JSON-schema validation, one repair round
  ontology_clients.py      clients for PubChem, RxNorm/RxClass, ChEMBL, HGNC, NCBI Taxonomy, OLS, OncoTree
config/overrides.json      reviewed corrections, each with its reason
input/                     drug_mentions.csv, disease_mentions.csv
output/                    results (see below)
```

## Input

Both files are CSV, one row per mention, and extra columns are carried through to the mention-level output.
Labels are grouped by a trivial-variant key (case, Unicode, Greek letters, punctuation and spacing), so
`TNF-α` and `TNF alpha` are normalized once.

**`input/drug_mentions.csv`** (3,920 rows, one per extracted outcome)

| column | required | meaning |
|---|---|---|
| `intervention` | yes | the label as written, e.g. `Acetaminophen (APAP)`, `Trovafloxacin + LPS`, `Vehicle (0.1% DMSO)` |
| `study_id` | yes | any study identifier; used to count studies per label |
| `dose`, `readout` | no | context shown to GPT (first 80 / 60 characters) |
| `pmid`, `outcome_id`, `model_id` | no | carried through |

**`input/disease_mentions.csv`** (890 rows, one per disease label of a model)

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

The context columns are shown to GPT as is, so for a new corpus they can be left empty or filled with whatever
describes the label's setting.

## What each step does

**Drugs** ([normalize/drugs.py](normalize/drugs.py))

1. GPT parses each unique label into a role (`treatment`, `control`, `not_an_intervention`), a relation
   (`single`, `combination`, `sequential`, `alternatives`) and its agents. Each agent gets a kind (small molecule,
   protein, antibody, microorganism, physical condition, …), a US generic standard name, a salt or form qualifier,
   search names, an HGNC symbol for proteins and an organism for microbes.
2. Agents are merged across labels by standard name and looked up in PubChem (collapsed to the parent compound,
   so salts and hydrates merge), RxNorm, ChEBI, ChEMBL (antibodies), HGNC (proteins) and NCBI Taxonomy (microbes).
3. Code accepts an agent without GPT when all registry hits agree and the standard name itself matched. Otherwise
   GPT picks one retrieved candidate or none. Agents with no match get one retry round of new search names.
4. Each grounded compound is enriched with its RxNorm ingredient (checked to map back to the same PubChem
   compound), ChEMBL ID, max clinical phase, mechanism and ATC levels 1–4. GPT then assigns one of 31 analysis
   classes from that evidence (e.g. `anticancer: kinase inhibitor`, `analgesic / NSAID`, `toxin or environmental chemical`).
5. Reviewed corrections from `config/overrides.json` are applied.

**Diseases** ([normalize/diseases.py](normalize/diseases.py))

1. GPT gives each unique label a condition type (`disease`, `cancer`, `induced_injury`, `pathological_process`,
   `physiological_state`, `not_a_condition`), a standard name, search names and qualifiers (metastatic, resistant,
   stage, …). It also gives an inducing agent, affected organ, and cancer site and histology where they apply.
2. Candidates come from the EBI Ontology Lookup Service in an order set by the condition type (diseases: MONDO,
   then EFO, then HP; processes: GO first). A unique exact label or exact synonym match is accepted in code. Other
   labels are decided by GPT among the candidates, with one retry round of new search names.
3. Each cancer label also gets an OncoTree code, which GPT picks among OncoTree candidates.
4. GPT sets a family for each grounded concept. The family must be the concept itself or one of its own ontology
   ancestors, which code checks (triple-negative breast carcinoma → breast cancer). GPT also gives 1–2 disease
   areas. Families that name the same entity in different ontologies are then merged.
5. Reviewed family merges and per-label corrections from `config/overrides.json` are applied.

GPT answers are validated against a JSON schema and per-item checks (for example, a chosen ID must be among the
candidates). A failed batch gets one repair round and is then retried item by item.

## Output

| file | one row per | key columns |
|---|---|---|
| `drug_label_crosswalk.csv` | unique drug label (1,203) | `role`, `relation`, `normalized_intervention`, `ingredient_ids`, `ingredient_names`, `analysis_classes` |
| `drug_ingredients.csv` | active ingredient (804) | `ingredient_id`, `name`, `kind`, `analysis_class`, `match`, `method`, PubChem/RxNorm/ChEMBL/HGNC/ChEBI/NCBI IDs, ATC levels, `mechanisms` |
| `drug_component_decisions.csv` | parsed agent (830) | `standard_name`, `forms`, `search_names`, `candidates` offered, chosen `ingredient_id`, `match`, `method`, `note` |
| `drug_mentions_normalized.csv` | input row | input columns plus `norm_*` columns from the crosswalk |
| `disease_label_crosswalk.csv` | unique disease label (267) | `condition_type`, `standard_name`, `qualifiers`, `ontology_id`, `ontology_label`, `disease_family`, `areas`, `oncotree_code`, `override` |
| `disease_concepts.csv` | grounded concept (175) | `id`, `label`, `ancestors`, `family_name` as chosen by GPT, before the reviewed merges |
| `disease_mentions_normalized.csv` | input row | input columns plus `norm_*` columns from the crosswalk |
| `overrides_applied.csv` | reviewed correction | what changed, the reason, and `applied` or `label not found` |
| `review_queue.csv` | flagged label | groundable agents without a registry match, low-confidence matches, conditions without an ontology match |
| `summary.json` | run | counts, GPT calls and tokens, registry requests |

`ingredient_id` is the registry identifier (`CID:2244`, `RXCUI:…`, `HGNC:…`, `CHEBI:…`, `NCBITaxon:…`, `CHEMBL:…`).
`ANTI:HGNC:…` marks an unnamed research antibody grouped by its verified target, and `LOCAL:<name>` marks an agent
with no registry match. `method` records how each decision was made (`registry_exact_name`,
`gpt_choice_among_registry_candidates`, `gpt_choice_after_retry_search`, `reviewed_override`, `ontology_exact_label`, …).
List cells are JSON.

## Reviewed corrections (`config/overrides.json`)

| section | entries | what it does |
|---|---|---|
| `drug_parse_overrides` | 1 | fixes a label's parse before agents are merged (R-naproxen must not merge into naproxen) |
| `drug_decisions` | 10 | replaces GPT's identity decision for an agent with a reviewed registry ID |
| `ingredient_class_overrides` | 5 | sets the analysis class of an ingredient |
| `disease_family_merges` | 25 | relabels every row of one disease family (optionally one condition type) |
| `overrides` | 14 | sets crosswalk fields for one raw disease label |

These entries were reviewed for the organ-on-chip corpus in October 2026. On another corpus, an entry whose label does not occur does nothing and is listed as
`label not found`. Remove or extend entries as needed.
