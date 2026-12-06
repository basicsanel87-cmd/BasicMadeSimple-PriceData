#!/usr/bin/env python3
"""Hong Kong: supermarket and drugstore shelf prices and offers.

Source : Consumer Council (Hong Kong), Online Price Watch, published on
         DATA.GOV.HK as "Online Price Watch" (updated daily):
         https://data.gov.hk/en-data/dataset/cc-pricewatch-pricewatch
         file https://online-price-watch.consumer.org.hk/opw/opendata/pricewatch_en.csv
Licence: DATA.GOV.HK Terms and Conditions of Use
         (https://data.gov.hk/en/terms-and-conditions): the Data may be
         downloaded, distributed and reproduced "for both commercial and
         non-commercial purposes on a free-of-charge basis" on condition that
         the source is identified and the Government and the Relevant
         Organisations (here: Consumer Council) are acknowledged as owners of
         the intellectual property rights.
Output : <out>/HK.part.json - one chain of type "retailer" per shop code with
         kind 3 (shelf price, "regular") and kind 4 (offer price) rows.

The file holds no barcodes and, for the whole file, one date (the day the
Consumer Council refreshed it: HTTP Last-Modified; today if the server does
not send it). Nothing is invented: a price exists only where a product name
matches an explicit rule of catalog/map_hk.json, the pack size printed in the
name converts to the unit of the catalogue product and the unit price lies
within 0.25x .. 4x of the median of the same catalogue product over all shops.
Rejected rows are counted (and listed with --log-rejects).

Offers (column "Offers") become kind 4 rows only where a price per item can be
computed from the text (see "offers" in map_hk.json). Most Hong Kong offers
are multi-buy offers ("2 for $14"): the offer price is then the price per item
when the required quantity is bought, the regular price is the shelf price.
The source gives no end date, validTo is null. Use --offers single to keep
only single-item offers (percentage off one item).
"""
import argparse, collections, csv, datetime, email.utils, io, json, os, re, statistics, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pricelib import norm, UA

URL = 'https://online-price-watch.consumer.org.hk/opw/opendata/pricewatch_en.csv'
PAGE = 'https://data.gov.hk/en-data/dataset/cc-pricewatch-pricewatch'
COLUMNS = ['Category 1', 'Category 2', 'Category 3', 'Product Code', 'Brand', 'Product Name', 'Supermarket Code', 'Price', 'Offers']
CHAINS = {  # shop code -> (chain id, display name)
    'PARKNSHOP': ('parknshop', 'PARKnSHOP'), 'WELLCOME': ('wellcome', 'Wellcome'), 'JASONS': ('marketplace', 'Market Place'),
    'AEON': ('aeon', 'AEON'), 'WATSONS': ('watsons', 'Watsons'), 'MANNINGS': ('mannings', 'Mannings'),
    'LUNGFUNG': ('lungfung', 'Lung Fung'), 'DCHFOOD': ('dchfood', 'DCH Food Mart'), 'SASA': ('sasa', 'Sa Sa'),
}

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default=os.path.join(HERE, '..', 'catalog'))
ap.add_argument('--out', required=True)
ap.add_argument('--cache', default=None, help='folder for the downloaded CSV (kept for inspection)')
ap.add_argument('--csv', default=None, help='use this local CSV instead of downloading (tests); date = file date or --today')
ap.add_argument('--today', default=None)
ap.add_argument('--audit', default=None, help='write every accepted source row (product, shop, name, unit price, offer) to this file')
ap.add_argument('--offers', choices=('all', 'single', 'none'), default='all')
ap.add_argument('--min-products', type=int, default=5, help='chains with fewer priced products are dropped')
ap.add_argument('--min-total', type=int, default=30, help='fail if fewer catalogue products are priced')
ap.add_argument('--log-rejects', default=None, help='write rejected rows (reason, shop, name) to this file')
args = ap.parse_args()
TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()


def die(msg):
    print(f'build_hk: {msg}; nothing written', file=sys.stderr)
    sys.exit(1)


