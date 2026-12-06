# Pipeline walkthrough: real calls from `dev150_step4b2`

Profile `literature_mesh_context`. Everything below is copied from the work folder `benchmarks/runs/dev150_step4b2`; nothing is generated again. Paths are relative to that folder, which is a local run folder and not part of the repository. Regenerate with `python -m benchmarks walkthrough --workdir <work folder>`.

Each example follows one mention: (1) GPT reads the label, (2) code searches the registries or ontologies, (3) GPT chooses among the candidates unless an automatic acceptance rule (see the README, "What each step does") already decided, (4) the decision and its score. "Automatic acceptance" explains for each case why the rule did or did not apply.

## Drug example: "NH3" (`bc5cdr_chemical:dev:00015`)

- **Input row:** text = `NH3`, doc_id = `6436733`, sentence = "Ammonia (NH3) was higher in patients who, during continuous therapy, complained of drowsiness (7 patients) than in those who were symptom-free (17 patients), although VPA plasma levels were similar in both groups."
- **Gold:** `["D000641"]` (from `gold/gold_mentions.csv`, never shown to the pipeline)

### Step 1: parse the label into agents (GPT, `drug_propose`)

- Log: `output/llm_requests/drug_propose/drug_propose_e7af098a1f1e/` (one API call with 25 items; `request_0.json` is what was sent, `validated.json` the checked answer)

**System prompt** (the same for every call of this task in this run):

```text
You normalize chemical, drug and other agent names mentioned in biomedical literature.
For each label identify the agent or agents it names and split it into its agents.
Each label comes with the sentence it occurs in. Use the sentence only to expand abbreviations and to read ambiguous names. Normalize the agent the label itself names, whether the sentence describes it as given, measured, produced or only mentioned: a label that names an agent is a treatment with that agent as a component.

role:
- treatment: the label names one or more chemical, drug or biological agents, whatever their part in the text (given, measured, endogenous or only mentioned).
- control: the label names only a vehicle, placebo or no treatment.
- not_an_intervention: the label names no agent at all.
relation: single | combination (applied together) | sequential (pretreatment then treatment) | alternatives (agents tested separately but listed together) | none (control / not an intervention).
components (empty for control and not_an_intervention unless a real agent is named): one entry per agent with
- text: the agent as written.
- kind: one of ['small_molecule', 'peptide', 'protein', 'antibody', 'nucleic_acid', 'cell_therapy', 'microorganism', 'virus', 'vaccine', 'microbial_product', 'mixture_or_extract', 'extracellular_vesicles', 'nanomaterial', 'physical_or_culture_condition', 'other', 'chemical_class']. Use microbial_product for LPS, poly(I:C), bacterial toxins; mixture_or_extract for plant extracts, serum, conditioned medium, smoke; physical_or_culture_condition for radiation, shear stress, stretch, hypoxia, high glucose, temperature. Use chemical_class for a named class or group of compounds rather than one compound (diuretics, NSAIDs, anthracyclines, fatty acids, lipids, estrogens).
- standard_name: the preferred generic name. Drugs: US generic name (USAN/INN as used in RxNorm, e.g. "acetaminophen" not "paracetamol"), base compound without salt, hydrate or formulation words. Proteins: common protein name (e.g. "tumor necrosis factor"). Antibodies: INN if named (e.g. "bevacizumab"), otherwise "anti-<target> antibody". Microbes: scientific name.
- form_qualifier: salt, hydrate, isomer, formulation or delivery form removed from the name (e.g. "hydrochloride", "liposomal"), else null.
- search_names: 1-4 names for exact lookup in PubChem/RxNorm/ChEBI: the standard name first, then well-known synonyms or the research code; include the salt name if one was written.
- gene_symbol: HGNC symbol of the protein for proteins/cytokines/growth factors/protein hormones, or of the antibody target (anti-PD-L1 -> CD274); else null.
- organism: scientific name for microorganisms, viruses and microbe-derived products when stated or standard (LPS from E. coli -> "Escherichia coli"); else null.
Doses are context only; never put doses in names.
General rules:
- Work only from the label and the context given. Do not use outside facts about the specific paper.
- Never invent database identifiers. When asked to choose an identifier, choose only from the candidates given, or null.
- Keep output compact; notes at most one short sentence.
- Return exactly one output item per input key, copying the key unchanged.
```

