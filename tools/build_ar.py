#!/usr/bin/env python3
"""Argentina: shelf prices of supermarket chains from SEPA / Precios Claros.

Source : Secretaria de Comercio Interior, "Precios Claros - Base SEPA" on datos.produccion.gob.ar
         (CKAN package sepa-precios). Licence on the data set page: Creative Commons Attribution 4.0
         (CC BY 4.0); Precios Claros terms: contents under CC BY 2.5 Argentina.
         Seven ZIP files (one per weekday, ~330 MB each) with one nested ZIP per trader
         (comercio.csv, sucursales.csv, productos.csv; field list: Annex II of Resolution 678/2020).
Output : <out>/AR.part.json - one chain per supermarket banner, kind 3 (list price) rows and kind 4
         (promotion 1 = general promotion without customer segmentation, with its end date).

Efficient by design: the weekday ZIP is downloaded once to the cache (the server ignores HTTP Range, so
the whole file must be fetched; a stalled download is restarted), then it is read as a stream: the
outer archive is walked entry by entry from the local headers (the central directory of the files on the
server is not reliable), each nested ZIP is held in memory only while it is read, productos.csv is read
line by line and only compact aggregates are kept (per chain and catalogue product: per article the
distinct branch prices with counts). Nothing is unpacked to disk.

Nothing is invented: a price exists only where an article's description matches a keyword rule in
catalog/map_ar.json, its pack size (description and presentation fields agree) converts to the catalogue
unit and the unit price lies within 0.25x-4x of the median of the same product over all chains. Traders
whose last update is older than --max-age-days are ignored.
"""
import argparse, collections, datetime, io, json, os, re, statistics, struct, sys, time, urllib.request, zipfile, zlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pricelib import norm, slug, fetch_json, UA

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default='catalog')
ap.add_argument('--out', default='work/parts')
ap.add_argument('--cache', default='work/ar_cache')
ap.add_argument('--day', default='auto', help='auto (newest published file) or lunes..domingo')
ap.add_argument('--zip', default=None, help='use this local ZIP instead of downloading')
ap.add_argument('--today', default=None)
ap.add_argument('--max-age-days', type=int, default=7, help='ignore traders whose last update is older')
ap.add_argument('--min-products', type=int, default=10)
ap.add_argument('--min-skus', type=int, default=2, help='articles needed for a chain price of a product')
ap.add_argument('--keep-zip', action='store_true')
args = ap.parse_args()

TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
CKAN = 'https://datos.produccion.gob.ar/api/3/action/package_show?id=sepa-precios'
products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mp = json.load(open(os.path.join(args.catalog, 'map_ar.json'), encoding='utf-8'))
rules = mp['rules']
for r in rules:
    assert r['pid'] in products, 'unknown catalogue id ' + r['pid']
    r['_any'] = [re.compile(x) for x in r['any']]
    r['_none'] = [re.compile(x) for x in r.get('none', [])]
    r['_unit'] = products[r['pid']]['unit']
chain_defs = mp['chains']
for c in chain_defs:
    c['_any'] = [re.compile(x) for x in c['any']]
os.makedirs(args.cache, exist_ok=True)
os.makedirs(args.out, exist_ok=True)


def die(msg):
    print('build_ar: ' + msg, file=sys.stderr)
    sys.exit(1)


# ------------------------------------------------------------------ download
def pick_resource():
    d = fetch_json(CKAN)['result']
    lic = (d.get('license_id') or '') + ' ' + (d.get('license_title') or '')
    if 'cc-by' not in lic.lower() and 'creative commons attribution' not in lic.lower():
        die(f'the licence of the data set changed ({lic.strip()}); check it before using the data')
    best = None
    for res in d['resources']:
        m = re.search(r'sepa_(\w+)\.zip', res.get('url', ''))
        if not m or (res.get('format') or '').upper() != 'ZIP':
            continue
        day = m.group(1)
        dm = re.search(r'(\d{4}-\d\d-\d\d)', res.get('description') or '')
        stamp = dm.group(1) if dm else (res.get('last_modified') or '')[:10]
        if args.day != 'auto' and day != args.day:
            continue
        if best is None or stamp > best[0]:
            best = (stamp, day, res)
    if not best:
        die('no matching SEPA ZIP resource in the CKAN package')
    return best[0], best[2], d


