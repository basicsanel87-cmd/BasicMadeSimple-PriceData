#!/usr/bin/env python3
"""Switzerland: national average retail prices from two federal open-data sources.

Source 1: Federal Office for Agriculture (BLW), "Marktzahlen ... Monatliche Konsumentenpreise"
          (cubes MilkDairyProducts, BreadCerealsFlourBakedGoods, Oilseeds, FruitsVegetablesPotatoes,
          each "Consumption_Price_Month", value chain "Ab Detailhandel", region "Schweiz"),
          linked data on LINDAS, read with one SPARQL POST (no key):
          https://lindas.admin.ch/query   (graph https://lindas.admin.ch/foag/agricultural-market-data)
          Terms of use (opendata.swiss, listed on every one of these datasets):
          https://opendata.swiss/terms-of-use#terms_by = "Freie Nutzung. Quellenangabe ist Pflicht.
          Sie duerfen diesen Datensatz fuer kommerzielle Zwecke nutzen. Eine Quellenangabe ist Pflicht
          (Autor, Titel und Link zum Datensatz)."
Source 2: Federal Statistical Office (BFS), "LIK, ausgewaehlte Durchschnittspreise aktueller Monat"
          (xlsx, average CHF prices of selected survey positions of the consumer price index, about
          20 foods; published about the 2nd of each month). The file id changes with every release, so
          the link is read from https://statistik.admin.ch/de/konsumentenpreise (one page request).
          Terms (https://www.bfs.admin.ch/de/nutzungsbedingungen): "Freie Nutzung. Quellenangabe ist
          Pflicht. OPEN BY ... Sie duerfen diesen Datensatz fuer kommerzielle Zwecke nutzen."
          The BFS itself notes that these are a by-product of the index survey and say nothing about
          price development; they are used here only as a level of the current price.
Output  : <out>/CH.part.json - one chain "avg_ch" of type "national_average" with kind 5 rows
          (CHF per kg, per litre or per piece; median of the listed values of a product).

Nothing is invented: a value counts only if its exact BFS article name or BLW (product, production
system) pair is listed in catalog/avg_ch.json, its pack/unit converts to the catalogue unit, it is at
most 2 months (BFS) or 3 months (BLW) old and, for BLW, within 0.5x..2x of the median of the previous
12 months of the same series (rejects are logged on stderr). A BFS page or file that cannot be read
only drops the BFS values; the build fails when fewer than --min-rows prices remain. newestDate is the
first day of the newest month among the values of a product.
"""
import argparse, csv, datetime, io, json, os, re, statistics, sys, urllib.parse, urllib.request, zipfile
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pricelib import UA

PAGE = 'https://statistik.admin.ch/de/konsumentenpreise'
SPARQL = 'https://lindas.admin.ch/query'
CUBES = ['MilkDairyProducts', 'BreadCerealsFlourBakedGoods', 'Oilseeds', 'FruitsVegetablesPotatoes']
NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
BLW_UNIT = {'kg': 'kg', 'Liter': 'l', 'Stück': 'piece'}
BFS_FACTOR = {'kg': ('kg', 1.0), 'gr': ('kg', 0.001), 'l': ('l', 1.0), 'dl': ('l', 0.1), 'Stk': ('piece', 1.0)}

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default=os.path.join(HERE, '..', 'catalog'))
ap.add_argument('--out', required=True)
ap.add_argument('--cache', default=None, help='folder where the downloaded files are kept')
ap.add_argument('--today', default=None)
ap.add_argument('--min-rows', type=int, default=30)
args = ap.parse_args()
TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
TODAY_M = TODAY.year * 12 + TODAY.month - 1


def die(msg):
    print(f'build_ch: {msg}; nothing written', file=sys.stderr)
    sys.exit(1)


def keep(name, raw):
    if args.cache:
        os.makedirs(args.cache, exist_ok=True)
        open(os.path.join(args.cache, name), 'wb').write(raw)


def request(url, data=None, accept='*/*', limit=30_000_000):
    req = urllib.request.Request(url, data=data, headers={'User-Agent': UA, 'Accept': accept})
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.read(limit)


notes = []

