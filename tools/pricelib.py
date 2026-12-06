"""Small helpers shared by the builders (text normalisation, statistics, IO)."""
import json, os, re, statistics, unicodedata, urllib.request

UA = 'BasicMadeSimple-PriceData/1.0 (+https://github.com/basicsanel87-cmd/BasicMadeSimple-PriceData)'

CYR = dict(zip('абвгдђежзијклљмнњопрстћуфхцчџш', ['a','b','v','g','d','dj','e','z','z','i','j','k','l','lj','m','n','nj','o','p','r','s','t','c','u','f','h','c','c','dz','s']))
CYR.update({'ё': 'e', 'ы': 'i', 'э': 'e', 'ю': 'ju', 'я': 'ja', 'щ': 'sc', 'ъ': '', 'ь': '', 'й': 'j'})


def norm(text):
    """Lower case, Cyrillic to Latin, no diacritics, single spaces."""
    t = (text or '').lower()
    t = ''.join(CYR.get(c, c) for c in t)
    t = t.replace('đ', 'dj')
    t = ''.join(c for c in unicodedata.normalize('NFKD', t) if not unicodedata.combining(c))
    return re.sub(r'\s+', ' ', t).strip()


def lower_quartile(values):
    v = sorted(values)
    if len(v) <= 3:
        return v[0]
    return v[(len(v) - 1) // 4]


def fetch(url, dest, max_bytes=120_000_000, timeout=120):
    """Downloads [url] to [dest]; raises on HTTP errors or oversized files."""
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=timeout) as r, open(dest, 'wb') as f:
        size = 0
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            size += len(chunk)
            if size > max_bytes:
                raise RuntimeError('file too large')
            f.write(chunk)
    return dest


def fetch_json(url, timeout=60):
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def slug(text):
    return re.sub(r'[^a-z0-9]+', '_', norm(text)).strip('_')[:40]