def download(url, dest, expect, tries=4):
    """Whole-file download (Range is ignored by the server). A stall of 60 s or a size that differs from the
    published size starts the download again."""
    for i in range(tries):
        try:
            t0 = time.time()
            req = urllib.request.Request(url, headers={'User-Agent': UA})
            size = 0
            with urllib.request.urlopen(req, timeout=60) as r, open(dest, 'wb') as f:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    size += len(chunk)
            print(f'AR: downloaded {size / 1e6:.0f} MB in {time.time() - t0:.0f} s ({size / 1e6 / max(1, time.time() - t0):.1f} MB/s)', file=sys.stderr)
            if expect and abs(size - expect) > 0.01 * expect:
                raise RuntimeError(f'size {size} differs from the published size {expect}')
            return size
        except Exception as e:
            print(f'AR: download attempt {i + 1} failed: {e}', file=sys.stderr)
            time.sleep(10 * (i + 1))
    die('download failed')


def outer_entries(path):
    """Yields (name, bytes) of the entries of the outer ZIP read sequentially from the local headers."""
    with open(path, 'rb') as f:
        pos = 0
        while True:
            f.seek(pos)
            h = f.read(30)
            if len(h) < 30 or h[:4] != b'PK\x03\x04':
                return
            _, _, flag, comp, _, _, _, csize, _, nlen, elen = struct.unpack('<4sHHHHHIIIHH', h)
            if flag & 8 or csize == 0xFFFFFFFF:
                raise RuntimeError('unsupported ZIP layout (data descriptor or ZIP64)')
            name = f.read(nlen).decode('utf-8', 'replace')
            f.seek(pos + 30 + nlen + elen)
            raw = f.read(csize)
            if len(raw) != csize:
                raise RuntimeError(f'outer ZIP truncated inside {name}')
            pos += 30 + nlen + elen + csize
            if name.endswith('/'):
                continue
            yield name, (raw if comp == 0 else zlib.decompress(raw, -15))


# ------------------------------------------------------------------ pack sizes
W = {'kg': 1.0, 'kgs': 1.0, 'kgm': 1.0, 'kgr': 1.0, 'kilo': 1.0, 'kilos': 1.0, 'gr': .001, 'grs': .001, 'grm': .001, 'grms': .001, 'g': .001, 'gramos': .001, 'gm': .001}
V = {'l': 1.0, 'lt': 1.0, 'lts': 1.0, 'ltr': 1.0, 'ltrs': 1.0, 'litro': 1.0, 'litros': 1.0, 'ml': .001, 'cc': .001, 'cm3': .001, 'cmq': .001, 'cmc': .001, 'cl': .01}
C = {'un', 'u', 'uni', 'unid', 'unidad', 'unidades', 'ud', 'uds', 'ea', 'cu', 'pck', 'pack'}
NUM = r'(\d+(?:[.,]\d+)?)'
TOK = re.compile(NUM + r'\s*(kgs?|kgm|kgr|kilos?|grms?|grs?|gramos|gm|g|lts?|ltrs?|ltr|litros?|l|ml|cc|cm3|cmq|cmc|cl)(?![a-z])')
MULT = re.compile(r'(?<![\d.,])(\d{1,2})\s*[x*]\s*' + NUM + r'\s*(?:kgs?|kgm|grms?|grs?|gramos|g|lts?|ltrs?|ltr|litros?|l|ml|cc|cm3|cmq|cl)(?![a-z])')
BAD_PACK = re.compile(r'\bcombo\b|\bpack\b|\bpck\b|\+|\bpromo\b|\bx\s*\d{1,2}\s*(?:un|u|uni|unid|unidades)\b|\b\d{1,2}\s*(?:un|uni|unid|unidades|latas?|botellas?|sobres?|bolsas?|sachets?)\b')


