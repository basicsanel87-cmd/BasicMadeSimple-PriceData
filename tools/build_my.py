#!/usr/bin/env python3
"""Malaysia: shelf prices of supermarket chains from PriceCatcher.

Source : PriceCatcher, Ministry of Domestic Trade and Cost of Living (KPDN) and
         Department of Statistics Malaysia (DOSM), published on data.gov.my under
         Creative Commons Attribution 4.0 International (CC BY 4.0):
         https://data.gov.my/data-catalogue/pricecatcher
         Monthly files  https://storage.data.gov.my/pricecatcher/pricecatcher_YYYY-MM.csv
         (date, premise_code, item_code, price in MYR) and the look-ups
         lookup_premise.csv (premise name, type, state) and lookup_item.csv
         (item name, pack size). The CSV variant is used, so no extra Python
         package is needed; files are streamed row by row (low memory).
Output : <out>/MY.part.json - chains of type "retailer", kind 3 rows (price per
         kg, per litre or per piece in MYR).

Method : a premise belongs to a chain only if its name matches a rule in
         catalog/map_my.json and it is a hypermarket, supermarket or mini
         market (wet markets, shops and restaurants are ignored). An item is
         priced only if a keyword rule matches its name and its pack size
         (lookup_item.unit) converts to the catalogue unit. Per premise and item
         the newest price of the last --days days is used; the price of a chain
         and product is the median over its items of the median of each item. Prices more than 4x above or below
         the median of the same product (first over all premises, then over all
         chains) are dropped and listed in <cache>/my_rejects.tsv.
Nothing is invented: a row exists only where real PriceCatcher prices exist.
"""
import argparse, collections, csv, datetime, json, os, re, statistics, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pricelib import norm, fetch

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default='catalog')
ap.add_argument('--cache', default='work/my_cache', help='folder for downloaded CSV files')
ap.add_argument('--out', default='work/parts')
ap.add_argument('--today', default=None)
ap.add_argument('--days', type=int, default=60, help='use prices of the last N days before the newest date')
ap.add_argument('--no-download', action='store_true', help='use files already in --cache')
ap.add_argument('--min-products', type=int, default=10, help='products a chain needs')
ap.add_argument('--min-premises', type=int, default=3, help='premises of a chain that must report prices')
ap.add_argument('--national-states', type=int, default=8, help='a chain in at least this many states is offered nationwide; smaller chains get a postcode scope')
ap.add_argument('--min-obs', type=int, default=3, help='observations (premise x item) for one chain price')
args = ap.parse_args()

TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
BASE = 'https://storage.data.gov.my/pricecatcher/'
products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mp = json.load(open(os.path.join(args.catalog, 'map_my.json'), encoding='utf-8'))
os.makedirs(args.cache, exist_ok=True)
os.makedirs(args.out, exist_ok=True)


def die(msg):
    print('build_my: ' + msg, file=sys.stderr)
    sys.exit(1)


# ------------------------------------------------------------------ rules
chains = [dict(c, _any=[re.compile(x) for x in c['any']]) for c in mp['chains']]
types = {t.strip().lower() for t in mp['types']}
rules = []
for r in mp['rules']:
    pids = r.get('pids') or [r['pid']]
    for pid in pids:
        if pid not in products:
            die(f'rule for unknown product {pid}')
    rules.append(dict(r, _pids=pids, _any=[re.compile(x) for x in r['any']],
                      _none=[re.compile(x) for x in r['none']],
                      _unit=re.compile(r['unitre']) if r.get('unitre') else None))

