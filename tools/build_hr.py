#!/usr/bin/env python3
"""Croatia: current shelf and promotion prices from the chains' own price lists.

Source : Every retail chain in Croatia must publish a machine-readable price
         list per store every day (Pravilnik o načinu objave cjenika
         proizvoda, NN 132/2026, before that NN 75/2025 and 101/2026): article,
         code, brand, net quantity, unit, retail price, special-sale flag or
         price, unit price, barcode, anchor price. The files are published for
         consumers and for automated comparison tools. We read them from each
         chain's own website (no third-party archive):
           Konzum    https://www.konzum.hr/cjenici
           Spar      https://www.spar.hr/datoteke_cjenici/Cjenik<YYYYMMDD>.json
           Kaufland  https://www.kaufland.hr/akcije-novosti/popis-mpc.html
           Plodine   https://www.plodine.hr/info-o-cijenama
           Studenac  https://www.studenac.hr/popis-maloprodajnih-cijena
         A sample of stores per chain is read (prices are set nationally).
         Art. 5 of the rulebook obliges the trader to allow software and
         automated programs to collect the data. Konzum and Spar are held
         back (see HELD_BACK) until their terms of use are cleared.
Output : <out>/HR.part.json - chains of type "retailer", kind 3 (regular shelf
         price) and kind 4 (special-sale price on the day of the lists).

Nothing is invented: an article counts only when its name matches a catalogue
product by the keyword rules in catalog/rules_hr.json and its package size can
be read from the list or from the name.
"""
import argparse, collections, csv, datetime, html, io, json, os, re, statistics, sys, urllib.request, zipfile
import xml.etree.ElementTree as ET
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pricelib import UA, norm, lower_quartile

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default='catalog')
ap.add_argument('--cache', default='work/hr_cache')
ap.add_argument('--out', default='work/parts')
ap.add_argument('--today', default=None)
ap.add_argument('--max-stores', type=int, default=25, help='store lists read per chain')
ap.add_argument('--max-age', type=int, default=3)
ap.add_argument('--min-products', type=int, default=10)
ap.add_argument('--include-held-back', action='store_true',
                help='also read the chains in HELD_BACK (only after their terms are cleared)')
ap.add_argument('--only', default=None, help='comma separated chain keys (testing)')
ap.add_argument('--local', default=None, help='folder with <chain>/ sample files instead of downloading (testing)')
args = ap.parse_args()

TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json')))}
rules = json.load(open(os.path.join(args.catalog, 'rules_hr.json')))
for r in rules:
    r['_any'] = [re.compile(x) for x in r['any']]
    r['_none'] = [re.compile(x) for x in r['none']]
os.makedirs(args.out, exist_ok=True)
os.makedirs(args.cache, exist_ok=True)


def get(url, limit=400_000_000, timeout=180):
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise RuntimeError('file too large')
    return data