def f(s):
    return float(s.replace(',', '.'))


def desc_pack(t, kind):
    """Pack content stated in the description: kg or l (kind 'kg'/'l'); None if absent."""
    last = None
    for m in TOK.finditer(t):
        u = m.group(2)
        if (kind == 'kg' and u in W) or (kind == 'l' and u in V):
            last = m
    if not last:
        return None
    u = last.group(2)
    amount = f(last.group(1)) * (W if kind == 'kg' else V)[u]
    mm = MULT.search(t)
    if mm:
        return None                                       # multipack: not taken as one article
    return amount if amount > 0 else None


def present_pack(qty, unit, kind):
    """Pack content from the presentation fields; None if unclear. Some traders write kg/l into a field
    labelled gr/ml (0.42 'gr'); anything below 10 in a gram/ml field is therefore only used if the
    description confirms it."""
    try:
        q = f(qty)
    except ValueError:
        return None, False
    u = unit.strip().lower().rstrip('.')
    if kind == 'kg' and u in W:
        amount, scaled = q * W[u], False
        if W[u] == .001 and q < 10:
            amount, scaled = q, True
        return amount, scaled
    if kind == 'l' and u in V:
        amount, scaled = q * V[u], False
        if V[u] in (.001, .01) and q < 10:
            amount, scaled = q, True
        return amount, scaled
    return None, False


def count_pack(qty, unit, t, text_only=False):
    """Number of pieces (eggs, rolls, nappies...) from the description and/or the presentation fields.
    A quantity of 1 in a unit-type field says nothing (it can be one pack); if both sources give a number
    they have to agree."""
    text = None
    if re.search(r'\b(?:1 2|media) docena\b|\b1/2 docena\b', t):
        text = 6
    elif re.search(r'\bdocena\b', t):
        text = 12
    elif re.search(r'\bmaple\b', t):
        m = re.search(r'\bmaple\b.*?(\d{2})\b', t)
        text = int(m.group(1)) if m else 30
    else:
        m = (re.search(r'(?<![a-z0-9])(?:x|por)\s*(\d{1,3})(?![\d.,]*\s*(?:g|gr|grs|kg|ml|cc|l|lt|m|mt|mts|cm)\b)(?![a-z])', t)
             or re.search(r'(?<![a-z0-9.,])(\d{1,3})\s*(?:un|uni|unid|unidades|u|rollos?|rol|cu|ud)\b', t))
        if m and 1 <= int(m.group(1)) <= 300:
            text = int(m.group(1))
    num = None
    u = unit.strip().lower().rstrip('.')
    if not text_only and u in C:
        try:
            q = f(qty)
            if q > 1 and q == int(q) and q <= 300:
                num = int(q)
        except ValueError:
            pass
    if text and num and text != num:
        return None
    return text or num


def article_pack(rule, desc, qty, unit):
    """(pack, why) with pack = content in the catalogue unit, or (None, reason)."""
    t = norm(desc).replace('-', ' ')
    kind = rule['_unit']
    if kind == 'piece':
        n = count_pack(qty, unit, t, bool(rule.get('text_only')))
        if rule.get('piece') and n:
            return float(n), ''
        return None, 'no piece count'
    if BAD_PACK.search(t) and not rule.get('allow_multi'):
        return None, 'multipack'
    if rule.get('fresh'):                                 # loose fruit and vegetables: sold by weight, quantity 1 kg, plain name
        u = unit.strip().lower().rstrip('.')
        try:
            ok = u in ('kg', 'kgm', 'kgr', 'kgs') and f(qty) == 1.0 and len(t.split()) <= 5
        except ValueError:
            ok = False
        if not ok or re.search(r'\b(?:iqf|cong|congelad\w*|cocid\w*|vacio|pelad\w*|organic\w*|mix|bandeja|baby|rallad\w*)\b', t):
            return None, 'not loose produce by the kilo'
        return 1.0, ''
    kinds = ['kg', 'l'] if (rule.get('liquid') and kind == 'kg') else [kind]
    for k in kinds:                                       # yoghurt and cream are counted per kg in the catalogue
        d = desc_pack(t, k)
        p, scaled = present_pack(qty, unit, k)
        if d and p:
            if abs(d - p) <= 0.03 * d:
                return d, ''
            return None, 'description and presentation disagree'
        if d:
            return d, ''
        if p and not scaled:
            return p, ''
    return None, 'no clear pack size'


