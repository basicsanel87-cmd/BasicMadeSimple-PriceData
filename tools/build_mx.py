#!/usr/bin/env python3
"""Mexico: shelf prices of the big supermarket chains from PROFECO "Quien es quien en los precios".

Source : Procuraduria Federal del Consumidor (PROFECO), programme "Quien es
         quien en los precios", published on the open data portal
         https://www.datos.gob.mx/dataset/programa_quien_es_quien_precios_2026
         (and ..._2025 at the turn of the year). Licence: Creative Commons
         Attribution 4.0 (CC BY 4.0) - the script reads the licence field of
         the data set through the CKAN API and stops if it is not "cc-by".
Access : CKAN API of datos.gob.mx without a key:
           1. datastore_search, paged (32 000 rows a page, only the needed columns)
           2. /datastore/dump/<resource_id>?format=csv   (streamed)
           3. the file URL of the resource                (streamed)
         The portal is protected by a firewall that answers "HTTP 403 Access
         Denied" to some networks (seen from a Belgian address, also for the
         API). If every route is refused the script ends with a clear message
         and writes nothing. --csv <file> reads a file fetched by other means.
Output : <out>/MX.part.json - chains of type "retailer", kind 3 rows (MXN per
         kg, per litre or per piece; date = real observation date).

Method : rows of the newest file(s) of the last --days days before the newest
         observation. A row is used only if the chain matches catalog/map_mx.json,
         a keyword rule matches the product and the pack size (presentacion)
         converts to the catalogue unit. Per chain and product: median of the
         unit prices, n = rows, newest date. Rows more than 4x above or below
         the median of the same product over all rows, and chain prices more
         than 4x away from the median over chains, are dropped and logged to
         <cache>/mx_rejects.tsv. Never an invented price.
"""
import argparse, collections, csv, datetime, io, json, os, re, statistics, sys, time, urllib.error, urllib.parse, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pricelib import norm, UA

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default='catalog')
ap.add_argument('--out', default='work/parts')
ap.add_argument('--cache', default='work/mx_cache', help='folder for logs (rejects, unmatched names)')
ap.add_argument('--today', default=None)
ap.add_argument('--csv', action='append', default=[], help='read this CSV file instead of the portal (repeatable)')
ap.add_argument('--files', type=int, default=2, help='how many of the newest resource files to read')
ap.add_argument('--days', type=int, default=31, help='use observations of the last N days before the newest one')
ap.add_argument('--max-age-days', type=int, default=240, help='refuse data whose newest observation is older than this')
ap.add_argument('--min-obs', type=int, default=3, help='observations for one chain price')
ap.add_argument('--min-products', type=int, default=8, help='products a chain needs')
ap.add_argument('--source', default='auto', choices=['auto', 'api', 'dump', 'file'])
ap.add_argument('--max-rows', type=int, default=0, help='stop after N rows per file (tests)')
args = ap.parse_args()

TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
CKAN = 'https://www.datos.gob.mx/api/3/action/'
DATASETS = ['programa_quien_es_quien_precios_%d' % y for y in (TODAY.year, TODAY.year - 1)]
os.makedirs(args.cache, exist_ok=True)
os.makedirs(args.out, exist_ok=True)
products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mp = json.load(open(os.path.join(args.catalog, 'map_mx.json'), encoding='utf-8'))
chains = [dict(c, _any=[re.compile(x) for x in c['any']]) for c in mp['chains']]
rules = []
for r in mp['rules']:
    assert r['pid'] in products, r['pid']
    rules.append(dict(r, _any=[re.compile(x) for x in r['any']], _none=[re.compile(x) for x in r['none']]))


def die(msg):
    print('build_mx: FAILED, nothing written: ' + msg, file=sys.stderr)
    sys.exit(1)


class Blocked(Exception):
    pass


def http(url, timeout=120):
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'application/json, text/csv, */*'})
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise Blocked(f'HTTP {e.code} from {urllib.parse.urlsplit(url).netloc} ("Access Denied": the portal firewall refuses this network)')
        raise


def api(action, **params):
    url = CKAN + action + '?' + urllib.parse.urlencode(params)
    last = None
    for i in range(3):
        try:
            with http(url) as r:
                d = json.load(r)
            if not d.get('success'):
                raise RuntimeError(str(d.get('error'))[:200])
            return d['result']
        except Blocked:
            raise
        except Exception as e:
            last = e
            time.sleep(3 * (i + 1))
    raise RuntimeError(f'{action}: {last}')


