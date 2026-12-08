#!/usr/bin/env python3
"""Czech Republic: national average consumer prices of selected goods (monthly), Czech Statistical Office.

Source : Czech Statistical Office (CZSO), DataStat selection CEN0101NT01 "Prumerne spotrebitelske ceny
         vybranych druhu zbozi" (average consumer prices of selected goods; 86 items, CZK per stated pack,
         monthly, from retail-chain scanner data since January 2026). Keyless CSV download (about 100 kB,
         the last 13 months):
         https://data.csu.gov.cz/api/dotaz/v1/data/vybery/CEN0101NT01?format=CSV
         Metadata: https://data.csu.gov.cz/api/katalog/v1/vybery/CEN0101NT01
Licence: CZSO terms of use (https://csu.gov.cz/podminky_pro_vyuzivani_a_dalsi_zverejnovani_statistickych_udaju_csu):
         statistical data are licensed under Creative Commons Attribution 4.0 International
         (https://creativecommons.org/licenses/by/4.0/): commercial reuse allowed with attribution.
Output : <out>/CZ.part.json - one chain "avg_cz" of type "national_average" with kind 5 rows
         (CZK per kg, per litre or per piece).

Nothing is invented: a row exists only where the CSV has a numeric value for an item whose exact Czech
label (including the pack in brackets) is listed in catalog/avg_cz.json (so a changed pack size is
refused), the value is at most 4 months old and lies within 0.5x..2x of the median of the previous
months (at least 3 needed; rejects on stderr). Several items of one product are combined with the median.
newestDate is the first day of the newest month of the values used.
"""
import argparse, csv, datetime, io, json, os, statistics, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pricelib import UA

URL = 'https://data.csu.gov.cz/api/dotaz/v1/data/vybery/CEN0101NT01?format=CSV'
MONTHS = ['leden', 'únor', 'březen', 'duben', 'květen', 'červen', 'červenec', 'srpen', 'září', 'říjen',
          'listopad', 'prosinec']

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default=os.path.join(HERE, '..', 'catalog'))
ap.add_argument('--out', required=True)
ap.add_argument('--cache', default=None, help='folder where the downloaded CSV is kept')
ap.add_argument('--file', default=None, help='read this CSV instead of downloading (tests)')
ap.add_argument('--today', default=None)
ap.add_argument('--max-age', type=int, default=4, help='oldest accepted month, in months')
ap.add_argument('--min-rows', type=int, default=30)
args = ap.parse_args()
TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
TODAY_M = TODAY.year * 12 + TODAY.month - 1


def die(msg):
    print(f'build_cz: {msg}; nothing written', file=sys.stderr)
    sys.exit(1)


if args.file:
    raw = open(args.file, 'rb').read()
else:
    req = urllib.request.Request(URL, headers={'User-Agent': UA, 'Accept': 'text/csv,*/*'})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            raw = r.read(20_000_000)
    except Exception as e:
        die(f'download failed ({e})')
if args.cache:
    os.makedirs(args.cache, exist_ok=True)
    open(os.path.join(args.cache, 'CEN0101NT01.csv'), 'wb').write(raw)


def month_index(text):
    parts = text.strip().split()
    if len(parts) != 2 or parts[0] not in MONTHS:
        raise ValueError(text)
    return int(parts[1]) * 12 + MONTHS.index(parts[0])


products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mapping = json.load(open(os.path.join(args.catalog, 'avg_cz.json'), encoding='utf-8'))['items']
wanted = {lab for ents in mapping.values() for lab, _ in ents}
series, seen = {}, set()                        # item label -> {month index: value}
try:
    for r in csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))):
        if r['Území'].strip() != 'Česko' or r['MJ_SYMBOL'].strip() != 'Kč':
            continue
        lab = r['Druh zboží'].strip()
        seen.add(lab)
        if lab not in wanted:
            continue
        try:
            v = float(r['Hodnota'])
            mi = month_index(r['Měsíce'])
        except ValueError:
            continue
        if v > 0:
            series.setdefault(lab, {})[mi] = v
except Exception as e:
    die(f'unexpected file ({e})')
if not seen:
    die('the CSV has no national CZK rows')

rows, notes = [], []
for pid, ents in mapping.items():
    if pid not in products:
        notes.append(f'{pid}: not in the catalogue'); continue
    vals = []
    for lab, amount in ents:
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

doc = {'country': 'CZ', 'currency': 'CZK', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'cz_czso_cen0101nt01', 'name': 'Czech Statistical Office, DataStat CEN0101NT01, Average consumer prices of selected goods',
                    'url': 'https://data.csu.gov.cz/api/katalog/v1/vybery/CEN0101NT01',
                    'licence': 'CC BY 4.0 (CZSO terms of use, https://creativecommons.org/licenses/by/4.0/)',
                    'publisher': 'Czech Statistical Office (Cesky statisticky urad)'}],
       'chains': [{'id': 'avg_cz', 'name': 'Czech Republic, national average', 'type': 'national_average', 'source': 0}],
       'prices': rows}
os.makedirs(args.out, exist_ok=True)
tmp = os.path.join(args.out, 'CZ.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'CZ.part.json'))
print(f'CZ: {len(rows)} average prices', file=sys.stderr)
for n in notes:
    print('skip', n, file=sys.stderr)