def text(raw):
    for enc in ('utf-8-sig', 'cp1250'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode('utf-8', 'replace')


def num(s):
    s = (s or '').strip().replace('€', '').replace(' ', '')
    if s.count(',') == 1 and s.count('.') == 0:
        s = s.replace(',', '.')
    elif s.count(',') == 1 and s.count('.') >= 1:
        s = s.replace('.', '').replace(',', '.')
    try:
        return float(s)
    except ValueError:
        return None


def spread(items, n):
    """At most n items, evenly spread over the list (stores of all regions)."""
    if len(items) <= n:
        return items
    step = len(items) / n
    return [items[int(i * step)] for i in range(n)]


HOUSE = re.compile(r'^(?:klc|kbio|k-?bio|k-?classic|k-?free|k-?fav|k-?gold|k plus|s budget|spar natur pur|spar)\b\.?\s*')


def match(name, brand=''):
    """First rule whose keyword stands among the first two words of the article
    name, after a leading brand ("JABUKA IDARED" is an apple, "BOMBON SUMI
    JABUKA" is not; "Z bregov trajno mlijeko" is milk)."""
    raw = re.sub(HOUSE, '', norm(name)).strip()
    t = raw
    b = re.sub(r'[^a-z0-9 ]', '', norm(brand)).strip()
    plain = re.sub(r'[^a-z0-9 ]', '', t)
    if b and len(b) > 1 and plain.startswith(b + ' '):
        t = ' '.join(t.split()[len(b.split()):])               # drop the brand in front
    words = [m.end() for m in re.finditer(r'\S+', t)]
    limit = words[1] if len(words) > 1 else len(t)
    for r in rules:
        for p in r['_any']:
            # staples: the product word must open the name itself ("BANANA", "KBio.Banana kg");
            # a brand in front ("CEDEVITA LIMUN", "COK.BANANA") makes it another product
            m = p.search(raw) if r.get('first') else p.search(t)
            if m and (m.start() == 0 if r.get('first') else m.start() < limit):
                if not any(n.search(t) for n in r['_none']):
                    return r['pid']
                break
    return None


SIZE = re.compile(r'(?:(\d{1,2})\s*[x×]\s*)?(\d+(?:[.,]\d+)?)\s*(kg|g|gr|ml|cl|dl|l|lit)\b')
FACTOR = {'kg': 1.0, 'g': 0.001, 'gr': 0.001, 'l': 1.0, 'lit': 1.0, 'ml': 0.001, 'cl': 0.01, 'dl': 0.1}
COUNT = re.compile(r'\b(\d{1,3})\s*/\s*1\b|\b(\d{1,3})\s*(?:kom|kom\.|rol|role|rola|kos|komada)\b|\b[sml]\s?(\d{1,2})\b|\bx\s?(\d{1,3})\b')
NETO = re.compile(r'(\d+(?:[.,]\d+)?)\s*(kg|g|l|ml|ko|kom)?', re.I)


def quantity(pid, name, neto=None, neto_unit=None):
    """Amount of the article in the product's unit (kg, l or pieces), or None."""
    want = products[pid]['unit']
    t = norm(name)
    if want == 'piece':
        m = COUNT.search(t)
        if m:
            n = int(next(g for g in m.groups() if g))
            return n if 1 <= n <= 120 else None
        if neto and neto_unit in ('ko', 'kom') and 1 < neto <= 120:
            return neto
        return None
    named = list(SIZE.finditer(t))
    if neto and neto_unit in ('kg', 'g', 'l', 'ml') and not (named and abs(neto - 1.0) < 1e-9):
        q = neto * (0.001 if neto_unit in ('g', 'ml') else 1)
        is_l = neto_unit in ('l', 'ml')
        if q >= 0.05 and ((want == 'l') == is_l or (want == 'kg' and pid in ('g_yogurt', 'g_sourcream'))):
            return q
    sizes = list(SIZE.finditer(t))
    if sizes:
        m = sizes[-1]
        is_l = m.group(3) in ('ml', 'cl', 'dl', 'l', 'lit')
        if (want == 'l') != is_l and not (want == 'kg' and pid in ('g_yogurt', 'g_sourcream')):
            return None
        q = float(m.group(2).replace(',', '.')) * FACTOR[m.group(3)] * (int(m.group(1)) if m.group(1) else 1)
        return q if q >= 0.05 else None             # sachets and samples are no shopping size
    if re.search(r'\b(kg|/kg|po kg|rinfuza|vag)\b', t) and want == 'kg':
        return 1.0
    return None


def parse_neto(s, unit=None):
    m = NETO.search((s or '').replace(',', '.'))
    if not m:
        return None, None
    try:
        q = float(m.group(1))
    except ValueError:
        return None, None
    u = (m.group(2) or unit or '').lower()
    u = {'kom': 'ko', 'kos': 'ko'}.get(u, u)
    return q, u


# ---------------------------------------------------------------- chain readers
# Each yields (store, sku, name, price, on_sale, sale_price, neto, neto_unit, brand)
def rows_csv(raw, delim=None):
    t = text(raw).replace('\x00', '')
    first = t.split('\n', 1)[0]
    if delim is None:
        delim = max((';', ',', '\t'), key=first.count)
    reader = csv.reader(io.StringIO(t, newline=''), delimiter=delim)
    header = [norm(h) for h in next(reader, [])]
    return header, reader


def col(header, *keys):
    for i, h in enumerate(header):
        if all(k in h for k in keys):
            return i
    return None


def read_konzum(raw, store):
    h, rd = rows_csv(raw, ',')
    c = dict(name=col(h, 'naziv proizvoda'), sku=col(h, 'sifra'), neto=col(h, 'neto'), price=col(h, 'maloprodajna'),
             flag=col(h, 'poseban oblik prodaje'), brand=col(h, 'marka'))
    for r in rd:
        try:
            q, u = parse_neto(r[c['neto']])
            yield store, r[c['sku']], r[c['name']], num(r[c['price']]), r[c['flag']].strip().upper() == 'DA', None, q, u, r[c['brand']]
        except (IndexError, TypeError):
            continue


def read_spar(raw, store):
    h, rd = rows_csv(raw, ';')
    c = dict(name=col(h, 'naziv'), sku=col(h, 'sifra'), neto=col(h, 'neto'), unit=col(h, 'jedinica mjere'),
             price=col(h, 'mpc'), brand=col(h, 'marka'))
    for r in rd:
        try:
            flag = r[c['price'] + 1].strip().upper()
            q, u = parse_neto(r[c['neto']], norm(r[c['unit']]))
            yield store, r[c['sku']], r[c['name']], num(r[c['price']]), flag == 'DA', None, q, u, r[c['brand']]
        except (IndexError, TypeError):
            continue


def read_kaufland(raw, store):
    h, rd = rows_csv(raw, '\t')
    c = dict(name=col(h, 'naziv proizvoda'), sku=col(h, 'sifra'), price=col(h, 'maloprod'), akc=col(h, 'akc'),
             sale=col(h, 'poseb'), qty=col(h, 'kol.jed'), unit=col(h, 'jed.mj. ('), up=col(h, 'cijena jed'),
             brand=col(h, 'marka'))
    for r in rd:
        try:
            on_sale = r[c['akc']].strip().upper() == 'A'
            sale = num(r[c['sale']]) if c['sale'] is not None else None
            u = norm(r[c['unit']]) if c['unit'] is not None else ''
            q = None
            if u in ('kg', 'l'):
                price, up = num(r[c['price']]), num(r[c['up']])
                q = price / up if price and up else None
            yield store, r[c['sku']], r[c['name']], num(r[c['price']]), on_sale, sale, q, u if q else None, r[c['brand']]
        except (IndexError, TypeError, ZeroDivisionError):
            continue


def read_plodine(raw, store):
    h, rd = rows_csv(raw, ';')
    c = dict(name=col(h, 'naziv proizvoda'), sku=col(h, 'sifra'), neto=col(h, 'neto'), unit=col(h, 'jedinica'),
             price=col(h, 'mpc'), flag=col(h, 'poseban oblik prodaje'), avail=col(h, 'dostupno'), brand=col(h, 'marka'))
    for r in rd:
        try:
            if c['avail'] is not None and 'nedostup' in norm(r[c['avail']]):
                continue
            q, u = parse_neto(r[c['neto']])
            yield store, r[c['sku']], r[c['name']], num(r[c['price']]), r[c['flag']].strip().upper() == 'DA', None, q, u, r[c['brand']]
        except (IndexError, TypeError):
            continue


def read_studenac(raw, store):
    root = ET.fromstring(raw)
    for p in root.iter('Proizvod'):
        g = lambda k: (p.findtext(k) or '').strip()
        reg, sale = num(g('MaloprodajnaCijena')), num(g('MaloprodajnaCijenaAkcija'))
        on_sale = g('PosebniOblikProdaje').upper() == 'DA' and sale is not None
        yield store, g('SifraProizvoda'), g('NazivProizvoda'), reg if reg else sale, on_sale, sale, None, None, g('MarkaProizvoda')


# ---------------------------------------------------------------- discovery
def recent_days():
    return [TODAY - datetime.timedelta(days=d) for d in range(0, args.max_age + 1)]


def konzum():
    for day in recent_days():
        page = text(get(f'https://www.konzum.hr/cjenici?date={day.isoformat()}', 5_000_000))
        links = [html.unescape(x) for x in re.findall(r'href="(https://[^"]+\.CSV)"', page, re.I)]
        if links:
            for url in spread(links, args.max_stores):
                yield day, url, get(url, 30_000_000), read_konzum
            return


def spar():
    for day in recent_days():
        try:
            idx = json.loads(get(f'https://www.spar.hr/datoteke_cjenici/Cjenik{day:%Y%m%d}.json', 5_000_000))
        except Exception:
            continue
        files = [f['URL'] for f in idx.get('files', []) if f.get('URL', '').lower().endswith('.csv')]
        for url in spread(files, args.max_stores):
            yield day, url, get(url, 30_000_000), read_spar
        return


def kaufland():
    page = text(get('https://www.kaufland.hr/akcije-novosti/popis-mpc.html', 10_000_000))
    links = sorted(set(html.unescape(x) for x in re.findall(r'href="(https://www\.kaufland\.hr/content/dam/[^"]+\.csv)"', page)))
    dated = collections.defaultdict(list)
    for url in links:
        m = re.search(r'_(\d{8})_\d{4}\.csv$', url)
        if m:
            dated[m.group(1)].append(url.replace(' ', '%20'))
    if not dated:
        return
    newest = max(dated)
    day = datetime.datetime.strptime(newest, '%Y%m%d').date()
    for url in spread(sorted(dated[newest]), args.max_stores):
        yield day, url, get(url, 30_000_000), read_kaufland


def newest_zip(page_url, pattern, date_fmt):
    page = text(get(page_url, 10_000_000))
    best = None
    for url in set(re.findall(pattern, page)):
        m = re.search(r'(\d{2}_\d{2}_\d{4}|\d{4}-\d{2}-\d{2})', url)
        if not m:
            continue
        day = datetime.datetime.strptime(m.group(1), date_fmt).date()
        if best is None or day > best[0]:
            best = (day, url)
    return best


def plodine():
    best = newest_zip('https://www.plodine.hr/info-o-cijenama', r'https://www\.plodine\.hr/cjenici/cjenici_[0-9_]+\.zip', '%d_%m_%Y')
    if not best:
        return
    day, url = best
    z = zipfile.ZipFile(io.BytesIO(get(url)))
    for name in spread(sorted(n for n in z.namelist() if n.lower().endswith('.csv')), args.max_stores):
        yield day, name, z.read(name), read_plodine


def studenac():
    best = newest_zip('https://www.studenac.hr/popis-maloprodajnih-cijena', r'https://www\.studenac\.hr/cjenici/PROIZVODI-[0-9-]+\.zip', '%Y-%m-%d')
    if not best:
        return
    day, url = best
    outer = zipfile.ZipFile(io.BytesIO(get(url)))
    inner = [n for n in outer.namelist() if n.lower().endswith('.zip')]
    members = []
    for n in inner:
        zi = zipfile.ZipFile(io.BytesIO(outer.read(n)))
        members += [(zi, m) for m in zi.namelist() if m.lower().endswith('.xml')]
    xml_direct = [(outer, m) for m in outer.namelist() if m.lower().endswith('.xml')]
    for zi, m in spread(sorted(members + xml_direct, key=lambda x: x[1]), args.max_stores):
        yield day, m, zi.read(m), read_studenac


CHAINS = {'konzum': ('Konzum', konzum), 'spar': ('Spar', spar), 'kaufland': ('Kaufland', kaufland),
          'plodine': ('Plodine', plodine), 'studenac': ('Studenac', studenac)}
SOURCE_URL = {'konzum': 'https://www.konzum.hr/cjenici', 'spar': 'https://www.spar.hr/usluge/cjenici',
              'kaufland': 'https://www.kaufland.hr/akcije-novosti/popis-mpc.html',
              'plodine': 'https://www.plodine.hr/info-o-cijenama',
              'studenac': 'https://www.studenac.hr/popis-maloprodajnih-cijena'}
# Chains whose lists are not used for now (the readers stay):
HELD_BACK = {
    # General terms of konzum.hr, section 8: any commercial use of the site's
    # content needs Konzum's prior consent; not resolved for the statutory lists.
    'konzum': 'terms of use restrict commercial use',
    # Terms of spar.hr could not be read (the site refuses automated requests).
    'spar': 'terms of use not verified',
}
LOCAL_READERS = {'konzum': read_konzum, 'spar': read_spar, 'kaufland': read_kaufland, 'plodine': read_plodine,
                 'studenac': read_studenac}


def local(key):
    folder = os.path.join(args.local, key)
    for f in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        yield TODAY - datetime.timedelta(days=1), f, open(os.path.join(folder, f), 'rb').read(), LOCAL_READERS[key]


# ---------------------------------------------------------------- collect
data = {}      # key -> pid -> sku -> {'reg': [], 'sale': [], 'stores': set()}
days = {}
for key, (label, discover) in CHAINS.items():
    if args.only and key not in args.only.split(','):
        continue
    if key in HELD_BACK and not args.include_held_back:
        print(f'{label}: held back ({HELD_BACK[key]})')
        continue
    per = collections.defaultdict(dict)
    n_files = 0
    try:
        for day, store, raw, reader in (local(key) if args.local else discover()):
            n_files += 1
            days[key] = day
            for st, sku, name, price, on_sale, sale, q, u, brand in reader(raw, store):
                pid = match(name, brand)
                if not pid or not price or price <= 0:
                    continue
                qty = quantity(pid, name, q, u)
                if not qty:
                    continue
                rec = per[pid].setdefault(sku or norm(name), {'reg': [], 'sale': [], 'stores': set(), 'name': name})
                rec['stores'].add(st)
                if on_sale:
                    rec['sale'].append((sale or price) / qty)
                    if sale and price > sale * 1.02:
                        rec['reg'].append(price / qty)
                else:
                    rec['reg'].append(price / qty)
    except Exception as e:                     # one chain's site must not stop the others
        print(f'HR {label}: {e}', file=sys.stderr)
    if key in days and (TODAY - days[key]).days > args.max_age:
        print(f'HR {label}: newest list {days[key]} is too old', file=sys.stderr)
        continue
    print(f'HR {label}: {n_files} store lists, {sum(len(v) for v in per.values())} matching articles', file=sys.stderr)
    if per:
        data[key] = per

pooled = collections.defaultdict(list)
for per in data.values():
    for pid, skus in per.items():
        pooled[pid] += [statistics.median(s['reg']) for s in skus.values() if s['reg']]
med = {pid: statistics.median(v) for pid, v in pooled.items() if len(v) >= 3}

out_chains, sources, prices = [], [], []
for key, per in data.items():
    day = days[key]
    rows = []
    for pid, skus in per.items():
        if pid not in med:
            continue
        ok = lambda x: 0.4 * med[pid] <= x <= 2.5 * med[pid]
        regs = [statistics.median(s['reg']) for s in skus.values() if s['reg'] and ok(statistics.median(s['reg']))]
        if not regs:
            continue
        reg = lower_quartile(regs)
        sale = None
        for s in skus.values():
            if not s['sale'] or len(s['sale']) < 0.5 * (len(s['sale']) + len(s['reg'])):
                continue                       # not a chain-wide special sale
            sp = statistics.median(s['sale'])
            rp = statistics.median(s['reg']) if s['reg'] else None
            if ok(sp) and sp < reg * 0.98 and (sale is None or sp < sale[0]):
                sale = (sp, rp)
        rows.append((pid, reg, len(regs), sale))
    if len(rows) < args.min_products:
        print(f'HR {CHAINS[key][0]}: only {len(rows)} products - left out', file=sys.stderr)
        continue
    cidx = len(out_chains)
    out_chains.append({'id': key, 'name': CHAINS[key][0], 'type': 'retailer', 'source': len(sources)})
    sources.append({'id': 'hr_cjenik_' + key, 'name': f'{CHAINS[key][0]} – cjenik (NN 132/2026)',
                    'url': SOURCE_URL[key], 'licence': 'statutory public price list', 'publisher': CHAINS[key][0]})
    valid_to = (day + datetime.timedelta(days=1)).isoformat()
    for pid, reg, n, sale in rows:
        prices.append([pid, cidx, round(reg, 4), n, day.isoformat(), 3])
        if sale:
            row = [pid, cidx, round(sale[0], 4), n, day.isoformat(), 4, valid_to]
            if sale[1] and sale[1] > sale[0]:
                row.append(round(sale[1], 4))
            prices.append(row)

doc = {'country': 'HR', 'currency': 'EUR', 'generated': TODAY.isoformat(),
       'sources': sources, 'chains': out_chains, 'prices': prices}
json.dump(doc, open(os.path.join(args.out, 'HR.part.json'), 'w'), ensure_ascii=False, separators=(',', ':'))
print(f'HR: {len(out_chains)} chains, {len(prices)} rows, {sum(1 for p in prices if p[5] == 4)} sale rows')
