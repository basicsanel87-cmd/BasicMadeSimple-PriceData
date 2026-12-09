#!/usr/bin/env python3
"""Hungary: current shelf prices of the big chains from the GVH price monitor.

Source : Gazdasági Versenyhivatal (Hungarian Competition Authority),
         Árfigyelő - daily product data download ("Napi termékadatok
         letöltése" on https://arfigyelo.gvh.hu). One XLSX with, per chain and
         article: category, unit, pack size, lowest and highest price and unit
         price over the chain's stores, and in how many stores it is sold.
         Chains are required by law to report these prices.
         Visitor terms (ÁFF, XII.4): the registered, non-archived data are
         public. We name the source and use no logos or pictures.
Output : <out>/HU_retail.part.json - chains of type "retailer", kind 3 rows
         (the lowest unit price the chain reported for the day; promotions are
         not reported separately, so there are no kind 4 rows).

Nothing is invented: only GVH categories that correspond to one catalogue
product are used, and only articles sold in a fair share of a chain's stores.
"""
import argparse, collections, datetime, email.utils, io, json, os, statistics, sys, urllib.request, zipfile
import xml.etree.ElementTree as ET
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pricelib import UA, lower_quartile, slug

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default='catalog')
ap.add_argument('--cache', default='work/hu_retail_cache')
ap.add_argument('--out', default='work/parts')
ap.add_argument('--today', default=None)
ap.add_argument('--file', default=None, help='use this XLSX instead of downloading')
ap.add_argument('--max-age', type=int, default=4)
ap.add_argument('--min-share', type=float, default=0.2, help='share of the chain\'s stores that must sell an article')
ap.add_argument('--min-products', type=int, default=10)
args = ap.parse_args()

TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
URL = 'https://cdnarfigyeloprodweu.azureedge.net/excel/arfigyelo_napi_termekadatok.xlsx'
products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json')))}
os.makedirs(args.out, exist_ok=True)

CATEGORY = {
    1: 'g_milk', 3: 'g_milk', 2: 'g_lowfatmilk', 4: 'g_lowfatmilk', 5: 'g_sourcream', 6: 'g_sourcream',
    7: 'g_yogurt', 9: 'g_quark', 12: 'g_butter', 14: 'g_eggs', 15: 'g_pork', 16: 'g_porkloin',
    17: 'g_wholechicken', 18: 'g_chicken', 19: 'g_chickenleg', 20: 'g_chickenwing', 21: 'g_turkey',
    23: 'g_wiener', 28: 'g_apple', 29: 'g_pear', 31: 'g_banana', 32: 'g_lemon', 33: 'g_orange',
    34: 'g_tomato', 35: 'g_pepper', 36: 'g_carrot', 40: 'g_onion', 41: 'g_potato',
    46: 'g_whitebread', 47: 'g_mixedbread', 48: 'g_bread', 49: 'g_ryebread', 50: 'g_pasta',
    51: 'g_sunfloweroil', 52: 'g_flour', 54: 'g_sugar', 58: 'g_biscuits', 61: 'g_orangejuice',
    67: 'g_water', 81: 'g_cookingcream', 82: 'g_cream', 85: 'g_porkmince', 86: 'g_beef',
    93: 'g_fish', 95: 'g_rice', 96: 'g_lentils', 97: 'g_broccoli', 101: 'g_coffee', 109: 'g_cheese',
    113: 'g_feta', 114: 'g_mozzarella', 120: 'g_oliveoil', 126: 'g_toiletpaper', 131: 'g_detergent',
    134: 'g_dishsoap', 139: 'g_soap', 141: 'g_shampoo', 145: 'g_toothpaste', 161: 'g_diapers',
    162: 'g_diapers',
}
UNIT = {'kg': 'kg', 'l': 'l', 'db': 'piece'}
NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'


def load():
    if args.file:
        return open(args.file, 'rb').read(), TODAY
    req = urllib.request.Request(URL, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=180) as r:
        raw = r.read(60_000_000)
        lm = r.headers.get('Last-Modified')
    day = email.utils.parsedate_to_datetime(lm).date() if lm else TODAY
    if args.cache:
        os.makedirs(args.cache, exist_ok=True)
        open(os.path.join(args.cache, 'napi.xlsx'), 'wb').write(raw)
    return raw, day


def num(x):
    try:
        return float(str(x).replace(',', '.'))
    except (TypeError, ValueError):
        return None


raw, day = load()
if (TODAY - day).days > args.max_age:
    sys.exit(f'HU retail: the GVH file is from {day}, too old - nothing written')
z = zipfile.ZipFile(io.BytesIO(raw))
strings = [''.join(t.text or '' for t in si.iter(NS + 't'))
           for si in ET.fromstring(z.read('xl/sharedStrings.xml')).findall(NS + 'si')]
sheet = ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
rows = []
for row in sheet.iter(NS + 'row'):
    d = {}
    for c in row.findall(NS + 'c'):
        v = c.find(NS + 'v')
        if v is None:
            continue
        col = ''.join(ch for ch in c.get('r') if ch.isalpha())
        d[col] = strings[int(v.text)] if c.get('t') == 's' else v.text
    rows.append(d)
head = rows[0] if rows else {}
if head.get('E') != 'Üzletlánc név' or head.get('J') != 'Minimum egységár' or head.get('C') != 'Kategória azonosító':
    sys.exit('HU retail: unexpected columns in the GVH file - nothing written')

data = collections.defaultdict(lambda: collections.defaultdict(list))   # chain -> pid -> unit prices
for d in rows[1:]:
    try:
        cat = int(d.get('C', ''))
    except ValueError:
        continue
    pid = CATEGORY.get(cat)
    if not pid or UNIT.get(d.get('F')) != products[pid]['unit']:
        continue
    up, sold, total = num(d.get('J')), num(d.get('M')), num(d.get('N'))
    if not up or up <= 0 or not sold or not total or sold / total < args.min_share:
        continue
    data[d.get('E', '').strip()][pid].append(up)

pooled = collections.defaultdict(list)
for ch in data.values():
    for pid, v in ch.items():
        pooled[pid] += v
med = {pid: statistics.median(v) for pid, v in pooled.items() if len(v) >= 3}

out_chains, prices = [], []
for name in sorted(data):
    rows_ = []
    for pid, v in data[name].items():
        if pid not in med:
            continue
        v = [x for x in v if 0.4 * med[pid] <= x <= 2.5 * med[pid]]
        if v:
            rows_.append((pid, lower_quartile(v), len(v)))
    if len(rows_) < args.min_products:
        continue
    cidx = len(out_chains)
    out_chains.append({'id': slug(name), 'name': name, 'type': 'retailer', 'source': 0})
    for pid, up, n in rows_:
        prices.append([pid, cidx, round(up, 2), n, day.isoformat(), 3])

doc = {'country': 'HU', 'currency': 'HUF', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'gvh_arfigyelo', 'name': 'Gazdasági Versenyhivatal – Árfigyelő, napi termékadatok',
                    'url': 'https://arfigyelo.gvh.hu', 'licence': 'public data (GVH ÁFF XII.4), source named',
                    'publisher': 'Gazdasági Versenyhivatal'}],
       'chains': out_chains, 'prices': prices}
json.dump(doc, open(os.path.join(args.out, 'HU_retail.part.json'), 'w'), ensure_ascii=False, separators=(',', ':'))
print(f'HU retail: file of {day}, {len(out_chains)} chains, {len(prices)} rows')
