# Benchmark results (dev split, December 2026)

These are development measurements made while generalizing the pipeline. They are not final numbers: the test split
has not been used yet.

## Setup

- **Split and sample:** `dev` split of all five datasets, every mention of 150 randomly chosen unique names per
  dataset (`--sample 150 --seed 13`). That is 915 / 496 / 521 / 371 / 354 scored mentions for BC5CDR-chemical,
  BioRED-chemical, BC5CDR-disease, NCBI Disease and BioRED-disease.
- **Model:** GPT-5.4 (Azure), with answers cached per item.
- **Scoring:** the strict routes of [crosswalk.py](crosswalk.py), with retired MeSH IDs carried to current IDs.
- **Metrics:** P = correct / mentions with a prediction; R = correct / all scored mentions (equal to accuracy);
  F1 combines the two. "Unique" counts each distinct (name, gold) pair once, so a name that occurs 63 times weighs as
  much as one that occurs once. With context, mentions of the same name can get different outcomes in different
  documents; each outcome then counts with its share of that name's mentions.

Each configuration adds one change to the one before it:

| run | profile settings | change |
|---|---|---|
| baseline | `condition_type` disease scheme; diseases to MONDO / EFO / HP / GO; no context | the pipeline as first generalized |
| step 2 | `facets` disease scheme (kind, neoplastic, etiology); all ontologies searched | independent disease attributes instead of one class |
| step 3 | MeSH searched first for diseases; MeSH candidates and MeSH IDs for drugs | MeSH as target vocabulary |
| step 4a | + `chemical_class` drug kind (`literature_mesh` profile) | class concepts such as "diuretics" |
| step 4b | + sentence of each mention as context, one decision per name and document | context |
| step 5 | + MeSH as `disease_target` (more MeSH candidates, only MeSH exact matches accepted in code, MeSH-worded search names); stereoisomers and esters kept as distinct drugs; no counts in GPT items (`literature_mesh_context` profile as committed) | search and acceptance |

## F1 by configuration

Mention-level F1, with unique-name F1 in brackets.

| dataset | baseline | step 2 | step 3 | step 4a | step 4b | step 5 |
|---|---|---|---|---|---|---|
| BC5CDR-chemical | 0.941 (0.915) | 0.941 (0.915) | 0.941 (0.920) | 0.971 (0.920) | **0.980 (0.944)** | 0.971 (0.929) |
| BioRED-chemical | 0.822 (0.807) | 0.822 (0.807) | 0.879 (0.832) | **0.929 (0.900)** | **0.929** (0.890) | 0.927 (0.878) |
| BC5CDR-disease | 0.625 (0.645) | 0.608 (0.641) | 0.659 (0.685) | 0.659 (0.685) | 0.676 (0.705) | **0.766 (0.721)** |
| NCBI Disease | 0.679 (0.662) | 0.729 (0.695) | 0.784 (0.729) | 0.784 (0.729) | **0.852 (0.749)** | 0.849 (0.736) |
| BioRED-disease | 0.667 (0.621) | 0.683 (0.633) | 0.804 **(0.710)** | 0.804 **(0.710)** | **0.817** (0.708) | 0.807 (0.712) |
| mean of five | 0.747 (0.730) | 0.757 (0.738) | 0.813 (0.775) | 0.829 (0.789) | 0.851 (0.799) | **0.864** (0.795) |

Step 2 changes only diseases, so its drug scores repeat the baseline. Step 4a changes only drugs.

## Current configuration (`literature_mesh_context`, step 5)

| dataset | mentions | P | R | F1 | correct | wrong | no_crosswalk | no_prediction |
|---|---|---|---|---|---|---|---|---|
| BC5CDR-chemical | 915 | 0.979 | 0.964 | 0.971 | 882 | 10 | 9 | 14 |
| BioRED-chemical | 496 | 0.936 | 0.917 | 0.927 | 455 | 18 | 13 | 10 |
| BC5CDR-disease | 521 | 0.781 | 0.752 | 0.766 | 392 | 76 | 34 | 19 |
| NCBI Disease | 371 | 0.864 | 0.836 | 0.849 | 310 | 28 | 21 | 12 |
| BioRED-disease | 354 | 0.824 | 0.791 | 0.807 | 280 | 26 | 34 | 14 |

## What each change did

- **Step 2 (facets):** diseases without a prediction fell sharply, for example 44 → 12 mentions in BC5CDR-disease.
  The old scheme sent abbreviations and symptoms to `not_a_condition` and never searched for them. More predictions
  then landed on HP and GO terms that do not translate into MeSH, so BC5CDR-disease F1 dipped slightly.
- **Step 3 (MeSH target):** the largest gain. Disease F1 rose by 0.05–0.12, and most correct disease predictions are
  now MeSH IDs that need no translation.