# ------------------------------------------------------------------ pack sizes
MASS = {'kg': 1.0, 'kilo': 1.0, 'g': 0.001, 'gm': 0.001, 'gr': 0.001}
VOL = {'l': 1.0, 'liter': 1.0, 'litre': 1.0, 'ml': 0.001}
SIZE = re.compile(r'^(?:\+-\s*)?(?:(\d{1,3})\s*x\s*)?(\d+(?:[.,]\d+)?)\s*([a-z]+)$')
COUNT = re.compile(r'^(\d{1,4})\s*(biji|beg|batang|pad|pads|keping)$')
CODE = re.compile(r'^[a-z](\d{1,3})$')
NAMECOUNT = re.compile(r'\b(\d{1,3})\s*pads?\b')


def pack(unit, name, want, rule):
    """Pack size of an item in the catalogue unit (kg, l or pieces), or None."""
    u = norm(unit)
    if want == 'piece':
        if rule['_unit'] and not rule['_unit'].match(u):
            return None
        m = COUNT.match(u) or CODE.match(u)
        if m:
            n = int(m.group(1))
            return n if 1 <= n <= 1000 else None
        if u in ('paket', 'pad'):
            m = NAMECOUNT.search(norm(name))
            if m and 1 <= int(m.group(1)) <= 100:
                return int(m.group(1))
        return None
    m = SIZE.match(u)
    if not m:
        return None
    mult = int(m.group(1)) if m.group(1) else 1
    amount = float(m.group(2).replace(',', '.')) * mult
    unit_ = m.group(3)
    if want == 'kg':
        return amount * MASS[unit_] if unit_ in MASS else None
    if unit_ in VOL:
        return amount * VOL[unit_]
    if unit_ in MASS and rule.get('density'):          # cooking oil sold by weight
        return amount * MASS[unit_] / rule['density']
    return None


# ------------------------------------------------------------------ download
def month_files():
    start = TODAY - datetime.timedelta(days=args.days)
    out, y, m = [], start.year, start.month
    while (y, m) <= (TODAY.year, TODAY.month):
        out.append(f'pricecatcher_{y}-{m:02d}.csv')
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def get(name, optional=False, final=False):
    """Downloads one file (final: it will not change any more, so a cached copy is kept)."""
    dest = os.path.join(args.cache, name)
    if args.no_download or (final and os.path.exists(dest)):
        return dest if os.path.exists(dest) else None
    for attempt in range(3):
        try:
            fetch(BASE + name, dest + '.part', max_bytes=200_000_000, timeout=180)
            os.replace(dest + '.part', dest)
            return dest
        except Exception as e:
            if optional and getattr(e, 'code', None) == 404:
                return None
            if attempt == 2:
                die(f'cannot download {name}: {e}')
            time.sleep(5 * (attempt + 1))


def read_csv(path):
    f = open(path, encoding='utf-8-sig', newline='')
    rd = csv.reader(f)
    header = [h.strip().lower() for h in next(rd)]
    return f, rd, header


prem_path, item_path = get('lookup_premise.csv'), get('lookup_item.csv')
if not prem_path or not item_path:
    die('look-up files missing')
data_files = []
for name in month_files():
    p = get(name, optional=True, final=name < f'pricecatcher_{TODAY.year}-{TODAY.month:02d}.csv')
    if p:
        data_files.append(p)
if not data_files:
    die('no PriceCatcher month file available')

# ------------------------------------------------------------------ premises -> chains
premise_chain, premise_state = {}, {}
f, rd, h = read_csv(prem_path)
need = ('premise_code', 'premise', 'premise_type', 'state')
if any(k not in h for k in need):
    die(f'unexpected columns in lookup_premise: {h}')
ix = {k: h.index(k) for k in need}
for row in rd:
    if len(row) < len(h) or row[ix['premise_type']].strip().lower() not in types:
        continue
    name = norm(row[ix['premise']])
    if 'duty-free' in name or 'duty free' in name:
        continue
    for c in chains:
        if any(p.search(name) for p in c['_any']):
            premise_chain[row[ix['premise_code']]] = c['id']
            premise_state[row[ix['premise_code']]] = row[ix['state']].strip()
            break
f.close()

