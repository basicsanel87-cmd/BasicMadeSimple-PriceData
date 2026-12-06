#!/usr/bin/env python3
"""Saudi Arabia: national average prices of goods and services.

Source : General Authority for Statistics (GASTAT), "Average Prices of Goods and
         Services", monthly Excel tables (APGSTables-<Mon><Year>-AR-EN.xlsx), found
         on https://stats.gov.sa/en/statistics-tabs?tab=436312&category=121662
         (two requests per run: the list page, then the newest xlsx).
Licence: GASTAT Use Policy, clause 1.2.2 (https://stats.gov.sa/en/use-policy):
         the materials and data may be copied, reproduced, published,
         distributed, adapted, modified, translated, built upon and reused "for
         any purpose, including commercial use ... provided that GASTAT is
         acknowledged as the official source and any modifications are clearly
         indicated"; modified material must not be presented as official GASTAT
         statistics or imply endorsement (1.4.2). robots.txt does not exclude
         /documents/ or the list page.
Output : <out>/SA.part.json - one chain "avg_sa" of type "national_average",
         kind 5 rows (SAR per kg, per litre).

Nothing is invented: a row exists only where table 1 has a numeric average for the
item named in catalog/avg_sa.json, its unit text ("10 kg", "500 gm", "1.5 L",
"500 ml") converts to the catalogue unit, the value is at most 6 months old and it
is within 0.5x..2x of the previous month and 0.4x..2.5x of the same month a year
earlier (a unit change makes such jumps; those rows are dropped and logged).
The average is a statistic over many shops (often for one named brand), never the
price of a particular shop. newestDate is the first day of the table's month.
"""
import argparse, datetime, html, json, os, re, sys, urllib.request, urllib.parse, zipfile
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pricelib import UA

LIST_URL = 'https://stats.gov.sa/en/statistics-tabs?tab=436312&category=121662'
MONTHS = {m: i + 1 for i, m in enumerate('Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split())}
NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default=os.path.join(HERE, '..', 'catalog'))
ap.add_argument('--out', required=True)
ap.add_argument('--cache', default=None, help='folder where the downloaded xlsx is kept')
ap.add_argument('--xlsx', default=None, help='use this local xlsx instead of downloading (tests)')
ap.add_argument('--today', default=None)
ap.add_argument('--min-rows', type=int, default=15)
args = ap.parse_args()
TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()


def die(msg):
    print(f'build_sa: {msg}; nothing written', file=sys.stderr)
    sys.exit(1)


def get(url, limit):
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            raw = r.read(limit + 1)
    except Exception as e:
        die(f'download failed ({url[:80]}: {e})')
    if len(raw) > limit:
        die('download unexpectedly large')
    return raw


def newest_xlsx():
    page = html.unescape(get(LIST_URL, 3_000_000).decode('utf-8', 'replace'))
    best = None
    for m in re.finditer(r'''(?:https://stats\.gov\.sa)?(/documents/\d+/\d+/(APGS[^"'<>\s]*?)\.xlsx[^"'<>\s]*)''', page):
        d = re.search(r'([A-Z][a-z]{2})[a-z]*-?(\d{4})', m.group(2))
        if not d or d.group(1) not in MONTHS:
            continue
        key = (int(d.group(2)), MONTHS[d.group(1)])
        if best is None or key > best[0]:
            best = (key, 'https://stats.gov.sa' + m.group(1))
    if best is None:
        die('no APGS xlsx link found on the list page (layout changed?)')
    return best


if args.xlsx:
    raw, file_month = open(args.xlsx, 'rb').read(), None
else:
    file_month, url = newest_xlsx()
    raw = get(url, 8_000_000)
    if args.cache:
        os.makedirs(args.cache, exist_ok=True)
        open(os.path.join(args.cache, 'apgs.xlsx'), 'wb').write(raw)

# ------------------------------------------------------------------ xlsx (stdlib)
try:
    import io
    z = zipfile.ZipFile(io.BytesIO(raw))
    strings = [''.join(t.text or '' for t in si.iter(NS + 't')) for si in ET.fromstring(z.read('xl/sharedStrings.xml')).findall(NS + 'si')]
    wb = ET.fromstring(z.read('xl/workbook.xml'))
    rels = {r.get('Id'): r.get('Target') for r in ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))}
    rid = None
    for s in wb.iter(NS + 'sheet'):
        if s.get('name') == '1':
            rid = s.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id')
    target = rels[rid].lstrip('/')
    sheet = ET.fromstring(z.read(target if target.startswith('xl/') else 'xl/' + target))