- **Step 4a (chemical classes):** class mentions ("diuretic", "macrolide", "lipids", "NSAIDs") are now grounded to
  class concepts instead of nothing. In BC5CDR-chemical, mentions without a prediction fell from 77 to 34.
- **Step 4b (context):** helps with abbreviations and ambiguous names. A first version of the prompt hurt two
  datasets:
  - It dropped compounds that the sentence describes as measured, such as serotonin and uric acid.
  - It narrowed mentions to what the sentence implies, for example "tumor" in a lung cancer study became Lung
    Neoplasms.

  The prompt now tells GPT to use the sentence only to expand abbreviations and read ambiguous names, and to keep the
  level of detail the label itself has. The table shows that version.
- **Step 5 (MeSH as target):** aimed at diseases that went to a non-MeSH term although MeSH has the concept. Before,
  code accepted an exact label match in a lower-ranked ontology, so "toxicity" became EFO "toxicity" because MeSH
  has no concept with that exact name. Now only MeSH exact matches are accepted in code, MeSH gets 10 candidate slots
  with deeper search, and the prompt asks for one MeSH-worded search name.
  - BC5CDR-disease rose from 0.676 to 0.766: 49 mentions became correct, 5 became wrong. Examples: "toxicity" → Drug-Related
    Side Effects and Adverse Reactions (41 of 63 mentions now), "decreased renal function" → Renal Insufficiency.
  - Across the three disease sets, decisions whose gold concept was not among the candidates fell from 158 to 125 (of
    673).
  - The other datasets moved by 0.01 or less in both directions, from a few names whose single decision changed
    (for example "NMDA", "NaCl" and "neurotoxicity" got worse; "APC", "DVP" and "inflammatory" got better). Mean
    mention F1 rose from 0.851 to 0.864; mean unique-name F1 stayed level (0.799 → 0.795).
  - The same step keeps stereoisomers and esters as their own drugs and leaves counts out of the GPT items, so the same
    name gets the same cached answer in any sample. Neither changed the scores noticeably on these samples.

## Remaining errors in the current configuration

- **BC5CDR-disease follows corpus conventions.** It annotates many general terms with their drug-induced MeSH
  concept: "dyskinesia" (19 mentions) → Dyskinesia, Drug-Induced; "hypersensitivity" (8) → Drug Hypersensitivity;
  "toxicity" → Drug-Related Side Effects and Adverse Reactions (22 of 63 mentions still miss it, going to EFO
  "toxicity" or MeSH "Poisoning"). The pipeline returns the general concept.
- **Abbreviations:** "NMDA" (12 mentions in BC5CDR-chemical) is either not resolved or resolved to the NMDA receptor;
  "NaCl" gets no prediction.
- **Wrong level of detail:** "hereditary breast cancer" → Breast Cancer, Familial (the gold is the hereditary syndrome
  or, in other abstracts, Breast Neoplasms) and "depsipeptide" → romidepsin (the gold is the class).
- **No MeSH concept chosen:** for some names GPT still prefers an HP or EFO term that has no route into MeSH, such as
  "hyperactivity" and "neurotoxicity" (7 mentions each in BioRED-disease).
- **Search is still the main source of disease errors.** Of 192 disease decisions that were not correct, the gold
  concept was not among the (up to 24) recorded candidates in 125; 67 were wrong choices among candidates that
  included the gold concept.

## Caveats

- **Sample size and variance:** each dataset contributes only 150 names. Each name is decided once, so one changed
  GPT answer moves every mention of that name. For example, "heparin" (48 mentions) flipped between two runs.
  Differences of 0.02–0.04 between configurations can be noise. The unique-name scores are less sensitive to this.
- **Tuned on these samples:** the step 4b prompt and the step 5 search hint (which names MeSH wordings such as
  "drug toxicity") were written after looking at errors in this same sample, so their scores here are optimistic.
  The test split has not been used.
- **What the drug sets cover:** about 80–84% of chemical mentions are small molecules. Monoclonal antibodies do not
  occur, and therapeutic proteins and peptides are rare. BioRED annotates proteins such as insulin and TNF-α as genes,
  so they are not in its chemical set. These benchmarks therefore do not test how the pipeline grounds proteins,
  antibodies and microbes through HGNC, ChEMBL and NCBI Taxonomy.
- **Comparability:** published systems report mention-level accuracy on the full test sets, usually with
  abbreviations expanded. They are not directly comparable to these sampled dev numbers.

## Cost

GPT cost of the runs above:

| run | cost |
|---|---|
| baseline | $1.63 |
| step 2 | $1.28 |
| step 3 | $1.37 |
| step 4a | $0.69 + $0.20 (rerun) |
| step 4b | $2.95 + $2.67 (rerun) |
| step 5 | $3.47 |

## Reproduce

```bash
python -m benchmarks run --split dev --sample 150 --profile literature_mesh_context --workdir benchmarks/runs/dev150_context
```

With the GPT cache in `cache/`, a rerun on the same sample makes no new calls.
