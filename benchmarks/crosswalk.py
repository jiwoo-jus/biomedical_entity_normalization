"""Translate pipeline predictions into the ID space of a benchmark's gold labels.

The pipeline outputs PubChem / RxNorm / ChEBI / HGNC IDs for drugs and MONDO / EFO / HP / GO IDs for diseases; gold
labels use other vocabularies. Each ID space below turns one prediction into {gold-space ID: routes that produced it};
a hit on any route counts, and the routes are reported per mention.

  Both ID spaces first take MeSH IDs the pipeline gave itself (route 'direct': a MESH: ingredient or ontology ID, or
  the mesh_id the pipeline adds to grounded compounds when the profile has the 'mesh' drug source).
  mesh_chemical (MeSH, as in CTD Chemicals)
    pubchem   PubChem CID -> MeSH records linked to that compound (NCBI E-utilities, pccompound_mesh), or the MeSH
              records CTD lists with that CID
    name      registry name of the prediction (PubChem title, RxNorm name, registry label) = a CTD Chemicals name or
              synonym
    reverse   gold MeSH -> PubChem compounds (mesh_pccompound_noexp) -> parent CID = predicted CID; tried only for
              mentions that are not already correct
  medic (MeSH and OMIM, as merged in CTD's MEDIC)
    xref      MeSH / OMIM cross-references of the predicted ontology term (EBI OLS)
    doid      DOID cross-reference of the term -> MEDIC concepts listing that DOID
    medgen    MedGen concept citing the MONDO / HP term (or its MEDGEN xref) -> MeSH (NCBI medgen_mesh link: the same
              UMLS concept)
    oxo       (lenient) MeSH, OMIM or DOID mappings of the term in EBI OxO (exact or related scope; narrower and
              broader mappings are not used)
    umls      (lenient) UMLS CUIs that OxO maps the term to (mostly the term's own database cross-references, e.g. for
              HP) -> MedGen concept with that CUI -> MeSH
    The lenient routes also carry related concepts (HP 'Seizure' -> MeSH 'Epilepsy'), so they count only in the
    second, lenient score (LENIENT_ROUTES).
    name      ontology label = a MEDIC name or synonym
    MeSH and OMIM IDs that MEDIC treats as one concept are merged on both the gold and the predicted side.

Gold IDs that MeSH has retired since the corpus was made (e.g. supplementary concept C471405 'sorafenib', now
descriptor D000077157) are looked up in an older MeSH release and carried to the current IDs with the same name,
synonym or CAS number (RetiredMesh); the gold side then accepts both.

Name matching only uses registry or ontology labels, never the name GPT proposed, and also matches inverted MeSH
headings uninverted ("Urinary Incontinence, Stress" = "stress urinary incontinence").

To score against another vocabulary, add a class with the same methods and register it in ID_SPACES.
"""
from __future__ import annotations

import gzip
import re
from collections import defaultdict
from urllib.parse import quote

from normalize.common import pre_key
from normalize.ontology_clients import OLS, Registry

from .catalog import RETIRED_MESH_YEARS
from .data import fetch
from .formats import clean_id

EUTILS = 'https://eutils.ncbi.nlm.nih.gov/entrez/eutils'
OXO = 'https://www.ebi.ac.uk/spot/oxo/api'
MESH_UI = re.compile(r'^[CD]\d{6,9}$')


# ============================================================================= vocabulary names (CTD)
def name_keys(name):
    """Lookup keys of a vocabulary name: the name itself and, for inverted MeSH headings, the uninverted form."""
    keys = {pre_key(name)}
    parts = [p.strip() for p in name.split(', ')]
    if 1 < len(parts) <= 3:
        keys.add(pre_key(' '.join(reversed(parts))))
    return keys - {''}


def ctd_rows(name):
    """Rows of a CTD vocabulary file as {field: value}, by the field names in its '# Fields:' header (CTD adds
    columns between releases, so positions are not fixed)."""
    fields = None
    with gzip.open(fetch(name), 'rt', encoding='utf-8') as f:
        prev = ''
        for line in f:
            line = line.rstrip('\n')
            if line.startswith('#'):
                if prev.strip() == '# Fields:':
                    fields = line[1:].strip().split('\t')
                prev = line
                continue
            if fields is None:
                raise ValueError(f'{name}: no "# Fields:" header')
            row = line.split('\t')
            yield dict(zip(fields, row + [''] * (len(fields) - len(row))))


