"""Downloads (kept in benchmarks/raw/) and reading members of downloaded archives without extracting them."""
from __future__ import annotations

import zipfile
from pathlib import Path

import requests

from .catalog import DOWNLOADS

RAW = Path(__file__).resolve().parent / 'raw'


def fetch(name):
    """Path of a download from catalog.DOWNLOADS, downloading it once."""
    path = RAW / name
    if path.exists() and path.stat().st_size > 0:
        return path
    RAW.mkdir(parents=True, exist_ok=True)
    url = DOWNLOADS[name]
    print(f'downloading {url}', flush=True)
    r = requests.get(url, timeout=(30, 600), headers={'User-Agent': 'Mozilla/5.0 (benchmark download)'})
    r.raise_for_status()
    tmp = path.with_suffix(path.suffix + '.part')
    tmp.write_bytes(r.content)
    tmp.replace(path)
    return path


def member_text(name, member):
    """Text of one file: a member of a downloaded zip archive, or the download itself when member is None."""
    path = fetch(name)
    if member is None:
        return path.read_text(encoding='utf-8')
    with zipfile.ZipFile(path) as z:
        return z.read(member).decode('utf-8')