# ------------------------------------------------------------------ items -> products
item_map = {}      # item_code -> [(pid, pack)]
item_name = {}
skipped_units = collections.Counter()
f, rd, h = read_csv(item_path)
need = ('item_code', 'item', 'unit')
if any(k not in h for k in need):
    die(f'unexpected columns in lookup_item: {h}')
ix = {k: h.index(k) for k in need}
for row in rd:
    if len(row) < len(h):
        continue
    name = norm(row[ix['item']])
    if not name:
        continue
    for r in rules:
        if not any(p.search(name) for p in r['_any']) or any(p.search(name) for p in r['_none']):
            continue
        for pid in r['_pids']:
            want = products[pid]['unit']
            amount = pack(row[ix['unit']], row[ix['item']], want, r)
            if not amount or amount <= 0 or amount < r.get('min', 0):
                skipped_units[(pid, row[ix['item']][:50], row[ix['unit']])] += 1
                continue
            lst = item_map.setdefault(row[ix['item_code']], [])
            if all(pid != q for q, _ in lst):
                lst.append((pid, amount))
            item_name[row[ix['item_code']]] = row[ix['item']].strip()
f.close()
if not item_map:
    die('no item matched: the item look-up has probably changed')

# ------------------------------------------------------------------ prices
latest = {}                  # (premise, item) -> (date, price)
rows_read = 0
for path in sorted(data_files):
    f, rd, h = read_csv(path)
    need = ('date', 'premise_code', 'item_code', 'price')
    if any(k not in h for k in need):
        die(f'unexpected columns in {os.path.basename(path)}: {h}')
    i_d, i_p, i_i, i_pr = (h.index(k) for k in need)
    for row in rd:
        rows_read += 1
        if len(row) < 4:
            continue
        pc = row[i_p]
        if pc not in premise_chain or row[i_i] not in item_map:
            continue
        d = row[i_d]
        try:
            price = float(row[i_pr])
        except ValueError:
            continue
        if price <= 0:
            continue
        key = (pc, row[i_i])
        old = latest.get(key)
        if old is None or d >= old[0]:
            latest[key] = (d, price)
    f.close()
if not latest:
    die('no price of a mapped item in a mapped premise')
# newest date of the matched data; older prices are dropped
newest_day = max(v[0] for v in latest.values())
cut = (datetime.date.fromisoformat(newest_day) - datetime.timedelta(days=args.days)).isoformat()
if (TODAY - datetime.date.fromisoformat(newest_day)).days > 10:
    die(f'newest PriceCatcher price is from {newest_day}: data are stale')
latest = {k: v for k, v in latest.items() if v[0] >= cut}

# ------------------------------------------------------------------ chain prices
obs = collections.defaultdict(list)    # (chain, pid) -> [(unit price, date, premise, item)]
for (pc, ic), (d, price) in latest.items():
    for pid, amount in item_map[ic]:
        obs[(premise_chain[pc], pid)].append((price / amount, d, pc, ic))

def price_of(lst):
    """Median over the items of the median of each item, so that an item surveyed in many premises does not
    outweigh the others (o = unit price, date, premise, item)."""
    by_item = collections.defaultdict(list)
    for o in lst:
        by_item[o[3]].append(o[0])
    return statistics.median(statistics.median(v) for v in by_item.values())


rejects = []
pooled = collections.defaultdict(list)
for (ch, pid), lst in obs.items():
    pooled[pid] += [o[0] for o in lst]
pmed = {pid: statistics.median(v) for pid, v in pooled.items() if len(v) >= 5}
chain_rows = collections.defaultdict(dict)
for (ch, pid), lst in obs.items():
    if pid not in pmed:
        continue
    keep = []
    for o in lst:
        if 0.25 * pmed[pid] <= o[0] <= 4 * pmed[pid]:
            keep.append(o)
        else:
            rejects.append((ch, pid, item_name[o[3]], round(o[0], 4), 'premise price vs median %.4f' % pmed[pid]))
    if len(keep) >= args.min_obs and len({o[2] for o in keep}) >= 2:
        chain_rows[ch][pid] = keep
