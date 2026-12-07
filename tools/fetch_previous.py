#!/usr/bin/env python3
"""Downloads the currently published feed (public GitHub Pages) so that
build_feed.py can keep the last valid file of a country whose source failed
today. Every file is checked against the SHA-256 of the previous manifest; a
file that cannot be fetched or does not match is simply skipped. Never fails."""
import argparse, hashlib, json, os, sys, urllib.request

ap = argparse.ArgumentParser()
ap.add_argument('--out', required=True)
ap.add_argument('--base', default='https://basicsanel87-cmd.github.io/BasicMadeSimple-PriceData/feed')
args = ap.parse_args()
os.makedirs(args.out, exist_ok=True)


def get(name):
    for _ in range(3):
        try:
            with urllib.request.urlopen(f'{args.base}/{name}', timeout=60) as r:
                return r.read()
        except Exception as e:  # network trouble: try again, then give up quietly
            err = e
    print(f'skip {name}: {err}')
    return None


raw = get('manifest.json')
if raw is None:
    sys.exit(0)
try:
    manifest = json.loads(raw)
except ValueError:
    sys.exit(0)
ok = 0
for cc, e in manifest.get('countries', {}).items():
    data = get(e['file'])
    if data is None or hashlib.sha256(data).hexdigest() != e['sha256']:
        continue
    with open(os.path.join(args.out, e['file']), 'wb') as f:
        f.write(data)
    ok += 1
with open(os.path.join(args.out, 'manifest.json'), 'wb') as f:
    f.write(raw)
print(f'previous feed: {ok} of {len(manifest.get("countries", {}))} files kept for fallback')