**This item in the user message** (the message lists every item of the batch as JSON after `INPUT ITEMS (JSON):`):

```json
{
 "key": "dr_4c7c298e1d",
 "label": "NH3",
 "other_variants": [],
 "n_records": 2,
 "n_studies": 1,
 "context": [
  {
   "sentence": "Ammonia (NH3) was higher in patients who, during continuous therapy, complained of drowsiness (7 patients) than in those who were symptom-free (17 patients), although VPA plasma levels were similar in both groups."
  },
  {
   "sentence": "By measuring VPA-induced changes of blood NH3 content, it may be possible to identify patients at higher risk of obtundation when VPA is given chronically."
  }
 ]
}
```

**GPT answer for this item:**

```json
{
 "key": "dr_4c7c298e1d",
 "role": "treatment",
 "relation": "single",
 "components": [
  {
   "text": "NH3",
   "kind": "small_molecule",
   "standard_name": "ammonia",
   "form_qualifier": null,
   "search_names": [
    "ammonia",
    "NH3"
   ],
   "gene_symbol": null,
   "organism": null
  }
 ],
 "note": "Expanded from context."
}
```

### Step 2: registry search for "ammonia" (code)

Agents with this standard name are merged across labels into component `dc_4fba3a5173` and looked up with the search names ['ammonia', 'NH3']. Candidates:

```text
CID:222 Ammonia
RXCUI:1299884 ammonia
```

**Automatic acceptance:** accepted - exactly one PubChem candidate (Ammonia), found by the standard name 'ammonia', and 1 RxNorm candidate(s).

### Step 4: result

- **Decision** (`output/drug_component_decisions.csv`): ingredient_id = `CID:222`, match = `exact`, method = `registry_exact_name`
- **Mention row** (`output/drug_mentions_normalized.csv`): role = `treatment`, ingredient_ids = `["CID:222"]`
- **Score** (`results/per_mention.csv`): prediction in the gold ID space = `["D000641"]`, outcome = **`correct`**, routes = `["direct", "name", "pubchem"]`

## Drug example: "NE" (`bc5cdr_chemical:dev:02264`)

- **Input row:** text = `NE`, doc_id = `1732442`, sentence = "Radiolabeled metaiodobenzylguanidine (MIBG), an analog of norepinephrine (NE), serves as an index of adrenergic neuron integrity and function."
- **Gold:** `["D009638"]` (from `gold/gold_mentions.csv`, never shown to the pipeline)

### Step 1: parse the label into agents (GPT, `drug_propose`)

- Log: `output/llm_requests/drug_propose/drug_propose_e7af098a1f1e/` (one API call with 25 items; `request_0.json` is what was sent, `validated.json` the checked answer)

**System prompt:** shown above for this task.

**This item in the user message** (the message lists every item of the batch as JSON after `INPUT ITEMS (JSON):`):

```json
{
 "key": "dr_39893bc93e",
 "label": "NE",
 "other_variants": [],
 "n_records": 1,
 "n_studies": 1,
 "context": [
  {
   "sentence": "Radiolabeled metaiodobenzylguanidine (MIBG), an analog of norepinephrine (NE), serves as an index of adrenergic neuron integrity and function."
  }
 ]
}
```

**GPT answer for this item:**

```json
{
 "key": "dr_39893bc93e",
 "role": "treatment",
 "relation": "single",
 "components": [
  {
   "text": "NE",
   "kind": "small_molecule",
   "standard_name": "norepinephrine",
   "form_qualifier": null,
   "search_names": [
    "norepinephrine",
    "noradrenaline",
    "NE"
   ],
   "gene_symbol": null,
   "organism": null
  }
 ],
 "note": "Expanded from context."
}
```

### Step 2: registry search for "norepinephrine" (code)

Agents with this standard name are merged across labels into component `dc_d122167e8d` and looked up with the search names ['norepinephrine', 'noradrenaline', 'NE']. Candidates:

```text
CID:439260 Norepinephrine   <- found by 'norepinephrine'/'noradrenaline'
CID:23935 Neon   <- found by 'NE'
RXCUI:7512 norepinephrine
RXCUI:7301 neon
```

**Automatic acceptance:** not accepted - 2 PubChem candidates: Norepinephrine (found by 'norepinephrine'/'noradrenaline'), Neon (found by 'NE'). The rule needs exactly one.

