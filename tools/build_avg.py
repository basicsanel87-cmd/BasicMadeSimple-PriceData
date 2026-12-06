#!/usr/bin/env python3
"""National average retail prices of Canada and the United States.

Canada : Statistics Canada, table 18-10-0245-01 "Monthly average retail prices
         for selected products" (Statistics Canada Open Licence; commercial use
         with attribution).
USA    : U.S. Bureau of Labor Statistics, Average Price Data (series APU0000...,
         U.S. city average; public domain), read through the public API.
Ireland: Central Statistics Office, table CPM12 "National Average Price" (CC BY 4.0).
New Zealand: Stats NZ, Food Price Index selected monthly weighted average prices
         (CC BY 4.0).
Output : <out>/CA.part.json and <out>/US.part.json with one chain of type
         "national_average" and kind 5 rows (price per kg, per litre or per piece).

These are statistical averages over many shops. They are never the price of a
particular shop and the app shows them separately from retailer prices.
"""
import argparse, csv, datetime, io, json, os, re, sys, urllib.request, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default='catalog')
ap.add_argument('--out', default='work/parts')
ap.add_argument('--cache', default='work/avg_cache')
ap.add_argument('--today', default=None)
ap.add_argument('--only', default='CA,US,IE,NZ')
args = ap.parse_args()
TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
UA = 'BasicMadeSimple-PriceData/1.0 (+https://github.com/basicsanel87-cmd/BasicMadeSimple-PriceData)'
os.makedirs(args.out, exist_ok=True)
os.makedirs(args.cache, exist_ok=True)
products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}


def get(url, data=None, headers=None, tries=3):
    h = {'User-Agent': UA}
    h.update(headers or {})
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=h)
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except Exception as e:
            if i == tries - 1:
                raise
            import time; time.sleep(3 * (i + 1))


def write(cc, currency, sources, chain, rows):
    doc = {'country': cc, 'currency': currency, 'generated': TODAY.isoformat(), 'sources': sources,
           'chains': [chain], 'prices': rows}
    with open(os.path.join(args.out, f'{cc}.part.json'), 'w', encoding='utf-8') as f:
        json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
    print(f'{cc}: {len(rows)} average prices')


# ---------------------------------------------------------------- Canada
UNITS = {'kilogram': ('kg', 1.0), 'kilograms': ('kg', 1.0), 'gram': ('kg', 0.001), 'grams': ('kg', 0.001),
         'litre': ('l', 1.0), 'litres': ('l', 1.0), 'millilitre': ('l', 0.001), 'millilitres': ('l', 0.001)}


def label_size(label):
    """('kg'|'l'|'piece', amount in that unit) from a Statistics Canada product label."""
    t = label.strip().lower()
    if t.endswith(', unit'):
        return 'piece', 1.0
    if t.endswith('1 dozen'):
        return 'piece', 12.0
    if t.endswith('per kilogram'):
        return 'kg', 1.0
    m = re.search(r'(\d+(?:\.\d+)?)\s+(kilograms?|grams?|litres?|millilitres?)\s*$', t)
    if m:
        u, f = UNITS[m.group(2)]
        return u, float(m.group(1)) * f
    return None


def canada():
    mapping = json.load(open(os.path.join(args.catalog, 'avg_ca.json'), encoding='utf-8'))
    raw = get('https://www150.statcan.gc.ca/n1/tbl/csv/18100245-eng.zip')
    z = zipfile.ZipFile(io.BytesIO(raw))
    rows = csv.DictReader(io.TextIOWrapper(z.open('18100245.csv'), encoding='utf-8-sig'))
    newest = {}
    for r in rows:
        if r['GEO'] != 'Canada' or not r['VALUE']:
            continue
        key = r['Products'].strip()
        if key not in newest or r['REF_DATE'] > newest[key][0]:
            newest[key] = (r['REF_DATE'], float(r['VALUE']))
    out = []
    for pid, label in mapping.items():
        pr = products.get(pid)
        if not pr or label not in newest:
            continue
        size = label_size(label)
        if not size or size[0] != pr['unit']:
            print('skip', pid, label, size, pr['unit'], file=sys.stderr); continue
        month, value = newest[label]
        y, m = int(month[:4]), int(month[5:7])
        if (TODAY.year - y) * 12 + TODAY.month - m > 6:
            continue                                   # not current any more
        out.append([pid, 0, round(value / size[1], 4), 1, f'{month}-01', 5])
    src = [{'id': 'ca_statcan_18100245', 'name': 'Statistics Canada, Table 18-10-0245-01, Monthly average retail prices for selected products',
            'url': 'https://doi.org/10.25318/1810024501-eng', 'licence': 'Statistics Canada Open Licence',
            'publisher': 'Statistics Canada'}]
    write('CA', 'CAD', src, {'id': 'avg_ca', 'name': 'Canada, national average', 'type': 'national_average', 'source': 0}, out)


