"""Corpus readers. Each reader turns a file's text into documents and annotations in one shape:

    docs         {doc_id: document text; title and abstract joined by a newline, so offsets stay valid}
    annotations  dicts with doc_id, start, end, text, type, ids (list of str, gold IDs as written, prefixes removed),
                 composite (True when the annotation lists its parts separately)

To support another format, add a reader with the same output and register it in READERS.
"""
from __future__ import annotations

import io
import re

NIL = {'-1', '-', ''}


def clean_id(x):
    """MESH:D000001 -> D000001; OMIM IDs keep their prefix."""
    x = x.strip()
    for p in ('MESH:', 'MeSH:', 'MSH:'):
        if x.startswith(p):
            return x[len(p):]
    return x


def split_ids(s):
    return [clean_id(x) for x in re.split(r'[|+,;]', s) if x.strip()]


def read_pubtator(text):
    """PubTator: 'pmid|t|title', 'pmid|a|abstract', then 'pmid<TAB>start<TAB>end<TAB>text<TAB>type<TAB>ids[<TAB>parts]'.
    A seventh column (BC5CDR) lists the parts of a composite mention. Relation lines are skipped."""
    docs, anns = {}, []
    for line in io.StringIO(text):
        line = line.rstrip('\n')
        parts = line.split('|', 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1] in ('t', 'a'):
            # Offsets count the title without trailing spaces (BioRED titles have one) plus one separator.
            docs[parts[0]] = parts[2].rstrip() if parts[0] not in docs else docs[parts[0]] + '\n' + parts[2]
            continue
        f = line.split('\t')
        if len(f) >= 6 and f[0].isdigit() and f[1].isdigit() and f[2].isdigit():
            ids = [i for i in split_ids(f[5]) if i not in NIL]
            anns.append({'doc_id': f[0], 'start': int(f[1]), 'end': int(f[2]), 'text': f[3], 'type': f[4], 'ids': ids,
                         'composite': len(f) > 6 and bool(f[6].strip())})
    return docs, anns


READERS = {'pubtator': read_pubtator}


def sentence_at(text, start, end):
    """The sentence of `text` that contains the span [start, end); spans across sentences get all of them."""
    bounds = [0] + [m.end() for m in re.finditer(r'[.!?]\s+(?=[A-Z0-9(\[])|\n', text)] + [len(text)]
    a = max(b for b in bounds if b <= start)
    z = min((b for b in bounds if b >= end), default=len(text))
    return text[a:z].strip()


# ----------------------------------------------------------------------------- abbreviations
def _long_form(sf, words):
    """Schwartz & Hearst (2003): the shortest tail of `words` that contains the short form's characters in order, the
    first one at a word start."""
    lf = ' '.join(words)
    s, l = len(sf) - 1, len(lf) - 1
    while s >= 0:
        c = sf[s].lower()
        if not c.isalnum():
            s -= 1
            continue
        while (l >= 0 and lf[l].lower() != c) or (s == 0 and l > 0 and lf[l - 1].isalnum()):
            l -= 1
        if l < 0:
            return None
        l, s = l - 1, s - 1
    out = lf[lf.rfind(' ', 0, l + 1) + 1:].strip()
    return out if (len(out) > len(sf) and ' ' in out) or len(out) > len(sf) + 2 else None


def abbreviations(text):
    """{short form: long form} for 'long form (SF)' definitions in one document."""
    out = {}
    for m in re.finditer(r'\(([^()]{1,12})\)', text):
        sf = m[1].strip()
        if not (2 <= len(sf) <= 10 and sf[0].isalnum() and any(ch.isalpha() for ch in sf) and len(sf.split()) <= 2):
            continue
        before = re.split(r'[.;:]\s|[()\[\]]', text[:m.start()])[-1].split()
        lf = _long_form(sf, before[-min(len(sf) + 5, len(sf) * 2):]) if before else None
        if lf:
            out.setdefault(sf, lf)
    return out
