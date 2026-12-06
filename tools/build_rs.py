#!/usr/bin/env python3
"""Serbia: current retailer price lists from the national open data portal.

Source : data.gov.rs - price lists that traders must publish under the
         "Pravilnik o uslovima, sadrzaju i nacinu objavljivanja cenovnika".
         Licence: Serbian Open Data Licence (https://data.gov.rs/sr/terms/):
         commercial re-use, adaptation, redistribution; attribution with the
         source, download date, address and a note of changes.
Output : <out>/RS.part.json - chains of type "retailer" with kind 3 (regular
         price) and kind 4 (sale price with end date) rows.

Nothing is invented: a price exists only where a trader's own current list
(VAZECI_CENOVNIK) contains an article that matches a catalogue product by the
keyword rules in catalog/rules_rs.json.
"""
import argparse, csv, datetime, io, json, os, re, statistics, sys, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pricelib import norm, lower_quartile, fetch, fetch_json, slug

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default='catalog')
ap.add_argument('--cache', default='work/rs_cache', help='folder for downloaded CSV files')
ap.add_argument('--out', default='work/parts')
ap.add_argument('--today', default=None)
ap.add_argument('--no-download', action='store_true', help='use files already in --cache')
ap.add_argument('--min-products', type=int, default=10)
args = ap.parse_args()

TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json')))}
rules = json.load(open(os.path.join(args.catalog, 'rules_rs.json')))
for r in rules:
    r['_any'] = [re.compile(x) for x in r['any']]
    r['_none'] = [re.compile(x) for x in r['none']]
os.makedirs(args.cache, exist_ok=True)
os.makedirs(args.out, exist_ok=True)

API = 'https://data.gov.rs/api/1/datasets/?q=%D0%9F%D1%80%D0%B0%D0%B2%D0%B8%D0%BB%D0%BD%D0%B8%D0%BA%D1%83&page_size=100'


def discover():
    out, url = [], API
    while url:
        d = fetch_json(url)
        for ds in d.get('data', []):
            if 'cenovnik' not in norm(ds.get('title', '')):
                continue
            csvs = [r for r in ds.get('resources', [])
                    if (r.get('format') or '').lower() == 'csv' and 'ean.csv' not in r['url'].lower()]
            if not csvs:
                continue
            out.append({'id': ds['id'], 'title': ds.get('title', ''), 'page': ds.get('page') or '', 'url': csvs[0]['url'],
                        'org': (ds.get('organization') or {}).get('name') or '',
                        'license': ds.get('license') or ''})
        url = d.get('next_page')
    return out


def read_csv(path):
    raw = open(path, 'rb').read()
    for enc in ('utf-8-sig', 'cp1250'):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode('utf-8', 'replace')
    text = text.replace('\x00', '')
    first = text.split('\n', 1)[0]
    delim = ';' if first.count(';') >= first.count(',') else ','
    reader = csv.reader(io.StringIO(text, newline=''), delimiter=delim)
    header = [norm(h) for h in next(reader)]

    def rows():
        try:
            yield from reader
        except csv.Error as e:                         # one broken line must not lose the file
            print(f'{path}: stopped at a broken line ({e})', file=sys.stderr)
    return header, rows()


def col(header, *keys):
    for i, h in enumerate(header):
        if all(k in h for k in keys):
            return i
    return None


def num(s):
    try:
        return float((s or '').strip().replace(',', '.'))
    except ValueError:
        return None


def day(s):
    for fmt in ('%d-%m-%Y', '%Y-%m-%d', '%d.%m.%Y'):
        try:
            return datetime.datetime.strptime((s or '').strip()[:10], fmt).date()
        except ValueError:
            pass
    return None


def unit_kind(u):
    u = norm(u).strip('. ')
    if u in ('kg', 'g'): return 'kg'
    if u in ('l', 'lit', 'litar', 'ml'): return 'l'
    if u in ('kom', 'komad', 'kom.'): return 'piece'
    return None


def clean_format(name):
    n = re.sub(r'\s+-\s+(?:xl|xs|s|m|l)$', '', name.strip(), flags=re.I)
    n = re.sub(r'\s+', ' ', n)
    return n.title() if n.isupper() else n