### Step 3: choose among the candidates (GPT, `drug_adjudicate`)

- Log: `output/llm_requests/drug_adjudicate/drug_adjudicate_3e27e261ca33/` (one API call with 15 items; `request_0.json` is what was sent, `validated.json` the checked answer)

**System prompt** (the same for every call of this task in this run):

```text
You verify database matches for intervention components from biomedical literature.
For each item you get the component as parsed (text, kind, standard_name) and candidates retrieved from
PubChem (parent compound), RxNorm, ChEBI, ChEMBL, HGNC or NCBI Taxonomy.
Choose the single candidate that denotes the same agent, or null if none does.
- Judge whether the candidate is the active agent named by standard_name. Salt, hydrate, formulation, dye/fluorophore
  conjugate, labelled or nanoparticle-encapsulated forms are recorded separately as form qualifiers and still count as the
  same agent (match = salt_or_form). Several candidates may denote the same compound (e.g. with and without stereo
  descriptors); choose the one whose title is the agent's name.
- Proteins (cytokines, growth factors, enzymes, protein hormones): choose the HGNC gene candidate; choose an RxNorm product
  only for a named approved biologic drug (alteplase, insulin glargine, a therapeutic antibody INN).
- A different stereoisomer, a prodrug/metabolite, a related compound, or a whole class is NOT the same agent: choose null unless nothing else fits and the label itself is generic (then match = broader).
- For mixtures, extracts and generic terms ("cytokine cocktail", "chemotherapy") choose null.
- For a chemical_class component, the right candidate is the class concept itself (a ChEBI or MeSH class such as "Diuretics"), not one member compound; match = exact when it names the same class.
- MeSH candidates are acceptable for any agent; when a PubChem, HGNC or RxNorm candidate and a MeSH candidate denote the same agent equally well, choose the PubChem, HGNC or RxNorm one.
- For a chemical_class component, choose the MeSH class when a MeSH and a ChEBI class fit equally well.
match: exact | salt_or_form | broader | none. confidence: high | medium | low.
General rules:
- Work only from the label and the context given. Do not use outside facts about the specific paper.
- Never invent database identifiers. When asked to choose an identifier, choose only from the candidates given, or null.
- Keep output compact; notes at most one short sentence.
- Return exactly one output item per input key, copying the key unchanged.
```

**This item in the user message** (the message lists every item of the batch as JSON after `INPUT ITEMS (JSON):`):

```json
{
 "key": "dc_d122167e8d",
 "texts": [
  "NE"
 ],
 "kind": "small_molecule",
 "standard_name": "norepinephrine",
 "form_qualifiers": [],
 "gene_symbol": null,
 "organism": null,
 "candidates": [
  {
   "id": "CID:439260",
   "source": "PubChem parent compound",
   "label": "Norepinephrine",
   "formula": "C8H11NO3",
   "inchikey": "SFLSHLFXELFNJZ-QMMMGPOBSA-N",
   "matched_names": [
    "norepinephrine",
    "noradrenaline"
   ]
  },
  {
   "id": "CID:23935",
   "source": "PubChem parent compound",
   "label": "Neon",
   "formula": "Ne",
   "inchikey": "GKAOGPIIYCISHV-UHFFFAOYSA-N",
   "matched_names": [
    "NE"
   ]
  },
  {
   "id": "RXCUI:7512",
   "source": "RxNorm ingredient",
   "label": "norepinephrine"
  },
  {
   "id": "RXCUI:7301",
   "source": "RxNorm ingredient",
   "label": "neon"
  }
 ]
}
```

**GPT answer for this item:**

```json
{
 "key": "dc_d122167e8d",
 "chosen_id": "CID:439260",
 "match": "exact",
 "confidence": "high",
 "note": "NE here is norepinephrine, not neon."
}
```

### Step 4: result

- **Decision** (`output/drug_component_decisions.csv`): ingredient_id = `CID:439260`, match = `exact`, method = `gpt_choice_among_registry_candidates`, note = "NE here is norepinephrine, not neon."
- **Mention row** (`output/drug_mentions_normalized.csv`): role = `treatment`, ingredient_ids = `["CID:439260"]`
- **Score** (`results/per_mention.csv`): prediction in the gold ID space = `["D009638"]`, outcome = **`correct`**, routes = `["direct", "name", "pubchem"]`

