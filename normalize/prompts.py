"""Controlled vocabularies and prompt templates for drug and disease normalization.

Identifiers always come from registries (ontology_clients.Registry); the prompts only parse labels, propose search
names, choose among retrieved candidates, or place a grounded concept into a roll-up level.

The templates carry <<slot>> markers for what depends on the profile (profiles/<name>/profile.json): the wording
that says where the labels come from ("wording"), the controlled vocabularies ("vocabularies") and the disease
ontologies ("grounding"). normalize/profiles.py fills them and render_prompts() returns the finished prompts. The
organ-on-chip profile fills them with the original organ-chip text and lists, so its prompts are byte-identical to the
ones the cached GPT answers in cache/llm were made with. Cached answers are keyed on the finished prompt text, so a
profile with other wording gets its own answers. Bump PROMPT_VERSION when a template changes so cached answers are not
reused.

Disease labels are classified in one of two schemes (profile "grounding.disease_scheme"):
  condition_type  one class per label (disease, cancer, induced_injury, pathological_process, physiological_state,
                  not_a_condition) that also fixes the ontologies searched; kept for the organ-on-chip profile.
  facets          independent attributes: kind (disease, phenotype, process, state, not_a_condition), neoplastic and
                  etiology. Every label is searched in all of the profile's ontologies; kind only changes their order.
"""
from types import SimpleNamespace

PROMPT_VERSION = '2026-10-01.1'
SLOTS = ('drug_intro', 'drug_roles', 'disease_intro', 'source', 'drug_form_rule',  # profile wording
         'drug_kinds', 'drug_kind_notes', 'drug_adjudicate_notes', 'drug_candidate_sources', 'drug_classes',  # from the profile
         'disease_areas', 'disease_sources', 'disease_search_hint', 'ontology_preference')

# What counts as a removable form of a drug (wording "drug_form_rule"). The organ-on-chip prompt moves isomer words
# into the form too (LEGACY_FORM_RULE), which can merge an enantiomer or ester into its parent; other profiles keep
# stereoisomers and esters as their own compounds (DISTINCT_FORM_RULE).
LEGACY_FORM_RULE = ('salt, hydrate, isomer, formulation or delivery form removed from the name (e.g. "hydrochloride", '
                    '"liposomal"), else null.')
DISTINCT_FORM_RULE = ('salt, hydrate, formulation or delivery form removed from the name (e.g. "hydrochloride", '
                      '"liposomal"), else null. Stereoisomers (R-/S-, levo-/dextro-, (+)/(-)) and esters are distinct '
                      'compounds, not forms: keep them in standard_name (S-ketamine -> esketamine; R-naproxen and '
                      'prednisolone acetate stay as written).')
LEGACY_DRUG_SOURCES = 'PubChem (parent compound), RxNorm, ChEBI, ChEMBL, HGNC or NCBI Taxonomy'
# Search-name hint for a target ontology (grounding.disease_target), added to the facets disease prompt.
TARGET_SEARCH_HINTS = {
    'mesh': (' Include at least one name in MeSH wording: MeSH names tumors "<site> Neoplasms" and drug effects '
             '"Drug-Induced <condition>" or "Drug-Related Side Effects and Adverse Reactions" (entry term "drug '
             'toxicity").')}

COMMON_RULES = """General rules:
- Work only from the label and the context given. Do not use outside facts about the specific paper.
- Never invent database identifiers. When asked to choose an identifier, choose only from the candidates given, or null.
- Keep output compact; notes at most one short sentence.
- Return exactly one output item per input key, copying the key unchanged."""

# ----------------------------------------------------------------------------- drugs
# Default vocabularies; a profile can replace them ("vocabularies"). The organ-on-chip profile lists its own copies.
DRUG_KINDS = ['small_molecule', 'peptide', 'protein', 'antibody', 'nucleic_acid', 'cell_therapy', 'microorganism', 'virus',
              'vaccine', 'microbial_product', 'mixture_or_extract', 'extracellular_vesicles', 'nanomaterial',
              'physical_or_culture_condition', 'other']
