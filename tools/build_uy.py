#!/usr/bin/env python3
"""Uruguay: shelf prices of supermarket chains from the national price information system SIPC.

Source : Catalogo de Datos Abiertos, "Defensa del Consumidor - Sistema de Informacion de Precios al
         Consumidor - 2026" (https://catalogodatos.gub.uy/dataset/defensa-del-consumidor-sistema-de-
         informacion-de-precios-al-consumidor-2026), Area Defensa del Consumidor, Ministerio de Economia
         y Finanzas. Licence: "Licencia de Datos Abiertos - Uruguay" v0.1 (commercial and non-commercial
         use, adaptation, redistribution; the provider, the licence, the data set and the changes made
         must be named).
Output : <out>/UY.part.json - chains with kind 3 (price on an ordinary day) and kind 4 (offer of the
         day, with the shop's own earlier ordinary price) rows.

How the 1.5 GB file is read: precios_2026.csv is sorted by date (checked at run time). The server supports
HTTP Range, so the script finds the first line of the wanted window by bisection (a few KB per probe)
and then streams only the last --days days (~5-6 MB per day) - never the whole file.

Nothing is invented: a price exists only where a shop's own declaration for a SIPC product matches a
rule in catalog/map_uy.json, the pack size in the product specification converts to the catalogue unit,
and the unit price lies within 0.25x-4x of the median of the same catalogue product over all shops.
"""
import argparse, csv, datetime, io, json, os, re, statistics, sys, time, urllib.request, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pricelib import norm, fetch, slug, UA

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default='catalog')
ap.add_argument('--out', default='work/parts')
ap.add_argument('--cache', default='work/uy_cache', help='folder for the small CSV files and the reject log')
ap.add_argument('--today', default=None)
ap.add_argument('--days', type=int, default=30, help='length of the window before the newest declaration')
ap.add_argument('--fresh-days', type=int, default=14, help='a shop price older than this (before the newest day) is not used')
ap.add_argument('--max-age-days', type=int, default=120, help='refuse data whose newest day is older than this')
ap.add_argument('--sale-grace-days', type=int, default=1, help='offers of the day older than this are expired and dropped')
ap.add_argument('--min-products', type=int, default=8)
ap.add_argument('--keep-window', action='store_true', help='keep the downloaded window in --cache (for repeated test runs)')
ap.add_argument('--max-mb', type=int, default=400, help='abort if the window would be larger than this')
args = ap.parse_args()

BASE = 'https://catalogodatos.gub.uy/dataset/c2edcd30-8a99-45da-b208-b76056de430e/resource/'
URL_PRICES = BASE + '8226cb72-6ff0-4ed5-84a4-6eb7ee3be208/download/precios_2026.csv'
URL_PRODUCTS = BASE + '03e4e104-5a4a-4597-988f-7ba6df749ff8/download/productos.csv'
URL_SHOPS = BASE + '26a1743a-2a63-4712-a220-a5a19879e748/download/establecimiento.csv'
PAGE = 'https://catalogodatos.gub.uy/dataset/defensa-del-consumidor-sistema-de-informacion-de-precios-al-consumidor-2026'

TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
rules = json.load(open(os.path.join(args.catalog, 'map_uy.json'), encoding='utf-8'))['rules']
for r in rules:
    assert r['pid'] in products, 'unknown catalogue id ' + r['pid']
    r['_any'] = [re.compile(x) for x in r['any']]
    r['_none'] = [re.compile(x) for x in r.get('none', [])]
os.makedirs(args.cache, exist_ok=True)
os.makedirs(args.out, exist_ok=True)


def die(msg):
    print('build_uy: ' + msg, file=sys.stderr)
    sys.exit(1)


def retry(fn, tries=3):
    for i in range(tries):
        try:
            return fn()
        except Exception as e:
            if i == tries - 1:
                raise
            print(f'retry after: {e}', file=sys.stderr)
            time.sleep(5 * (i + 1))


def ranged(url, start, end=None, timeout=120):
    """Opens bytes start..end (inclusive; open end) of [url]; fails unless the server answers 206."""
    rng = f'bytes={start}-' + ('' if end is None else str(end))
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Range': rng})
    r = urllib.request.urlopen(req, timeout=timeout)
    if r.status != 206:
        r.close()
        raise RuntimeError(f'server ignored the Range request (HTTP {r.status})')
    return r


def total_size(url):
    r = ranged(url, 0, 0)
    try:
        m = re.match(r'bytes 0-0/(\d+)$', r.headers.get('Content-Range', ''))
        if not m:
            raise RuntimeError('no Content-Range')
        return int(m.group(1))
    finally:
        r.close()


