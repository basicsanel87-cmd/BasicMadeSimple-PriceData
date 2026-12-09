#!/usr/bin/env python3
"""Slovenia: annual average retail prices of goods, from the Statistical Office
of the Republic of Slovenia (SURS), SiStat table 0411005S, read through the
public key-less PxWeb API. SURS allows use "for any purpose, including
for-profit (commercial)" with the source stated (stat.si, Copyright).

Output : <out>/SI.part.json with one chain of type "national_average" and kind
         5 rows (EUR per kg, per litre or per piece). The value is an average
         over a whole year, so the date is YYYY-12-31 of the newest year.

These are statistical averages over many shops, never the price of a shop.
"""
import argparse, datetime, json, os, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pricelib import UA

URL = 'https://pxweb.stat.si/SiStatData/api/v1/en/Data/0411005S.px'

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default=os.path.join(HERE, '..', 'catalog'))
ap.add_argument('--out', required=True)
ap.add_argument('--cache', default=None)
ap.add_argument('--today', default=None)
ap.add_argument('--max-age', type=int, default=2, help='oldest accepted year, in years before this one')
ap.add_argument('--min-rows', type=int, default=12)
args = ap.parse_args()
TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()


def die(msg):
    print(f'build_si: {msg}; nothing written', file=sys.stderr)
    sys.exit(1)


years = [str(TODAY.year - k) for k in range(args.max_age + 2, -1, -1)]
series, labels = {}, {}
try:
    meta = urllib.request.Request(URL, headers={'User-Agent': UA})
    with urllib.request.urlopen(meta, timeout=90) as r:
        have = next(v['values'] for v in json.loads(r.read())['variables'] if v['code'] == 'LETO')
    years = [y for y in years if y in have]
    body = json.dumps({'query': [{'code': 'LETO', 'selection': {'filter': 'item', 'values': years}}],
                       'response': {'format': 'json-stat2'}}).encode()
    req = urllib.request.Request(URL, data=body, headers={'User-Agent': UA, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=90) as r:
        d = json.loads(r.read(20_000_000))
    item = next(k for k in d['id'] if k not in ('LETO', 'MERITVE'))
    sizes = dict(zip(d['id'], d['size']))
    step = {}
    mul = 1
    for k in reversed(d['id']):
        step[k] = mul
        mul *= sizes[k]
    cat = d['dimension'][item]['category']
    yidx = d['dimension']['LETO']['category']['index']
    for code, i in cat['index'].items():
        labels[code] = cat['label'][code].lstrip('.… ').strip()
        for y, j in yidx.items():
            v = d['value'][i * step[item] + j * step['LETO']]
            if v:
                series.setdefault(code, {})[int(y)] = float(v)
except Exception as e:
    die(f'download failed or unexpected answer ({e})')

products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mapping = json.load(open(os.path.join(args.catalog, 'avg_si.json'), encoding='utf-8'))['items']
rows, notes = [], []
for pid, (code, label, amount) in mapping.items():
    if pid not in products or amount <= 0:
        notes.append(f'{pid}: not in the catalogue'); continue
    if labels.get(code) != label:
        notes.append(f'{pid}: label of {code} is "{labels.get(code)}", expected "{label}"'); continue
    pts = sorted(series.get(code, {}).items())
    if not pts:
        notes.append(f'{pid}: no value'); continue
    y, value = pts[-1]
    if TODAY.year - y > args.max_age:
        notes.append(f'{pid}: newest value {y} too old'); continue
    if len(pts) > 1 and not 0.5 * pts[-2][1] <= value <= 2 * pts[-2][1]:
        notes.append(f'{pid}: {value} outside 0.5x..2x of the year before ({pts[-2][1]})'); continue
    rows.append([pid, 0, round(value / amount, 4), 1, f'{y}-12-31', 5])
if len(rows) < args.min_rows:
    die(f'only {len(rows)} prices (expected at least {args.min_rows}); the layout may have changed\n' + '\n'.join(notes))

doc = {'country': 'SI', 'currency': 'EUR', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'si_surs_0411005s', 'name': 'SURS, SiStat 0411005S, Average retail prices of goods and services, annually',
                    'url': 'https://pxweb.stat.si/SiStatData/pxweb/en/Data/-/0411005S.px',
                    'licence': 'SURS terms of use: any purpose incl. commercial, source required',
                    'publisher': 'Statistical Office of the Republic of Slovenia'}],
       'chains': [{'id': 'avg_si', 'name': 'Slovenia, national annual average', 'type': 'national_average', 'source': 0}],
       'prices': rows}
os.makedirs(args.out, exist_ok=True)
tmp = os.path.join(args.out, 'SI.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'SI.part.json'))
print(f'SI: {len(rows)} average prices', file=sys.stderr)
for n in notes:
    print('skip', n, file=sys.stderr)