# ---------------------------------------------------------------- BLW (SPARQL)
since = TODAY_M - 14
since_key = f'{since // 12}-{since % 12 + 1:02d}'
cube_values = ' '.join(f'<https://agriculture.ld.admin.ch/foag/cube/{c}/Consumption_Price_Month>' for c in CUBES)
QUERY = f"""PREFIX cube: <https://cube.link/>
PREFIX d: <https://agriculture.ld.admin.ch/foag/dimension/>
PREFIX schema: <http://schema.org/>
SELECT ?date ?prod ?unit ?vcd ?ps ?price WHERE {{
 VALUES ?cube {{ {cube_values} }}
 ?cube cube:observationSet/cube:observation ?o .
 ?o d:date ?date ; d:product ?p ; d:unit ?u ; d:value-chain-detail ?v ; d:sales-region ?r ; d:production-system ?psy ; <https://agriculture.ld.admin.ch/foag/measure/price> ?price .
 FILTER(STR(?date) >= "https://ld.admin.ch/time/month/{since_key}")
 ?p schema:name ?prod . FILTER(LANG(?prod)="de")
 ?r schema:name "Schweiz"@de .
 ?u schema:name ?unit . FILTER(LANG(?unit)="de")
 ?v schema:name ?vcd . FILTER(LANG(?vcd)="de")
 ?psy schema:name ?ps . FILTER(LANG(?ps)="de")
}}"""
blw = {}          # (prod, ps, unit) -> {month_index: price or None when ambiguous}
try:
    raw = request(SPARQL, urllib.parse.urlencode({'query': QUERY}).encode(), 'text/csv')
    keep('blw.csv', raw)
    for r in csv.DictReader(io.StringIO(raw.decode('utf-8'))):
        m = re.search(r'/month/(\d{4})-(\d{2})$', r['date'])
        if not m or r['vcd'] != 'Ab Detailhandel':
            continue
        try:
            price = float(r['price'])
        except ValueError:
            continue
        ser = blw.setdefault((r['prod'].strip(), r['ps'].strip(), r['unit'].strip()), {})
        mi = int(m.group(1)) * 12 + int(m.group(2)) - 1
        ser[mi] = price if mi not in ser or ser[mi] == price else None
except Exception as e:
    notes.append(f'BLW SPARQL failed ({e})')

# ---------------------------------------------------------------- BFS (xlsx)
bfs, bfs_month = {}, None
try:
    page = request(PAGE, accept='text/html').decode('utf-8', 'replace')
    i = page.find('ausgewählte Durchschnittspreise aktueller Monat')
    m = re.search(r'dam-api\.bfs\.admin\.ch/hub/api/dam/assets/(\d+)/master', page[i:i + 20000]) if i >= 0 else None
    if not m:
        raise ValueError('download link not found on the BFS page')
    xl = request('https://' + m.group(0))
    keep('bfs.xlsx', xl)
    z = zipfile.ZipFile(io.BytesIO(xl))
    sst = [''.join(t.text or '' for t in si.iter('{%s}t' % NS['m'])) for si in ET.fromstring(z.read('xl/sharedStrings.xml')).findall('m:si', NS)]
    sheet = ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
    for row in sheet.iter('{%s}row' % NS['m']):
        cells = {}
        for c in row.findall('m:c', NS):
            v = c.find('m:v', NS)
            if v is not None and v.text is not None:
                cells[re.match(r'[A-Z]+', c.get('r')).group(0)] = sst[int(v.text)] if c.get('t') == 's' else v.text
        if row.get('r') == '4' and 'A' in cells:                     # Excel date serial of the survey month
            d = datetime.date(1899, 12, 30) + datetime.timedelta(days=int(float(cells['A'])))
            bfs_month = d.year * 12 + d.month - 1
        if {'A', 'B', 'C', 'D'} <= cells.keys():
            try:
                bfs[cells['A'].strip()] = (float(cells['B']), cells['C'].strip(), float(cells['D']))
            except ValueError:
                pass
    if bfs_month is None or not bfs:
        raise ValueError('unexpected workbook layout')
except Exception as e:
    bfs, bfs_month = {}, None
    notes.append(f'BFS file not used ({e})')

