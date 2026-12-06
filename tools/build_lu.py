#!/usr/bin/env python3
"""Luxembourg: average prices of common foods in June of each year, from STATEC (LUSTAT).

Source : STATEC Luxembourg, LUSTAT data portal, dataflow LU1:DSD_PRIX_PRODUIT@DF_E5300
         "Average prices of certain products in June" (annual, EUR, about 13 foods, since 2000),
         SDMX REST API without key, CSV with labels:
         https://lustat.statec.lu/rest/data/LU1,DSD_PRIX_PRODUIT@DF_E5300/all?format=csvfilewithlabels
Licence: the STATEC datasets on the Luxembourg open data portal are published under CC0 1.0
         (data.public.lu, licence "cc-zero", dataset "Economie totale et prix - Prix",
         https://data.public.lu/); no conditions. STATEC is credited as the source anyway.
Output : <out>/LU.part.json - one chain "avg_lu" of type "national_average" with kind 5 rows
         (EUR per kg, per litre or per piece; the June average of the newest year).

Nothing is invented: a row exists only where the dataflow has a value for the product code, its
English label (with pack size) is exactly the one listed in catalog/avg_lu.json, the pack converts
to the catalogue unit, the value is at most 18 months old (the June value of year Y counts as
Y-06) and lies within 0.5x..2x of the median of the previous (up to 5) years (rejects on stderr).
The value is a once-a-year average over Luxembourg, so newestDate is YYYY-06-01.
"""
import argparse, csv, datetime, io, json, os, statistics, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pricelib import UA

URL = 'https://lustat.statec.lu/rest/data/LU1,DSD_PRIX_PRODUIT@DF_E5300/all?format=csvfilewithlabels'

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default=os.path.join(HERE, '..', 'catalog'))
ap.add_argument('--out', required=True)
ap.add_argument('--cache', default=None, help='folder where the downloaded CSV is kept')
ap.add_argument('--today', default=None)
ap.add_argument('--max-age', type=int, default=18, help='oldest accepted value, in months')
ap.add_argument('--min-rows', type=int, default=8)
args = ap.parse_args()
TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()


def die(msg):
    print(f'build_lu: {msg}; nothing written', file=sys.stderr)
    sys.exit(1)


req = urllib.request.Request(URL, headers={'User-Agent': UA, 'Accept': 'text/csv'})
try:
    with urllib.request.urlopen(req, timeout=90) as r:
        raw = r.read(20_000_000)
except Exception as e:
    die(f'download failed ({e})')
if args.cache:
    os.makedirs(args.cache, exist_ok=True)
    open(os.path.join(args.cache, 'DF_E5300.csv'), 'wb').write(raw)
series, labels = {}, {}
try:
    for r in csv.DictReader(io.StringIO(raw.decode('utf-8'))):
        if r['UNIT_MEASURE'] != 'EUR' or r['FREQ'] != 'A':
            continue
        labels[r['COMMON_PRODUCT']] = r['Common products'].strip()
        try:
            series.setdefault(r['COMMON_PRODUCT'], {})[int(r['TIME_PERIOD'])] = float(r['OBS_VALUE'])
        except ValueError:
            pass                                                  # empty value of a year
except Exception as e:
    die(f'unexpected answer ({e})')

products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mapping = json.load(open(os.path.join(args.catalog, 'avg_lu.json'), encoding='utf-8'))['items']
rows, notes = [], []
for pid, (code, label, amount, unit) in mapping.items():
    pr = products.get(pid)
    if not pr or pr['unit'] != unit or amount <= 0:
        notes.append(f'{pid}: catalogue unit differs from mapping'); continue
    if labels.get(code) != label:
        notes.append(f'{pid}: label of {code} is "{labels.get(code)}", expected "{label}"'); continue
    pts = sorted((y, v) for y, v in series[code].items() if v > 0)
    if not pts:
        notes.append(f'{pid}: no value'); continue
    y, value = pts[-1]
    if (TODAY.year - y) * 12 + TODAY.month - 6 > args.max_age:
        notes.append(f'{pid}: newest value {y} too old'); continue
    hist = [v for _, v in pts[-6:-1]]
    if len(hist) >= 3 and not 0.5 * statistics.median(hist) <= value <= 2 * statistics.median(hist):
        notes.append(f'{pid}: {value} outside 0.5x..2x of the previous years ({statistics.median(hist)})'); continue
    rows.append([pid, 0, round(value / amount, 4), 1, f'{y}-06-01', 5])
if len(rows) < args.min_rows:
    die(f'only {len(rows)} prices (expected at least {args.min_rows}); the layout may have changed\n' + '\n'.join(notes))

doc = {'country': 'LU', 'currency': 'EUR', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'lu_statec_prix_produit', 'name': 'STATEC Luxembourg, LUSTAT, Average prices of certain products in June',
                    'url': 'https://lustat.statec.lu/vis?df[ds]=ds-release&df[id]=DSD_PRIX_PRODUIT%40DF_E5300&df[ag]=LU1',
                    'licence': 'CC0 1.0 (data.public.lu, licence cc-zero)',
                    'publisher': 'STATEC Institut national de la statistique et des etudes economiques du Grand-Duche de Luxembourg'}],
       'chains': [{'id': 'avg_lu', 'name': 'Luxembourg, national average (June)', 'type': 'national_average', 'source': 0}],
       'prices': rows}
os.makedirs(args.out, exist_ok=True)
tmp = os.path.join(args.out, 'LU.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'LU.part.json'))
print(f'LU: {len(rows)} average prices', file=sys.stderr)
for n in notes:
    print('skip', n, file=sys.stderr)
