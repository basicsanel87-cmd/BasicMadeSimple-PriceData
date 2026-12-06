#!/usr/bin/env python3
"""Hungary: annual average consumer prices of selected products, from KSH (Hungarian Central Statistical Office).

Source : KSH STADAT table 1.1.1.4 "Egyes termekek es szolgaltatasok eves fogyasztoi atlagara (nyers adatok) [Ft]"
         (about 170 products and services, 1995 to last year, HUF per kg / litre / piece / pack), CSV without key:
         https://www.ksh.hu/stadat_files/ara/hu/ara0004.csv   (35 kB, ISO-8859-2, ';' separated,
         thousands separated by a space, ".." = no value). Updated once a year (newest year appears in spring).
Licence: KSH Terms of Use (https://www.ksh.hu/copyright_eng): "HCSO uses standardised international licence
         Creative Commons Attribution 4.0 International (CC BY 4.0), according to which all of the content
         available on the Website - including tables, figures and infographics - can be copied, reproduced
         and redistributed without limitations." Condition (3.2): "Any content can only be used if HCSO is
         indicated as a source (Source: HCSO / ksh.hu)". The exception for data files queried on request
         from internal databases does not apply to this public STADAT table.
Output : <out>/HU.part.json - one chain "avg_hu" of type "national_average" with kind 5 rows
         (HUF per kg, per litre or per piece; annual average of the newest year).

Nothing is invented: a row exists only where the table has a number for the item code of catalog/avg_hu.json,
its name is exactly the listed one (so a changed pack size is refused), the pack converts to the catalogue
unit, the value is at most 18 months old (a year counts as 31 December of that year) and lies within 0.5x..2x
of the median of the previous 3 years (this drops typing errors in the table such as cocoa powder 2025;
rejects on stderr). Several items of one product are combined with the median. It is a yearly average
over all shops and months, not a current shelf price; newestDate is YYYY-12-31.
"""
import argparse, csv, datetime, io, json, os, statistics, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pricelib import UA

URL = 'https://www.ksh.hu/stadat_files/ara/hu/ara0004.csv'

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default=os.path.join(HERE, '..', 'catalog'))
ap.add_argument('--out', required=True)
ap.add_argument('--cache', default=None, help='folder where the downloaded CSV is kept')
ap.add_argument('--today', default=None)
ap.add_argument('--max-age', type=int, default=18, help='oldest accepted value, in months')
ap.add_argument('--min-rows', type=int, default=25)
args = ap.parse_args()
TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()


def die(msg):
    print(f'build_hu: {msg}; nothing written', file=sys.stderr)
    sys.exit(1)


req = urllib.request.Request(URL, headers={'User-Agent': UA, 'Accept': 'text/csv,*/*'})
try:
    with urllib.request.urlopen(req, timeout=90) as r:
        raw = r.read(5_000_000)
except Exception as e:
    die(f'download failed ({e})')
if args.cache:
    os.makedirs(args.cache, exist_ok=True)
    open(os.path.join(args.cache, 'ara0004.csv'), 'wb').write(raw)

names, series = {}, {}
try:
    rd = list(csv.reader(io.StringIO(raw.decode('iso-8859-2'), newline=''), delimiter=';'))
    header = next(r for r in rd if r and r[0].strip() == 'Kódszám')
    years = [int(y) for y in header[2:] if y.strip().isdigit()]
    for r in rd:
        if len(r) < 3 or not r[0].strip().isdigit():
            continue
        names[r[0].strip()] = r[1].strip()
        pts = {}
        for y, cell in zip(years, r[2:]):
            c = cell.replace('\xa0', '').replace(' ', '')
            try:
                if c and c != '..' and float(c.replace(',', '.')) > 0:
                    pts[y] = float(c.replace(',', '.'))
            except ValueError:
                pass
        series[r[0].strip()] = pts
    if not years or len(series) < 50:
        raise ValueError('table layout changed')
except Exception as e:
    die(f'unexpected file ({e})')

products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mapping = json.load(open(os.path.join(args.catalog, 'avg_hu.json'), encoding='utf-8'))['items']
rows, notes = [], []
for pid, ents in mapping.items():
    pr = products.get(pid)
    if not pr:
        notes.append(f'{pid}: not in the catalogue'); continue
    vals = []
    for code, name, amount in ents:
        if names.get(code) != name:
            notes.append(f'{pid}: item {code} is "{names.get(code)}", expected "{name}"'); continue
        pts = series[code]
        if not pts or amount <= 0:
            notes.append(f'{pid}: {code} has no value'); continue
        y = max(pts)
        if (TODAY.year - y) * 12 + TODAY.month - 12 > args.max_age:
            notes.append(f'{pid}: {code} newest year {y} too old'); continue
        hist = [pts[k] for k in sorted(pts) if y - 3 <= k < y]
        if len(hist) >= 2 and not 0.5 * statistics.median(hist) <= pts[y] <= 2 * statistics.median(hist):
            notes.append(f'{pid}: {code} {pts[y]} outside 0.5x..2x of the previous years ({statistics.median(hist)})'); continue
        vals.append((pts[y] / amount, y))
    if vals:
        rows.append([pid, 0, round(statistics.median(v for v, _ in vals), 2), 1, f'{max(y for _, y in vals)}-12-31', 5])
if len(rows) < args.min_rows:
    die(f'only {len(rows)} prices (expected at least {args.min_rows}); the layout may have changed\n' + '\n'.join(notes))

doc = {'country': 'HU', 'currency': 'HUF', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'hu_ksh_stadat_ara0004', 'name': 'KSH (Hungarian Central Statistical Office), STADAT 1.1.1.4 annual average consumer prices of selected products',
                    'url': 'https://www.ksh.hu/stadat_files/ara/hu/ara0004.html',
                    'licence': 'CC BY 4.0 per KSH Terms of Use, source "HCSO / ksh.hu" (https://www.ksh.hu/copyright_eng)',
                    'publisher': 'Hungarian Central Statistical Office (KSH)'}],
       'chains': [{'id': 'avg_hu', 'name': 'Hungary, national annual average', 'type': 'national_average', 'source': 0}],
       'prices': rows}
os.makedirs(args.out, exist_ok=True)
tmp = os.path.join(args.out, 'HU.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'HU.part.json'))
print(f'HU: {len(rows)} average prices', file=sys.stderr)
for n in notes:
    print('skip', n, file=sys.stderr)