# ------------------------------------------------------------------ columns
ALIASES = {
    'product': ('producto',), 'pres': ('presentacion',), 'brand': ('marca',), 'cat': ('categoria',),
    'price': ('precio',), 'date': ('fecha_registro', 'fecha registro', 'fecha'),
    'chain': ('cadena_comercial', 'cadena comercial', 'cadena'),
}
REQUIRED = ('product', 'pres', 'price', 'date', 'chain')


def pick_columns(names):
    """Maps our keys to the real column names; stops if a needed column is missing."""
    byn = {norm(n).replace(' ', '_'): n for n in names}
    out = {}
    for k, al in ALIASES.items():
        for a in al:
            if a.replace(' ', '_') in byn:
                out[k] = byn[a.replace(' ', '_')]
                break
    miss = [k for k in REQUIRED if k not in out]
    if miss:
        die(f'columns {miss} not found; the file has: {list(names)}')
    return out


# ------------------------------------------------------------------ row sources
def csv_rows(stream, label):
    reader = csv.reader(io.TextIOWrapper(stream, encoding='utf-8-sig', errors='replace', newline=''))
    try:
        header = next(reader)
    except StopIteration:
        raise RuntimeError(f'{label}: empty')
    cols = pick_columns(header)
    idx = {k: header.index(v) for k, v in cols.items()}
    need = max(idx.values())
    n = 0
    for row in reader:
        if len(row) <= need:
            continue
        yield {k: row[i] for k, i in idx.items()}
        n += 1
        if args.max_rows and n >= args.max_rows:
            return


def api_rows(rid):
    meta = api('datastore_search', resource_id=rid, limit=0)
    cols = pick_columns([f['id'] for f in meta['fields'] if f['id'] != '_id'])
    fields = ','.join(cols.values())
    inv = {v: k for k, v in cols.items()}
    offset, total, n = 0, None, 0
    while True:
        d = api('datastore_search', resource_id=rid, limit=32000, offset=offset, fields=fields, sort='_id')
        recs = d['records']
        for r in recs:
            yield {inv[k]: ('' if v is None else str(v)) for k, v in r.items() if k in inv}
        offset += len(recs)
        n += len(recs)
        total = d.get('total', total)
        if not recs or (total is not None and offset >= total) or (args.max_rows and n >= args.max_rows):
            return
        time.sleep(0.3)


def dump_rows(rid):
    with http(f'https://www.datos.gob.mx/datastore/dump/{rid}?format=csv', timeout=300) as r:
        yield from csv_rows(r, 'dump ' + rid)


def file_rows(url):
    with http(url, timeout=300) as r:
        yield from csv_rows(r, url)


def resource_rows(res):
    """Rows of one resource, trying the routes in order; a mid-stream failure is not retried
    by another route (that would double count rows) unless nothing was read yet."""
    routes = []
    if args.source in ('auto', 'api') and res.get('datastore_active'):
        routes.append(('datastore_search', lambda: api_rows(res['id'])))
    if args.source in ('auto', 'dump') and res.get('datastore_active'):
        routes.append(('datastore dump', lambda: dump_rows(res['id'])))
    if args.source in ('auto', 'file') and res.get('url'):
        routes.append(('file url', lambda: file_rows(res['url'])))
    errors = []
    for name, fn in routes:
        got = False
        try:
            for row in fn():
                got = True
                yield row
            if got:
                return
            errors.append(f'{name}: no rows')
        except Blocked as e:
            if got:
                raise
            errors.append(f'{name}: {e}')
        except Exception as e:
            if got:
                raise
            errors.append(f'{name}: {e}')
    die(f'resource "{res.get("name")}" could not be read: ' + '; '.join(errors))


def discover():
    """Newest CSV resources of the programme (this year's and last year's data set)."""
    found, errors = [], []
    for ds in DATASETS:
        try:
            pkg = api('package_show', id=ds)
        except Blocked as e:
            die(f'{e}. datos.gob.mx blocks this network; run the build from another network (the GitHub Actions runner) or pass --csv <file>.')
        except Exception as e:
            errors.append(f'{ds}: {e}')
            continue
        lic = pkg.get('license_id') or ''
        if not lic.startswith('cc-by') or lic.startswith(('cc-by-nc', 'cc-by-sa', 'cc-by-nd')):
            die(f'data set {ds} has licence "{lic}", expected cc-by: check the terms before using the data')
        for r in pkg.get('resources', []):
            if (r.get('format') or '').lower() == 'csv':
                found.append(dict(r, _page=f'https://www.datos.gob.mx/dataset/{ds}', _lic=pkg.get('license_title') or lic,
                                  _org=(pkg.get('organization') or {}).get('title') or 'Procuraduría Federal del Consumidor (PROFECO)'))
    if not found:
        die('no CSV resource found: ' + '; '.join(errors))
    found.sort(key=lambda r: (r.get('last_modified') or r.get('created') or '', r.get('name') or ''), reverse=True)
    return found[:max(1, args.files)]


