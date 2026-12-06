"""Cached clients for the public registries used by drug and disease normalization.

Every HTTP response is stored on disk keyed by URL, so re-runs make no network calls
and the exact registry answers behind each mapping are kept. Only identifiers that a
registry actually returned are ever used downstream.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlencode

import requests

OLS = 'https://www.ebi.ac.uk/ols4/api'
PUBCHEM = 'https://pubchem.ncbi.nlm.nih.gov/rest'
RXNAV = 'https://rxnav.nlm.nih.gov/REST'
CHEMBL = 'https://www.ebi.ac.uk/chembl/api/data'
EUTILS = 'https://eutils.ncbi.nlm.nih.gov/entrez/eutils'
# Minimum seconds between requests per host (published limits: PubChem 5/s, NCBI 3/s).
MIN_INTERVAL = {'pubchem.ncbi.nlm.nih.gov': 0.22, 'eutils.ncbi.nlm.nih.gov': 0.36, 'rxnav.nlm.nih.gov': 0.06,
                'www.ebi.ac.uk': 0.05, 'api.cellosaurus.org': 0.1, 'rest.genenames.org': 0.15, 'oncotree.mskcc.org': 0.1}


class Registry:
    def __init__(self, cache_dir):
        self.cache = Path(cache_dir)
        self.cache.mkdir(parents=True, exist_ok=True)
        self.session = requests.Session()
        self.session.headers['User-Agent'] = 'ooc-entity-normalization/1.0 (research; contact via OSC)'
        self.locks = {host: threading.Lock() for host in MIN_INTERVAL}
        self.last = dict.fromkeys(MIN_INTERVAL, 0.0)
        self.stats = {'cache_hits': 0, 'requests': 0}

    def get(self, url, accept='application/json', allow_404=True):
        """GET with disk cache. Returns parsed JSON (or text), or None for 404/400 'not found'."""
        key = hashlib.sha256(f'{accept} {url}'.encode()).hexdigest()
        path = self.cache / key[:2] / f'{key}.json'
        if path.exists():
            self.stats['cache_hits'] += 1
            return json.loads(path.read_text())['body']
        host = url.split('/')[2]
        body = None
        for attempt in range(8):
            lock = self.locks.get(host)
            if lock:
                with lock:
                    wait = MIN_INTERVAL[host] - (time.time() - self.last[host])
                    if wait > 0:
                        time.sleep(wait)
                    self.last[host] = time.time()
            try:
                r = self.session.get(url, headers={'Accept': accept}, timeout=(15, 60))
            except requests.RequestException:
                time.sleep(min(30, 2 ** attempt))
                continue
            self.stats['requests'] += 1
            if r.status_code in (429, 500, 502, 503, 504):
                retry_after = r.headers.get('Retry-After', '')
                time.sleep(float(retry_after) if retry_after.replace('.', '', 1).isdigit() else min(30, 2 ** attempt + 1))
                continue
            if r.status_code in (404, 400) and allow_404:
                body = None
                break
            r.raise_for_status()
            body = r.json() if 'json' in accept else r.text
            break
        else:
            raise RuntimeError(f'Registry request failed after retries: {url}')
        path.parent.mkdir(exist_ok=True)
        tmp = path.with_suffix(f'.{threading.get_ident()}.tmp')  # atomic: parallel lookups may fetch the same URL
        tmp.write_text(json.dumps({'url': url, 'fetched_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'body': body}))
        tmp.replace(path)
        return body

    # ---------------- OLS (MONDO, UBERON, CL, EFO, HP, GO, NCIT, ChEBI, MeSH) ----------------
    def ols_search(self, q, ontologies, rows=8, exact=False):
        params = {'q': q, 'ontology': ','.join(ontologies), 'rows': rows, 'type': 'class',
                  'queryFields': 'label,synonym', 'fieldList': 'obo_id,label,synonym,ontology_name,description,is_obsolete'}
        if exact:
            params['exact'] = 'true'
        data = self.get(f'{OLS}/search?{urlencode(params)}') or {}
        out = []
        for d in data.get('response', {}).get('docs', []):
            if d.get('is_obsolete') or not d.get('obo_id'):
                continue
            # OLS returns imported terms under several ontologies; keep the defining prefix only.
            prefix = d['obo_id'].split(':')[0].lower()
            if prefix not in ontologies:
                continue
            oid = d['obo_id']
            if prefix == 'mesh':  # MeSH descriptors and supplementary concepts only (no qualifiers), as MESH:D000001
                local = oid.split(':', 1)[1]
                if not re.fullmatch(r'[CD]\d{6,9}', local):
                    continue
                oid = f'MESH:{local}'
            out.append({'id': oid, 'label': d.get('label', ''), 'synonyms': (d.get('synonym') or [])[:40],
                        'definition': ((d.get('description') or [''])[0] or '')[:240]})
        return out

    @staticmethod
    def _iri(obo_id):
        prefix, local = obo_id.split(':', 1)
        if prefix == 'EFO':
            return f'http://www.ebi.ac.uk/efo/EFO_{local}'
        if prefix == 'MESH':
            return f'http://id.nlm.nih.gov/mesh/{local}'
        return f'http://purl.obolibrary.org/obo/{prefix}_{local}'

    def ols_term(self, obo_id):
        onto = obo_id.split(':')[0].lower()
        iri = quote(quote(self._iri(obo_id), safe=''), safe='')
        d = self.get(f'{OLS}/ontologies/{onto}/terms/{iri}')
        if not d:
            return None
        return {'id': obo_id, 'label': d.get('label', ''), 'synonyms': (d.get('synonyms') or [])[:8],
                'obsolete': d.get('is_obsolete', False)}

    def ols_ancestors(self, obo_id):
        """All hierarchical ancestors (is_a and, for UBERON/CL, part_of)."""
        onto = obo_id.split(':')[0].lower()
        iri = quote(quote(self._iri(obo_id), safe=''), safe='')
        out, page = [], 0
        while True:
            d = self.get(f'{OLS}/ontologies/{onto}/terms/{iri}/hierarchicalAncestors?size=200&page={page}')
            if not d:
                break
            for t in d.get('_embedded', {}).get('terms', []):
                if t.get('obo_id'):
                    out.append({'id': t['obo_id'], 'label': t.get('label', '')})
            info = d.get('page', {})
            if info.get('number', 0) + 1 >= info.get('totalPages', 1):
                break
            page += 1
        return out

    def ols_parents(self, obo_id):
        onto = obo_id.split(':')[0].lower()
        iri = quote(quote(self._iri(obo_id), safe=''), safe='')
        d = self.get(f'{OLS}/ontologies/{onto}/terms/{iri}/hierarchicalParents?size=100') or {}
        return [{'id': t['obo_id'], 'label': t.get('label', '')} for t in d.get('_embedded', {}).get('terms', []) if t.get('obo_id')]

    # ---------------- PubChem ----------------
    def pubchem_cids(self, name):
        d = self.get(f'{PUBCHEM}/pug/compound/name/{quote(name, safe="")}/cids/JSON')
        return (d or {}).get('IdentifierList', {}).get('CID', [])[:5]

    def pubchem_props(self, cid):
        d = self.get(f'{PUBCHEM}/pug/compound/cid/{cid}/property/Title,InChIKey,MolecularFormula,IUPACName/JSON')
        props = (d or {}).get('PropertyTable', {}).get('Properties', [])
        return props[0] if props else None

    def pubchem_parent(self, cid):
        d = self.get(f'{PUBCHEM}/pug/compound/cid/{cid}/cids/JSON?cids_type=parent')
        cids = (d or {}).get('IdentifierList', {}).get('CID', [])
        return cids[0] if cids else cid

    def pubchem_mesh(self, cid):
        """MeSH UIs (D000001, C000001) of the MeSH records NCBI links to a PubChem compound."""
        d = self.get(f'{EUTILS}/elink.fcgi?dbfrom=pccompound&db=mesh&linkname=pccompound_mesh&id={cid}&retmode=json') or {}
        uids = [u for ls in d.get('linksets', []) for l in ls.get('linksetdbs', []) for u in l.get('links', [])][:10]
        if not uids:
            return []
        s = (self.get(f'{EUTILS}/esummary.fcgi?db=mesh&retmode=json&id={",".join(map(str, uids))}') or {}).get('result', {})
        return [s[u]['ds_meshui'] for u in s.get('uids', []) if s.get(u, {}).get('ds_meshui')]

    def pubchem_autocomplete(self, q):
        d = self.get(f'{PUBCHEM}/autocomplete/compound/{quote(q, safe="")}/json?limit=6')
        return (d or {}).get('dictionary_terms', {}).get('compound', [])

    # ---------------- RxNorm / RxClass ----------------
    def rxnorm_rxcui(self, name):
        d = self.get(f'{RXNAV}/rxcui.json?{urlencode({"name": name, "search": 2})}')
        return (d or {}).get('idGroup', {}).get('rxnormId', []) or []

    def rxnorm_ingredients(self, rxcui):
        d = self.get(f'{RXNAV}/rxcui/{rxcui}/related.json?tty=IN+MIN')
        out = []
        for g in (d or {}).get('relatedGroup', {}).get('conceptGroup', []) or []:
            for c in g.get('conceptProperties', []) or []:
                out.append({'rxcui': c['rxcui'], 'name': c['name'], 'tty': c['tty']})
        if not out:  # the rxcui may itself be an ingredient
            p = self.get(f'{RXNAV}/rxcui/{rxcui}/properties.json')
            prop = (p or {}).get('properties')
            if prop and prop.get('tty') in ('IN', 'MIN'):
                out.append({'rxcui': prop['rxcui'], 'name': prop['name'], 'tty': prop['tty']})
        return out

    def rxclass_atc(self, rxcui):
        d = self.get(f'{RXNAV}/rxclass/class/byRxcui.json?rxcui={rxcui}&relaSource=ATC')
        out = {}
        for item in (d or {}).get('rxclassDrugInfoList', {}).get('rxclassDrugInfo', []) or []:
            c = item['rxclassMinConceptItem']
            if item['minConcept']['rxcui'] == str(rxcui):
                out[c['classId']] = c['className']
        return [{'atc': k, 'name': v} for k, v in sorted(out.items())]

    def atc_name(self, code):
        d = self.get(f'{RXNAV}/rxclass/class/byId.json?classId={code}')
        c = (d or {}).get('rxclassMinConceptList', {}).get('rxclassMinConcept', [])
        return c[0]['className'] if c else None

    # ---------------- ChEMBL ----------------
    def chembl_by_inchikey(self, inchikey):
        d = self.get(f'{CHEMBL}/molecule.json?molecule_structures__standard_inchi_key={inchikey}&limit=1')
        mols = (d or {}).get('molecules', [])
        return self._chembl_molecule(mols[0]) if mols else None

    def chembl_search(self, name):
        d = self.get(f'{CHEMBL}/molecule/search.json?{urlencode({"q": name, "limit": 3})}')
        return [self._chembl_molecule(m) for m in (d or {}).get('molecules', [])]

    @staticmethod
    def _chembl_molecule(m):
        return {'chembl_id': m.get('molecule_chembl_id'), 'pref_name': m.get('pref_name'), 'max_phase': m.get('max_phase'),
                'molecule_type': m.get('molecule_type'), 'atc': m.get('atc_classifications') or [],
                'inchikey': ((m.get('molecule_structures') or {}).get('standard_inchi_key'))}

    def chembl_mechanisms(self, chembl_id):
        d = self.get(f'{CHEMBL}/mechanism.json?molecule_chembl_id={chembl_id}&limit=10')
        return [{'mechanism': x.get('mechanism_of_action'), 'action_type': x.get('action_type'), 'target': x.get('target_chembl_id')}
                for x in (d or {}).get('mechanisms', [])]

    def chembl_atc_names(self, code):
        d = self.get(f'{CHEMBL}/atc_class/{code}.json')
        if not d:
            return None
        return {f'level{i}': d.get(f'level{i}') for i in range(1, 6)} | {f'level{i}_name': d.get(f'level{i}_description') for i in range(1, 6)}

    # ---------------- HGNC ----------------
    def hgnc(self, symbol):
        """Exact symbol, then alias, then previous symbol; returns list of matches."""
        for field in ('symbol', 'alias_symbol', 'prev_symbol'):
            d = self.get(f'https://rest.genenames.org/fetch/{field}/{quote(symbol, safe="")}')
            docs = (d or {}).get('response', {}).get('docs', [])
            if docs:
                return [{'hgnc_id': x['hgnc_id'], 'symbol': x['symbol'], 'name': x.get('name', ''), 'matched_on': field,
                         'uniprot': (x.get('uniprot_ids') or [''])[0]} for x in docs]
        return []

    # ---------------- NCBI Taxonomy / PubMed ----------------
    def taxonomy(self, name):
        d = self.get(f'{EUTILS}/esearch.fcgi?{urlencode({"db": "taxonomy", "term": name, "retmode": "json"})}')
        ids = (d or {}).get('esearchresult', {}).get('idlist', [])
        if not ids:
            return None
        s = self.get(f'{EUTILS}/esummary.fcgi?db=taxonomy&id={ids[0]}&retmode=json')
        r = (s or {}).get('result', {}).get(ids[0], {})
        return {'taxid': ids[0], 'scientific_name': r.get('scientificname', ''), 'rank': r.get('rank', '')}

    def pubmed_summaries(self, pmids):
        out = {}
        for i in range(0, len(pmids), 150):
            chunk = ','.join(map(str, pmids[i:i + 150]))
            d = self.get(f'{EUTILS}/esummary.fcgi?db=pubmed&id={chunk}&retmode=json') or {}
            for pmid in d.get('result', {}).get('uids', []):
                out[pmid] = d['result'][pmid]
        return out

    # ---------------- Cellosaurus / OncoTree ----------------
    def cellosaurus(self, name):
        """Cell lines whose identifier or synonym equals `name` (ignoring case/punctuation). Search ranking is
        unreliable, so several query forms are tried (exact id, synonym, letter-digit spacing) and filtered here."""
        key = lambda s: re.sub(r'[^a-z0-9]', '', s.lower())
        spaced = re.sub(r'(?<=[A-Za-z])(?=\d)', ' ', name)
        exact = []
        for q in dict.fromkeys([f'id:"{name}"', f'sy:"{name}"', f'id:"{spaced}"', f'idsy:"{name}"']):
            params = urlencode({'q': q, 'rows': 60, 'format': 'json', 'fields': 'id,ac,sy,ca,ox,di,derived-from-site,cell-type'})
            d = self.get(f'https://api.cellosaurus.org/search/cell-line?{params}') or {}
            lines = d.get('Cellosaurus', {}).get('cell-line-list', [])
            exact = [c for c in lines if any(key(n['value']) == key(name) for n in c.get('name-list', []))]
            if exact:
                break
        out = []
        for c in exact:
            names = c.get('name-list', [])
            out.append({
                'ac': next((a['value'] for a in c.get('accession-list', []) if a.get('type') == 'primary'), ''),
                'name': next((n['value'] for n in names if n.get('type') == 'identifier'), ''),
                'synonyms': [n['value'] for n in names if n.get('type') == 'synonym'][:6],
                'category': c.get('category', ''),
                'species': [s.get('label', '') for s in c.get('species-list', [])],
                'disease': [x.get('label', '') for x in c.get('disease-list', []) if x.get('database') == 'NCIt'],
                'site': [s['site'].get('value', '') for s in c.get('derived-from-site-list', []) if s.get('site')],
                'cell_type': (c.get('cell-type') or {}).get('value', '') if isinstance(c.get('cell-type'), dict) else '',
            })
        return out

    def oncotree(self):
        return self.get('https://oncotree.mskcc.org/api/tumorTypes') or []