def match(name):
    """First rule whose keyword stands at the start of the article name (first
    two words). "Jabuka Idared 1kg" is an apple; "Nektar jabuka" is not."""
    t = norm(name)
    first = t.find(' ')
    limit = (t.find(' ', first + 1) if first >= 0 else len(t))
    limit = len(t) if limit < 0 else limit
    for r in rules:
        for p in r['_any']:
            m = p.search(t)
            if m and (m.start() < limit or r.get('anywhere')):
                if not any(n.search(t) for n in r['_none']):
                    return r
                break
    return None


COUNT = re.compile(r'(\d{1,3})\s*/\s*1\b|\b(\d{1,3})\s*(?:kom|rol|rolni|rolne|komada)\b|\bx\s*(\d{1,3})\b')


SIZE = re.compile(r'(?:(\d{1,2})\s*x\s*)?(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|cl|dl|l|lit)\b')
FACTOR = {'kg': 1.0, 'g': 0.001, 'gr': 0.001, 'l': 1.0, 'lit': 1.0, 'ml': 0.001, 'cl': 0.01, 'dl': 0.1}


def name_size(name):
    """Package size in kg or l written in the article name, or None."""
    last = None
    for m in SIZE.finditer(norm(name)):
        last = m
    if not last:
        return None
    mult = int(last.group(1)) if last.group(1) else 1
    size = float(last.group(2).replace(',', '.')) * FACTOR[last.group(3)] * mult
    return size if size > 0 else None


def piece_count(name):
    m = COUNT.search(norm(name))
    if not m:
        return None
    n = int(next(g for g in m.groups() if g))
    return n if 1 <= n <= 200 else None


datasets = [] if args.no_download else discover()
files = []
for ds in datasets:
    dest = os.path.join(args.cache, ds['id'] + '.csv')
    try:
        fetch(ds['url'], dest)
        files.append((ds, dest))
    except Exception as e:  # one broken trader must not stop the others
        print(f'skip {ds["url"][:70]}: {e}', file=sys.stderr)
if args.no_download:
    files = [({'id': f[:-4], 'page': '', 'url': '', 'org': '', 'license': 'sodl'}, os.path.join(args.cache, f))
             for f in sorted(os.listdir(args.cache)) if f.endswith('.csv')]

# (chain name) -> pid -> list of (unit price, sku key, list date, sale tuple or None, sku name)
chains = collections.defaultdict(lambda: collections.defaultdict(list))
chain_info = {}
for ds, path in files:
    try:
        header, rows = read_csv(path)
    except Exception as e:
        print(f'unreadable {path}: {e}', file=sys.stderr); continue
    c_name, c_unit = col(header, 'naziv', 'proizvoda'), col(header, 'jedinica', 'mere')
    c_fmt, c_date = col(header, 'naziv', 'trgovca'), col(header, 'datum', 'cenovnika')
    c_reg, c_up = col(header, 'redovna', 'cena'), col(header, 'cena', 'po', 'jedinici')
    c_sale, c_s0, c_s1 = col(header, 'snizena', 'cena'), col(header, 'pocetka', 'snizenja'), col(header, 'kraja', 'snizenja')
    c_type, c_bar, c_brand = col(header, 'vrsta'), col(header, 'barkod'), col(header, 'robna')
    if None in (c_name, c_unit, c_fmt, c_date, c_reg, c_up):
        print(f'unknown columns in {path}', file=sys.stderr); continue
    for row in rows:
        if len(row) <= max(c_name, c_unit, c_fmt, c_date, c_reg, c_up):
            continue
        if c_type is not None and len(row) > c_type and 'vazec' not in norm(row[c_type]):
            continue                                   # monthly snapshots are history, not current
        fmt = row[c_fmt]
        if 'online' in norm(fmt) or 'web' in norm(fmt):
            continue
        listed = day(row[c_date])
        if listed is None or listed > TODAY or (TODAY - listed).days > 14:
            continue
        r = match(row[c_name])
        if r is None:
            continue
        kind = unit_kind(row[c_unit])
        want = products[r['pid']]['unit']
        if kind != want and not (r.get('liquid_as_kg') and want == 'kg' and kind == 'l'):
            continue
        up, reg = num(row[c_up]), num(row[c_reg])
        if not up or up <= 0 or not reg or reg <= 0:
            continue
        if want == 'piece':
            # the unit price column is sometimes the pack price: count pieces
            n_pieces = piece_count(row[c_name])
            if not n_pieces:
                continue
            up = reg / n_pieces
        if want != 'piece' and abs(up - reg) <= 0.01 * reg:
            # some lists copy the shelf price into the unit price column:
            # derive the unit price from the size in the article name
            sz = name_size(row[c_name])
            if sz:
                up = reg / sz
        sale = None
        if c_sale is not None and len(row) > c_sale:
            sp, s0, s1 = num(row[c_sale]), day(row[c_s0]) if c_s0 else None, day(row[c_s1]) if c_s1 else None
            if sp and 0 < sp < reg * 0.98 and s0 and s1 and s0 <= TODAY <= s1 and (s1 - TODAY).days <= 60:
                sale = (up * sp / reg, s1, up)
        chain = clean_format(fmt)
        bar = row[c_bar] if c_bar is not None and len(row) > c_bar else row[c_name]
        chains[chain][r['pid']].append((up, bar, listed, sale, row[c_name].strip()))
        chain_info.setdefault(chain, ds)