# Kinds the drug step knows how to look up. chemical_class is a named group of compounds (diuretics, fatty acids);
# it is grounded to class concepts (ChEBI, MeSH) instead of single compounds.
SUPPORTED_DRUG_KINDS = DRUG_KINDS + ['chemical_class']
DRUG_KIND_NOTES = {'chemical_class': ' Use chemical_class for a named class or group of compounds rather than one '
                                     'compound (diuretics, NSAIDs, anthracyclines, fatty acids, lipids, estrogens).'}
# Extra adjudication rules, added when the profile has the kind or source (empty for the organ-on-chip profile).
DRUG_ADJUDICATE_NOTES = {
    'chemical_class': '\n- For a chemical_class component, the right candidate is the class concept itself (a ChEBI or MeSH '
                      'class such as "Diuretics"), not one member compound; match = exact when it names the same class.',
    'mesh': '\n- MeSH candidates are acceptable for any agent; when a PubChem, HGNC or RxNorm candidate and a MeSH candidate '
            'denote the same agent equally well, choose the PubChem, HGNC or RxNorm one.',
    'chemical_class+mesh': '\n- For a chemical_class component, choose the MeSH class when a MeSH and a ChEBI class fit equally well.'}
DRUG_ROLES = ['treatment', 'control', 'not_an_intervention']
DRUG_RELATIONS = ['single', 'combination', 'sequential', 'alternatives', 'none']

# KNOWN ISSUE (organ-on-chip profile only, kept on purpose, see NOTES "Known issues"): its form rule
# (LEGACY_FORM_RULE) includes "isomer", and "acetate"-type words can be esters, so single enantiomers and esters can
# lose their name; DRUG_ADJUDICATE says the opposite. The affected labels are corrected in profiles/ooc/overrides.json.
# Other profiles use DISTINCT_FORM_RULE.
DRUG_PROPOSE = f"""<<drug_intro>>

<<drug_roles>>
relation: single | combination (applied together) | sequential (pretreatment then treatment) | alternatives (agents tested separately but listed together) | none (control / not an intervention).
components (empty for control and not_an_intervention unless a real agent is named): one entry per agent with
- text: the agent as written.
- kind: one of <<drug_kinds>>. Use microbial_product for LPS, poly(I:C), bacterial toxins; mixture_or_extract for plant extracts, serum, conditioned medium, smoke; physical_or_culture_condition for radiation, shear stress, stretch, hypoxia, high glucose, temperature.<<drug_kind_notes>>
- standard_name: the preferred generic name. Drugs: US generic name (USAN/INN as used in RxNorm, e.g. "acetaminophen" not "paracetamol"), base compound without salt, hydrate or formulation words. Proteins: common protein name (e.g. "tumor necrosis factor"). Antibodies: INN if named (e.g. "bevacizumab"), otherwise "anti-<target> antibody". Microbes: scientific name.
- form_qualifier: <<drug_form_rule>>
- search_names: 1-4 names for exact lookup in PubChem/RxNorm/ChEBI: the standard name first, then well-known synonyms or the research code; include the salt name if one was written.
- gene_symbol: HGNC symbol of the protein for proteins/cytokines/growth factors/protein hormones, or of the antibody target (anti-PD-L1 -> CD274); else null.
- organism: scientific name for microorganisms, viruses and microbe-derived products when stated or standard (LPS from E. coli -> "Escherichia coli"); else null.
Doses are context only; never put doses in names.
{COMMON_RULES}"""

DRUG_ADJUDICATE = f"""You verify database matches for intervention components from <<source>>.
For each item you get the component as parsed (text, kind, standard_name) and candidates retrieved from
<<drug_candidate_sources>>.
Choose the single candidate that denotes the same agent, or null if none does.
- Judge whether the candidate is the active agent named by standard_name. Salt, hydrate, formulation, dye/fluorophore
  conjugate, labelled or nanoparticle-encapsulated forms are recorded separately as form qualifiers and still count as the
  same agent (match = salt_or_form). Several candidates may denote the same compound (e.g. with and without stereo
  descriptors); choose the one whose title is the agent's name.
- Proteins (cytokines, growth factors, enzymes, protein hormones): choose the HGNC gene candidate; choose an RxNorm product
  only for a named approved biologic drug (alteplase, insulin glargine, a therapeutic antibody INN).
- A different stereoisomer, a prodrug/metabolite, a related compound, or a whole class is NOT the same agent: choose null unless nothing else fits and the label itself is generic (then match = broader).
- For mixtures, extracts and generic terms ("cytokine cocktail", "chemotherapy") choose null.<<drug_adjudicate_notes>>
match: exact | salt_or_form | broader | none. confidence: high | medium | low.
{COMMON_RULES}"""