def synonyms(row, *fields):
    return [n for f in fields for n in (row.get(f) or '').split('|') if n]


def add(routes, ids, route):
    for i in ids:
        routes[i].add(route)


# ============================================================================= NCBI E-utilities
def batches(xs, n):
    xs = sorted(xs)
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def elink(reg, dbfrom, db, linkname, ids):
    """{id: [linked ids]} for one link type; one linkset per input id."""
    out = {}
    for b in batches({str(i) for i in ids}, 100):
        url = f'{EUTILS}/elink.fcgi?dbfrom={dbfrom}&db={db}&linkname={linkname}&retmode=json&' + '&'.join(f'id={i}' for i in b)
        for ls in (reg.get(url) or {}).get('linksets', []):
            links = next((l['links'] for l in ls.get('linksetdbs', []) if l.get('linkname') == linkname), [])
            for src in ls.get('ids', []):
                out[str(src)] = [str(x) for x in links]
    return out


def mesh_ui_of_uids(reg, uids):
    """MeSH database UIDs (68001241) -> MeSH UIs (D001241)."""
    out = {}
    for b in batches({str(u) for u in uids}, 200):
        res = (reg.get(f'{EUTILS}/esummary.fcgi?db=mesh&retmode=json&id={",".join(b)}') or {}).get('result', {})
        for u in res.get('uids', []):
            ui = res.get(u, {}).get('ds_meshui')
            if ui:
                out[u] = ui
    return out


def mesh_uids_of_uis(reg, uis):
    """MeSH UIs -> database UIDs. Six-digit D/C UIs map to 68/67 + digits (checked against esummary); other UIs
    (C000nnnnnn) are looked up with esearch."""
    guess = {}
    for ui in uis:
        if re.fullmatch(r'D\d{6}', ui):
            guess[ui] = '68' + ui[1:]
        elif re.fullmatch(r'C\d{6}', ui):
            guess[ui] = '67' + ui[1:]
    back = mesh_ui_of_uids(reg, guess.values())
    out = {ui: uid for ui, uid in guess.items() if back.get(uid) == ui}
    for ui in sorted(set(uis) - set(out)):
        d = reg.get(f'{EUTILS}/esearch.fcgi?db=mesh&retmode=json&term={quote(ui)}') or {}
        hit = [u for u, v in mesh_ui_of_uids(reg, d.get('esearchresult', {}).get('idlist', [])).items() if v == ui]
        if hit:
            out[ui] = hit[0]
    return out


# ============================================================================= retired MeSH IDs (gold side)
CAS = re.compile(r'^\d{2,7}-\d{2}-\d$')


def old_mesh_records(year, wanted):
    """{UI: {'names': [...], 'cas': [...]}} for the wanted UIs in one MeSH release (ASCII descriptor and
    supplementary files)."""
    out = {}
    for kind in 'dc':
        rec = {'names': [], 'cas': []}
        with open(fetch(f'mesh{year}_{kind}.bin'), encoding='utf-8', errors='replace') as f:
            for line in f:
                line = line.rstrip('\n')
                if line == '*NEWRECORD':
                    rec = {'names': [], 'cas': []}
                    continue
                key, _, val = line.partition(' = ')
                if key in ('MH', 'NM'):
                    rec['names'].append(val)
                elif key in ('ENTRY', 'PRINT ENTRY', 'SY'):
                    rec['names'].append(val.split('|')[0])
                elif key == 'RN' and CAS.match(val.strip()):
                    rec['cas'].append(val.strip())
                elif key == 'UI' and val in wanted:
                    out[val] = rec
    return out