# ------------------------------------------------------------------ matching
_memo = {}


def match(desc, qty, unit):
    key = (desc, qty, unit)
    hit = _memo.get(key, 0)
    if hit != 0:
        return hit
    res = None
    t = norm(desc)
    t = re.sub(r'[.,;:/()\-]+', ' ', t)
    t = re.sub(r'\s+', ' ', t).strip()
    first = t.find(' ')
    limit = t.find(' ', first + 1) if first >= 0 else len(t)
    limit = len(t) if limit < 0 else limit
    for r in rules:
        ok = False
        for p in r['_any']:
            m = p.search(t)
            if m and ((m.start() == 0 if r.get('first') else m.start() < limit) or r.get('anywhere')):
                ok = True
                break
        if not ok or any(n.search(t) for n in r['_none']):
            continue
        pack, why = article_pack(r, desc, qty, unit)
        if pack is None:
            res = ('reject', r['pid'], why)
        else:
            if r.get('liquid') and r['_unit'] == 'kg':
                pass
            res = (r['pid'], pack, r)
        break
    if len(_memo) > 700_000:
        _memo.clear()
    _memo[key] = res
    return res


# ------------------------------------------------------------------ promotions
END = re.compile(r'hasta(?: el)?\s*(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})')
START = re.compile(r'desde(?: el)?\s*(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})')
CONDITIONAL = re.compile(r'\d\s*x\s*\d|segunda|2da|2do|lleva|llevand|comprando|a partir de|minimo|unidades? de|cada\s+\d|tarjeta|jubilad|banco|cuenta dni|mercado ?pago|modo|clarin|club|socios?|app\b|cupon|credito|debito|billetera|\bbna\b|naranja x|con dni')


def mkdate(d, m, y):
    y = int(y)
    y += 2000 if y < 100 else 0
    try:
        return datetime.date(y, int(m), int(d))
    except ValueError:
        return None


def promo_end(leyenda):
    t = norm(leyenda)
    if CONDITIONAL.search(t):
        return None
    e = END.search(t)
    if not e:
        return None
    end = mkdate(*e.groups())
    s = START.search(t)
    start = mkdate(*s.groups()) if s else None
    if not end or end < TODAY or (end - TODAY).days > 60 or (start and start > TODAY):
        return None
    return end


# ------------------------------------------------------------------ main pass
def chain_of(banner):
    t = norm(banner)
    for c in chain_defs:
        if any(p.search(t) for p in c['_any']):
            return c
    return None


def parse_comercio(text):
    out = {}
    lines = [l for l in text.replace('\r', '').split('\n') if l.strip()]
    hdr = None
    for l in lines:
        cells = [c.strip().lstrip('﻿') for c in l.split('|')]
        if cells and cells[0] == 'id_comercio':
            hdr = cells
            continue
        if hdr and len(cells) >= len(hdr):
            row = dict(zip(hdr, cells))
            out[(row['id_comercio'], row['id_bandera'])] = row
    return out


class Agg:
    __slots__ = ('skus', 'rows')

    def __init__(self):
        self.skus = {}                                    # sku -> {unit price: count}
        self.rows = 0


