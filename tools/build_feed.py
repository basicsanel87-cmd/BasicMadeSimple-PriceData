#!/usr/bin/env python3
"""Turns the per-country files into the published feed folder.

feed/manifest.json   small index the app downloads first
feed/ref_<CC>.json   one price file per country (the app fetches only its own)
feed/ATTRIBUTION.txt, feed/LICENSE-ODbL.txt
"""
import argparse, datetime, hashlib, json, os, shutil, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coverage

ap = argparse.ArgumentParser()
ap.add_argument('--src', required=True, help='folder with ref_<CC>.json from build_reference.py')
ap.add_argument('--out', required=True)
ap.add_argument('--extra', default=None, help='folder with <CC>.part.json files (retailer lists, averages) merged into the countries')
ap.add_argument('--previous', default=None, help='folder with the previously published feed (fetch_previous.py): a country whose source failed today keeps its last valid file')
ap.add_argument('--max-carry-days', type=int, default=60)
ap.add_argument('--max-chain-carry-days', type=int, default=7,
                help='an official chain list missing today is kept from the previous feed for at most this many days')
ap.add_argument('--today', default=None)
args = ap.parse_args()

today = args.today or datetime.datetime.now(datetime.timezone.utc).date().isoformat()
os.makedirs(args.out, exist_ok=True)
countries = {}
docs = {}
for name in sorted(os.listdir(args.src)):
    if name.startswith('ref_') and name.endswith('.json'):
        docs[name[4:-5]] = json.load(open(os.path.join(args.src, name), encoding='utf-8'))
        assert docs[name[4:-5]]['country'] == name[4:-5], name


def merge(base, part):
    """Adds the chains, sources and rows of an official list to a country file.
    A chain present in both is taken from the official list only."""
    ids = {c['id'] for c in part['chains']}
    keep = [i for i, c in enumerate(base['chains']) if c['id'] not in ids]
    remap = {old: new for new, old in enumerate(keep)}
    chains = [base['chains'][i] for i in keep]
    rows = [[r[0], remap[r[1]]] + r[2:] for r in base['prices'] if r[1] in remap]
    sources = list(base.get('sources', []))
    off_c, off_s = len(chains), len(sources)
    for c in part['chains']:
        c = dict(c)
        if 'source' in c:
            c['source'] += off_s
        chains.append(c)
    sources += part.get('sources', [])
    rows += [[r[0], r[1] + off_c] + r[2:] for r in part['prices']]
    base.update(chains=chains, prices=rows, sources=sources)
    base['generated'] = max(base['generated'], part['generated'])
    return base


if args.extra and os.path.isdir(args.extra):
    for name in sorted(os.listdir(args.extra)):
        if not name.endswith('.part.json'):
            continue
        part = json.load(open(os.path.join(args.extra, name), encoding='utf-8'))
        cc = part['country']
        if cc in docs:
            assert docs[cc]['currency'] == part['currency'], cc
            docs[cc] = merge(docs[cc], part)
        else:
            part.setdefault('source', 'official retailer price lists')
            docs[cc] = part

if args.previous and os.path.isdir(args.previous):
    # A national source can fail on a given day. The country then keeps the
    # last valid file with its ORIGINAL generation date (never re-dated), but
    # only for a limited time, so that very old prices do not stay forever.
    for name in sorted(os.listdir(args.previous)):
        if not (name.startswith('ref_') and name.endswith('.json')):
            continue
        cc = name[4:-5]
        if cc in docs:
            continue
        try:
            old = json.load(open(os.path.join(args.previous, name), encoding='utf-8'))
            age = (datetime.date.fromisoformat(today) - datetime.date.fromisoformat(old['generated'])).days
        except Exception:
            continue
        if old.get('country') == cc and old.get('prices') and 0 <= age <= args.max_carry_days:
            docs[cc] = old
            print(f'{cc}: no new data today, last valid file from {old["generated"]} kept')


