# Benchmarks: name in, ID out, compared with gold

This package scores the pipeline on public normalization corpora. Each annotated mention string is fed to the
pipeline as a label, with one of the `literature*` profiles, and the ID the pipeline returns is compared with the gold
ID. Current dev results are in [RESULTS.md](RESULTS.md).

```bash
python -m benchmarks run --split dev --sample 150 --profile literature_mesh_context   # the best configuration so far
```

```bash
python -m benchmarks list                     # datasets
python -m benchmarks run --split dev          # all datasets: prepare, run the pipeline, score
python -m benchmarks run --datasets bc5cdr_chemical,ncbi_disease --split test --workdir benchmarks/runs/final
```

To see what the pipeline actually sent and received for a few mentions, with the reason for every decision made in
code, see [WALKTHROUGH.md](WALKTHROUGH.md) or write one for any work folder:

```bash
python -m benchmarks walkthrough --workdir benchmarks/runs/dev --mentions <mention_id>,<mention_id>
```

To see why mentions were not correct (prediction broader or narrower than gold, drug-induced variant, not evaluable,
no prediction) and how the score changes under other rules:

```bash
python -m benchmarks errors --workdir benchmarks/runs/dev --review benchmarks/not_evaluable_review.csv
```

`run` is three steps, which can also be run one at a time:

```bash
python -m benchmarks prepare --split dev --workdir benchmarks/runs/dev
python run.py all --profile literature --input benchmarks/runs/dev/input --output benchmarks/runs/dev/output
python -m benchmarks score --workdir benchmarks/runs/dev
```

- **Splits:** use `dev` while you change the pipeline and look at errors. Use `test` once, for the number you report.
  Tuning prompts or rules on test errors inflates the test score.
- **Profiles:** `--profile` picks the pipeline profile (default `literature`, which grounds diseases to MONDO / HP /
  EFO / GO). `literature_mesh` targets MeSH directly, which suits these MeSH-annotated corpora.
  `literature_mesh_context` also gives GPT the sentence of each mention and decides per name and document; it scored
  best on dev ([RESULTS.md](RESULTS.md)). Every work folder's input has a `sentence` column; only the context profile
  shows it to GPT.
