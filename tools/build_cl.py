#!/usr/bin/env python3
"""Chile: supermarket price benchmark from ODEPA's weekly consumer prices.

Source : Oficina de Estudios y Politicas Agrarias (ODEPA), Ministerio de
         Agricultura, "Precios al Consumidor",
         https://datos.odepa.gob.cl/dataset/precios-consumidor
         Licence: Creative Commons Attribution (CC BY; CKAN licence id "cc-by").
         Read through the open CKAN datastore API (no key): only the newest
         few weeks of outlet type "Supermercado" are requested (some 3 000
         rows per week), never the whole 55 MB year file.
Output : <out>/CL.part.json with two chains, both built from the same rows:
           avg_cl     "Chile, supermarket average (ODEPA)"  national_average,
                      kind 5: median over the regions of the regional price
           avg_cl_rm  "Region Metropolitana de Santiago, supermarket average
                      (ODEPA)" regional_average, kind 6
         ODEPA publishes no chain names, only the outlet type; the numbers are
         averages of supermarkets in 9 regions, never the price of one shop.

Rules (safety):
 * a product is mapped only by an explicit rule in catalog/avg_cl.json and only
   first grade ("Primera", "1a ...") of fruit and vegetables;
 * the pack size in "Unidad" (e.g. "$/botella 900 ml") must convert into the
   unit of the catalogue product (kg, l, piece) - otherwise the row is dropped;
 * per region and product the ODEPA average prices of the newest week that has
   data (window: last --weeks weeks) are pooled with the median; a regional
   figure outside 0.25x..4x of the median over all regions is rejected (logged);
 * the national figure needs at least --min-regions regions.
No price is ever estimated or filled in.
"""
import argparse, collections, datetime, json, os, re, statistics, sys, time, urllib.parse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pricelib import norm, fetch_json

BASE = 'https://datos.odepa.gob.cl/api/3/action/'
PACKAGE = 'precios-consumidor'
OUTLET = 'Supermercado'
PAGE = 10000

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default='catalog')
ap.add_argument('--out', default='work/parts')
ap.add_argument('--cache', default=None, help='folder for the raw API answers (also used with --no-download)')
ap.add_argument('--no-download', action='store_true', help='use the answers already in --cache')
ap.add_argument('--today', default=None)
ap.add_argument('--weeks', type=int, default=3, help='how many of the newest weeks to read')
ap.add_argument('--min-regions', type=int, default=3)
ap.add_argument('--max-age-days', type=int, default=60, help='refuse data older than this')
ap.add_argument('--min-products', type=int, default=15)
args = ap.parse_args()

TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
rules = json.load(open(os.path.join(args.catalog, 'avg_cl.json'), encoding='utf-8'))['rules']
for r in rules:
    assert r['pid'] in products, r['pid']
    r['_re'] = re.compile(r['name'])
if args.cache:
    os.makedirs(args.cache, exist_ok=True)
os.makedirs(args.out, exist_ok=True)


def die(msg):
    print(f'CL: FAILED, nothing written: {msg}', file=sys.stderr)
    sys.exit(1)


def api(action, **params):
    """CKAN call with retries; answers are cached as JSON when --cache is set."""
    key = re.sub(r'[^A-Za-z0-9]+', '_', action + '_' + json.dumps(params, sort_keys=True))[:150] + '.json'
    path = os.path.join(args.cache, key) if args.cache else None
    if path and os.path.exists(path) and args.no_download:
        return json.load(open(path, encoding='utf-8'))
    if args.no_download:
        die('--no-download needs --cache with earlier answers')
    url = BASE + action + '?' + urllib.parse.urlencode(params)
    err = None
    for i in range(4):
        try:
            d = fetch_json(url, timeout=90)
            if not d.get('success'):
                raise RuntimeError(f'API says no success: {str(d)[:200]}')
            if path:
                json.dump(d, open(path, 'w', encoding='utf-8'), ensure_ascii=False)
            return d['result']
        except Exception as e:
            err = e
            time.sleep(3 * (i + 1))
    die(f'ODEPA API not reachable ({action}): {err}')