# ------------------------------------------------------------------ download (one request)
def download():
    req = urllib.request.Request(URL, headers={'User-Agent': UA})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read(30_000_000 + 1)
            lm = r.headers.get('Last-Modified')
    except Exception as e:
        die(f'download failed ({e})')
    if len(raw) > 30_000_000:
        die('file unexpectedly large')
    day = None
    if lm:
        try:
            day = email.utils.parsedate_to_datetime(lm).astimezone(datetime.timezone.utc).date()
        except (TypeError, ValueError):
            day = None
    return raw, day


if args.csv:
    raw = open(args.csv, 'rb').read()
    day = TODAY
else:
    raw, day = download()
    if args.cache:
        os.makedirs(args.cache, exist_ok=True)
        with open(os.path.join(args.cache, 'pricewatch_en.csv'), 'wb') as f:
            f.write(raw)
if day is not None and (TODAY - day).days > 7:
    die(f'source file is stale (last modified {day})')
if day is None or day > TODAY:
    day = TODAY                                          # no usable date from the server: the day of this run
DATE = day.isoformat()

reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig', 'replace'), newline=''))
if reader.fieldnames is None or any(c not in reader.fieldnames for c in COLUMNS):
    die(f'unexpected columns {reader.fieldnames}')
rows = list(reader)
if len(rows) < 3000:
    die(f'only {len(rows)} rows in the source file')

products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mapping = json.load(open(os.path.join(args.catalog, 'map_hk.json'), encoding='utf-8'))
rules = []
for rule in mapping['rules']:
    if rule['pid'] not in products:
        die(f'rule for unknown product {rule["pid"]}')
    rule = dict(rule)
    rule['_any'] = [re.compile(x) for x in rule['any']]
    rule['_none'] = [re.compile(x) for x in rule.get('none', [])]
    rule['_cat'] = [re.sub(r'\s+', ' ', c.lower()) for c in rule.get('cat', [])]
    rule['_unit'] = products[rule['pid']]['unit']
    rules.append(rule)

# ------------------------------------------------------------------ pack sizes
NUM = r'(\d+(?:[.,]\d+)?)'
MASS = {'kg': 1.0, 'kgs': 1.0, 'g': 0.001, 'gm': 0.001, 'gms': 0.001, 'gram': 0.001, 'grams': 0.001,
        'lb': 0.45359237, 'lbs': 0.45359237, 'pound': 0.45359237, 'pounds': 0.45359237, 'oz': 0.0283495}
VOL = {'ml': 0.001, 'l': 1.0, 'lt': 1.0, 'ltr': 1.0, 'litre': 1.0, 'liter': 1.0, 'cl': 0.01, 'dl': 0.1}
PER_POUND = re.compile(r'per\s+(?:pound|lb)\b')
DEFAULT_COUNT = r"pcs?|pieces?|pc|'?s|slices?|rolls?|rl|sheets?|tea ?bags?|bags?|capsules?|cubes?|pellets?|packs?|boxes|bx"


def tokens(text, table):
    """(amount in base unit, multiplier) for each "N unit" in text; "N x 25g" and "25g x N" multiply."""
    unit = '|'.join(sorted(table, key=len, reverse=True))
    out = []
    for m in re.finditer(r'(?:(\d{1,3})\s*[x*]\s*)?(?<![\w.])' + NUM + r'\s*(' + unit + r')\b(?:\s*[x*]\s*(\d{1,3})\b(?!\s*(?:g|kg|ml|l|lt|oz)\b))?', text):
        a = float(m.group(2).replace(',', '.')) * table[m.group(3)]
        mult = int(m.group(1) or m.group(4) or 1)
        out.append(a * mult)
    return out


def pack_size(name, unit, count_words):
    """Pack size in kg, l or pieces from the name, or (None, reason)."""
    t = name.lower().replace('×', 'x').replace('’', "'")
    if unit == 'kg':
        c = tokens(t, MASS)
        if PER_POUND.search(t):
            c.append(MASS['lb'])
    elif unit == 'l':
        c = tokens(t, VOL)
    else:
        words = count_words or DEFAULT_COUNT
        c = []
        for m in re.finditer(r'(?:(\d{1,3})\s*[x*]\s*)?(?<![\w.])(\d{1,4})\s*(?:' + words + r')(?![a-z])(?:\s*[x*]\s*(\d{1,3})\b(?!\s*(?:g|kg|ml|l|oz)\b))?', t):
            c.append(int(m.group(2)) * int(m.group(1) or m.group(3) or 1))
    c = [x for x in c if x > 0]
    if not c:
        return None, 'no size in name'
    if max(c) > 1.03 * min(c):
        return None, 'conflicting sizes'
    return max(c), None