# (chain id) -> pid -> sku -> {price: count};   promos: chain -> pid -> sku -> [n_promo, [(sale, regular, end)]]
agg = collections.defaultdict(lambda: collections.defaultdict(dict))
promo = collections.defaultdict(lambda: collections.defaultdict(dict))
sku_rows = collections.defaultdict(int)
stats = collections.Counter()
rej = collections.Counter()
rej_ex = {}
chain_meta = {}
unknown_banners = set()
per_chain_rows = collections.Counter()
example = {}                                              # (chain, pid) -> description of one matched article


def read_products(inner, comercio, bandera_ids):
    name = [n for n in inner.namelist() if n.lower().endswith('productos.csv')][0]
    with inner.open(name) as fh:
        head = fh.readline()
        try:
            head.decode('utf-8')
            enc = 'utf-8'
        except UnicodeDecodeError:
            enc = 'cp1252'
        cols = [c.strip().lstrip('﻿') for c in head.decode(enc, 'replace').strip().split('|')]
        ix = {c: i for i, c in enumerate(cols)}
        need = ['id_bandera', 'productos_ean', 'id_producto', 'productos_descripcion', 'productos_cantidad_presentacion',
                'productos_unidad_medida_presentacion', 'productos_precio_lista']
        if any(c not in ix for c in need):
            raise RuntimeError('unknown productos.csv header: ' + head[:200].decode(enc, 'replace'))
        i_b, i_e, i_i, i_d, i_q, i_u, i_p = (ix[c] for c in need)
        i_p1, i_l1 = ix.get('productos_precio_unitario_promo1'), ix.get('productos_leyenda_promo1')
        width = len(cols)
        for raw in fh:
            stats['rows'] += 1
            r = raw.decode(enc, 'replace').rstrip('\r\n').split('|')
            if len(r) < width - 1:
                stats['broken lines'] += 1
                continue
            chain = bandera_ids.get(r[i_b].strip())
            if chain is None:
                continue
            desc, qty, unit = r[i_d].strip(), r[i_q].strip(), r[i_u].strip()
            m = match(desc, qty, unit)
            if m is None:
                continue
            if m[0] == 'reject':
                rej[(m[1], m[2])] += 1
                rej_ex.setdefault((m[1], m[2]), desc)
                continue
            pid, pack, rule = m
            try:
                price = float(r[i_p])
            except ValueError:
                continue
            if not 0 < price < 100_000_000:
                continue
            up = price / pack
            sku = r[i_e].strip().lstrip('0') or r[i_i].strip() or desc
            if len(sku) < 6 or sku in ('0', ''):
                sku = desc
            d = agg[chain][pid].setdefault(sku, {})
            key = round(up, 4)
            if key in d:
                d[key] += 1
            elif len(d) < 60:
                d[key] = 1
            sku_rows[(chain, pid, sku)] += 1
            example.setdefault((chain, pid, sku), desc)
            per_chain_rows[chain] += 1
            stats['matched rows'] += 1
            if i_p1 is not None and len(r) > i_l1:
                try:
                    sp = float(r[i_p1])
                except ValueError:
                    sp = 0
                if 0 < sp < price * 0.98 and sp >= price * 0.2:
                    end = promo_end(r[i_l1])
                    if end:
                        pm = promo[chain][pid].setdefault(sku, [0, []])
                        pm[0] += 1
                        if len(pm[1]) < 30:
                            pm[1].append((sp / pack, up, end))