def num(s):
    try:
        return float(str(s).strip().replace(',', '.'))
    except ValueError:
        return None


# ------------------------------------------------------------------ discover
pkg = api('package_show', id=PACKAGE)
lic = pkg.get('license_id') or ''
if lic != 'cc-by':
    die(f'unexpected licence "{lic}" (expected cc-by): check the terms before using the data')
resources = []
for r in pkg.get('resources', []):
    m = re.search(r'precios consumidor a(?:n|ñ)o (\d{4})', norm(r.get('name', '')))
    if m and r.get('datastore_active'):
        resources.append((int(m.group(1)), r['id']))
resources.sort(reverse=True)
if not resources:
    die('no datastore resource "Detalle de Precios Consumidor ano YYYY" found')


def query(rid, filters, sort=None, limit=PAGE):
    out, offset, total = [], 0, None
    while True:
        p = dict(resource_id=rid, filters=json.dumps(filters, ensure_ascii=False), limit=limit, offset=offset)
        if sort:
            p['sort'] = sort
        d = api('datastore_search', **p)
        out += d['records']
        total = d.get('total', len(out))
        if len(d['records']) < limit or len(out) >= total:
            return out
        offset += limit


# newest week: the last record of the newest non-empty year
newest = None
for year, rid in resources:
    d = api('datastore_search', resource_id=rid, limit=1, sort='_id desc')
    if d['records']:
        newest = datetime.date.fromisoformat(d['records'][0]['Fecha inicio'])
        break
if newest is None:
    die('the datastore has no records')
if (TODAY - newest).days > args.max_age_days:
    die(f'newest ODEPA week starts {newest}, older than {args.max_age_days} days')

records = []
weeks_found = []
for i in range(args.weeks):
    monday = (newest - datetime.timedelta(days=7 * i)).isoformat()
    for year, rid in resources[:2]:                  # a week at New Year may sit in the previous year's file
        rows = query(rid, {'Fecha inicio': monday, 'Tipo de punto monitoreo': OUTLET})
        if rows:
            records += rows
            weeks_found.append(monday)
            break
if not records:
    die('no supermarket rows in the newest weeks')

# ------------------------------------------------------------------ unit conversion
PACK = re.compile(r'(\d+(?:[.,]\d+)?)\s*(kilos?|kgs?|gramos?|grs?|g|litros?|lts?|l|ml|unidades|unidad)\b')
FACT = {'kilo': ('kg', 1.0), 'kilos': ('kg', 1.0), 'kg': ('kg', 1.0), 'kgs': ('kg', 1.0),
        'gramo': ('kg', .001), 'gramos': ('kg', .001), 'gr': ('kg', .001), 'grs': ('kg', .001), 'g': ('kg', .001),
        'litro': ('l', 1.0), 'litros': ('l', 1.0), 'lt': ('l', 1.0), 'lts': ('l', 1.0), 'l': ('l', 1.0), 'ml': ('l', .001),
        'unidad': ('piece', 1.0), 'unidades': ('piece', 1.0)}


def pack(unidad):
    """('kg'|'l'|'piece', amount in that unit) for ODEPA's "Unidad", or None."""
    u = norm(unidad)
    if u in ('$/kilo', '$/kg'):
        return 'kg', 1.0
    if u == '$/litro':
        return 'l', 1.0
    if u == '$/unidad':
        return 'piece', 1.0
    m = PACK.search(u)
    if not m:
        return None
    kind, f = FACT[m.group(2)]
    amount = float(m.group(1).replace(',', '.')) * f
    return (kind, amount) if amount > 0 else None


def first_grade(product):
    """Fruit and vegetables come as "Name|variety|grade": only the first grade."""
    parts = norm(product).split('|')
    if len(parts) < 3:
        return True
    g = parts[-1].strip()
    return g == 'primera' or g.startswith('1a')