# ------------------------------------------------------------------ offers
def offer_price(text, price, mode):
    """(price per item, quantity to buy, single) from the Offers text, or None."""
    for tier in text.split(' / '):
        s = tier.strip().lower().replace('for$', 'for $')
        if 'sel prod' in s or 'select' in s:
            continue
        m = re.fullmatch(r'(\d+(?:\.\d+)?)\s*%\s*off', s)
        if m and float(m.group(1)) < 100:
            return price * (1 - float(m.group(1)) / 100), 1, True
        if mode == 'single':
            continue
        m = re.fullmatch(r'(\d+)\s*for\s*\$\s*(\d+(?:\.\d+)?)', s) or re.fullmatch(r'buy (\d+) (?:item\(s\) )?for \$\s*(\d+(?:\.\d+)?)', s) \
            or re.fullmatch(r'buy (\d+) at \$\s*(\d+(?:\.\d+)?)', s)
        if m and 2 <= int(m.group(1)) <= 24:
            n = int(m.group(1))
            return float(m.group(2)) / n, n, False
        m = re.fullmatch(r'buy (\d+) to save \$\s*(\d+(?:\.\d+)?)', s)
        if m and 2 <= int(m.group(1)) <= 24:
            n = int(m.group(1))
            return (n * price - float(m.group(2))) / n, n, False
        m = re.fullmatch(r'buy (\d+) get (\d+) free', s)
        if m and 1 <= int(m.group(1)) <= 12 and 1 <= int(m.group(2)) <= 12:
            n, k = int(m.group(1)), int(m.group(2))
            return price * n / (n + k), n + k, False
        m = re.fullmatch(r'buy (\d+)(?:nd|rd|th) at half price', s)
        if m and 2 <= int(m.group(1)) <= 6:
            n = int(m.group(1))
            return price * (n - 0.5) / n, n, False
        m = re.fullmatch(r'(\d+)(?:nd|rd|th) item for (\d+(?:\.\d+)?)\s*% off', s)
        if m and 2 <= int(m.group(1)) <= 6 and float(m.group(2)) < 100:
            n = int(m.group(1))
            return price * (n - float(m.group(2)) / 100) / n, n, False
        m = re.fullmatch(r'buy (\d+) save (\d+(?:\.\d+)?)\s*%', s)
        if m and 2 <= int(m.group(1)) <= 24 and float(m.group(2)) < 100:
            return price * (1 - float(m.group(2)) / 100), int(m.group(1)), False
    return None


# ------------------------------------------------------------------ matching
rejects = collections.Counter()
reject_log = []


def reject(reason, row):
    rejects[reason] += 1
    if args.log_rejects:
        reject_log.append(f'{reason}\t{row["Supermarket Code"]}\t{row["Product Name"]}\t{row["Price"]}')


matched = collections.defaultdict(list)       # pid -> [(shop, unit price, offer tuple or None, name, regular unit price)]
for row in rows:
    shop = row['Supermarket Code'].strip()
    if shop not in CHAINS:
        reject('unknown shop code', row); continue
    name = norm(row['Product Name'])
    cat2 = re.sub(r'\s+', ' ', row['Category 2'].lower()).strip()
    rule = None
    for rl in rules:
        if rl['_cat'] and cat2 not in rl['_cat']:
            continue
        if any(p.search(name) for p in rl['_any']) and not any(p.search(name) for p in rl['_none']):
            rule = rl
            break
    if rule is None:
        rejects['no rule'] += 1; continue          # most of the file: no catalogue counterpart
    try:
        price = float(row['Price'])
    except ValueError:
        reject('bad price', row); continue
    if not 0 < price < 100000:
        reject('bad price', row); continue
    size, why = pack_size(row['Product Name'], rule['_unit'], rule.get('count'))
    if size is None and rule.get('one') and why == 'no size in name' and rule['_unit'] == 'piece':
        size, why = 1, None
    if size is None:
        reject(why, row); continue
    if (rule.get('pmin') is not None and size < rule['pmin']) or (rule.get('pmax') is not None and size > rule['pmax']):
        reject('pack size outside the range of the rule', row); continue
    up = price / size
    offer = None
    if args.offers != 'none' and row['Offers'].strip():
        o = offer_price(row['Offers'], price, args.offers)
        if o and 0.2 * price <= o[0] < 0.995 * price:
            offer = (o[0] / size, o[1], o[2], row['Offers'].strip())
        elif o is None:
            rejects['offer not computable'] += 1
        else:
            reject('offer price implausible', row)
    matched[rule['pid']].append((shop, up, offer, row['Product Name'], price / size))

