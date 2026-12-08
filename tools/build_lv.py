#!/usr/bin/env python3
"""Latvia: national average retail prices of selected commodities (monthly), Official Statistics Portal.

Source : Official Statistics Portal of Latvia (Centrala statistikas parvalde, CSP), table PCC010m
         "Average retail prices of selected commodity" (about 150 items, about 120 of them food and
         drink, EUR per stated pack, monthly since 2005). PxWeb API without key: a GET on the table URL
         returns the metadata, a POST with a JSON query returns the data (CSV, last 13 months):
         https://data.stat.gov.lv/api/v1/en/OSP_PUB/VEK/PC/PCC/PCC010m
Licence: the CSP API description (https://stat.gov.lv/en/api-un-kodu-vardnicas/api-v2) states
         "license": "https://creativecommons.org/share-your-work/public-domain/cc0/" for the API data
         (CC0 1.0, public domain dedication; the source is named anyway).
Output : <out>/LV.part.json - one chain "avg_lv" of type "national_average" with kind 5 rows
         (EUR per kg, per litre or per piece).

Nothing is invented: a row exists only where the CSV has a numeric value (".." or "..." / "…" mean no
value) for an item whose exact English label (including the pack) is listed in catalog/avg_lv.json, the
value is at most 4 months old and lies within 0.5x..2x of the median of the previous months (at least 3
needed; rejects on stderr). Several items of one product are combined with the median.
newestDate is the first day of the newest month of the values used.
"""
import argparse, csv, datetime, io, json, os, re, statistics, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pricelib import UA

URL = 'https://data.stat.gov.lv/api/v1/en/OSP_PUB/VEK/PC/PCC/PCC010m'
QUERY = {'query': [{'code': 'TIME', 'selection': {'filter': 'top', 'values': ['13']}}], 'response': {'format': 'csv'}}

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default=os.path.join(HERE, '..', 'catalog'))
ap.add_argument('--out', required=True)
ap.add_argument('--cache', default=None, help='folder where the downloaded CSV is kept')
ap.add_argument('--file', default=None, help='read this CSV instead of downloading (tests)')
ap.add_argument('--today', default=None)
ap.add_argument('--max-age', type=int, default=4, help='oldest accepted month, in months')
ap.add_argument('--min-rows', type=int, default=35)
args = ap.parse_args()
TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
TODAY_M = TODAY.year * 12 + TODAY.month - 1


def die(msg):
    print(f'build_lv: {msg}; nothing written', file=sys.stderr)
    sys.exit(1)


if args.file:
    raw = open(args.file, 'rb').read()
else:
    req = urllib.request.Request(URL, data=json.dumps(QUERY).encode(), method='POST',
                                 headers={'User-Agent': UA, 'Content-Type': 'application/json', 'Accept': 'text/csv,*/*'})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            raw = r.read(20_000_000)
    except Exception as e:
        die(f'download failed ({e})')
if args.cache:
    os.makedirs(args.cache, exist_ok=True)
    open(os.path.join(args.cache, 'PCC010m.csv'), 'wb').write(raw)

products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mapping = json.load(open(os.path.join(args.catalog, 'avg_lv.json'), encoding='utf-8'))['items']
norm = lambda s: re.sub(r'\s+', ' ', s).strip()
wanted = {norm(lab) for ents in mapping.values() for lab, _ in ents}
series, seen = {}, set()                        # item label -> {month index: value}
try:
    table = list(csv.reader(io.StringIO(raw.decode('utf-8-sig'))))
    months = []
    for h in table[0][1:]:
        m = re.fullmatch(r'(\d{4})M(\d{2})', h.strip())
        months.append(int(m.group(1)) * 12 + int(m.group(2)) - 1 if m else None)
    for r in table[1:]:
        if not r:
            continue
        lab = norm(r[0])
        seen.add(lab)
        if lab not in wanted:
            continue
        for mi, cell in zip(months, r[1:]):
            try:
                v = float(cell)
            except ValueError:
                continue                        # "…" = no value
            if mi is not None and v > 0:
                series.setdefault(lab, {})[mi] = v
except Exception as e:
    die(f'unexpected file ({e})')
if not seen or not any(months):
    die('the CSV has no item rows or no month columns')

rows, notes = [], []
for pid, ents in mapping.items():
    if pid not in products:
        notes.append(f'{pid}: not in the catalogue'); continue
    vals = []
    for lab, amount in ents:
        lab = norm(lab)
        ser = series.get(lab)
        if lab not in seen:
            notes.append(f'{pid}: item "{lab}" not in the file (renamed or pack changed?)'); continue
        if not ser or amount <= 0:
            notes.append(f'{pid}: "{lab}" has no value'); continue
        mi = max(ser)
        if TODAY_M - mi > args.max_age or TODAY_M - mi < -1:
            notes.append(f'{pid}: "{lab}" newest month too old'); continue
        hist = [ser[m] for m in sorted(ser) if mi - 12 <= m < mi]
        if len(hist) < 3:
            notes.append(f'{pid}: "{lab}" has too few earlier months to check'); continue
        med = statistics.median(hist)
        if not 0.5 * med <= ser[mi] <= 2 * med:
            notes.append(f'{pid}: "{lab}" {ser[mi]} outside 0.5x..2x of the previous months ({med})'); continue
        vals.append((ser[mi] / amount, mi))
    if not vals:
        continue
    newest = max(mi for _, mi in vals)
    rows.append([pid, 0, round(statistics.median(v for v, _ in vals), 4), 1, f'{newest // 12}-{newest % 12 + 1:02d}-01', 5])
if len(rows) < args.min_rows:
    die(f'only {len(rows)} prices (expected at least {args.min_rows}); the layout may have changed\n' + '\n'.join(notes))

doc = {'country': 'LV', 'currency': 'EUR', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'lv_csp_pcc010m', 'name': 'Official Statistics Portal of Latvia, table PCC010m, Average retail prices of selected commodity',
                    'url': 'https://data.stat.gov.lv/pxweb/en/OSP_PUB/START__VEK__PC__PCC/PCC010m/',
                    'licence': 'CC0 1.0 (CSP API terms, https://stat.gov.lv/en/api-un-kodu-vardnicas/api-v2)',
                    'publisher': 'Central Statistical Bureau of Latvia'}],
       'chains': [{'id': 'avg_lv', 'name': 'Latvia, national average', 'type': 'national_average', 'source': 0}],
       'prices': rows}
os.makedirs(args.out, exist_ok=True)
tmp = os.path.join(args.out, 'LV.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'LV.part.json'))
print(f'LV: {len(rows)} average prices', file=sys.stderr)
for n in notes:
    print('skip', n, file=sys.stderr)