# ------------------------------------------------------------------ parsing
DATE_FORMATS = ('%Y-%m-%d', '%d/%m/%Y', '%Y/%m/%d', '%d-%m-%Y')


def day(s):
    s = (s or '').strip()[:10]
    for f in DATE_FORMATS:
        try:
            return datetime.datetime.strptime(s, f).date()
        except ValueError:
            pass
    return None


def num(s):
    try:
        return float(str(s).strip().replace('$', '').replace(',', ''))
    except ValueError:
        return None


SIZE = re.compile(r'(?:(\d{1,3})\s*[x*]\s*)?(\d+(?:\.\d+)?)\s*(kgs?|kilos?|kilogramos?|grs?|g|gramos?|lts?|litros?|l|ml|cl)\b')
FACTOR = {'kg': ('kg', 1.0), 'kgs': ('kg', 1.0), 'kilo': ('kg', 1.0), 'kilos': ('kg', 1.0), 'kilogramo': ('kg', 1.0), 'kilogramos': ('kg', 1.0),
          'g': ('kg', .001), 'gr': ('kg', .001), 'grs': ('kg', .001), 'gramo': ('kg', .001), 'gramos': ('kg', .001),
          'l': ('l', 1.0), 'lt': ('l', 1.0), 'lts': ('l', 1.0), 'litro': ('l', 1.0), 'litros': ('l', 1.0), 'ml': ('l', .001), 'cl': ('l', .01)}
COUNT = re.compile(r'\b(\d{1,3})\s*(?:pzas?|pzs?|pz|piezas?|rollos?|unidades?|panales|huevos?)\b|\b(\d{1,3})\s*(?:u|pza)\b')


def pack(kind, *texts):
    """Amount of [kind] ('kg'|'l'|'piece') in the first text that states one, or None."""
    for t in texts:
        t = norm(t).replace(',', '.') if kind != 'piece' else norm(t)
        if kind == 'piece':
            m = COUNT.search(t)
            if m:
                n = int(m.group(1) or m.group(2))
                if 1 <= n <= 500:
                    return float(n)
            continue
        m = None
        for m in SIZE.finditer(t):
            pass
        if m:
            k, f = FACTOR[m.group(3)]
            if k == kind:
                amount = float(m.group(2)) * f * (int(m.group(1)) if m.group(1) else 1)
                if amount > 0:
                    return amount
    return None


def match_chain(name):
    t = norm(name)
    for c in chains:
        if any(p.search(t) for p in c['_any']):
            return c['id']
    return None


def match_product(name, pres):
    t = norm(name)
    tp = t + ' ' + norm(pres)
    for r in rules:
        if any(p.search(t) for p in r['_any']) and not any(p.search(tp) for p in r['_none']):
            return r['pid']
    return None


# ------------------------------------------------------------------ read
if args.csv:
    sources = [({'name': os.path.basename(p), '_page': 'https://www.datos.gob.mx/dataset/programa_quien_es_quien_precios_2026',
                 '_lic': 'Creative Commons Attribution 4.0 (CC BY 4.0)', '_org': 'Procuraduría Federal del Consumidor (PROFECO)'},
                (lambda p=p: csv_rows(open(p, 'rb'), p))) for p in args.csv]
else:
    sources = [(res, (lambda res=res: resource_rows(res))) for res in discover()]

obs = []                                   # (pid, chain id, unit price, date)
unknown_chain = collections.Counter()
unmatched = collections.Counter()
skipped = collections.Counter()
n_rows = 0
newest = None
buffered = []                              # rows that matched chain and product (compact)
for res, make in sources:
    for r in make():
        n_rows += 1
        d = day(r['date'])
        if d is None or d > TODAY:
            skipped['bad date'] += 1
            continue
        if newest is None or d > newest:
            newest = d
        ch = match_chain(r['chain'])
        if ch is None:
            unknown_chain[norm(r['chain'])] += 1
            continue
        pid = match_product(r['product'], r['pres'])
        if pid is None:
            unmatched[norm(r['product'])] += 1
            continue
        unit = products[pid]['unit']
        amount = pack(unit, r['pres'], r['product'])
        price = num(r['price'])
        if amount is None:
            skipped[f'pack not convertible to {unit}'] += 1
            continue
        if not price or price <= 0:
            skipped['no price'] += 1
            continue
        buffered.append((pid, ch, price / amount, d, norm(r['product']) + ' | ' + norm(r['pres'])))