cross = collections.defaultdict(list)
for ch, d in chain_rows.items():
    for pid, lst in d.items():
        cross[pid].append(price_of(lst))
cmed = {pid: statistics.median(v) for pid, v in cross.items() if len(v) >= 3}
for ch, d in chain_rows.items():
    for pid in list(d):
        m = price_of(d[pid])
        if pid in cmed and not 0.25 * cmed[pid] <= m <= 4 * cmed[pid]:
            del d[pid]
            rejects.append((ch, pid, '', round(m, 4), 'chain price vs chain median %.4f' % cmed[pid]))

out_chains, prices, log, trace = [], [], [], []
for c in chains:
    ch = c['id']
    d = chain_rows.get(ch, {})
    if len(d) < args.min_products:
        log.append(f'{ch}: dropped ({len(d)} products)')
        continue
    premises = {o[2] for lst in d.values() for o in lst}
    states = {premise_state[pc] for pc in premises}
    if len(premises) < args.min_premises:
        log.append(f'{ch}: dropped ({len(premises)} premises with prices)')
        continue
    scope = None
    if len(states) < args.national_states:      # regional chain: offer it only in the postcode areas of its states
        if any(st not in mp['state_areas'] for st in states):
            log.append(f'{ch}: dropped (unknown state {sorted(states)})')
            continue
        scope = sorted({a for st in states for a in mp['state_areas'][st]})
    idx = len(out_chains)
    n_obs = 0
    for pid in sorted(d):
        lst = d[pid]
        up = price_of(lst)
        prices.append([pid, idx, round(up, 4), len(lst), max(o[1] for o in lst), 3])
        trace.append((ch, pid, round(up, 4), len(lst), '; '.join(sorted({item_name[o[3]] for o in lst}))[:300]))
        n_obs += len(lst)
    entry = {'id': c['id'], 'name': c['name'], 'type': 'retailer', 'obs': n_obs, 'source': 0}
    if scope:
        entry['scope'] = scope
    out_chains.append(entry)
    log.append(f'{ch}: {len(d)} products, {len(premises)} premises, {len(states)} states, {n_obs} observations' + (f', scope {scope}' if scope else ''))

if not prices:
    die('no chain has enough prices: the mapping or the data have changed')
with open(os.path.join(args.cache, 'my_rejects.tsv'), 'w', encoding='utf-8') as f:
    for r in rejects:
        f.write('\t'.join(map(str, r)) + '\n')
with open(os.path.join(args.cache, 'my_rows.tsv'), 'w', encoding='utf-8') as f:   # which source items stand behind each row
    for t in trace:
        f.write('\t'.join(map(str, t)) + '\n')
with open(os.path.join(args.cache, 'my_unit_skips.tsv'), 'w', encoding='utf-8') as f:
    for (pid, name, unit), n in sorted(skipped_units.items()):
        f.write(f'{pid}\t{name}\t{unit}\n')

doc = {'country': 'MY', 'currency': 'MYR', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'my_pricecatcher', 'name': 'PriceCatcher (KPDN, DOSM), data.gov.my',
                    'url': 'https://data.gov.my/data-catalogue/pricecatcher',
                    'licence': 'Creative Commons Attribution 4.0 International (CC BY 4.0)',
                    'publisher': 'Ministry of Domestic Trade and Cost of Living (KPDN); Department of Statistics Malaysia (DOSM)'}],
       'chains': out_chains, 'prices': prices}
tmp = os.path.join(args.out, 'MY.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'MY.part.json'))
print('\n'.join(log))
print(f'MY: {len(out_chains)} chains, {len(prices)} rows, {len({r[0] for r in prices})} products, {len(rejects)} rejects; '
      f'{rows_read} price rows read from {len(data_files)} files, prices {cut}..{newest_day}')