def run(zip_path):
    stale = []
    t_start = time.time()
    for name, data in outer_entries(zip_path):
        if not name.lower().endswith('.zip'):
            continue
        try:
            inner = zipfile.ZipFile(io.BytesIO(data))
            cname = [n for n in inner.namelist() if n.lower().endswith('comercio.csv')][0]
            raw = inner.read(cname)
            try:
                text = raw.decode('utf-8-sig')
            except UnicodeDecodeError:
                text = raw.decode('cp1252')
            com = parse_comercio(text)
            bandera_ids = {}
            for (cid, bid), row in com.items():
                upd = row.get('comercio_ultima_actualizacion', '')[:10]
                try:
                    age = (TODAY - datetime.date.fromisoformat(upd)).days
                except ValueError:
                    age = 999
                c = chain_of(row.get('comercio_bandera_nombre', ''))
                if c is None:
                    unknown_banners.add(row.get('comercio_bandera_nombre', '').strip())
                    continue
                if age > args.max_age_days:
                    stale.append(f'{c["name"]} (last update {upd})')
                    continue
                bandera_ids[bid] = c['id']
                chain_meta[c['id']] = c
            if not bandera_ids:
                continue
            before = stats['matched rows']
            read_products(inner, com, bandera_ids)
            print(f'AR: {name.split("/")[-1][:40]} {len(data) / 1e6:.0f} MB: {stats["matched rows"] - before} matched rows ({time.time() - t_start:.0f} s)', file=sys.stderr)
        except Exception as e:
            print(f'AR: skipped {name}: {e}', file=sys.stderr)
            stats['skipped files'] += 1
        del data
    return stale


# ------------------------------------------------------------------ run
stamp, res, pkg = pick_resource() if not args.zip else ('local', {'url': '', 'size': 0}, {'name': 'sepa-precios'})
zip_path = args.zip
if not zip_path:
    age = (TODAY - datetime.date.fromisoformat(stamp)).days
    if age > args.max_age_days:
        die(f'the newest SEPA file is from {stamp}, older than {args.max_age_days} days')
    zip_path = os.path.join(args.cache, os.path.basename(res['url']))
    download(res['url'], zip_path, res.get('size'))
t0 = time.time()
stale = run(zip_path)
if not args.keep_zip and not args.zip and os.path.exists(zip_path):
    os.remove(zip_path)
if not agg:
    die('no price could be built (unknown file layout or no current trader)')
if stats['skipped files'] > 3:
    die(f'{stats["skipped files"]} nested files could not be read')

# ------------------------------------------------------------------ chain prices
sku_price = {}                                            # (chain, pid) -> [(sku, median branch price, branches)]
for ch, byp in agg.items():
    for pid, skus in byp.items():
        lst = []
        for sku, d in skus.items():
            vals = sorted(d)
            tot = sum(d.values())
            half, acc = tot / 2, 0
            for v in vals:
                acc += d[v]
                if acc >= half:
                    med = v
                    break
            lst.append((sku, med, tot))
        sku_price[(ch, pid)] = lst
pooled = collections.defaultdict(list)
for (ch, pid), lst in sku_price.items():
    pooled[pid] += [x[1] for x in lst]
pooled_med = {pid: statistics.median(v) for pid, v in pooled.items() if len(v) >= 5}
rejects = []
final = collections.defaultdict(dict)
for (ch, pid), lst in sku_price.items():
    if pid not in pooled_med:
        continue
    m = pooled_med[pid]
    keep = []
    for sku, v, n in lst:
        if 0.25 * m <= v <= 4 * m:
            keep.append((sku, v, n))
        else:
            rejects.append(f'{pid} {ch} sku {sku}: unit price {v:.2f} vs median {m:.2f}')
    rule_min = max([r.get('min', args.min_skus) for r in rules if r['pid'] == pid] or [args.min_skus])
    if len(keep) >= min(rule_min, args.min_skus) and keep:
        final[ch][pid] = (statistics.median(v for _, v, _ in keep), len(keep), keep)
# chain level plausibility against the other chains
cross = collections.defaultdict(list)
for ch, byp in final.items():
    for pid, (v, n, _) in byp.items():
        cross[pid].append(v)
for ch, byp in final.items():
    for pid in list(byp):
        if len(cross[pid]) >= 3:
            m = statistics.median(cross[pid])
            if not 0.4 * m <= byp[pid][0] <= 2.5 * m:
                rejects.append(f'{pid} {ch}: chain price {byp[pid][0]:.2f} vs chain median {m:.2f}')
                del byp[pid]

