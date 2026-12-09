#!/usr/bin/env python3
"""Refuses to publish a feed that is broken or much smaller than expected."""
import datetime, hashlib, json, os, sys

feed = sys.argv[1]
m = json.load(open(os.path.join(feed, 'manifest.json')))
c = m['countries']
errors = []
for must in ('DE', 'FR', 'GB', 'US', 'NO'):
    if must not in c:
        errors.append(f'missing country {must}')
for cc, e in c.items():
    raw = open(os.path.join(feed, e['file']), 'rb').read()
    if hashlib.sha256(raw).hexdigest() != e['sha256']:
        errors.append(f'{cc}: checksum')
    doc = json.loads(raw)
    if doc['country'] != cc or not doc['prices'] or not doc['chains']:
        errors.append(f'{cc}: empty or wrong country')
    if e.get('coverage') not in ('compare', 'offers', 'partial', 'averages', 'thin', 'none'):
        errors.append(f'{cc}: coverage level missing or unknown')
    if e['bytes'] > 3_000_000:
        errors.append(f'{cc}: file unexpectedly large ({e["bytes"]})')
    for ch in doc['chains']:
        sc = ch.get('scope')
        if sc is not None and not (isinstance(sc, list) and len(sc) <= 200 and all(isinstance(a, str) and len(a) <= 8 for a in sc)):
            errors.append(f'{cc}: malformed scope of {ch.get("name")}')
    for row in doc['prices']:
        if len(row) < 6 or row[5] not in (0, 1, 2, 3, 4, 5, 6) or not 0 <= row[1] < len(doc['chains']):
            errors.append(f'{cc}: malformed row {row}'); break
        if not (isinstance(row[2], (int, float)) and 0 < row[2] < 10_000_000):
            errors.append(f'{cc}: implausible price {row}'); break
# Countries that are well supplied today: their loss must be noticed at once.
PROTECTED = ('BE', 'NL', 'BG', 'AR', 'RS', 'HR', 'FR', 'HU')
for cc in PROTECTED:
    if cc not in c:
        print(f'::warning::well-supplied country {cc} is missing from the feed')
    elif (datetime.date.fromisoformat(m['generated'])
          - datetime.date.fromisoformat(c[cc]['generated'])).days > 3:
        print(f'::warning::well-supplied country {cc} has had no new data since {c[cc]["generated"]}')
if len(c) < 20:
    errors.append(f'only {len(c)} countries')
if errors:
    print('\n'.join(errors)); sys.exit(1)
print(f'feed ok: {len(c)} countries')
