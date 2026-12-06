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
| step 5 | + MeSH as `disease_target` (more MeSH candidates, only MeSH exact matches accepted in code, MeSH-worded search names); stereoisomers and esters kept as distinct drugs; no counts in GPT items | search and acceptance |
| step 6 | + when GPT chose a concept outside MeSH and MeSH candidates were retrieved, a GPT step picks the MeSH candidate that is the same concept, if any (diseases: it replaces the choice; drugs: it becomes the agent's `mesh_id`) (`literature_mesh_context` profile as committed) | MeSH equivalent |

## F1 by configuration

Mention-level F1, with unique-name F1 in brackets.

| dataset | baseline | step 2 | step 3 | step 4a | step 4b | step 5 | step 6 |
|---|---|---|---|---|---|---|---|
| BC5CDR-chemical | 0.941 (0.915) | 0.941 (0.915) | 0.941 (0.920) | 0.971 (0.920) | **0.980** (0.944) | 0.971 (0.929) | 0.978 **(0.948)** |
| BioRED-chemical | 0.822 (0.807) | 0.822 (0.807) | 0.879 (0.832) | 0.929 **(0.900)** | 0.929 (0.890) | 0.927 (0.878) | **0.939** (0.898) |
| BC5CDR-disease | 0.625 (0.645) | 0.608 (0.641) | 0.659 (0.685) | 0.659 (0.685) | 0.676 (0.705) | 0.766 (0.721) | **0.768 (0.728)** |
| NCBI Disease | 0.679 (0.662) | 0.729 (0.695) | 0.784 (0.729) | 0.784 (0.729) | **0.852 (0.749)** | 0.849 (0.736) | 0.844 (0.729) |
| BioRED-disease | 0.667 (0.621) | 0.683 (0.633) | 0.804 (0.710) | 0.804 (0.710) | 0.817 (0.708) | 0.807 **(0.712)** | **0.827** (0.719) |
| mean of five | 0.747 (0.730) | 0.757 (0.738) | 0.813 (0.775) | 0.829 (0.789) | 0.851 (0.799) | 0.864 (0.795) | **0.871 (0.804)** |

Step 2 changes only diseases, so its drug scores repeat the baseline. Step 4a changes only drugs.

## Current configuration (`literature_mesh_context`, step 6)

| dataset | mentions | P | R | F1 | correct | wrong | no_crosswalk | no_prediction |
|---|---|---|---|---|---|---|---|---|
| BC5CDR-chemical | 915 | 0.986 | 0.971 | 0.978 | 888 | 11 | 2 | 14 |
| BioRED-chemical | 496 | 0.949 | 0.929 | 0.939 | 461 | 18 | 7 | 10 |
| BC5CDR-disease | 521 | 0.783 | 0.754 | 0.768 | 393 | 80 | 29 | 19 |
| NCBI Disease | 371 | 0.858 | 0.830 | 0.844 | 308 | 31 | 20 | 12 |
| BioRED-disease | 354 | 0.844 | 0.811 | 0.827 | 287 | 26 | 27 | 14 |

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
- **Step 6 (MeSH equivalent):** aimed at predictions that are the right concept but outside MeSH, so that they
  cannot be scored (see "Error analysis"). Where GPT chose an HP, EFO, MONDO, HGNC, ChEBI or PubChem concept and MeSH
  candidates had been retrieved, a further GPT step picks the MeSH candidate that is the same concept, or none.
  - Not-evaluable mentions fell from 111 to 85. Examples now scored correct: "hyperactivity" (HP Hyperactivity →
    MeSH Hyperkinesis, 7 mentions), "luteinizing hormone" and "LH" (HGNC LHB → MeSH Luteinizing Hormone, 5),
    NT-proBNP, fMLP, "impaired memory functioning" → Memory Disorders.
  - A first version of the prompt matched the chosen record word for word and mapped HGNC LHB ("luteinizing hormone
    subunit beta") to MeSH "Luteinizing Hormone, beta Subunit". The prompt now says that a gene record chosen for a
    protein stands for the protein the label names.
  - Some mentions became wrong instead of not evaluable, mostly where the gold is coarser than the prediction:
    "irritability" → Irritable Mood (gold Mental Disorders), "inherited breast cancer" → Breast Cancer, Familial
    (gold Breast Neoplasms).
  - The step's answers vary between runs: in one run "neurotoxicity" (7 mentions) was mapped to Neurotoxicity
    Syndromes, in the run reported here GPT judged them not the same concept.
  - Mean mention F1 rose from 0.864 to 0.871 and mean unique-name F1 from 0.795 to 0.804.

## Published results for comparison

The table below repeats Acc@1 on the test sets from Table 1 of the SapBERT paper (Liu et al., "Self-Alignment
Pretraining for Biomedical Entity Representations", NAACL 2021, arXiv:2010.11784). Next to it is this pipeline's recall,
which equals accuracy, in the current configuration on the dev sample.

| system | training on the corpus | NCBI Disease | BC5CDR-disease | BC5CDR-chemical |
|---|---|---|---|---|
| PubMedBERT + SapBERT | none | 92.0 | 93.5 | 96.5 |
| PubMedBERT + SapBERT, fine-tuned | yes | 92.3 | 93.2 | 96.5 |
| BioSyn (supervised state of the art at the time) | yes | 91.1 | 93.2 | 96.6 |
| BioSyn initialised with SapBERT | yes | 92.5 | 93.6 | 96.8 |
| this pipeline (`literature_mesh_context`, dev sample) | none | 83.0 | 75.4 | 97.1 |

The numbers are not directly comparable:

| | SapBERT / BioSyn | this pipeline |
|---|---|---|
| data | full test set | 150 sampled names per dataset from the dev set |
| vocabulary at prediction time | the corpus's own gold vocabulary (MEDIC, CTD Chemicals): every answer is already a gold-space ID | public registries and ontologies (PubChem, RxNorm, ChEBI, MeSH, MONDO, …) without knowing the gold vocabulary; answers outside MeSH are translated afterwards, and some cannot be |
| prior knowledge | encoder pretrained on all UMLS synonym pairs; "none" in the table means no fine-tuning on the corpus's training data | a general-purpose LLM, no training of any kind |
| preprocessing | BioSyn's: abbreviations expanded (AB3P), text lowercased, composite mentions split into parts | mentions as annotated, with the sentence as context; composite mentions left out |
| runs | mean of five | one run |

The setting is harder for this pipeline: it must find the concept without the gold dictionary, and an untranslatable
answer counts as wrong. For chemicals it is level with the published systems. For diseases it is 8–18 points lower.
That gap is too large to explain by the setting alone. Part of it comes from corpus conventions such as "toxicity" →
Drug-Related Side Effects and Adverse Reactions and "dyskinesia" → Dyskinesia, Drug-Induced. Supervised systems learn
these from the training data, and a system that searches only the gold vocabulary has fewer non-gold concepts to
choose instead. Part is search: the gold concept is often not among this pipeline's candidates (see below). A fair comparison needs both kinds of system run on the same mentions with the same scoring,
which has not been done yet.

## Error analysis (step 6)

`python -m benchmarks errors --workdir <run> --review benchmarks/not_evaluable_review.csv` breaks down every scored
mention that was not correct. Wrong predictions are placed relative to the gold concept with MeSH tree numbers. The
"unrelated" count is an upper bound: relations across MeSH branches and gold OMIM IDs are not detected, so some of
these are close, for example "epileptic seizures" → Seizures where the gold is Epilepsy.

| mentions | BC5CDR-chem | BioRED-chem | BC5CDR-dis | NCBI | BioRED-dis | total |
|---|---|---|---|---|---|---|
| correct | 888 | 461 | 393 | 308 | 287 | 2,337 |
| wrong: prediction broader than gold | 1 | 2 | 0 | 3 | 5 | 11 |
| wrong: prediction narrower than gold | 1 | 12 | 4 | 15 | 8 | 40 |
| wrong: sibling of gold | 3 | 3 | 7 | 5 | 0 | 18 |
| wrong: gold is the drug-induced variant | 0 | 0 | 33 | 0 | 4 | 37 |
| wrong: no MeSH relation found | 6 | 1 | 36 | 8 | 9 | 60 |
| not evaluable (no route into MeSH) | 2 | 7 | 29 | 20 | 27 | 85 |
| no prediction: abbreviation | 8 | 0 | 2 | 0 | 1 | 11 |
| no prediction: other | 6 | 10 | 17 | 12 | 13 | 58 |

**The not-evaluable mentions.** Each of the 85 was judged against the gold concept in
[not_evaluable_review.csv](not_evaluable_review.csv). This is a single review that nobody else has checked:

| judgment | mentions | examples |
|---|---|---|
| same concept as the gold | 25 | "neurotoxicity" → EFO neurotoxicity (gold Neurotoxicity Syndromes); "nephropathy" → HP Nephropathy (gold Kidney Diseases); "3-methyladenine" → PubChem CID without a MeSH link |
| narrower than the gold | 37 | "prostate carcinoma" → MONDO prostate carcinoma (gold Prostatic Neoplasms); "colorectal adenocarcinoma" |
| broader or only related | 19 | "toxicity" → EFO toxicity (gold Drug-Related Side Effects and Adverse Reactions, 9 mentions) |
| wrong | 4 | "muscle damage" → "muscle injury, non-human animal" |

The 25 same-concept mentions have three causes:
- **The MeSH concept was among the candidates (9),** but the step 6 check did not accept it as the same concept:
  "neurotoxicity", "QTc prolongation", "extrapyramidal symptom".
- **The MeSH concept was not retrieved (9),** and the chosen MONDO or HP term has no route into MeSH: "ITD",
  "nephropathy", "growth retardation".
- **The drug record has no link to MeSH and its name differs (7):**
  - PubChem has no MeSH link for des-Arg10-HOE 140 or 3-methyladenine, and their PubChem titles are an IUPAC name
    or contain a typo.
  - ChEBI "benzisoxazole" is called "1,2-benzisoxazole" in MeSH.
  - The gold ID for cytochrome c is missing from the CTD vocabulary.

**Scores under other rules** (F1, mentions / unique names):

| rule | BC5CDR-chem | BioRED-chem | BC5CDR-dis | NCBI | BioRED-dis |
|---|---|---|---|---|---|
| A. as scored (not evaluable = wrong) | 0.978 / 0.948 | 0.939 / 0.898 | 0.768 / 0.728 | 0.844 / 0.729 | 0.827 / 0.719 |
| D. A, with same-concept not-evaluable counted correct | 0.979 / 0.955 | 0.951 / 0.932 | 0.770 / 0.735 | 0.852 / 0.750 | 0.867 / 0.747 |
| B. not-evaluable mentions left out | 0.980 / 0.961 | 0.953 / 0.936 | 0.815 / 0.810 | 0.893 / 0.825 | 0.897 / 0.809 |
| C. B, with broader, narrower and drug-induced-variant counted correct | 0.982 / 0.975 | 0.981 / 0.965 | 0.891 / 0.870 | 0.945 / 0.909 | 0.950 / 0.891 |

- **A** is the headline score and the only one to set next to published results.
- **D** is the closest estimate of how often the pipeline names the right concept. It relies on the single review
  above.
- **B** is optimistic, because the left-out mentions include broader and wrong answers.
- **C** treats a nearby concept as correct, which normalization benchmarks do not do. It shows how much of the
  remaining error is a choice of level rather than a wrong concept: of the wrong disease predictions, 46%
  (BC5CDR-disease), 58% (NCBI Disease) and 65% (BioRED-disease) are broader, narrower or the drug-induced variant.

## Remaining errors in the current configuration

- **BC5CDR-disease follows corpus conventions.** It annotates many general terms with their drug-induced MeSH
  concept: "dyskinesia" (19 mentions) → Dyskinesia, Drug-Induced; "hypersensitivity" (8) → Drug Hypersensitivity;
  "toxicity" → Drug-Related Side Effects and Adverse Reactions (22 of 63 mentions still miss it, going to EFO
  "toxicity" or MeSH "Poisoning"). The pipeline returns the general concept.
- **Abbreviations:** "NMDA" (12 mentions in BC5CDR-chemical) is either not resolved or resolved to the NMDA receptor;
  "NaCl" gets no prediction.
- **Wrong level of detail:** "hereditary breast cancer" → Breast Cancer, Familial (the gold is the hereditary syndrome
  or, in other abstracts, Breast Neoplasms) and "depsipeptide" → romidepsin (the gold is the class).
- **No MeSH concept chosen:** 25 not-evaluable mentions name the gold concept outside MeSH (see "Error analysis").
- **Search is still the main source of disease errors.** At step 5, of 192 disease decisions that were not correct,
  the gold concept was not among the (up to 24) recorded candidates in 125; 67 were wrong choices among candidates
  that included the gold concept.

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
- **Comparability:** published systems are measured under different conditions; see "Published results for
  comparison" above.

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
| step 6 | $0.35 + $0.53 (prompt revised) |

## Reproduce

```bash
python -m benchmarks run --split dev --sample 150 --profile literature_mesh_context --workdir benchmarks/runs/dev150_context
```

With the GPT cache in `cache/`, a rerun on the same sample makes no new calls. Then:

```bash
python -m benchmarks errors --workdir benchmarks/runs/dev150_context --review benchmarks/not_evaluable_review.csv
```

The review file is keyed by dataset, mention and predicted label. Mentions it does not list are left unjudged.