# ------------------------------------------------------------------ map and pool
# (pid, region) -> {week: [unit prices]}
pool = collections.defaultdict(lambda: collections.defaultdict(list))
week_end = {}
src_names = collections.defaultdict(set)
skipped = collections.Counter()
for r in records:
    name = norm(r['Producto'])
    rule = next((x for x in rules if x['_re'].search(name)), None)
    if rule is None:
        skipped['no rule'] += 1
        continue
    if not first_grade(r['Producto']):
        skipped['not first grade'] += 1
        continue
    pk = pack(r['Unidad'])
    pr = products[rule['pid']]
    if pk is None or pk[0] != pr['unit']:
        skipped[f'pack not convertible to {pr["unit"]}'] += 1
        continue
    price = num(r['Precio promedio'])
    if not price or price <= 0:
        skipped['no price'] += 1
        continue
    up = price / pk[1]
    reg = r['Region'].strip()
    wk = r['Fecha inicio']
    pool[(rule['pid'], reg)][wk].append(up)
    week_end[wk] = r.get('Fecha termino') or wk
    src_names[rule['pid']].add((r['Producto'].strip(), r['Unidad'].strip()))

# newest week with data per (pid, region), then median of that week's rows
regional = collections.defaultdict(dict)             # pid -> region -> (price, n rows, week)
for (pid, reg), weeks in pool.items():
    wk = max(weeks)
    regional[pid][reg] = (statistics.median(weeks[wk]), len(weeks[wk]), wk)

rejects, national, rm = [], [], []
for pid, regs in sorted(regional.items()):
    med = statistics.median(v[0] for v in regs.values())
    good = {}
    for reg, (v, n, wk) in regs.items():
        if not 0.25 * med <= v <= 4 * med:
            rejects.append(f'{pid} {reg}: {v:.2f} vs median {med:.2f} over regions')
        else:
            good[reg] = (v, n, wk)
    if len(good) < args.min_regions:
        rejects.append(f'{pid}: only {len(good)} regions with data (< {args.min_regions}), skipped')
        continue
    newest_wk = max(g[2] for g in good.values())
    date = datetime.date.fromisoformat(week_end[newest_wk])
    national.append([pid, 0, round(statistics.median(g[0] for g in good.values()), 2), len(good), date.isoformat(), 5])
    for reg, (v, n, wk) in good.items():
        if reg.startswith('Regi') and 'Metropolitana' in reg:
            rm.append([pid, 1, round(v, 2), n, week_end[wk], 6])

for line in rejects:
    print('reject:', line, file=sys.stderr)
if args.cache:
    with open(os.path.join(args.cache, 'rejects_cl.txt'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(rejects) + '\n')
if len(national) < args.min_products:
    die(f'only {len(national)} products priced (< {args.min_products}); ODEPA data changed?')

prices = national + rm
src = [{'id': 'cl_odepa_precios_consumidor',
        'name': 'ODEPA, Precios al Consumidor (supermercados, semanal)',
        'url': 'https://datos.odepa.gob.cl/dataset/precios-consumidor',
        'licence': 'Creative Commons Attribution (CC BY)',
        'publisher': 'Oficina de Estudios y Políticas Agrarias (ODEPA), Chile'}]
chains = [{'id': 'avg_cl', 'name': 'Chile, supermarket average (ODEPA)', 'type': 'national_average', 'source': 0},
          {'id': 'avg_cl_rm', 'name': 'Región Metropolitana de Santiago, supermarket average (ODEPA)', 'type': 'regional_average', 'source': 0}]
doc = {'country': 'CL', 'currency': 'CLP', 'generated': TODAY.isoformat(), 'sources': src, 'chains': chains, 'prices': prices}
tmp = os.path.join(args.out, 'CL.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'CL.part.json'))
print(f'CL: weeks {sorted(weeks_found)}, {len(records)} supermarket rows read, {len(national)} national rows, '
      f'{len(rm)} Region Metropolitana rows, {len(rejects)} rejects; skipped {dict(skipped)}')