DRUG_RETRY = f"""Earlier database searches failed for these intervention components. Propose up to 4 different
search names likely to match PubChem/RxNorm/ChEBI exactly (alternative generic names, IUPAC-free common names,
research codes, spelling corrections, removing brand or formulation words). If the agent cannot be a registered
chemical (e.g. a proprietary mixture), return an empty list.
{COMMON_RULES}"""

DRUG_CLASSES = [
    'anticancer: anthracycline / topoisomerase inhibitor', 'anticancer: platinum compound',
    'anticancer: microtubule-targeting agent', 'anticancer: antimetabolite', 'anticancer: alkylating agent',
    'anticancer: kinase inhibitor', 'anticancer: other targeted or cytotoxic agent', 'immuno-oncology or therapeutic antibody',
    'cardiovascular: ion-channel blocker / antiarrhythmic', 'cardiovascular: adrenergic or inotropic agent',
    'cardiovascular: other', 'analgesic / NSAID', 'corticosteroid', 'immunosuppressant',
    'anti-infective: antibacterial', 'anti-infective: antiviral', 'anti-infective: antifungal or antiparasitic',
    'metabolic or endocrine drug', 'CNS drug', 'other approved drug',
    'cytokine, growth factor or protein hormone', 'inflammatory or immune stimulus', 'toxin or environmental chemical',
    'natural product, nutrient or metabolite', 'research tool compound', 'cell therapy or immune cells',
    'microorganism or virus', 'nanomaterial, particle or extracellular vesicle', 'physical or culture condition',
    'nucleic acid or gene modulation', 'other']

DRUG_CLASSIFY = f"""Assign each grounded intervention agent from <<source>> to one analysis class.
Use the registry evidence given (ATC classes, ChEMBL mechanism, max clinical phase, kind). Rules:
- Approved or clinical drugs go to their therapeutic class even when a paper used them as a toxicant
  (acetaminophen -> analgesic / NSAID; doxorubicin -> anthracycline; cisplatin -> platinum compound).
- Kinase inhibitors in oncology use (imatinib, sorafenib) -> anticancer: kinase inhibitor; kinase inhibitors that are
  laboratory probes without clinical use (U0126, wortmannin) -> research tool compound.
- Environmental or industrial chemicals, mycotoxins and venom/bacterial toxins -> toxin or environmental chemical.
- LPS, poly(I:C), zymosan -> inflammatory or immune stimulus.
Classes: <<drug_classes>>
{COMMON_RULES}"""

# ----------------------------------------------------------------------------- diseases
CONDITION_TYPES = ['disease', 'cancer', 'induced_injury', 'pathological_process', 'physiological_state', 'not_a_condition']
DISEASE_AREAS = ['cancer', 'cardiovascular', 'liver and biliary', 'kidney and urinary', 'gastrointestinal', 'respiratory',
                 'nervous system and mental', 'infectious', 'metabolic and endocrine', 'immune and inflammatory',
                 'musculoskeletal', 'skin', 'eye', 'blood and hematologic', 'reproductive and pregnancy',
                 'genetic and developmental', 'other or multi-system']