except Exception as e:
    die(f'cannot read the workbook ({e})')

table = []
for row in sheet.iter(NS + 'row'):
    cells = {}
    for c in row.findall(NS + 'c'):
        v = c.find(NS + 'v')
        if v is None:
            continue
        cells[re.match(r'[A-Z]+', c.get('r')).group()] = strings[int(v.text)] if c.get('t') == 's' else v.text
    table.append(cells)

title = ' '.join(table[1].values()) if len(table) > 1 else ''
m = re.search(r'\b([A-Z][a-z]{2})\w*\s+(\d{4})\b', title)
if not m or m.group(1) not in MONTHS:
    die(f'cannot read the month from the table title "{title[:80]}"')
month = (int(m.group(2)), MONTHS[m.group(1)])
if file_month and file_month != month:
    die(f'file name says {file_month}, table says {month}')
if not any(r.get('I', '').strip() == 'Unit' and r.get('J', '').strip() == 'Items' for r in table[:8]):
    die('unexpected table header (columns Unit / Items not found)')
if (TODAY.year - month[0]) * 12 + TODAY.month - month[1] > 6:
    die(f'the newest table is for {month[0]}-{month[1]:02d}, older than 6 months')


def num(x):
    try:
        v = float(x)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def norm_name(s):
    return re.sub(r'\s+', ' ', s or '').strip().lower()


UNIT = re.compile(r'^(\d+(?:\.\d+)?)\s*(kg|gm|g|l|ml)$', re.I)
FACTOR = {'kg': ('kg', 1.0), 'gm': ('kg', 0.001), 'g': ('kg', 0.001), 'l': ('l', 1.0), 'ml': ('l', 0.001)}
by_name = {}
for r in table:
    if 'J' in r and num(r.get('D')):
        by_name.setdefault(norm_name(r['J']), r)

products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mapping = {k: v for k, v in json.load(open(os.path.join(args.catalog, 'avg_sa.json'), encoding='utf-8')).items() if not k.startswith('_')}
rows, notes = [], []
for pid, (label, unit) in mapping.items():
    pr = products.get(pid)
    r = by_name.get(norm_name(label))
    if not pr or pr['unit'] != unit:
        notes.append(f'{pid}: catalogue unit differs from mapping'); continue
    if r is None:
        notes.append(f'{pid}: item "{label.strip()}" not in the table (or no number)'); continue
    um = UNIT.match((r.get('I') or '').strip())
    if not um or FACTOR[um.group(2).lower()][0] != unit:
        notes.append(f'{pid}: unit text "{r.get("I")}" does not convert to {unit}'); continue
    amount = float(um.group(1)) * FACTOR[um.group(2).lower()][1]
    price, prev, year_ago = num(r['D']), num(r.get('E')), num(r.get('F'))
    if (prev and not 0.5 * prev <= price <= 2 * prev) or (year_ago and not 0.4 * year_ago <= price <= 2.5 * year_ago):
        notes.append(f'{pid}: {price} jumps against previous month {prev} / year ago {year_ago} (unit change?)'); continue
    rows.append([pid, 0, round(price / amount, 4), 1, f'{month[0]}-{month[1]:02d}-01', 5])
if len(rows) < args.min_rows:
    die(f'only {len(rows)} prices (expected at least {args.min_rows}); the table layout may have changed\n' + '\n'.join(notes))

doc = {'country': 'SA', 'currency': 'SAR', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'sa_gastat_apgs', 'name': 'General Authority for Statistics (GASTAT), Average Prices of Goods and Services',
                    'url': 'https://stats.gov.sa/en/statistics-tabs?tab=436312&category=121662',
                    'licence': 'GASTAT Use Policy, clause 1.2.2 (reuse incl. commercial, with acknowledgement and notice of changes)',
                    'publisher': 'General Authority for Statistics, Saudi Arabia'}],
       'chains': [{'id': 'avg_sa', 'name': 'Saudi Arabia, national average', 'type': 'national_average', 'source': 0}],
       'prices': rows}
os.makedirs(args.out, exist_ok=True)
tmp = os.path.join(args.out, 'SA.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'SA.part.json'))
print(f'SA: {len(rows)} average prices for {month[0]}-{month[1]:02d}', file=sys.stderr)
for n in notes:
    print('skip', n, file=sys.stderr)
