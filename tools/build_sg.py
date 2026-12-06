#!/usr/bin/env python3
"""Singapore: national average retail prices of selected consumer items.

Source : Singapore Department of Statistics (SingStat), Table Builder,
         "Average Retail Prices Of Selected Consumer Items, Monthly" (M213761,
         37 items, from January 2024 on the 2024-based CPI basket) and, only with
         --annual, "... Annual" (M213821, 89 items). Public API without key:
         https://tablebuilder.singstat.gov.sg/api/table/tabledata/M213761
Licence: Singapore Open Data Licence version 1.0 (https://data.gov.sg/open-data-licence):
         use, copy, distribute, modify and adapt "whether commercially or
         non-commercially"; a conspicuous notice with the source and a link to the
         licence is required. SingStat Terms of Use (https://www.singstat.gov.sg/terms-of-use)
         add: credit the source, do not suggest official endorsement.
Output : <out>/SG.part.json - one chain "avg_sg" of type "national_average"
         with kind 5 rows (SGD per kg, per litre or per piece).

Nothing is invented: a row exists only where the table has a value for the
exact row text listed in catalog/avg_sg.json, the quantity of that row converts to
the catalogue unit, the value is at most 6 months old (annual rows: 18 months)
and lies within 0.5x..2x of the median of the 12 previous months (log of rejects
on stderr). The average is a statistic over many shops, never a shop's price.
The table gives the month of each value; newestDate is the first day of that month.
"""
import argparse, datetime, json, os, statistics, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pricelib import UA

API = 'https://tablebuilder.singstat.gov.sg/api/table/tabledata/'
MONTHLY, ANNUAL = 'M213761', 'M213821'
MONTHS = {m: i + 1 for i, m in enumerate('Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split())}

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default=os.path.join(HERE, '..', 'catalog'))
ap.add_argument('--out', required=True)
ap.add_argument('--cache', default=None, help='folder where the downloaded JSON is kept')
ap.add_argument('--today', default=None)
ap.add_argument('--annual', action='store_true', help='also use annual-only items (second request)')
ap.add_argument('--min-rows', type=int, default=8)
args = ap.parse_args()
TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()


def die(msg):
    print(f'build_sg: {msg}; nothing written', file=sys.stderr)
    sys.exit(1)


def get(table):
    req = urllib.request.Request(API + table, headers={'User-Agent': UA, 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read(20_000_000)
    except Exception as e:
        die(f'download of {table} failed ({e})')
    if args.cache:
        os.makedirs(args.cache, exist_ok=True)
        open(os.path.join(args.cache, table + '.json'), 'wb').write(raw)
    try:
        doc = json.loads(raw)
        if doc.get('StatusCode') != 200 or not doc['Data']['row']:
            raise ValueError(doc.get('Message') or 'no rows')
    except Exception as e:
        die(f'unexpected answer for {table} ({e})')
    return doc['Data']


def series(data):
    """row text -> list of ((year, month or None), value), oldest first."""
    out = {}
    for row in data['row']:
        pts = []
        for c in row['columns']:
            k, v = c['key'].split(), c['value']
            try:
                val = float(v)
            except (TypeError, ValueError):
                continue
            try:
                key = (int(k[0]), MONTHS[k[1]] if len(k) > 1 else None)
            except (ValueError, KeyError):
                continue
            if val > 0:
                pts.append((key, val))
        out[row['rowText'].strip()] = sorted(pts)
    return out


def age(key, annual):
    y, m = key
    if annual:                                   # annual average: counts as December of that year
        return (TODAY.year - y) * 12 + TODAY.month - 12
    return (TODAY.year - y) * 12 + TODAY.month - m


products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mapping = json.load(open(os.path.join(args.catalog, 'avg_sg.json'), encoding='utf-8'))
rows, notes = [], []


def convert(entries, ser, annual, seen):
    max_age = 18 if annual else 6
    for pid, (label, amount, unit) in entries.items():
        pr = products.get(pid)
        if pid in seen:
            continue
        if not pr or pr['unit'] != unit or amount <= 0:
            notes.append(f'{pid}: catalogue unit differs from mapping'); continue
        pts = ser.get(label)
        if not pts:
            notes.append(f'{pid}: row "{label}" not in the table'); continue
        key, value = pts[-1]
        if age(key, annual) > max_age:
            notes.append(f'{pid}: newest value {key} too old'); continue
        hist = [v for _, v in pts[-13:-1]]
        if len(hist) >= 3 and not 0.5 * statistics.median(hist) <= value <= 2 * statistics.median(hist):
            notes.append(f'{pid}: {value} outside 0.5x..2x of the previous months ({statistics.median(hist)})'); continue
        date = f'{key[0]}-{key[1]:02d}-01' if key[1] else f'{key[0]}-12-31'
        rows.append([pid, 0, round(value / amount, 4), 1, date, 5])
        seen.add(pid)


seen = set()
mdata = get(MONTHLY)
convert(mapping['monthly'], series(mdata), False, seen)
if args.annual:
    convert(mapping['annual'], series(get(ANNUAL)), True, seen)
if len(rows) < args.min_rows:
    die(f'only {len(rows)} prices (expected at least {args.min_rows}); the table layout may have changed\n' + '\n'.join(notes))

doc = {'country': 'SG', 'currency': 'SGD', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'sg_singstat_arp', 'name': 'Singapore Department of Statistics, SingStat Table Builder, Average Retail Prices Of Selected Consumer Items',
                    'url': 'https://tablebuilder.singstat.gov.sg/table/TS/' + MONTHLY,
                    'licence': 'Singapore Open Data Licence version 1.0 (https://data.gov.sg/open-data-licence)',
                    'publisher': 'Singapore Department of Statistics'}],
       'chains': [{'id': 'avg_sg', 'name': 'Singapore, national average', 'type': 'national_average', 'source': 0}],
       'prices': rows}
os.makedirs(args.out, exist_ok=True)
tmp = os.path.join(args.out, 'SG.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'SG.part.json'))
print(f'SG: {len(rows)} average prices (table updated {mdata.get("dataLastUpdated")})', file=sys.stderr)
for n in notes:
    print('skip', n, file=sys.stderr)