DISEASE_PROPOSE = f"""<<disease_intro>>
Classify each label and propose standard names for ontology lookup (MONDO for diseases; EFO/HP/GO for injuries,
phenotypes and processes).
condition_type:
- disease: a named non-cancer disease or disorder (genetic, metabolic, infectious, autoimmune, degenerative, etc.).
- cancer: any malignant neoplasm or tumor model.
- induced_injury: tissue damage/toxicity caused within the experiment by a drug, toxin, radiation, ischemia-reperfusion
  or mechanical trauma (e.g. drug-induced liver injury, nephrotoxicity, cardiotoxicity, radiation injury).
- pathological_process: a generic process rather than a named disease (inflammation, fibrosis, hypoxia, oxidative stress,
  angiogenesis, senescence, barrier dysfunction). Organ-specific named conditions (liver fibrosis, pulmonary fibrosis) are diseases.
- physiological_state: pregnancy, aging, development, exercise, healthy state.
- not_a_condition: the label is not a condition (an assay, a drug, a device).
standard_name: the most specific name a disease ontology would contain, without free-text qualifiers
  ("triple-negative breast carcinoma", "colorectal cancer", "metabolic dysfunction-associated steatohepatitis").
  Keep molecular, receptor and histologic subtypes that disease ontologies contain IN standard_name
  ("triple-negative breast cancer" -> "triple-negative breast carcinoma"; "lung adenocarcinoma" stays); grouping into
  families happens later. qualifiers are only for words that are not part of an ontology concept (metastatic, metastatic
  site, drug-resistant, stage, cell line names, inducing method).
  Metastatic cancers: name the primary cancer ("metastatic breast cancer" -> "breast cancer"; "breast cancer brain
  metastasis" -> "breast cancer") and put "metastatic" and the metastatic site in qualifiers; only when the primary is
  unknown use "metastatic malignant neoplasm".
search_names: 1-4 names for exact ontology lookup (standard name first, then common synonyms and abbreviations expanded).
qualifiers: subtype, stage, receptor status, resistance, metastatic status or etiology words that are not part of standard_name.
inducing_agent: for induced_injury, the causative agent if stated in label or context; else null.
affected_organ: the organ affected (for injuries, processes and diseases), else null.
cancer_primary_site and cancer_histology: for cancer only (e.g. "breast", "carcinoma"); else null.
{COMMON_RULES}"""

DISEASE_KINDS = ['disease', 'phenotype', 'process', 'state', 'not_a_condition']
DISEASE_ETIOLOGIES = ['induced', 'infectious', 'genetic', 'immune', 'other']

DISEASE_PROPOSE_FACETS = f"""<<disease_intro>>
Describe each label with the attributes below and propose standard names for lookup in <<disease_sources>>.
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
  and the label's own wording).<<disease_search_hint>>
qualifiers: stage, receptor status, resistance, metastatic status or severity words that are not part of standard_name.
inducing_agent: the causative agent if stated in label or context; else null.
affected_organ: the organ affected, else null.
cancer_primary_site and cancer_histology: for neoplasms only (e.g. "breast", "carcinoma"); else null.
{COMMON_RULES}"""

ONTOLOGY_ADJUDICATE = f"""You verify ontology matches for {{what}} from <<source>>.
For each item you get the label, its parsed standard name, context and candidate terms retrieved from {{sources}}.
Choose the candidate that denotes the same concept, or null if none does.
match: exact (same concept) | synonym (same concept, different wording) | broader (candidate is a parent concept; use
only when no exact concept exists among candidates) | none.
- Do not choose an in-situ, hereditary, susceptibility, stage-specific or anatomical-subsite concept for a general label.
- <<ontology_preference>>
- The ontology may word the same concept differently (sepsis = 'infectious disease with sepsis'; hypertension =
  'hypertensive disorder'); such a candidate is a synonym match, not a reason to choose null.
confidence: high | medium | low.
{{extra}}
{COMMON_RULES}"""

# Used only by profiles with a target vocabulary (grounding.disease_target, or the 'mesh' drug source): after an ID
# outside the target was chosen, find the target concept that is the same concept, if one was retrieved.
TARGET_EQUIVALENT = f"""A concept has already been chosen for each item, but it is not from {{target}}, the vocabulary the
results must use. For each item you get the label, the chosen concept (id, label, synonyms, definition when known)
and candidates retrieved from {{target}}.
Choose the {{target}} candidate that denotes what the label names, in the sense the chosen concept gives it, or null if
none does. Use the chosen concept to tell which meaning the label has, not as the thing to match word for word.
- Same concept means the same disease, finding, process or agent at the same level of detail; wording may differ
  (HP "Hyperactivity" = MeSH "Hyperkinesis").
- A gene record (HGNC) chosen for a protein agent stands for that protein, not for its gene or one of its subunits:
  for the label "luteinizing hormone" with HGNC LHB, choose MeSH "Luteinizing Hormone", not "Luteinizing Hormone, beta
  Subunit".
- A broader concept, a narrower concept, a related concept or a whole class is not the same: choose null.
match: exact | synonym | none. confidence: high | medium | low.
{COMMON_RULES}"""