# ---------------------------------------------------------------- USA
def usa():
    mapping = json.load(open(os.path.join(args.catalog, 'avg_us.json')))
    series = {}
    for pid, (code, size, unit) in mapping.items():
        if products.get(pid, {}).get('unit') != unit:
            print('skip', pid, unit, file=sys.stderr); continue
        series.setdefault(f'APU0000{code}', []).append((pid, size))
    ids = sorted(series)
    values = {}
    for i in range(0, len(ids), 25):                   # the keyless API takes 25 series per request
        body = json.dumps({'seriesid': ids[i:i + 25], 'startyear': str(TODAY.year - 1), 'endyear': str(TODAY.year)}).encode()
        d = json.loads(get('https://api.bls.gov/publicAPI/v1/timeseries/data/', body, {'Content-Type': 'application/json'}))
        if d.get('status') != 'REQUEST_SUCCEEDED':
            raise SystemExit(f'BLS API: {d.get("message")}')
        for s in d['Results']['series']:
            for p in s['data']:                        # newest first
                if re.fullmatch(r'M(0[1-9]|1[0-2])', p['period']) and p['value'] not in ('', '-'):
                    values[s['seriesID']] = (int(p['year']), int(p['period'][1:]), float(p['value']))
                    break
    out = []
    for sid, entries in series.items():
        if sid not in values:
            continue
        y, m, v = values[sid]
        if (TODAY.year - y) * 12 + TODAY.month - m > 6:
            continue
        for pid, size in entries:
            out.append([pid, 0, round(v / size, 4), 1, f'{y}-{m:02d}-01', 5])
    src = [{'id': 'us_bls_ap', 'name': 'U.S. Bureau of Labor Statistics, Average Price Data (U.S. city average)',
            'url': 'https://www.bls.gov/data/', 'licence': 'Public domain (U.S. Government work)',
            'publisher': 'U.S. Bureau of Labor Statistics'}]
    write('US', 'USD', src, {'id': 'avg_us', 'name': 'United States, national average', 'type': 'national_average', 'source': 0}, out)


# ---------------------------------------------------------------- Ireland
def ireland():
    mapping = json.load(open(os.path.join(args.catalog, 'avg_ie.json'), encoding='utf-8'))
    raw = get('https://ws.cso.ie/public/api.restful/PxStat.Data.Cube_API.ReadDataset/CPM12/CSV/1.0/en').decode('utf-8-sig')
    newest = {}
    for r in csv.DictReader(io.StringIO(raw)):
        if not r['VALUE']:
            continue
        try:
            t = datetime.datetime.strptime(r['Month'], '%Y %B')
        except ValueError:
            continue
        key = r['Consumer Item'].strip()
        if key not in newest or t > newest[key][0]:
            newest[key] = (t, float(r['VALUE']))
    out = []
    for pid, (label, amount, unit) in mapping.items():
        pr = products.get(pid)
        if not pr or pr['unit'] != unit or label not in newest:
            if pr and label in newest:
                print('skip', pid, unit, file=sys.stderr)
            continue
        t, value = newest[label]
        if (TODAY.year - t.year) * 12 + TODAY.month - t.month > 6:
            continue
        out.append([pid, 0, round(value / amount, 4), 1, f'{t.year}-{t.month:02d}-01', 5])
    src = [{'id': 'ie_cso_cpm12', 'name': 'Central Statistics Office Ireland, CPM12 National Average Price',
            'url': 'https://data.cso.ie/table/CPM12', 'licence': 'Creative Commons Attribution 4.0 (CC BY 4.0)',
            'publisher': 'Central Statistics Office, Ireland'}]
    write('IE', 'EUR', src, {'id': 'avg_ie', 'name': 'Ireland, national average', 'type': 'national_average', 'source': 0}, out)


# ---------------------------------------------------------------- New Zealand
def new_zealand():
    mapping = json.load(open(os.path.join(args.catalog, 'avg_nz.json'), encoding='utf-8'))
    page = get('https://www.stats.govt.nz/large-datasets/csv-files-for-download/').decode('utf-8', 'replace').replace('\\/', '/')
    found = {}
    for m in re.finditer(r'(Selected-price-indexes/Selected-price-indexes-([A-Za-z]+)-(\d{4})/Download-data/selected-price-indexes-[a-z]+-\d{4}\.csv)', page):
        try:
            found[datetime.datetime.strptime(f'{m.group(2)} {m.group(3)}', '%B %Y')] = m.group(1)
        except ValueError:
            pass
    if not found:
        raise RuntimeError('no Stats NZ selected price indexes file found')
    path = found[max(found)]
    raw = get('https://www.stats.govt.nz/assets/Uploads/' + path).decode('utf-8-sig')
    newest = {}
    for r in csv.DictReader(io.StringIO(raw)):
        if 'Weighted Average Prices' not in r['Group'] or r['Data_value'] in ('', 'NA'):
            continue
        key = r['Series_title_1'].strip()
        if key not in newest or r['Period'] > newest[key][0]:
            newest[key] = (r['Period'], float(r['Data_value']))
    out = []
    for pid, (label, amount, unit) in mapping.items():
        pr = products.get(pid)
        if not pr or pr['unit'] != unit or label not in newest:
            continue
        period, value = newest[label]
        y, m = int(period[:4]), int(period[5:7])
        if (TODAY.year - y) * 12 + TODAY.month - m > 6:
            continue
        out.append([pid, 0, round(value / amount, 4), 1, f'{y}-{m:02d}-01', 5])
    src = [{'id': 'nz_statsnz_fpi', 'name': 'Stats NZ, Food Price Index selected monthly weighted average prices',
            'url': 'https://www.stats.govt.nz/large-datasets/csv-files-for-download/',
            'licence': 'Creative Commons Attribution 4.0 International (CC BY 4.0)',
            'publisher': 'Stats NZ'}]
    write('NZ', 'NZD', src, {'id': 'avg_nz', 'name': 'New Zealand, national average', 'type': 'national_average', 'source': 0}, out)


for cc in args.only.split(','):
    try:
        {'CA': canada, 'US': usa, 'IE': ireland, 'NZ': new_zealand}[cc.strip()]()
    except Exception as e:
        print(f'{cc}: failed: {e}', file=sys.stderr)