## Disease example: "facial flush" (`bc5cdr_disease:dev:00400`)

- **Input row:** text = `facial flush`, doc_id = `7596955`, sentence = "Seven out of 12 subjects experienced headache of a short duration accompanying facial flush in one and nausea in one, especially after ingestion of CLZ."
- **Gold:** `["D005483"]` (from `gold/gold_mentions.csv`, never shown to the pipeline)

### Step 1: describe the label (GPT, `disease_propose`)

- Log: `output/llm_requests/disease_propose/disease_propose_94e748cb932f/` (one API call with 20 items; `request_0.json` is what was sent, `validated.json` the checked answer)

**System prompt** (the same for every call of this task in this run):

```text
You normalize disease, disorder and phenotype mentions from biomedical literature.
Each label comes with the sentence it occurs in. Use the sentence only to expand abbreviations and to read ambiguous names. Normalize what the label itself names, at the label's own level of detail: do not narrow it to a more specific disease the sentence mentions ("tumor" in a lung cancer study stays tumor; "carcinomas" stays carcinoma).
Describe each label with the attributes below and propose standard names for lookup in MeSH, MONDO, HP, EFO and GO.
kind:
- disease: a named disease, disorder, syndrome or injury, including cancers, infections, poisonings and drug- or
  toxin-induced injuries (drug-induced liver injury, nephrotoxicity, cardiomyopathy).
- phenotype: a sign, symptom, clinical finding or abnormal measurement rather than a disease entity (fever,
  hypotension, weight gain, eosinophilia, seizure, proteinuria).
- process: a biological or pathological process (inflammation, fibrosis, apoptosis, oxidative stress, angiogenesis).
  Organ-specific named conditions (liver fibrosis, pulmonary fibrosis) are diseases.
- state: a physiological state (pregnancy, aging, development, healthy state).
- not_a_condition: the label clearly names something else (an assay, a drug, a gene, a device).
  An abbreviation you can read as a condition is not not_a_condition: give the kind of its most likely reading and put
  the expansion first in search_names.
neoplastic: true for any neoplasm (benign or malignant tumor, cancer, carcinoma, sarcoma, lymphoma, leukemia, adenoma),
  else false.
etiology: the cause the label or context states: induced (drug, toxin, radiation, physical or ischemic injury),
  infectious, genetic, immune (autoimmune or allergic), other; null when not stated.
standard_name: the most specific name an ontology would contain for what the label names, without free-text qualifiers
  ("triple-negative breast carcinoma", "drug-induced liver injury", "male breast cancer"). Keep subtypes, sites,
  inheritance and causes that are part of a concept name; do not generalize ("hereditary breast cancer" stays).
  Metastatic cancers: name the primary cancer and put "metastatic" and the metastatic site in qualifiers.
search_names: 1-4 names for exact ontology lookup (standard name first, then common synonyms, expanded abbreviations
  and the label's own wording).
qualifiers: stage, receptor status, resistance, metastatic status or severity words that are not part of standard_name.
inducing_agent: the causative agent if stated in label or context; else null.
affected_organ: the organ affected, else null.
cancer_primary_site and cancer_histology: for neoplasms only (e.g. "breast", "carcinoma"); else null.
General rules:
- Work only from the label and the context given. Do not use outside facts about the specific paper.
- Never invent database identifiers. When asked to choose an identifier, choose only from the candidates given, or null.
- Keep output compact; notes at most one short sentence.
- Return exactly one output item per input key, copying the key unchanged.
```

**This item in the user message** (the message lists every item of the batch as JSON after `INPUT ITEMS (JSON):`):

```json
{
 "key": "ds_9341590751",
 "label": "facial flush",
 "other_variants": [],
 "n_records": 1,
 "n_studies": 1,
 "context": [
  {
   "sentence": "Seven out of 12 subjects experienced headache of a short duration accompanying facial flush in one and nausea in one, especially after ingestion of CLZ."
  }
 ]
}
```

**GPT answer for this item:**

```json
{
 "key": "ds_9341590751",
 "kind": "phenotype",
 "neoplastic": false,
 "etiology": null,
 "standard_name": "facial flushing",
 "search_names": [
  "facial flushing",
  "facial flush",
  "flushing"
 ],
 "qualifiers": [],
 "inducing_agent": null,
 "affected_organ": "face",
 "cancer_primary_site": null,
 "cancer_histology": null
}
```