def carry_missing_chains(doc, old):
    """An official list of a single chain can fail on a given day while the rest
    of the country is fine. Such a chain (one with a source entry) keeps its
    rows from the previous feed with their ORIGINAL dates, for a few days only;
    offers that have expired are dropped."""
    have = {c['id'] for c in doc['chains']}
    limit = (datetime.date.fromisoformat(today) - datetime.timedelta(days=args.max_chain_carry_days)).isoformat()
    carried = []
    for i, c in enumerate(old.get('chains', [])):
        if c['id'] in have or 'source' not in c or not isinstance(c['source'], int):
            continue
        rows = [r for r in old['prices'] if r[1] == i and str(r[4]) >= limit
                and not (len(r) > 6 and r[5] == 4 and r[6] and str(r[6]) < today)]
        if not rows:
            continue
        sources = doc.setdefault('sources', [])
        src = old.get('sources', [])[c['source']] if c['source'] < len(old.get('sources', [])) else None
        if src is None:
            continue
        idx = next((k for k, x in enumerate(sources) if x.get('id') == src.get('id')), None)
        if idx is None:
            sources.append(src)
            idx = len(sources) - 1
        nc = dict(c, source=idx)
        doc['chains'].append(nc)
        ci = len(doc['chains']) - 1
        doc['prices'] += [[r[0], ci] + r[2:] for r in rows]
        carried.append(f'{c["name"]} ({len(rows)})')
    return carried


if args.previous and os.path.isdir(args.previous):
    for cc, doc in docs.items():
        try:
            old = json.load(open(os.path.join(args.previous, f'ref_{cc}.json'), encoding='utf-8'))
        except Exception:
            continue
        if old.get('country') != cc or old.get('currency') != doc.get('currency'):
            continue
        got = carry_missing_chains(doc, old)
        if got:
            print(f'::warning::{cc}: official list missing today, last valid rows kept for ' + ', '.join(got))


def screen_single_sightings(doc):
    """Drops shop prices that rest on one single sighting and differ from the
    official average of the same product by more than a factor of three: such a
    price is far more likely a mislabelled or premium pack than a real shelf
    price. Prices with two or more sightings, and all official lists, stay."""
    avg = {}
    for r in doc['prices']:
        if len(r) > 5 and r[5] in (5, 6):
            avg.setdefault(r[0], []).append(r[2])
    if not avg:
        return 0
    med = {p: sorted(v)[len(v) // 2] for p, v in avg.items()}
    keep, dropped = [], 0
    for r in doc['prices']:
        kind = r[5] if len(r) > 5 else 0
        if kind in (0, 1, 2) and r[3] <= 1 and r[0] in med and med[r[0]] > 0:
            q = r[2] / med[r[0]]
            if q > 3 or q < 1 / 3:
                dropped += 1
                continue
        keep.append(r)
    doc['prices'] = keep
    return dropped


for cc, doc in sorted(docs.items()):
    n = screen_single_sightings(doc)
    if n:
        print(f'{cc}: {n} single-sighting prices far from the official average left out')
    name = f'ref_{cc}.json'
    raw = json.dumps(doc, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    with open(os.path.join(args.out, name), 'wb') as f:
        f.write(raw)
    countries[cc] = {
        'file': name,
        'sha256': hashlib.sha256(raw).hexdigest(),
        'bytes': len(raw),
        'generated': doc['generated'],
        'currency': doc['currency'],
        'chains': len(doc['chains']),
        'rows': len(doc['prices']),
        # how well the country is supplied today; the app shows it in the country selection
        'coverage': coverage.level(doc, today, cc),
    }
manifest = {'schema': 1, 'generated': today, 'source': 'Open Prices (Open Food Facts), ODbL 1.0; official retailer price lists where stated per source', 'countries': countries}
with open(os.path.join(args.out, 'manifest.json'), 'w') as f:
    json.dump(manifest, f, separators=(',', ':'), sort_keys=True)
for extra in ('ATTRIBUTION.txt', 'LICENSE-ODbL.txt'):
    if os.path.exists(extra):
        shutil.copyfile(extra, os.path.join(args.out, extra))
print(f'{len(countries)} countries, {sum(c["bytes"] for c in countries.values())/1e6:.2f} MB, generated {today}')