# ---------------------------------------------------------------- convert
products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mapping = json.load(open(os.path.join(args.catalog, 'avg_ch.json'), encoding='utf-8'))['items']
rows = []
for pid, ent in mapping.items():
    pr = products.get(pid)
    if not pr:
        notes.append(f'{pid}: not in the catalogue'); continue
    vals = []                                                       # (unit price, month index)
    for label in ent['bfs']:
        if label not in bfs or bfs_month is None:
            if bfs_month is not None:
                notes.append(f'{pid}: BFS row "{label}" not in the workbook')
            continue
        qty, unit, price = bfs[label]
        cls = BFS_FACTOR.get(unit)
        if not cls or cls[0] != pr['unit'] or qty <= 0 or price <= 0:
            notes.append(f'{pid}: BFS "{label}" unit {unit} does not fit catalogue unit {pr["unit"]}'); continue
        if TODAY_M - bfs_month > 2:
            notes.append(f'{pid}: BFS month too old'); continue
        vals.append((price / (qty * cls[1]), bfs_month))
    for prod, ps in ent['blw']:
        hits = [(k, s) for k, s in blw.items() if k[0] == prod and k[1] == ps]
        if len(hits) != 1:
            notes.append(f'{pid}: BLW "{prod}" / {ps}: {len(hits)} series'); continue
        (_, _, unit), ser = hits[0]
        if BLW_UNIT.get(unit) != pr['unit']:
            notes.append(f'{pid}: BLW "{prod}" unit {unit} does not fit catalogue unit {pr["unit"]}'); continue
        pts = sorted((mi, v) for mi, v in ser.items() if v is not None and v > 0)
        if not pts or max(ser) != pts[-1][0]:
            notes.append(f'{pid}: BLW "{prod}" newest month missing or ambiguous'); continue
        mi, v = pts[-1]
        if TODAY_M - mi > 3 or TODAY_M - mi < -1:
            notes.append(f'{pid}: BLW "{prod}" newest month too old'); continue
        hist = [x for _, x in pts[-13:-1]]
        if len(hist) >= 3 and not 0.5 * statistics.median(hist) <= v <= 2 * statistics.median(hist):
            notes.append(f'{pid}: BLW "{prod}" {v} outside 0.5x..2x of the previous months ({statistics.median(hist)})'); continue
        vals.append((v, mi))
    if not vals:
        continue
    newest = max(mi for _, mi in vals)
    rows.append([pid, 0, round(statistics.median(v for v, _ in vals), 4), 1, f'{newest // 12}-{newest % 12 + 1:02d}-01', 5])
if len(rows) < args.min_rows:
    die(f'only {len(rows)} prices (expected at least {args.min_rows})\n' + '\n'.join(notes))

doc = {'country': 'CH', 'currency': 'CHF', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'ch_blw_marktzahlen', 'name': 'Federal Office for Agriculture (BLW), Marktzahlen: monthly consumer prices (milk and dairy, bread/cereals/flour, oilseeds, fruit/vegetables/potatoes), LINDAS',
                    'url': 'https://opendata.swiss/de/organization/bundesamt-fur-landwirtschaft-blw',
                    'licence': 'opendata.swiss terms of use "Freie Nutzung. Quellenangabe ist Pflicht" (commercial use allowed with source), https://opendata.swiss/terms-of-use#terms_by',
                    'publisher': 'Federal Office for Agriculture BLW'},
                   {'id': 'ch_bfs_lik_avg', 'name': 'Federal Statistical Office (BFS), LIK, ausgewählte Durchschnittspreise aktueller Monat',
                    'url': 'https://statistik.admin.ch/de/konsumentenpreise',
                    'licence': 'BFS terms of use "Freie Nutzung. Quellenangabe ist Pflicht" (OPEN BY, commercial use allowed with source), https://www.bfs.admin.ch/de/nutzungsbedingungen',
                    'publisher': 'Federal Statistical Office FSO'}],
       'chains': [{'id': 'avg_ch', 'name': 'Switzerland, national average', 'type': 'national_average', 'source': 0}],
       'prices': rows}
os.makedirs(args.out, exist_ok=True)
tmp = os.path.join(args.out, 'CH.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'CH.part.json'))
print(f'CH: {len(rows)} average prices (BLW series {len(blw)}, BFS rows {len(bfs)})', file=sys.stderr)
for n in notes:
    print('skip', n, file=sys.stderr)
