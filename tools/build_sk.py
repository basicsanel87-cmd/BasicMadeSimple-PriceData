#!/usr/bin/env python3
"""Slovakia: national average consumer prices of selected products (monthly), Statistical Office SR.

Source : Statistical Office of the Slovak Republic, STATdata, dataset sp1828ms
         "Average consumer prices of selected products - monthly (since 2023)" (about 190 items,
         about 100 of them foods, EUR per stated pack, monthly), open-data download without key
         (zip with one CSV, about 60 kB):
         https://statdata.statistics.sk/public/api/dc/opendata/cube/dataset/sp1828ms/download?lang=EN&type=CSV
Licence: the dataset's DCAT metadata (https://statdata.statistics.sk/public/api/dc/opendata/cube/dataset/sp1828ms)
         states dcterms:license ".../licence/CC_BY_4_0" = Creative Commons Attribution 4.0
         International (https://creativecommons.org/licenses/by/4.0/): commercial reuse allowed with
         attribution. Publisher: Statisticky urad Slovenskej republiky (data.gov.sk legal subject 00166197).
Output : <out>/SK.part.json - one chain "avg_sk" of type "national_average" with kind 5 rows
         (EUR per kg, per litre or per piece).

Nothing is invented: a row exists only where the CSV has a numeric value for an item whose exact English
name and unit text are listed in catalog/avg_sk.json (so a changed pack size is refused), the pack converts
to the catalogue unit, the value is at most 4 months old and lies within 0.5x..2x of the median of the 12
previous months (rejects on stderr). Several items of one product are combined with the median.
The CSV also lists future months with "." instead of a number; those are ignored.
newestDate is the first day of the newest month of the values used.
"""
import argparse, csv, datetime, io, json, os, statistics, sys, urllib.request, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pricelib import UA

URL = 'https://statdata.statistics.sk/public/api/dc/opendata/cube/dataset/sp1828ms/download?lang=EN&type=CSV'
MEMBER = 'sp1828ms_CSV_EN.csv'

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default=os.path.join(HERE, '..', 'catalog'))
ap.add_argument('--out', required=True)
ap.add_argument('--cache', default=None, help='folder where the downloaded zip is kept')
ap.add_argument('--today', default=None)
ap.add_argument('--max-age', type=int, default=4, help='oldest accepted month, in months')
ap.add_argument('--min-rows', type=int, default=40)
args = ap.parse_args()
TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
TODAY_M = TODAY.year * 12 + TODAY.month - 1


def die(msg):
    print(f'build_sk: {msg}; nothing written', file=sys.stderr)
    sys.exit(1)


req = urllib.request.Request(URL, headers={'User-Agent': UA, 'Accept': '*/*'})
try:
    with urllib.request.urlopen(req, timeout=90) as r:
        raw = r.read(30_000_000)
except Exception as e:
    die(f'download failed ({e})')
if args.cache:
    os.makedirs(args.cache, exist_ok=True)
    open(os.path.join(args.cache, 'sp1828ms_CSV_EN.zip'), 'wb').write(raw)

products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mapping = json.load(open(os.path.join(args.catalog, 'avg_sk.json'), encoding='utf-8'))['items']
wanted = {(lab, ul) for ents in mapping.values() for lab, ul, _ in ents}
series, seen = {}, set()                        # (item, unit text) -> {month index: value}
try:
    with zipfile.ZipFile(io.BytesIO(raw)) as z, z.open(MEMBER) as f:
        for r in csv.DictReader(io.TextIOWrapper(f, encoding='utf-8', newline='')):
            key = (r['e_coicop'].strip(), r['e_unit'].strip())
            seen.add(key)
            if key not in wanted:
                continue
            try:
                v = float(r['value'])
                mi = int(r['e_year']) * 12 + int(float(r['e_month_code'])) - 1
            except ValueError:
                continue                        # "." = no value yet
            if v > 0:
                series.setdefault(key, {})[mi] = v
except Exception as e:
    die(f'unexpected file ({e})')
if not seen:
    die('the CSV is empty')

rows, notes = [], []
for pid, ents in mapping.items():
    pr = products.get(pid)
    if not pr:
        notes.append(f'{pid}: not in the catalogue'); continue
    vals = []
    for lab, ul, amount in ents:
        ser = series.get((lab, ul))
        if (lab, ul) not in seen:
            notes.append(f'{pid}: item "{lab}" / "{ul}" not in the file (renamed or pack changed?)'); continue
        if not ser or amount <= 0:
            notes.append(f'{pid}: "{lab}" has no value'); continue
        mi = max(ser)
        if TODAY_M - mi > args.max_age or TODAY_M - mi < -1:
            notes.append(f'{pid}: "{lab}" newest month too old'); continue
        hist = [ser[m] for m in sorted(ser) if mi - 12 <= m < mi]
        if len(hist) >= 3 and not 0.5 * statistics.median(hist) <= ser[mi] <= 2 * statistics.median(hist):
            notes.append(f'{pid}: "{lab}" {ser[mi]} outside 0.5x..2x of the previous months ({statistics.median(hist)})'); continue
        vals.append((ser[mi] / amount, mi))
    if not vals:
        continue
    newest = max(mi for _, mi in vals)
    rows.append([pid, 0, round(statistics.median(v for v, _ in vals), 4), 1, f'{newest // 12}-{newest % 12 + 1:02d}-01', 5])
if len(rows) < args.min_rows:
    die(f'only {len(rows)} prices (expected at least {args.min_rows}); the layout may have changed\n' + '\n'.join(notes))

doc = {'country': 'SK', 'currency': 'EUR', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'sk_susr_sp1828ms', 'name': 'Statistical Office of the Slovak Republic, STATdata sp1828ms, Average consumer prices of selected products',
                    'url': 'https://statdata.statistics.sk/public/api/dc/opendata/cube/dataset/sp1828ms',
                    'licence': 'CC BY 4.0 (dcterms:license in the dataset metadata, https://creativecommons.org/licenses/by/4.0/)',
                    'publisher': 'Statistical Office of the Slovak Republic'}],
       'chains': [{'id': 'avg_sk', 'name': 'Slovakia, national average', 'type': 'national_average', 'source': 0}],
       'prices': rows}
os.makedirs(args.out, exist_ok=True)
tmp = os.path.join(args.out, 'SK.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'SK.part.json'))
print(f'SK: {len(rows)} average prices', file=sys.stderr)
for n in notes:
    print('skip', n, file=sys.stderr)