# pooled median per pid over all chains: removes mis-parsed units
pooled = collections.defaultdict(list)
for ch in chains.values():
    for pid, items in ch.items():
        pooled[pid] += [i[0] for i in items]
med = {pid: statistics.median(v) for pid, v in pooled.items() if len(v) >= 3}

# second pass on the typical chain prices: a single specialty article must not
# stand for a whole chain (e.g. lactose-free milk, premium fruit)
chain_rows = {}
for name in chains:
    chain_rows[name] = {}
    for pid, lst in chains[name].items():
        if pid not in med:
            continue
        lst = [i for i in lst if 0.4 * med[pid] <= i[0] <= 2.5 * med[pid]]
        by_sku = {i[1]: i for i in lst}
        lst = list(by_sku.values())
        if lst:
            chain_rows[name][pid] = (lower_quartile([i[0] for i in lst]), lst)
cross = collections.defaultdict(list)
for rows_ in chain_rows.values():
    for pid, (up, _) in rows_.items():
        cross[pid].append(up)
cross_med = {pid: statistics.median(v) for pid, v in cross.items() if len(v) >= 5}
for rows_ in chain_rows.values():
    for pid in [p for p, (up, _) in rows_.items() if p in cross_med and not 0.4 * cross_med[p] <= up <= 2.5 * cross_med[p]]:
        del rows_[pid]

out_chains, out_sources, prices = [], [], []
src_index = {}
for name in sorted(chains):
    rows = []
    for pid, (up, lst) in chain_rows[name].items():
        newest = max(i[2] for i in lst)
        sales = sorted([i for i in lst if i[3]], key=lambda i: i[3][0])
        rows.append((pid, up, len(lst), newest, sales[0] if sales else None))
    if len(rows) < args.min_products:
        continue
    ds = chain_info[name]
    cidx = len(out_chains)
    if ds['id'] not in src_index:
        src_index[ds['id']] = len(out_sources)
        out_sources.append({'id': ds['id'], 'name': 'data.gov.rs · ' + (ds.get('title') or ds['id']),
                            'url': ds['page'] or ds['url'],
                            'licence': 'Serbian Open Data Licence (SODL)', 'publisher': ds['org']})
    out_chains.append({'id': slug(name), 'name': name, 'type': 'retailer', 'source': src_index[ds['id']]})
    for pid, up, n, newest, sale in rows:
        prices.append([pid, cidx, round(up, 4), n, newest.isoformat(), 3])
        if sale:
            prices.append([pid, cidx, round(sale[3][0], 4), n, newest.isoformat(), 4, sale[3][1].isoformat(), round(sale[3][2], 4)])

doc = {'country': 'RS', 'currency': 'RSD', 'generated': TODAY.isoformat(),
       'sources': out_sources, 'chains': out_chains, 'prices': prices}
json.dump(doc, open(os.path.join(args.out, 'RS.part.json'), 'w'), ensure_ascii=False, separators=(',', ':'))
print(f'RS: {len(out_chains)} chains, {len(prices)} rows, {sum(1 for p in prices if p[5]==4)} sale rows, from {len(files)} files')