# outliers against the median of the same product over all shops
kept = {}
for pid, lst in matched.items():
    if len(lst) < 2:
        rejects['product seen only once (unverifiable)'] += len(lst)
        continue
    med = statistics.median(x[1] for x in lst)
    ok = []
    for x in lst:
        if 0.25 * med <= x[1] <= 4 * med:
            ok.append(x)
        else:
            rejects['price outside 0.25x..4x of the median'] += 1
            reject_log.append(f'outlier\t{x[0]}\t{x[3]}\t{x[1]:.4f} vs median {med:.4f} for {pid}')
    if len(ok) >= 2:
        kept[pid] = ok
if args.audit:
    with open(args.audit, 'w', encoding='utf-8') as f:
        for pid in sorted(kept):
            for x in sorted(kept[pid], key=lambda x: (x[3], x[0])):
                f.write(f'{pid}\t{x[0]}\t{x[3]}\t{x[1]:.3f}\t{"" if not x[2] else "%.3f x%d | %s | shelf %.3f" % (x[2][0], x[2][1], x[2][3], x[4])}\n')

# ------------------------------------------------------------------ output
by_chain = collections.defaultdict(dict)
for pid, lst in kept.items():
    for shop in {x[0] for x in lst}:
        mine = [x for x in lst if x[0] == shop]
        by_chain[shop][pid] = mine
chains_out, prices = [], []
used = {shop for shop, d in by_chain.items() if len(d) >= args.min_products}
for shop in sorted(used, key=lambda s: -len(by_chain[s])):
    ci = len(chains_out)
    chains_out.append({'id': CHAINS[shop][0], 'name': CHAINS[shop][1], 'type': 'retailer', 'source': 0})
    for pid, mine in sorted(by_chain[shop].items()):
        prices.append([pid, ci, round(statistics.median(x[1] for x in mine), 4), len(mine), DATE, 3])
        offers = [x for x in mine if x[2]]
        if offers:
            prices.append([pid, ci, round(statistics.median(x[2][0] for x in offers), 4), len(offers), DATE, 4, None,
                           round(statistics.median(x[4] for x in offers), 4)])
if len({r[0] for r in prices}) < args.min_total:
    die(f'only {len({r[0] for r in prices})} catalogue products priced (expected at least {args.min_total}); the source layout may have changed')

doc = {'country': 'HK', 'currency': 'HKD', 'generated': DATE,
       'sources': [{'id': 'hk_cc_opw', 'name': 'Consumer Council, Online Price Watch (DATA.GOV.HK, online-shop prices)', 'url': PAGE,
                    'licence': 'DATA.GOV.HK Terms and Conditions of Use (commercial use allowed with attribution)',
                    'publisher': 'Consumer Council, Hong Kong'}],
       'chains': chains_out, 'prices': prices}
os.makedirs(args.out, exist_ok=True)
tmp = os.path.join(args.out, 'HK.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'HK.part.json'))
if args.log_rejects:
    with open(args.log_rejects, 'w', encoding='utf-8') as f:
        f.write('\n'.join(reject_log) + '\n')
n3 = sum(1 for p in prices if p[5] == 3)
n4 = sum(1 for p in prices if p[5] == 4)
print(f'HK: {len(chains_out)} chains, {n3} list rows, {n4} offer rows, {len({r[0] for r in prices})} catalogue products, '
      f'date {DATE}, {len(rows)} source rows', file=sys.stderr)
print('rejects: ' + ', '.join(f'{k} {v}' for k, v in rejects.most_common()), file=sys.stderr)
