#!/usr/bin/env python3
"""Cyprus: monthly average prices of basic consumer goods, Consumer Protection Service.

Source : Υπηρεσία Προστασίας Καταναλωτή (Consumer Protection Service, Ministry of Energy, Commerce
         and Industry), "Παρατηρητήριο Βασικών Καταναλωτικών Αγαθών" (observatory of basic consumer
         goods), one PDF per month with the highest, the lowest and the weighted average price of
         about 250 branded items over the supermarkets observed:
         https://consumer.gov.cy/gr/παρατηρητήρια-τιμών/1-βασικά-καταναλωτικά-αγαθά
Licence: listed on the national open data portal as "Παρατηρητήρια Τιμών" under Creative Commons
         Attribution 4.0 (https://data.gov.cy/el/dataset/paratiritiria-timon).
Output : <out>/CY.part.json - one chain "avg_cy" of type "national_average" with kind 5 rows
         (EUR per kg, per litre or per piece), dated the first day of the month observed.

Nothing is invented: a row exists only for an item whose exact label is listed in catalog/avg_cy.json.
The weighted average is used, never the lowest price. When the previous month's PDF has the same item,
the new value must lie within 0.5x..2x of it (rejects on stderr). Several items of one product are
combined with the median. Text is read with pypdf (pip install --target <dir> pypdf; --pylib <dir>).
"""
import argparse, datetime, json, os, re, statistics, sys, unicodedata, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pricelib import UA

BASE = 'https://consumer.gov.cy/'
INDEX = 'gr/παρατηρητήρια-τιμών/1-βασικά-καταναλωτικά-αγαθά'
MONTHS = ['january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september',
          'october', 'november', 'december']

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default='catalog')
ap.add_argument('--cache', default='work/cy_cache')
ap.add_argument('--out', default='work/parts')
ap.add_argument('--pylib', default='work/pylib', help='folder pypdf was installed into')
ap.add_argument('--today', default=None)
ap.add_argument('--max-age', type=int, default=3, help='months')
ap.add_argument('--min-rows', type=int, default=15)
args = ap.parse_args()
TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.date.today()
sys.path.insert(0, os.path.abspath(args.pylib))
from pypdf import PdfReader  # noqa: E402


def die(msg):
    print('CY:', msg, file=sys.stderr)
    sys.exit(1)


def get(path):
    url = path if path.startswith('http') else BASE + urllib.parse.quote(path.lstrip('/'), safe='/%-_.')
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=60) as f:
        return f.read()


def key(label):
    t = unicodedata.normalize('NFD', label)
    t = ''.join(c for c in t if not unicodedata.combining(c))
    return re.sub(r'\s+', ' ', t).strip().upper()


# ------------------------------------------------------------- find the PDFs
index = get(INDEX).decode('utf-8', 'replace')
years = {}
for href in re.findall(r'href="([^"]+)"', index):
    h = urllib.parse.unquote(href)
    m = re.search(r'/(20\d\d)-παρατηρητήριο-βασικών-καταναλωτικών-αγαθών$', h)
    if m:
        years[int(m.group(1))] = h
pdfs = {}   # month index (year*12+m) -> url
for year in sorted(years, reverse=True)[:2]:
    page = get(years[year]).decode('utf-8', 'replace')
    for href in re.findall(r'href="([^"]+paratiritirio_([a-z]+)_(20\d\d)\.pdf)"', page):
        url, month, y = href
        if month in MONTHS:
            pdfs[int(y) * 12 + MONTHS.index(month)] = url
if not pdfs:
    die('no observatory PDF found (page layout changed?)')
newest = max(pdfs)
today_m = TODAY.year * 12 + TODAY.month - 1
if today_m - newest > args.max_age:
    die(f'newest observatory is {newest // 12}-{newest % 12 + 1:02d}, too old')


ROW = re.compile(r'^\d{1,3}\s+(.+?)\s+(\d+[.,]\d{2})\s+(\d+[.,]\d{2})\s+(\d+[.,]\d{2})\s*$')


def read(month):
    os.makedirs(args.cache, exist_ok=True)
    path = os.path.join(args.cache, f'cy_{month}.pdf')
    if not os.path.exists(path):
        data = get(pdfs[month])
        if not data.startswith(b'%PDF'):
            die(f'{pdfs[month]} is not a PDF')
        with open(path, 'wb') as f:
            f.write(data)
    values = {}
    for page in PdfReader(path).pages:
        for line in (page.extract_text() or '').splitlines():
            m = ROW.match(line.strip())
            if m:
                hi, lo, avg = (float(x.replace(',', '.')) for x in m.groups()[1:])
                if 0 < lo <= avg <= hi:
                    values[key(m.group(1))] = avg
    return values


cur = read(newest)
prev = read(max(m for m in pdfs if m < newest)) if any(m < newest for m in pdfs) else {}
if len(cur) < 50:
    die(f'only {len(cur)} items read from the PDF (layout changed?)')

mapping = json.load(open(os.path.join(args.catalog, 'avg_cy.json'), encoding='utf-8'))
products = {p['id'] for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
rows, notes = [], []
date = f'{newest // 12}-{newest % 12 + 1:02d}-01'
for pid, ents in mapping.items():
    if pid.startswith('_'):
        continue
    if pid not in products:
        notes.append(f'{pid}: not in the catalogue'); continue
    vals = []
    for label, amount in ents:
        k = key(label)
        if k not in cur:
            notes.append(f'{pid}: "{label}" not in this month\'s PDF'); continue
        if k in prev and not 0.5 * prev[k] <= cur[k] <= 2 * prev[k]:
            notes.append(f'{pid}: "{label}" {cur[k]} outside 0.5x..2x of last month ({prev[k]})'); continue
        vals.append(cur[k] / amount)
    if vals:
        rows.append([pid, 0, round(statistics.median(vals), 4), len(vals), date, 5])
if len(rows) < args.min_rows:
    die(f'only {len(rows)} prices (expected at least {args.min_rows})\n' + '\n'.join(notes))

doc = {'country': 'CY', 'currency': 'EUR', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'cy_cps_observatory',
                    'name': 'Consumer Protection Service of Cyprus, observatory of basic consumer goods (monthly)',
                    'url': BASE + urllib.parse.quote(INDEX, safe='/-'),
                    'licence': 'CC BY 4.0 (data.gov.cy, dataset "Παρατηρητήρια Τιμών")',
                    'publisher': 'Υπηρεσία Προστασίας Καταναλωτή, Υπουργείο Ενέργειας, Εμπορίου και Βιομηχανίας'}],
       'chains': [{'id': 'avg_cy', 'name': 'Cyprus, average of supermarkets', 'type': 'national_average', 'source': 0}],
       'prices': rows}
os.makedirs(args.out, exist_ok=True)
tmp = os.path.join(args.out, 'CY.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'CY.part.json'))
print(f'CY: {len(rows)} average prices of {date}', file=sys.stderr)
for n in notes:
    print('skip', n, file=sys.stderr)