class RetiredMesh:
    """Old MeSH UI -> current IDs, for gold IDs missing from the current vocabulary."""

    def __init__(self, current_ids, names, cas=None):
        self.current, self.names, self.cas = current_ids, names, cas or {}
        self.map = {}

    def resolve(self, gold_ids):
        missing = {i for i in gold_ids if MESH_UI.match(i) and i not in self.current and i not in self.map}
        if not missing:
            return
        found = {}
        for year in RETIRED_MESH_YEARS:
            todo = missing - set(found)
            if todo:
                found.update(old_mesh_records(year, todo))
        for ui in missing:
            rec = found.get(ui, {'names': [], 'cas': []})
            new = set()
            for n in rec['names']:
                for k in name_keys(n):
                    new |= self.names.get(k, set())
            for c in rec['cas']:
                new |= self.cas.get(c, set())
            self.map[ui] = new
        print(f'gold MeSH IDs not in the current CTD vocabulary: {len(missing)}; carried to current IDs: {sum(bool(self.map[u]) for u in missing)}', flush=True)

    def expand(self, ids):
        out = set(ids)
        for i in ids:
            out |= self.map.get(i, set())
        return out


# ============================================================================= ID spaces
class MeshChemical:
    """Gold IDs are MeSH descriptors / supplementary concepts (CTD Chemicals)."""
    entity = 'drug'

    def __init__(self, reg):
        self.reg = reg
        self.names = defaultdict(set)
        self.by_cid = defaultdict(set)   # PubChem CID -> MeSH UIs, as CTD maps them
        cas = defaultdict(set)
        ids = set()
        for f in ctd_rows('CTD_chemicals.tsv.gz'):
            ui = clean_id(f['ChemicalID'])
            ids.add(ui)
            if f.get('CasRN'):
                cas[f['CasRN']].add(ui)
            if (f.get('PubChemCID') or '').strip():
                self.by_cid[f['PubChemCID'].strip().removeprefix('CID:')].add(ui)
            for n in [f['ChemicalName'], *synonyms(f, 'Synonyms', 'MESHSynonyms', 'CTDCuratedSynonyms')]:
                for k in name_keys(n):
                    self.names[k].add(ui)
        self.retired = RetiredMesh(ids, self.names, cas)

    def prepare_gold(self, gold_ids):
        self.retired.resolve(gold_ids)

    def gold(self, ids):
        return self.retired.expand(ids)

    def translate(self, preds):
        """Set pred['mapped'] = {MeSH UI: routes} for every prediction."""
        ings = {i['ingredient_id']: i for p in preds.values() for i in p['ingredients']}
        cids = {i['pubchem_cid'] for i in ings.values() if i.get('pubchem_cid')}
        cid_mesh = elink(self.reg, 'pccompound', 'mesh', 'pccompound_mesh', cids)
        ui_of = mesh_ui_of_uids(self.reg, {u for v in cid_mesh.values() for u in v})
        per_ing = {}
        for iid, g in ings.items():
            routes = defaultdict(set)
            if iid.startswith('MESH:'):
                add(routes, [iid[5:]], 'direct')
            if g.get('mesh_id'):
                add(routes, [g['mesh_id']], 'direct')
            if g.get('pubchem_cid'):
                add(routes, [ui_of[u] for u in cid_mesh.get(g['pubchem_cid'], []) if u in ui_of], 'pubchem')
                add(routes, self.by_cid.get(str(g['pubchem_cid']), ()), 'pubchem')
            for n in {g.get('pubchem_title'), g.get('rxnorm_name'), g.get('registry_label')} - {None, ''}:
                for k in name_keys(n):
                    add(routes, self.names.get(k, ()), 'name')
            per_ing[iid] = routes
        for p in preds.values():
            mapped = defaultdict(set)
            for i in p['ingredients']:
                for k, v in per_ing[i['ingredient_id']].items():
                    mapped[k] |= v
            p['mapped'] = mapped

    def rescue(self, rows, preds):
        """Reverse route for mentions not yet correct: gold MeSH -> linked PubChem compounds -> parent CID."""
        todo = [r for r in rows if r['outcome'] in ('wrong', 'no_crosswalk')]
        cids_of = {r['mention_id']: {i['pubchem_cid'] for i in preds[r['mention_id']]['ingredients'] if i.get('pubchem_cid')} for r in todo}
        todo = [r for r in todo if cids_of[r['mention_id']]]
        if not todo:
            return
        uid_of = mesh_uids_of_uis(self.reg, {i for r in todo for i in r['gold_ids'] if MESH_UI.match(i)})
        links = elink(self.reg, 'mesh', 'pccompound', 'mesh_pccompound_noexp', uid_of.values())
        parents = {ui: {str(self.reg.pubchem_parent(c)) for c in links.get(uid, [])[:10]} for ui, uid in uid_of.items()}
        for r in todo:
            if any(cids_of[r['mention_id']] & parents.get(i, set()) for i in r['gold_ids']):
                r['outcome'], r['hit_routes'] = 'correct', ['reverse']
                r['outcome_lenient'], r['hit_routes_lenient'] = 'correct', ['reverse']


