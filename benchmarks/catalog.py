"""Benchmark datasets and the files they come from.

A dataset entry:
    description
    entity        pipeline step that handles its mentions: 'drug' or 'disease'
    format        reader for its files (benchmarks/formats.py): 'pubtator'
    splits        {split: (download name, member path inside the archive)}
    types         annotation types to keep (None keeps all)
    composite_types   annotation types that are composite mentions (left out)
    multi_id      'any' (several gold IDs are alternatives: any of them counts) or 'composite' (several gold IDs mean
                  several concepts in one mention: the mention is left out)
    id_space      vocabulary of the gold IDs; benchmarks/crosswalk.py translates predictions into it
    references    {split: {system: (download name, member)}}: published system output on the same split, scored alike

To add a corpus in a supported format, add its download and an entry here.
"""

DOWNLOADS = {
    'CDR_Data.zip': 'https://ftp.ncbi.nlm.nih.gov/pub/lu/BC5CDR/CDR_Data.zip',
    'NCBItrainset_corpus.zip': 'https://www.ncbi.nlm.nih.gov/CBBresearch/Dogan/DISEASE/NCBItrainset_corpus.zip',
    'NCBIdevelopset_corpus.zip': 'https://www.ncbi.nlm.nih.gov/CBBresearch/Dogan/DISEASE/NCBIdevelopset_corpus.zip',
    'NCBItestset_corpus.zip': 'https://www.ncbi.nlm.nih.gov/CBBresearch/Dogan/DISEASE/NCBItestset_corpus.zip',
    'BIORED.zip': 'https://ftp.ncbi.nlm.nih.gov/pub/lu/BioRED/BIORED.zip',
    # Vocabularies used to translate predictions (CTD: free for research use, see ctdbase.org/about/legal.jsp).
    'CTD_diseases.tsv.gz': 'https://ctdbase.org/reports/CTD_diseases.tsv.gz',
    'CTD_chemicals.tsv.gz': 'https://ctdbase.org/reports/CTD_chemicals.tsv.gz',
}
# Gold IDs that MeSH has since retired (supplementary concepts promoted to descriptors, merged descriptors) are looked up
# in these MeSH releases and carried to current IDs by name, synonym or CAS number (crosswalk.RetiredMesh). 2014 and 2016 cover
# BC5CDR and NCBI Disease (IDs retired by 2016 are in 2014), 2022 covers BioRED. Downloaded only when needed.
RETIRED_MESH_YEARS = (2014, 2016, 2022)
for _y in RETIRED_MESH_YEARS:
    for _k in 'dc':
        DOWNLOADS[f'mesh{_y}_{_k}.bin'] = f'https://nlmpubs.nlm.nih.gov/projects/mesh/{_y}/asciimesh/{_k}{_y}.bin'

_CDR = 'CDR_Data/CDR.Corpus.v010516/'
_CDR_SPLITS = {'train': ('CDR_Data.zip', _CDR + 'CDR_TrainingSet.PubTator.txt'),
               'dev': ('CDR_Data.zip', _CDR + 'CDR_DevelopmentSet.PubTator.txt'),
               'test': ('CDR_Data.zip', _CDR + 'CDR_TestSet.PubTator.txt')}
_BIORED_SPLITS = {s: ('BIORED.zip', f'BioRED/{f}.PubTator') for s, f in (('train', 'Train'), ('dev', 'Dev'), ('test', 'Test'))}

DATASETS = {
    'bc5cdr_chemical': {
        'description': 'BioCreative V CDR: chemical mentions in 1,500 PubMed abstracts',
        'entity': 'drug', 'format': 'pubtator', 'splits': _CDR_SPLITS, 'types': ['Chemical'], 'multi_id': 'any',
        'id_space': 'mesh_chemical',
        'references': {'test': {'tmChem': ('CDR_Data.zip', 'CDR_Data/tmChem.TestSet/TestSet.tmChem.PubTator.txt')}},
    },
    'bc5cdr_disease': {
        'description': 'BioCreative V CDR: disease mentions in 1,500 PubMed abstracts',
        'entity': 'disease', 'format': 'pubtator', 'splits': _CDR_SPLITS, 'types': ['Disease'], 'multi_id': 'any',
        'id_space': 'medic',
        'references': {'test': {'DNorm': ('CDR_Data.zip', 'CDR_Data/DNorm.TestSet/TestSet.DNorm.PubTator.txt')}},
    },
    'ncbi_disease': {
        'description': 'NCBI Disease corpus: disease mentions in 793 PubMed abstracts',
        'entity': 'disease', 'format': 'pubtator',
        'splits': {'train': ('NCBItrainset_corpus.zip', 'NCBItrainset_corpus.txt'),
                   'dev': ('NCBIdevelopset_corpus.zip', 'NCBIdevelopset_corpus.txt'),
                   'test': ('NCBItestset_corpus.zip', 'NCBItestset_corpus.txt')},
        'types': None, 'composite_types': ['CompositeMention'], 'multi_id': 'any', 'id_space': 'medic',
    },
    'biored_chemical': {
        'description': 'BioRED: chemical mentions in 600 PubMed abstracts',
        'entity': 'drug', 'format': 'pubtator', 'splits': _BIORED_SPLITS, 'types': ['ChemicalEntity'],
        'multi_id': 'composite', 'id_space': 'mesh_chemical',
    },
    'biored_disease': {
        'description': 'BioRED: disease and phenotype mentions in 600 PubMed abstracts',
        'entity': 'disease', 'format': 'pubtator', 'splits': _BIORED_SPLITS, 'types': ['DiseaseOrPhenotypicFeature'],
        'multi_id': 'composite', 'id_space': 'medic',
    },
}