- **Smoke test:** `--sample 8` keeps every mention of 8 random unique names per dataset.
- **Abbreviations:** `--expand-abbreviations` replaces an abbreviation defined in the same abstract ("focal segmental
  glomerulosclerosis (FSGS)") by its long form, as BioSyn and SapBERT style evaluations do. They use the AB3P tool;
  this package uses the simpler Schwartz-Hearst rule, which sometimes picks a too-short long form ("MM" becomes
  "myeloma"). Without the option, every mention goes in exactly as annotated.
- **Files:** downloads are kept in `benchmarks/raw/`. Each work folder gets `input/` (pipeline input), `gold/` (gold
  IDs, kept apart so they never reach a prompt), `output/` (pipeline output) and `results/` (`summary.json`,
  `per_mention.csv`).
- **Cost:** GPT answers are cached in `cache/`, so only new names cost anything. As a rough guide, a 40-name smoke run
  cost $0.10.

## Datasets

| dataset | entity | gold IDs | test mentions scored (unique names) | reference system shipped with it |
|---|---|---|---|---|
| `bc5cdr_chemical` | drug | MeSH | 5,351 (1,010) | tmChem |
| `bc5cdr_disease` | disease | MeSH (MEDIC) | 4,310 (1,291) | DNorm |
| `ncbi_disease` | disease | MeSH / OMIM (MEDIC) | 940 (383) | none |
| `biored_chemical` | drug | MeSH | 741 (234) | none |
| `biored_disease` | disease | MeSH (MEDIC) | 904 (419) | none |

Every dataset has `train`, `dev` and `test` splits.

- **Composite mentions** are left out. Examples are "breast and ovarian cancer", BC5CDR mentions that list their
  parts, NCBI `CompositeMention`, and BioRED mentions with several IDs.
- **Mentions with no gold concept** (gold ID `-1` or `-`) are kept and reported separately. For them, abstaining is
  the right answer.
- **Several `|`-separated gold IDs** in BC5CDR or NCBI are treated as alternatives: any of them counts.

## Adding a dataset

1. Add the download to `DOWNLOADS` in [catalog.py](catalog.py).
2. Add an entry to `DATASETS` with:
   - its entity (`drug` or `disease`)
   - its format
   - its splits, as (download, archive member)
   - the annotation types to keep
   - how to treat several gold IDs
   - the gold ID space
3. A corpus in a new file format needs a reader in [formats.py](formats.py). Only PubTator is implemented so far.
4. A corpus with a new gold vocabulary needs an ID space in [crosswalk.py](crosswalk.py), for example ChEBI or MONDO
   directly.

## How predictions are translated into the gold IDs

| ID space | route | how |
|---|---|---|
| both | `direct` | MeSH IDs the pipeline gave itself: a `MESH:` ID, or the `mesh_id` of a grounded compound (profiles with the `mesh` drug source) |
| `mesh_chemical` | `pubchem` | PubChem CID → MeSH records linked to that compound (NCBI E-utilities `pccompound_mesh`), or listed with that CID in CTD Chemicals |
| | `name` | PubChem title, RxNorm name or registry label = a CTD Chemicals name, MeSH synonym or CTD-curated synonym |
| | `reverse` | gold MeSH → linked PubChem compounds → parent CID = predicted CID (only for mentions not yet correct) |
| `medic` | `xref` | MeSH / OMIM cross-references of the predicted MONDO / EFO / HP term (EBI OLS) |
| | `doid` | DOID cross-reference of the term → MEDIC concepts listing that DOID |
| | `medgen` | MedGen concept citing the MONDO / HP term → MeSH, the same UMLS concept (`medgen_mesh`) |
| | `name` | ontology label = a MEDIC name or synonym, also matching inverted headings such as "Urinary Incontinence, Stress" |
| | `oxo` (lenient) | MeSH / OMIM / DOID mappings of the term in EBI OxO, exact or related scope |
| | `umls` (lenient) | UMLS CUIs that OxO maps the term to → MedGen → MeSH |

The two lenient routes recover real matches that the strict routes miss. Examples are HP "Abnormality of
extrapyramidal motor function" → Extrapyramidal Disorders and GO "inflammatory response" → Inflammation. They also
carry related concepts that are not equivalent: HP "Seizure" → Epilepsy, MONDO "iron poisoning" → Iron Overload, and
GO "venom-mediated increase of sensory perception of pain" → Hyperalgesia. For that reason they count only in a
second, lenient score (`F1~`, `pipeline_lenient`, `outcome_lenient`). The headline score uses the strict routes.

A hit on any route counts, and `per_mention.csv` records which routes produced it.

**Retired gold IDs.** The corpora use MeSH IDs from when they were annotated. Some of those IDs no longer exist: for
example, supplementary concept `C471405` (sorafenib) became descriptor `D000077157`. This affects 2–6% of chemical
mentions and under 1% of disease mentions. A gold ID that is missing from the current CTD vocabulary is looked up in
the 2014, 2016 and 2022 MeSH releases (downloaded on first use, about 100 MB each). It is then carried to the current
ID with the same name, synonym or CAS number, and both IDs count as gold. Without this step, correct predictions such
as sorafenib, celecoxib and olanzapine were scored as wrong.

MeSH and OMIM IDs that MEDIC treats as one concept are merged on both sides. Name matching uses only registry or
ontology labels, never the standard name GPT proposed. CTD files are read by the field names in their header, because
CTD adds columns between releases.

## Reading the results

Each scored mention gets one outcome:

| outcome | meaning |
|---|---|
| `correct` | a translated prediction is a gold ID |
| `wrong` | the prediction translates, but to another concept. Broader and narrower concepts count as wrong |
| `no_crosswalk` | the pipeline gave an ID that no route could translate. This is not necessarily wrong; check these by hand |
| `no_prediction` | the pipeline gave no registry ID: no match, a `LOCAL:` ID, or a label judged not to be an agent or condition |

The printed table reports the following:

- **`P`, `R=acc`, `F1`:** precision is correct divided by the mentions where the pipeline gave a prediction, with
  `no_crosswalk` counted as a prediction. Recall, which equals accuracy, is correct divided by all scored mentions.
  F1 combines the two. Because gold mentions are the input, recall equals the accuracy that BioSyn and SapBERT
  report, and precision rewards abstaining instead of guessing.
- **`acc*`:** the same, leaving out `no_crosswalk`. This is an upper bound.
- **`F1~`:** F1 with the lenient routes added. The true score is between `F1` and `F1~` only roughly: check the
  `outcome_lenient` rows in `per_mention.csv` that differ from `outcome`.
- **Unique-name scores:** each distinct (name, gold) pair counted once, so a frequent name weighs as much as a rare
  one. With a context profile, mentions of the same name can get different outcomes in different documents; each
  outcome then counts with its share of the pair's mentions (3 of 41 correct counts as 0.07 correct).
- **`F1~` in the table header and `pipeline_lenient` in `summary.json`** are the lenient scores described above.
- **Reference systems:** BC5CDR ships the test-set output of tmChem and DNorm. They are scored the same way. They
  also do NER, so a gold mention they missed counts as not detected, and `accuracy on detected spans` is the fairer
  comparison.

## Caveats

- **Domain:** PubMed abstracts, not organ-on-chip papers. Many chemicals are endogenous ("potassium", "dopamine"), and
  many disease mentions are adverse effects.
- **Class mentions:** the chemical sets contain class mentions ("corticosteroids", "NSAIDs", "lipids") whose gold ID
  is a MeSH class. Profiles with the `chemical_class` kind ground these to class concepts; without it they come out as
  `no_prediction`.
- **Mostly small molecules:** about 80–84% of chemical mentions are small molecules. Monoclonal antibodies do not
  occur, and therapeutic proteins are rare; BioRED annotates proteins such as insulin as genes. Protein, antibody and
  microbe grounding is therefore barely tested here.
- **Corpus conventions:** BC5CDR annotates many disease mentions with their drug-induced MeSH concept ("dyskinesia" →
  Dyskinesia, Drug-Induced; "toxicity" → Drug-Related Side Effects and Adverse Reactions). A pipeline that returns
  the general concept is scored wrong there.
- **Variance:** each name is decided once, so one changed GPT answer moves every mention of that name. Compare
  configurations on the unique-name scores too.
- **Granularity:** MEDIC (MeSH) and MONDO divide diseases differently. Some `wrong` and `no_crosswalk` outcomes are
  vocabulary mismatches rather than pipeline errors. Read `per_mention.csv` before concluding.
- **Comparability:** published numbers such as SapBERT's are mention-level accuracy@1 with composite mentions split
  and abbreviations expanded. With `--expand-abbreviations` the setting is close to that, but not identical.