ONTOLOGY_RETRY = f"""Earlier ontology searches found no matching concept for these {{what}}. Propose up to 4 different
search names likely to match an ontology label or exact synonym in {{sources}} (more standard wording, broader
standard concept, expanded abbreviations, British/American spelling). Return an empty list if the label cannot
be an ontology concept.
{COMMON_RULES}"""

DISEASE_HIERARCHY = f"""You place grounded disease/condition concepts into analysis roll-up levels.
For each concept you get its ontology label, condition type and its ontology ancestors (id: label).
1. family_id: the level at which cross-study grouping is meaningful. Choose the concept itself or ONE of its ancestors.
   Policy: collapse molecular/receptor subtypes, stages, histologic subtypes and anatomical sub-sites into the clinically
   standard parent disease (triple-negative breast carcinoma -> breast cancer; colon carcinoma -> colorectal cancer;
   lung adenocarcinoma and non-small cell lung carcinoma -> lung cancer; MASH/NASH -> MASLD / steatotic liver disease
   if available as ancestor; glioblastoma stays glioblastoma unless a 'brain glioma/cancer' ancestor clearly groups
   other corpus concepts). Do not jump to organ-system or generic levels ("cancer", "liver disease", "neoplasm",
   "disease by anatomical system"). If no ancestor is suitable, use the concept itself.
   For concepts without an ontology id (id 'none'), family_id must be 'none' and family_name should reuse the
   name of a corpus concept when equivalent, else the concept name.
2. family_name: the label of the chosen family (exactly the ancestor label when family_id is an ancestor).
3. areas: 1 or 2 from <<disease_areas>>. Use the organ system affected; cancers -> 'cancer' (+ organ area not needed);
   infections -> 'infectious'; drug-induced injuries -> the injured organ's area.
The full corpus concept list is given for consistency; equivalent concepts must get the same family.
{COMMON_RULES}"""

DISEASE_FAMILY_CONSOLIDATE = f"""Disease families were assigned separately within MONDO, EFO, HP and GO, so the same clinical
entity can appear under different family names (e.g. 'Hepatic fibrosis' (HP) and 'fibrotic liver disease' (MONDO);
'steatosis', 'Hepatic steatosis', 'non-alcoholic fatty liver' and 'metabolic dysfunction-associated steatotic liver disease').
For each family return canonical_family: the family name, chosen ONLY from the given family list, that should represent it
(itself when it has no equivalent). Merge only names for the same clinical entity or its direct spectrum
(MASL/MASH/steatosis -> MASLD family). Prefer a MONDO-named family. Never merge different diseases, a cancer with a
non-cancer, or an organ-specific disease with a generic process (liver fibrosis is not 'fibrosis'; 'inflammatory response'
is not a disease).
{COMMON_RULES}"""



TEMPLATES = ('DRUG_PROPOSE', 'DRUG_ADJUDICATE', 'DRUG_RETRY', 'DRUG_CLASSIFY', 'DISEASE_PROPOSE', 'DISEASE_PROPOSE_FACETS',
             'ONTOLOGY_ADJUDICATE', 'ONTOLOGY_RETRY', 'DISEASE_HIERARCHY', 'DISEASE_FAMILY_CONSOLIDATE', 'TARGET_EQUIVALENT')


def render_prompts(wording):
    """The finished prompts for one profile ({slot: text} for every name in SLOTS; normalize/profiles.py builds it)."""
    missing = [k for k in SLOTS if not isinstance(wording.get(k), str)]
    if missing:
        raise ValueError(f'prompt slots without a value: {missing}')
    out = {}
    for name in TEMPLATES:
        text = globals()[name]
        for k in SLOTS:
            text = text.replace(f'<<{k}>>', wording[k])
        if '<<' in text:
            raise ValueError(f'{name}: unfilled slot in {text[text.index("<<"):][:40]!r}')
        out[name] = text
    return SimpleNamespace(**out)