### Step 2: ontology search (code)

Candidates from EBI OLS, as recorded in `output/disease_label_crosswalk.csv` (first 8):

```text
MESH:C535634 Harlequin syndrome
MESH:D005483 Flushing
MESH:C046227 flushing solution PBSuc 50
MESH:C422851 PB-2 flush solution
MONDO:0016040 harlequin syndrome
MONDO:0007623 flushing of ears and somnolence
MONDO:0008179 paroxysmal extreme pain disorder
HP:0001033 Facial flushing after alcohol intake
```

**Automatic acceptance:** Search order: MeSH, MONDO, HP, EFO, GO. No ontology had exactly one candidate whose label or synonym equals 'facial flush' or 'facial flushing' (ignoring case and punctuation), so GPT chose among all candidates.

### Step 3: choose among the candidates (GPT, `disease_adjudicate`)

No logged GPT call for this item: code decided, or the answer came from the cache.

### Step 4: result

- **Decision** (`output/disease_label_crosswalk.csv`): ontology_id = `MESH:D005483` "Flushing", match = `exact`, method = `gpt_choice_among_ontology_candidates`; kind = `phenotype`, neoplastic = `False`
- **Score** (`results/per_mention.csv`): prediction in the gold ID space = `["D005483"]`, outcome = **`correct`**, routes = `["direct", "name"]`

## Disease example: "toxicity" (`bc5cdr_disease:dev:00002`)

- **Input row:** text = `toxicity`, doc_id = `6794356`, sentence = "Tricuspid valve regurgitation and lithium carbonate toxicity in a newborn infant."
- **Gold:** `["D064420"]` (from `gold/gold_mentions.csv`, never shown to the pipeline)

### Step 1: describe the label (GPT, `disease_propose`)

- Log: `output/llm_requests/disease_propose/disease_propose_4216879ae38f/` (one API call with 20 items; `request_0.json` is what was sent, `validated.json` the checked answer)

**System prompt:** shown above for this task.

**This item in the user message** (the message lists every item of the batch as JSON after `INPUT ITEMS (JSON):`):

```json
{
 "key": "ds_332019621a",
 "label": "toxicity",
 "other_variants": [],
 "n_records": 1,
 "n_studies": 1,
 "context": [
  {
   "sentence": "Tricuspid valve regurgitation and lithium carbonate toxicity in a newborn infant."
  }
 ]
}
```

**GPT answer for this item:**

```json
{
 "key": "ds_332019621a",
 "kind": "disease",
 "neoplastic": false,
 "etiology": "induced",
 "standard_name": "lithium carbonate toxicity",
 "search_names": [
  "lithium carbonate toxicity",
  "lithium toxicity",
  "toxicity"
 ],
 "qualifiers": [
  "newborn"
 ],
 "inducing_agent": "lithium carbonate",
 "affected_organ": null,
 "cancer_primary_site": null,
 "cancer_histology": null
}
```

### Step 2: ontology search (code)

Candidates from EBI OLS, as recorded in `output/disease_label_crosswalk.csv` (first 8):

```text
MESH:D000081015 Ototoxicity
MESH:D013262 Stevens-Johnson Syndrome
MESH:D000069436 Toxicological Phenomena
MESH:D014116 Toxicology
MONDO:0001881 toxic shock syndrome
MONDO:0020544 streptococcal toxic-shock syndrome
MONDO:0020545 staphylococcal toxic-shock syndrome
MONDO:0001252 toxic multinodular goitre
```

**Automatic acceptance:** Search order: MeSH, MONDO, HP, EFO, GO. MeSH, MONDO, HP had no candidate whose label or synonym equals 'toxicity' or 'lithium carbonate toxicity'. In EFO, exactly one candidate's label equals 'toxicity' or 'lithium carbonate toxicity' (ignoring case and punctuation): EFO:0011061 "toxicity". Code accepted it, so GPT was not asked.

### Step 4: result

- **Decision** (`output/disease_label_crosswalk.csv`): ontology_id = `EFO:0011061` "toxicity", match = `exact`, method = `ontology_exact_label`; kind = `disease`, neoplastic = `False`, etiology = `induced`, inducing_agent = `lithium carbonate`
- **Score** (`results/per_mention.csv`): prediction in the gold ID space = `[]`, outcome = **`no_crosswalk`**, routes = `[]`