class Medic:
    """Gold IDs are MEDIC concepts: MeSH disease descriptors / supplementary concepts or OMIM entries."""
    entity = 'disease'

    def __init__(self, reg):
        self.reg = reg
        self.equiv = {}                 # ID -> MeSH/OMIM IDs MEDIC treats as one concept
        self.doid = defaultdict(set)    # DOID:n -> MEDIC primary IDs
        self.names = defaultdict(set)
        for f in ctd_rows('CTD_diseases.tsv.gz'):
            pid, alts = clean_id(f['DiseaseID']), [a for a in f['AltDiseaseIDs'].split('|') if a]
            group = {pid} | {clean_id(a) for a in alts if a.startswith(('MESH:', 'OMIM:'))}
            for i in group:
                self.equiv.setdefault(i, set()).update(group)
            for a in alts:
                if a.startswith('DO:'):
                    self.doid[a[3:]].add(pid)
            for n in [f['DiseaseName'], *synonyms(f, 'Synonyms')]:
                for k in name_keys(n):
                    self.names[k].add(pid)
        self.retired = RetiredMesh(set(self.equiv), self.names)

    def prepare_gold(self, gold_ids):
        self.retired.resolve(gold_ids)

    def gold(self, ids):
        out = set()
        for i in self.retired.expand(ids):
            out |= self.equiv.get(i, {i})
        return out

    def _xrefs(self, oid):
        """MeSH/OMIM, DOID and MedGen cross-references of an OLS term."""
        onto = oid.split(':')[0].lower()
        iri = quote(quote(Registry._iri(oid), safe=''), safe='')
        d = self.reg.get(f'{OLS}/ontologies/{onto}/terms/{iri}') or {}
        ann = d.get('annotation') or {}
        raw = list(ann.get('database_cross_reference', []))
        raw += [f'{x.get("database")}:{x.get("id")}' for x in d.get('obo_xref') or [] if x.get('database') and x.get('id')]
        for iri_ in ann.get('has exact match', []):
            m = re.search(r'identifiers\.org/mesh/([CD]\d+)$|omim\.org/entry/(\d+)$|obo/DOID_(\d+)$', iri_)
            if m:
                raw.append(f'MESH:{m[1]}' if m[1] else f'OMIM:{m[2]}' if m[2] else f'DOID:{m[3]}')
        mesh_omim, doids, medgen = set(), set(), set()
        for x in raw:
            db, _, local = x.partition(':')
            db = db.upper()
            if db in ('MESH', 'MSH') and MESH_UI.match(local):
                mesh_omim.add(local)
            elif db == 'OMIM' and local.isdigit():
                mesh_omim.add(f'OMIM:{local}')
            elif db == 'DOID' and local.isdigit():
                doids.add(f'DOID:{local}')
            elif db == 'MEDGEN' and local.isdigit():
                medgen.add(local)
        return mesh_omim, doids, medgen

    def _medgen_search(self, oid):
        """MedGen concepts that cite this MONDO or HP term (MedGen indexes both)."""
        if not oid.startswith(('MONDO:', 'HP:')):
            return set()
        d = self.reg.get(f'{EUTILS}/esearch.fcgi?db=medgen&retmode=json&term={quote(chr(34) + oid + chr(34))}') or {}
        ids = d.get('esearchresult', {}).get('idlist', [])
        return set(ids) if len(ids) <= 2 else set()

    def _oxo(self, oid):
        """MeSH/OMIM, DOID and UMLS mappings of a term in EBI OxO, exact or related scope only."""
        mesh_omim, doids, cuis, page = set(), set(), set(), 0
        while True:
            d = self.reg.get(f'{OXO}/mappings?fromId={quote(oid)}&size=500&page={page}') or {}
            for m in d.get('_embedded', {}).get('mappings', []):
                if m.get('scope') not in ('EXACT', 'RELATED'):
                    continue
                other = m['toTerm'] if (m['fromTerm'].get('curie') or '') == oid else m['fromTerm']
                db, _, local = (other.get('curie') or '').partition(':')
                db = db.upper()
                if db in ('MESH', 'MSH') and MESH_UI.match(local):
                    mesh_omim.add(local)
                elif db == 'OMIM' and local.isdigit():
                    mesh_omim.add(f'OMIM:{local}')
                elif db == 'DOID' and local.isdigit() and m.get('scope') == 'EXACT':
                    doids.add(f'DOID:{local}')
                elif db == 'UMLS' and re.fullmatch(r'C\d{7}', local):
                    cuis.add(local)
            info = d.get('page') or {}
            if info.get('number', 0) + 1 >= info.get('totalPages', 1):
                return mesh_omim, doids, cuis
            page += 1

    def _medgen_by_cui(self, cuis):
        """{CUI: MedGen UIDs} (MedGen concepts are UMLS concepts)."""
        out = defaultdict(set)
        for b in batches(cuis, 40):
            term = ' OR '.join(f'{c}[CUI]' for c in b)
            d = self.reg.get(f'{EUTILS}/esearch.fcgi?db=medgen&retmode=json&retmax=500&term={quote(term)}') or {}
            ids = d.get('esearchresult', {}).get('idlist', [])
            for c in batches(ids, 200):
                res = (self.reg.get(f'{EUTILS}/esummary.fcgi?db=medgen&retmode=json&id={",".join(c)}') or {}).get('result', {})
                for u in res.get('uids', []):
                    cui = res.get(u, {}).get('conceptid')
                    if cui in b:
                        out[cui].add(u)
        return out

    def translate(self, preds):
        terms = {i: p['pred_label'] for p in preds.values() for i in p['pred_ids']}
        none = (set(), set(), set())
        xrefs = {oid: self._xrefs(oid) if not oid.startswith('MESH:') else none for oid in terms}
        oxo = {oid: self._oxo(oid) if not oid.startswith('MESH:') else none for oid in terms}
        cui_mg = self._medgen_by_cui({c for v in oxo.values() for c in v[2]})
        medgen = {oid: xrefs[oid][2] | self._medgen_search(oid) for oid in terms}
        umls_mg = {oid: {u for c in oxo[oid][2] for u in cui_mg.get(c, ())} for oid in terms}
        mg_mesh = elink(self.reg, 'medgen', 'mesh', 'medgen_mesh',
                        {u for v in medgen.values() for u in v} | {u for v in umls_mg.values() for u in v})
        ui_of = mesh_ui_of_uids(self.reg, {u for v in mg_mesh.values() for u in v})
        per_term = {}
        for oid, label in terms.items():
            routes = defaultdict(set)
            if oid.startswith('MESH:'):
                add(routes, [oid[5:]], 'direct')
            mesh_omim, doids, _ = xrefs[oid]
            add(routes, mesh_omim, 'xref')
            for d in doids:
                add(routes, self.doid.get(d, ()), 'doid')
            add(routes, [ui_of[u] for m in medgen[oid] for u in mg_mesh.get(m, []) if u in ui_of], 'medgen')
            o_mesh, o_doids, _ = oxo[oid]
            add(routes, o_mesh, 'oxo')
            for d in o_doids:
                add(routes, self.doid.get(d, ()), 'oxo')
            add(routes, [ui_of[u] for m in umls_mg[oid] for u in mg_mesh.get(m, []) if u in ui_of], 'umls')
            for k in name_keys(label):
                add(routes, self.names.get(k, ()), 'name')
            expanded = defaultdict(set)
            for i, rs in routes.items():
                for j in self.gold([i]):
                    expanded[j] |= rs
            per_term[oid] = expanded
        for p in preds.values():
            mapped = defaultdict(set)
            for oid in p['pred_ids']:
                for k, v in per_term[oid].items():
                    mapped[k] |= v
            p['mapped'] = mapped

    def rescue(self, rows, preds):
        pass


ID_SPACES = {'mesh_chemical': MeshChemical, 'medic': Medic}
# Routes whose mappings include related, not only equivalent, concepts (e.g. OxO maps HP 'Seizure' to MeSH 'Epilepsy'
# and GO 'venom-mediated increase of sensory perception of pain' to 'Hyperalgesia'): they count only in the lenient
# score.
LENIENT_ROUTES = {'oxo', 'umls'}