def date_at(offset, size):
    """Date (YYYY-MM-DD) of the first complete line that starts at or after [offset]."""
    with ranged(URL_PRICES, offset, min(size - 1, offset + 8191)) as r:
        buf = r.read()
    lines = buf.split(b'\n')
    for ln in lines[1:-1]:                              # [0] is partial, the last one may be cut
        f = ln.split(b',')
        if len(f) >= 11 and re.fullmatch(rb'\d{4}-\d\d-\d\d', f[2]):
            return f[2].decode()
    raise RuntimeError(f'no complete line at offset {offset}')


def read_small(url, name):
    dest = os.path.join(args.cache, name)
    retry(lambda: fetch(url, dest, max_bytes=5_000_000))
    raw = open(dest, 'rb').read()
    for enc in ('utf-8-sig', 'cp1252'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode('latin-1')


# ------------------------------------------------------------------ small tables
SKIP_CHAIN = {'sin cadena', 'pedidosya', ''}
SKIP_WORDS = ('mayorista',)                              # wholesale sellers are not shelf prices for households
CHAIN_NAME = {'ta - ta': 'Ta-Ta', 'geant': 'Géant', 'planeta': 'Planeta'}
shops = {}
rd = csv.reader(io.StringIO(read_small(URL_SHOPS, 'establecimiento.csv'), newline=''), delimiter=';')
h = [norm(x) for x in next(rd)]
c_id, c_chain = h.index('id.establecimientos'), h.index('cadena')
for row in rd:
    if len(row) <= c_chain:
        continue
    key = norm(row[c_chain])
    if key in SKIP_CHAIN or any(w in key for w in SKIP_WORDS):
        continue
    shops[row[c_id].strip()] = CHAIN_NAME.get(key, row[c_chain].strip())
if len(shops) < 300:
    die(f'only {len(shops)} shops with a chain in establecimiento.csv')

SIZE_W = re.compile(r'(\d+(?:[.,]\d+)?)\s*(kg|kgs|kilos?|grs?|gs|gramos|g)\b')
SIZE_V = re.compile(r'(\d+(?:[.,]\d+)?)\s*(lts?|l|litros?|ml|cc|cm3|cl)\b')
FW = {'kg': 1.0, 'kgs': 1.0, 'kilo': 1.0, 'kilos': 1.0, 'gr': .001, 'grs': .001, 'gs': .001, 'gramos': .001, 'g': .001}
FV = {'lt': 1.0, 'lts': 1.0, 'l': 1.0, 'litro': 1.0, 'litros': 1.0, 'ml': .001, 'cc': .001, 'cm3': .001, 'cl': .01}


def pack(spec, unit):
    """Pack content of a SIPC specification in the catalogue unit (kg, l or pieces), or None."""
    t = norm(spec)
    if unit == 'kg':
        m = SIZE_W.search(t)
        return float(m.group(1).replace(',', '.')) * FW[m.group(2)] if m else None
    if unit == 'l':
        m = SIZE_V.search(t)
        return float(m.group(1).replace(',', '.')) * FV[m.group(2)] if m else None
    if re.search(r'\b1\s*/\s*2\s*docena', t):
        return 6.0
    m = re.search(r'\b(\d+)\s*docenas?\b', t)
    if m:
        return 12.0 * int(m.group(1))
    m = re.search(r'\b(\d+)\s*(?:unidad(?:es)?|rollos?|us)\b', t)
    return float(m.group(1)) if m else None


# SIPC product id -> (catalogue id, unit price factor) or None
sipc = {}
rd = csv.reader(io.StringIO(read_small(URL_PRODUCTS, 'productos.csv'), newline=''), delimiter=';')
h = [norm(x) for x in next(rd)]
c_pid, c_prod, c_spec, c_brand = h.index('id.producto'), h.index('producto'), h.index('especificacion'), h.index('marca')
for row in rd:
    if len(row) <= c_spec:
        continue
    name = norm(row[c_prod])
    for r in rules:
        if any(p.search(name) for p in r['_any']) and not any(p.search(name) for p in r['_none']):
            unit = products[r['pid']]['unit']
            size = pack(row[c_spec], unit)
            if size and size > 0:
                sipc[row[c_pid].strip()] = (r['pid'], size, row[c_prod].strip() + ' | ' + row[c_spec].strip())
            break
if len(sipc) < 40:
    die(f'only {len(sipc)} SIPC products could be mapped; the product table changed?')

# ------------------------------------------------------------------ window in the big file
size = retry(lambda: total_size(URL_PRICES))
with ranged(URL_PRICES, max(0, size - 200_000)) as r:     # the last complete lines hold the newest day
    tail = r.read().split(b'\n')
newest = max((ln.split(b',')[2].decode() for ln in tail[1:-1]
              if len(ln.split(b',')) >= 11 and re.fullmatch(rb'\d{4}-\d\d-\d\d', ln.split(b',')[2])), default=None)
if not newest:
    die('could not read the newest date at the end of precios_2026.csv')
newest_d = datetime.date.fromisoformat(newest)
if (TODAY - newest_d).days > args.max_age_days:
    die(f'newest declaration in precios_2026.csv is {newest}, older than {args.max_age_days} days: not publishing stale prices')
cutoff = (newest_d - datetime.timedelta(days=args.days)).isoformat()
lo, hi = 0, size
while hi - lo > 200_000:                                 # first offset whose line date >= cutoff
    mid = (lo + hi) // 2
    d = retry(lambda: date_at(mid, size))
    if d >= cutoff:
        hi = mid
    else:
        lo = mid
start = max(0, lo - 100_000)
if (size - start) > args.max_mb * 1_000_000:
    die(f'window of {(size - start) / 1e6:.0f} MB exceeds --max-mb')
print(f'UY: file {size / 1e6:.0f} MB, newest day {newest}, window from {cutoff}: reading {(size - start) / 1e6:.0f} MB from offset {start}', file=sys.stderr)


CHUNK = 6_000_000


WINDOW = os.path.join(args.cache, f'window_{start}_{size}.bin')


def chunks():
    """Yields the bytes start..end of the big file in Range pieces; a stalled or broken piece is
    requested again (the server stalls now and then), so a slow server costs time, not the run.
    The window is kept in the cache folder so that a second run (tests) does not download it again."""
    if os.path.exists(WINDOW) and os.path.getsize(WINDOW) == size - start:
        with open(WINDOW, 'rb') as fh:
            while True:
                data = fh.read(CHUNK)
                if not data:
                    return
                yield data
    pos = start
    tmp = WINDOW + '.tmp'
    with open(tmp, 'wb') as out:
        while pos < size:
            end = min(size - 1, pos + CHUNK - 1)

            def get():
                with ranged(URL_PRICES, pos, end, timeout=60) as r:
                    data = r.read()
                if len(data) != end - pos + 1:
                    raise RuntimeError(f'short piece ({len(data)} of {end - pos + 1} bytes)')
                return data
            data = retry(get, tries=6)
            out.write(data)
            yield data
            pos = end + 1
    os.replace(tmp, WINDOW)


def stream_window():
    """One pass over the window: latest ordinary price and latest offer per (shop, SIPC product)."""
    ordinary = {}                                        # key -> (date, price)
    offer = {}                                           # key -> (date, price)
    n_rows = n_bad = unsorted = 0
    first_date = None
    prev = ''
    carry = b''
    skipped_partial = False
    for piece in chunks():
        data = carry + piece
        cut = data.rfind(b'\n')
        if cut < 0:
            carry = data
            continue
        body, carry = data[:cut], data[cut + 1:]
        if not skipped_partial:                          # the first line of the window starts mid-line
            body = body[body.find(b'\n') + 1:]
            skipped_partial = True
        for row in csv.reader(body.decode('utf-8', 'replace').split('\n')):
            if len(row) < 11 or not re.fullmatch(r'\d{4}-\d\d-\d\d', row[2]):
                n_bad += 1
                continue
            n_rows += 1
            d = row[2]
            if first_date is None:
                first_date = d
            if d < prev:
                unsorted += 1
            else:
                prev = d
            if d < cutoff or row[7] != '\\N' or row[9] != '\\N':   # wholesale (Publico) and farmers' markets (Feria)
                continue
            shop, prod = row[8], row[10]
            if shop not in shops or prod not in sipc:
                continue
            try:
                price = float(row[5])
            except ValueError:
                continue
            if not 0 < price < 1_000_000:
                continue
            key = (shop, prod)
            tgt = offer if row[4] == '1' else ordinary
            old = tgt.get(key)
            if old is None or d >= old[0]:
                tgt[key] = (d, price)
    return ordinary, offer, n_rows, n_bad, first_date, unsorted


t0 = time.time()
ordinary, offer, n_rows, n_bad, first_date, unsorted = stream_window()
print(f'UY: streamed {n_rows} lines in {time.time() - t0:.0f} s, {n_bad} unreadable, first day {first_date}, '
      f'{len(ordinary)} ordinary and {len(offer)} offer keys', file=sys.stderr)
if n_rows < 100_000 or n_bad > n_rows * 0.01:
    die('too few or too many broken lines in the window; file format changed?')
if unsorted > n_rows * 0.001 or (first_date and first_date > (datetime.date.fromisoformat(cutoff) + datetime.timedelta(days=3)).isoformat()):
    die(f'precios_2026.csv is not sorted by date as assumed ({unsorted} out-of-order lines, first day {first_date})')

# ------------------------------------------------------------------ observations
fresh_from = (newest_d - datetime.timedelta(days=args.fresh_days)).isoformat()
obs = collections.defaultdict(list)                      # (pid) -> [(chain, shop, unit price, date, sipc id, spec)]
for (shop, prod), (d, price) in ordinary.items():
    if d < fresh_from:
        continue
    pid, sz, label = sipc[prod]
    obs[pid].append((shops[shop], shop, price / sz, d, prod, label))

rejects = []
pooled = {pid: statistics.median([o[2] for o in lst]) for pid, lst in obs.items() if len(lst) >= 3}
chain_prices = collections.defaultdict(lambda: collections.defaultdict(list))
for pid, lst in obs.items():
    if pid not in pooled:
        rejects.append(f'{pid}: only {len(lst)} observations, no cross-shop median; dropped')
        continue
    med = pooled[pid]
    for o in lst:
        if not 0.25 * med <= o[2] <= 4 * med:
            rejects.append(f'{pid}: {o[0]} / {o[5]} unit price {o[2]:.2f} vs median {med:.2f}')
            continue
        chain_prices[o[0]][pid].append(o)

sales = collections.defaultdict(dict)                    # chain -> pid -> (sale unit, regular unit, date)
for (shop, prod), (d, price) in offer.items():
    if d < fresh_from or (TODAY - datetime.date.fromisoformat(d)).days > args.sale_grace_days:
        continue                                         # an offer of the day that is over is not an offer
    reg = ordinary.get((shop, prod))
    if reg is None or reg[1] <= price * 1.02:
        continue                                         # no ordinary price of the same shop to compare with
    pid, sz, label = sipc[prod]
    if pid not in pooled or not 0.25 * pooled[pid] <= price / sz <= 4 * pooled[pid]:
        continue
    cur = sales[shops[shop]].get(pid)
    if cur is None or price / sz < cur[0]:
        sales[shops[shop]][pid] = (price / sz, reg[1] / sz, d)

out_chains, prices = [], []
samples = []
per_chain = {}
for name in sorted(chain_prices):
    rows = []
    for pid, lst in chain_prices[name].items():
        up = statistics.median(o[2] for o in lst)
        rows.append((pid, up, len(lst), max(o[3] for o in lst)))
    if len(rows) < args.min_products:
        continue
    cidx = len(out_chains)
    out_chains.append({'id': slug(name), 'name': name, 'type': 'retailer', 'obs': sum(r[2] for r in rows), 'source': 0})
    for pid, up, n, d in rows:
        samples.append(f'{name} | {chain_prices[name][pid][0][5]} -> {pid} | {up:.2f} UYU/{products[pid]["unit"]} | n={n} | {d}')
    per_chain[name] = len(rows)
    for pid, up, n, d in sorted(rows):
        prices.append([pid, cidx, round(up, 4), n, d, 3])
        s = sales[name].get(pid)
        if s:
            prices.append([pid, cidx, round(s[0], 4), n, s[2], 4, s[2], round(s[1], 4)])
if not prices:
    die('no prices produced')
src = [{'id': 'uy_sipc_2026', 'name': 'Sistema de Información de Precios al Consumidor (SIPC) 2026, Defensa del Consumidor',
        'url': PAGE, 'licence': 'Licencia de Datos Abiertos - Uruguay (v0.1)',
        'publisher': 'Área Defensa del Consumidor, Ministerio de Economía y Finanzas (Uruguay)'}]
doc = {'country': 'UY', 'currency': 'UYU', 'generated': TODAY.isoformat(), 'sources': src, 'chains': out_chains, 'prices': prices}
with open(os.path.join(args.out, 'UY.part.json'), 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
with open(os.path.join(args.cache, 'samples_uy.txt'), 'w', encoding='utf-8') as f:
    f.write('\n'.join(samples) + '\n')
if not args.keep_window and os.path.exists(WINDOW):
    os.remove(WINDOW)
with open(os.path.join(args.cache, 'rejects_uy.log'), 'w', encoding='utf-8') as f:
    f.write('\n'.join(rejects) + '\n')
print(f'UY: {len(out_chains)} chains, {len(prices)} rows ({sum(1 for p in prices if p[5] == 4)} offers), '
      f'{len({p[0] for p in prices})} catalogue products, newest day {newest}, {len(rejects)} rejects '
      f'(log: {os.path.join(args.cache, "rejects_uy.log")}); rows per chain: {per_chain}')