if not n_rows:
    die('no rows read')
if newest is None:
    die('no row with a valid date')
if (TODAY - newest).days > args.max_age_days:
    die(f'newest observation {newest} is older than {args.max_age_days} days')
cut = newest - datetime.timedelta(days=args.days)
obs = [o for o in buffered if o[3] >= cut]

# ------------------------------------------------------------------ plausibility
rejects = []
bypid = collections.defaultdict(list)
for o in obs:
    bypid[o[0]].append(o[2])
pmed = {pid: statistics.median(v) for pid, v in bypid.items() if len(v) >= 5}
kept = []
for o in obs:
    m = pmed.get(o[0])
    if m is None:
        rejects.append((o[0], o[1], round(o[2], 4), 'fewer than 5 rows for the product', o[4]))
        continue
    if not 0.25 * m <= o[2] <= 4 * m:
        rejects.append((o[0], o[1], round(o[2], 4), f'row vs product median {m:.4f}', o[4]))
        continue
    kept.append(o)
cell = collections.defaultdict(list)
for o in kept:
    cell[(o[1], o[0])].append(o)
price = {k: (statistics.median(x[2] for x in v), len(v), max(x[3] for x in v)) for k, v in cell.items() if len(v) >= args.min_obs}
cross = collections.defaultdict(list)
for (ch, pid), v in price.items():
    cross[pid].append(v[0])
cmed = {pid: statistics.median(v) for pid, v in cross.items() if len(v) >= 3}
for (ch, pid) in list(price):
    if pid in cmed and not 0.25 * cmed[pid] <= price[(ch, pid)][0] <= 4 * cmed[pid]:
        rejects.append((pid, ch, round(price[(ch, pid)][0], 4), f'chain price vs chain median {cmed[pid]:.4f}', ''))
        del price[(ch, pid)]

# ------------------------------------------------------------------ write
out_chains, rows = [], []
per_chain = collections.defaultdict(dict)
for (ch, pid), v in price.items():
    per_chain[ch][pid] = v
for c in chains:
    d = per_chain.get(c['id'], {})
    if len(d) < args.min_products:
        print(f'{c["id"]}: dropped ({len(d)} products)', file=sys.stderr)
        continue
    idx = len(out_chains)
    out_chains.append({'id': c['id'], 'name': c['name'], 'type': 'retailer', 'obs': sum(v[1] for v in d.values()), 'source': 0})
    for pid in sorted(d):
        med, n, last = d[pid]
        rows.append([pid, idx, round(med, 4), n, last.isoformat(), 3])
with open(os.path.join(args.cache, 'mx_rejects.tsv'), 'w', encoding='utf-8') as f:
    for r in rejects:
        f.write('\t'.join(map(str, r)) + '\n')
with open(os.path.join(args.cache, 'mx_unmatched.tsv'), 'w', encoding='utf-8') as f:
    f.write('# most frequent product names of the mapped chains without a rule\n')
    for name, n in unmatched.most_common(300):
        f.write(f'{n}\t{name}\n')
    f.write('# most frequent chain names not in map_mx.json\n')
    for name, n in unknown_chain.most_common(40):
        f.write(f'{n}\t{name}\n')
if not rows:
    die(f'no chain has enough prices ({n_rows} rows read, {len(buffered)} mapped); the mapping or the data have changed, see {args.cache}/mx_unmatched.tsv')
src = [{'id': 'mx_profeco_qqp', 'name': 'PROFECO, Quién es quién en los precios (datos.gob.mx)',
        'url': sources[0][0]['_page'], 'licence': 'Creative Commons Attribution 4.0 (CC BY 4.0)',
        'publisher': sources[0][0]['_org']}]
doc = {'country': 'MX', 'currency': 'MXN', 'generated': TODAY.isoformat(), 'sources': src, 'chains': out_chains, 'prices': rows}
tmp = os.path.join(args.out, 'MX.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'MX.part.json'))
print(f'MX: {n_rows} rows read, newest observation {newest}, window from {cut}, {len(buffered)} mapped, {len(obs)} in window, '
      f'{len(out_chains)} chains, {len(rows)} rows, {len(rejects)} rejects; skipped {dict(skipped)}')
for c in out_chains:
    print(f'  {c["id"]}: {sum(1 for r in rows if r[1] == out_chains.index(c))} products, {c["obs"]} observations')