stamp_d = stamp if stamp != 'local' else TODAY.isoformat()
out_chains, prices, per_chain = [], [], {}
samples = []
for ch in sorted(final, key=lambda c: chain_meta[c]['name']):
    byp = final[ch]
    if len(byp) < args.min_products:
        continue
    cidx = len(out_chains)
    out_chains.append({'id': ch, 'name': chain_meta[ch]['name'], 'type': 'retailer', 'obs': per_chain_rows[ch], 'source': 0})
    per_chain[chain_meta[ch]['name']] = len(byp)
    for pid in sorted(byp):
        v, n, keep = byp[pid]
        prices.append([pid, cidx, round(v, 4), n, stamp_d, 3])
        mid = sorted(keep, key=lambda k: abs(k[1] - v))[0]
        samples.append(f'{chain_meta[ch]["name"]} | {example.get((ch, pid, mid[0]), "?")} -> {pid} | {v:.2f} ARS/{products[pid]["unit"]} (median of {n} articles) | {stamp_d}')
        pm = promo.get(ch, {}).get(pid)
        if pm:
            on = [(sk, p) for sk, p in pm.items() if p[0] >= 0.5 * sku_rows[(ch, pid, sk)]]
            sales = [(statistics.median(x[0] for x in p[1]), statistics.median(x[1] for x in p[1]), min(x[2] for x in p[1])) for _, p in on]
            sales = [s for s in sales if 0.25 * pooled_med[pid] <= s[0] <= 4 * pooled_med[pid]]
            if sales:
                sale = statistics.median(s[0] for s in sales)
                reg = statistics.median(s[1] for s in sales)
                end = min(s[2] for s in sales)
                if sale < reg * 0.98:
                    prices.append([pid, cidx, round(sale, 4), len(sales), stamp_d, 4, end.isoformat(), round(reg, 4)])
if not prices:
    die('no prices produced')
src = [{'id': 'ar_sepa', 'name': 'Precios Claros - Base SEPA (' + stamp_d + ')',
        'url': 'https://datos.produccion.gob.ar/dataset/sepa-precios',
        'licence': 'Creative Commons Attribution 4.0 (CC BY 4.0)',
        'publisher': 'Secretaría de Comercio Interior, Argentina'}]
doc = {'country': 'AR', 'currency': 'ARS', 'generated': TODAY.isoformat(), 'sources': src, 'chains': out_chains, 'prices': prices}
dest = os.path.join(args.out, 'AR.part.json')
raw = json.dumps(doc, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
if len(raw) > 800_000:
    die(f'output is {len(raw)} bytes, more than the 800 KB limit')
with open(dest, 'wb') as fh:
    fh.write(raw)
with open(os.path.join(args.cache, 'samples_ar.txt'), 'w', encoding='utf-8') as fh:
    fh.write('\n'.join(samples) + '\n')
with open(os.path.join(args.cache, 'rejects_ar.log'), 'w', encoding='utf-8') as fh:
    fh.write('\n'.join(rejects) + '\n\n# pack size rejects (rule, reason, count, example)\n')
    for (pid, why), n in rej.most_common():
        fh.write(f'{pid}\t{why}\t{n}\t{rej_ex[(pid, why)]}\n')
try:
    import resource
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    rss_mb = rss / 1e6 if sys.platform == 'darwin' else rss / 1e3
except Exception:
    rss_mb = -1
print(f'AR: {len(out_chains)} chains, {len(prices)} rows ({sum(1 for p in prices if p[5] == 4)} promotions), '
      f'{len({p[0] for p in prices})} catalogue products, {len(raw) / 1e3:.0f} KB, source file {stamp_d}; '
      f'{stats["rows"]} source rows read, {stats["matched rows"]} matched, {sum(rej.values())} pack rejects, '
      f'{len(rejects)} price rejects; processing {time.time() - t0:.0f} s, peak memory {rss_mb:.0f} MB; stale traders ignored: {stale}; banners not in the map: {sorted(unknown_banners)}; rows per chain: {per_chain}')
