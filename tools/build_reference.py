#!/usr/bin/env python3
"""Builds the bundled reference-price files assets/prices/ref_<CC>.json.

Input : Open Prices observations (ODbL, https://prices.openfoodfacts.org) as
        downloaded by tools/prices/fetch_open_prices.py into --data <dir>,
        the OFF category taxonomy (--taxonomy), content/products.json.
Output: per country the median unit price of the most recent observations per
        (chain, generic product). Nothing is invented: a price exists only
        where real observations exist; every row carries n and the date of
        the newest observation.
"""
import argparse, collections, glob, json, os, re, statistics, unicodedata, datetime

ap = argparse.ArgumentParser()
ap.add_argument('--data', required=True)
ap.add_argument('--taxonomy', required=True)
ap.add_argument('--out', default='assets/prices')
ap.add_argument('--max-age-days', type=int, default=548)
ap.add_argument('--recent', type=int, default=12)
ap.add_argument('--min-chain-obs', type=int, default=12)
ap.add_argument('--max-chains', type=int, default=14)
ap.add_argument('--catalog', default='catalog')
ap.add_argument('--today', default=None, help='yyyy-mm-dd, default: today (UTC)')
ap.add_argument('--report-unmatched', default=None, help='write the most frequent category tags of observations that match no catalogue product')
ap.add_argument('--min-rows', type=int, default=12, help='smallest country file worth publishing')
args = ap.parse_args()

TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
tax = json.load(open(args.taxonomy))
products = json.load(open(os.path.join(args.catalog, 'products.json')))
en = {p['id']: p['en'] for p in products}
overrides = json.load(open(os.path.join(args.catalog, 'overrides.json')))

def strip(s):
    return ''.join(c for c in unicodedata.normalize('NFKD', s) if not unicodedata.combining(c))

SYN = {'tinned': 'canned', 'jarred': 'canned', 'yoghurt': 'yogurt', 'yoghurts': 'yogurts',
       'mince': 'ground', 'minced': 'ground', 'courgettes': 'zucchini', 'aubergine': 'eggplant',
       'chips': 'fries', 'crisps': 'chips', 'wholemeal': 'whole', 'wholegrain': 'whole', 'whole-grain': 'whole'}
STOP = {'of', 'and', 'in', 'with', 'the', 'a', 'for', 'fresh', 'ready', 'made', 'ready-made', 'pot', 'packet', 'jar', 'box'}

def toks(s):
    s = strip(s.lower()).replace('-', ' ')
    out = []
    for w in re.findall(r'[a-z0-9]+', s):
        w = SYN.get(w, w)
        if w in STOP: continue
        if w.endswith('ies'): w = w[:-3] + 'y'
        elif w.endswith('oes'): w = w[:-2]
        elif w.endswith('s') and not w.endswith('ss'): w = w[:-1]
        out.append(w)
    return frozenset(out)

# ---- load observations -----------------------------------------------------
obs_by_country = {}
tagcount = collections.Counter()
for f in sorted(glob.glob(os.path.join(args.data, '??.json'))):
    cc = os.path.basename(f)[:2]
    d = json.load(open(f))
    obs_by_country[cc] = d
    for i in d:
        tags = (i.get('product') or {}).get('categories_tags') or ([i['category_tag']] if i.get('category_tag') else [])
        for t in tags: tagcount[t] += 1

tagtoks = {}
for t, c in tagcount.items():
    node = tax.get(t)
    name = (node or {}).get('name', {}).get('en') if node else None
    if name is None and t.startswith('en:'):
        name = t[3:].replace('-', ' ')
    if name: tagtoks[t] = toks(name)

def resolve(phrase):
    want = toks(phrase)
    if not want: return None
    best = None
    for t, tk in tagtoks.items():
        if want <= tk:
            score = (len(tk - want), -tagcount[t])
            if best is None or score < best[0]: best = (score, t)
    return best[1] if best else None

# ---- generic product -> OFF node --------------------------------------------
pmap = {}
for p in products:
    pid = p['id']; name = en.get(pid, '')
    node = None
    ov = overrides.get(pid)
    if ov and ov in tagcount: node = ov
    if not node:
        for part in name.split(';'):
            node = resolve(part)
            if node: break
    if not node and ov:
        node = resolve(ov.split(':', 1)[-1].replace('-', ' '))
    if node: pmap[pid] = node
print('products mapped to an observed OFF category:', len(pmap), 'of', len(products))
if args.report_unmatched:
    cand = {}
    for p in products:
        if p['id'] in pmap: continue
        want = set()
        for part in en.get(p['id'], '').split(';'): want |= toks(part)
        best = []
        for t, tk in tagtoks.items():
            if tagcount[t] < 8 or not tk: continue
            inter = len(want & tk)
            if inter == 0: continue
            score = inter / len(want | tk)
            if score >= 0.5: best.append((round(score, 2), t, tagcount[t]))
        best.sort(reverse=True)
        if best: cand[p['id']] = best[:3]
    json.dump({'unmapped': [p['id'] for p in products if p['id'] not in pmap], 'mapped': pmap, 'candidates': cand},
              open(args.report_unmatched + '.products', 'w'), ensure_ascii=False)

parents = {t: set(tax.get(t, {}).get('parents', [])) for t in tax}
def ancestors(t, memo={}):
    if t in memo: return memo[t]
    memo[t] = set()
    out = set()
    for p in parents.get(t, ()):
        out.add(p); out |= ancestors(p)
    memo[t] = out
    return out

EXCLUDE_TAGS = ('en:meals', 'en:dishes', 'en:ready-meals', 'en:soups', 'en:instant-noodles',
                'en:noodle-soups', 'en:instant-foods', 'en:stuffed-pastas', 'en:snacks',
                'en:rice-cakes', 'en:beverages', 'en:dehydrated-soups', 'en:sauces',
                'en:pet-foods', 'en:baby-foods', 'en:dietary-supplements')
node_products = collections.defaultdict(list)
for pid, n in pmap.items(): node_products[n].append(pid)
prod = {p['id']: p for p in products}

def to_base(qty, unit):
    unit = (unit or '').lower()
    if unit in ('g', 'gr'): return qty / 1000.0, 'kg'
    if unit == 'kg': return qty, 'kg'
    if unit == 'piece': return qty, 'piece'
    if unit == 'mg': return qty / 1e6, 'kg'
    if unit == 'ml': return qty / 1000.0, 'l'
    if unit == 'cl': return qty / 100.0, 'l'
    if unit in ('l', 'litre', 'liter'): return qty, 'l'
    return None, None

PIECE_WORDS = (r'x|pcs?|pieces?|stk|st|st\u00fcck|stuck|eggs?|oeufs?|\u0153ufs|huevos|uova|eieren?|eier|rolls?|rollen?|rouleaux|'
               r'rotoli|rollos|sachets?|bags?|beutel|sacs?|tabs?|capsules?|kapseln|units?|unit\u00e9s?|unidades?|pi\u00e8ces?|'
               r'pezzi|st\u00fcck')
PIECE_RE = re.compile(r'^\s*(\d{1,3})\s*(?:' + PIECE_WORDS + r')\b', re.I)
PIECE_RE2 = re.compile(r'\b(\d{1,3})\s*(?:' + PIECE_WORDS + r')\b', re.I)
def piece_count(quantity):
    """Number of pieces in a pack label such as '10 eggs' or '6 x'; None if unclear.
    A weight or volume in the label (g, kg, ml, l) makes the count ambiguous."""
    q = strip((quantity or '').lower()).strip()
    if not q: return None
    if re.search(r'\d\s*(g|kg|mg|ml|cl|l|dl|oz|lb)\b', q): return None
    if re.fullmatch(r'\d{1,3}', q): return int(q)
    m = PIECE_RE.match(q) or PIECE_RE2.search(q)
    return int(m.group(1)) if m and int(m.group(1)) > 0 else None

CHAIN_DROP = re.compile(r'\b(city|express|market|markt|marche|supermarkt|supermarket|marken ?discount|mini|super|hyper|hypermarche|local|drive|proxi|contact|nord|sud|süd|bio|shop|store)\b')
def chain_key(loc):
    raw = (loc.get('osm_brand') or loc.get('osm_name') or '').strip()
    if not raw: return None, None
    k = strip(raw.lower())
    k = re.sub(r'[^a-z0-9 ]+', ' ', k)
    k2 = CHAIN_DROP.sub(' ', k)
    k2 = re.sub(r'\s+', ' ', k2).strip() or re.sub(r'\s+', ' ', k).strip()
    if k2 in NOT_A_CHAIN: return None, None
    if k2 in BRANCH_OF: return BRANCH_OF[k2], raw    # a branch folds into its chain
    return k2, raw

# Single shops and branch names that the crowd data lists as a "brand"; they are
# not chains a shopper could choose, so they never become a store in the app.
NOT_A_CHAIN = {'oliven eksotisk mat', 'bep 250', 'la maladiere centre', 'dumbo', 'metro acres',
               'kam yuen', 'direkten', 'dollarstore'}
BRANCH_OF = {'coop maladiere': 'coop', 'migros serrieres': 'migros'}

SHOP_TYPES = {'supermarket', 'convenience', 'chemist', 'greengrocer', 'variety_store', 'health_food',
              'department_store', 'butcher', 'bakery', 'deli', 'general', 'discount', 'wholesale', 'farm', 'seafood', 'cheese'}
def lower_quartile(values):
    """Low price level of what was recently seen: the cheaper typical choice.

    One to three observations: the lowest. Otherwise the lower quartile, so
    organic or premium items do not drag a generic product's price up."""
    v = sorted(values)
    if len(v) <= 3: return v[0]
    return v[(len(v) - 1) // 4]

# ---- where a chain really is -------------------------------------------------
# A chain's price must not be recommended in a region the chain does not serve.
# Postcode areas (the leading characters of the postcode) are used; no GPS.
#  * catalog/chain_scope.json: chains of a limited region, curated by hand.
#  * a "chain" seen at no more than LOCAL_MAX different shops is a local shop
#    (e.g. one supermarket a contributor photographed); its scope is the
#    postcode area of those shops. Without a known postcode it is never offered.
# Everything else is treated as present all over the country (no scope key).
LOCAL_MAX = 2
AREA_LEN = {'US': 3, 'CA': 1}
try:
    CURATED = json.load(open(os.path.join(args.catalog, 'chain_scope.json')))
except OSError:
    CURATED = {}

def postcode_area(cc, postcode):
    pc = re.sub(r'[^0-9A-Z]', '', str(postcode or '').upper())
    if not pc: return None
    if cc == 'GB':
        m = re.match(r'[A-Z]{1,2}', pc)
        return m.group(0) if m else None
    n = AREA_LEN.get(cc, 2)
    return pc[:n] if len(pc) >= n else None

# city states and tiny countries: one postcode area is the whole country
NO_SCOPE = {'SG', 'LI', 'MC', 'LU', 'MT', 'CY', 'AD', 'SM', 'VA', 'HK', 'MO'}

def chain_scope(cc, ck, nlocs, areas):
    ck = ck.replace(' ', '_')
    if cc in NO_SCOPE: return None
    cur = CURATED.get(cc, {}).get(ck)
    if isinstance(cur, list): return sorted(cur)
    if ck in CURATED.get('national', []): return None
    if nlocs <= LOCAL_MAX: return sorted(areas)
    return None

OUT = args.out
os.makedirs(OUT, exist_ok=True)
summary = {}
MED = {}        # pass 1: country -> product -> pooled median (local currency)
UNMATCHED = collections.Counter()   # (country, leaf category tag) -> observations without a catalogue product
EXPECT = {}     # pass 2: country -> product -> (low, high) plausibility band

def plausibility_bands():
    """Cross-country sanity band per product.

    Each country's price level is the median ratio of its product medians to
    the Germany/France medians (local currency per euro-ish unit, so no
    exchange rates are needed). A product's expected price in a country is the
    median of the other countries' prices rescaled by the two levels. Single
    mislabelled observations (a 5 EUR litre of water) fall far outside."""
    ref = [c for c in ('DE', 'FR') if c in MED]
    level = {}
    for c, m in MED.items():
        ratios = []
        for r in ref:
            if r == c: continue
            ratios += [m[p] / MED[r][p] for p in m if p in MED[r] and MED[r][p] > 0]
        if len(ratios) >= 8: level[c] = statistics.median(ratios)
    for c, m in MED.items():
        if c not in level: continue
        band = {}
        for p, v in m.items():
            others = [MED[o][p] / level[o] for o in level if o != c and p in MED[o]]
            if len(others) >= 2:
                e = statistics.median(others) * level[c]
                band[p] = (0.3 * e, 3.5 * e)
        EXPECT[c] = band

for PASS in (1, 2):
  if PASS == 2: plausibility_bands()
  for cc, data in obs_by_country.items():
      cur = collections.Counter(i.get('currency') for i in data if i.get('currency'))
      if not cur: continue
      currency = cur.most_common(1)[0][0]
      rows = collections.defaultdict(list)   # (chainkey, pid) -> [(date, unitprice, discounted)]
      chain_names = collections.defaultdict(collections.Counter)
      chain_obs = collections.Counter()
      chain_locs = collections.defaultdict(set)    # chain -> distinct observed shops
      chain_post = collections.defaultdict(collections.Counter)  # chain -> postcode area -> sightings
      for i in data:
          if i.get('currency') != currency or not i.get('date') or not i.get('price'): continue
          try:
              age = (TODAY - datetime.date.fromisoformat(i['date'])).days
          except ValueError: continue
          if age < 0 or age > args.max_age_days: continue
          loc = i.get('location') or {}
          if loc.get('osm_tag_value') not in SHOP_TYPES: continue
          ck, raw = chain_key(loc)
          if not ck: continue
          chain_obs[ck] += 1; chain_names[ck][raw] += 1
          chain_locs[ck].add(loc.get('osm_id') or loc.get('osm_name'))
          area = postcode_area(cc, loc.get('osm_address_postcode'))
          if area: chain_post[ck][area] += 1
          tags = (i.get('product') or {}).get('categories_tags') or ([i['category_tag']] if i.get('category_tag') else [])
          matched = [t for t in tags if t in node_products]
          if not matched:
              if args.report_unmatched and PASS == 2:
                  leaf = [t for t in tags if not any(t in ancestors(o) for o in tags if o != t)]
                  for t in leaf[:2]: UNMATCHED[(cc, t)] += 1
              continue
          # most specific matched nodes only
          spec = [t for t in matched if not any(t in ancestors(o) for o in matched if o != t)]
          # A generic commodity (pasta, rice, flour) is not priced from ready
          # meals, soups, instant noodles, filled pasta, snacks or drinks that
          # only carry its category: skip unless the product itself sits under
          # that excluded category.
          present = [x for x in EXCLUDE_TAGS if x in tags]
          if present:
              spec = [t for t in spec if all(t == x or x in ancestors(t) for x in present)]
              if not spec: continue
          # price per kg / l / piece: every reading the record supports
          cands = []                      # [(unit price, base)]
          if i['type'] == 'CATEGORY':
              pp = (i.get('price_per') or 'KILOGRAM').upper()
              base = {'KILOGRAM': 'kg', 'LITER': 'l', 'UNIT': 'piece'}.get(pp)
              if base: cands.append((float(i['price']), base))
          else:
              pr = i.get('product') or {}
              q, u = pr.get('product_quantity'), pr.get('product_quantity_unit')
              try: q = float(q)
              except (TypeError, ValueError): q = None
              if q and q > 0:
                  amt, base = to_base(q, u or 'g')
                  if amt and amt > 0 and base in ('kg', 'l'): cands.append((float(i['price']) / amt, base))
              n = piece_count(pr.get('quantity'))
              if n: cands.append((float(i['price']) / n, 'piece'))
          for unitprice, base in cands:
              if unitprice <= 0: continue
              for t in spec:
                  for pid in node_products[t]:
                      if prod[pid]['unit'] == base:
                          rows[(ck, pid)].append((i['date'], unitprice, bool(i.get('price_is_discounted'))))
      keep = [c for c, n in chain_obs.most_common() if n >= args.min_chain_obs][:args.max_chains]
      # country median per product for outlier control
      percountry = collections.defaultdict(list)
      for (ck, pid), v in rows.items():
          percountry[pid] += [x[1] for x in v]
      med = {pid: statistics.median(v) for pid, v in percountry.items()}
      if PASS == 1:
        MED[cc] = med
        continue
      band = EXPECT.get(cc, {})
      chains, idx = [], {}
      prices = []
      observed = {}   # (chainidx, pid) -> unit price
      for ck in keep:
          for (k2, pid), v in sorted(rows.items()):
              if k2 != ck: continue
              v = [x for x in v if 0.4 * med[pid] <= x[1] <= 3 * med[pid]]
              if pid in band:
                v = [x for x in v if band[pid][0] <= x[1] <= band[pid][1]]
              if not v: continue
              v.sort(reverse=True)  # newest first
              regular = [x for x in v if not x[2]]
              use = (regular or v)[:args.recent]
              up = lower_quartile([x[1] for x in use])
              # Few sightings are noisy (a single mislabelled or promotional
              # price would win every comparison): pull them towards the
              # country-wide median in proportion to how little was seen.
              if len(use) < 6:
                  w = len(use) / (len(use) + 2.0)
                  up = w * up + (1 - w) * med[pid]
              if pid in band:
                  up = min(max(up, band[pid][0]), band[pid][1])
              if ck not in idx:
                  idx[ck] = len(chains)
                  name = chain_names[ck].most_common(1)[0][0]
                  entry = {'id': ck.replace(' ', '_'), 'name': name, 'obs': chain_obs[ck]}
                  scope = chain_scope(cc, ck, len(chain_locs[ck]), chain_post[ck])
                  if scope is not None: entry['scope'] = scope
                  chains.append(entry)
              observed[(idx[ck], pid)] = up
              prices.append([pid, idx[ck], round(up, 4), len(use), use[0][0], 1 if not regular else 0])
      if len(prices) < args.min_rows: continue
      # country median per product from the observed chain prices
      pm = collections.defaultdict(list)
      newest = {}
      cnt = collections.Counter()
      for (ci, pid), up in observed.items():
          pm[pid].append(up)
      for pr in prices:
          cnt[pr[0]] += pr[3]
          newest[pr[0]] = max(newest.get(pr[0], ''), pr[4])
      pmed = {pid: statistics.median(v) for pid, v in pm.items()}
      # chain price level = median ratio to the country median over shared products
      for ci, ch in enumerate(chains):
          ratios = [up / pmed[pid] for (c2, pid), up in observed.items() if c2 == ci and len(pm[pid]) >= 2]
          if len(ratios) >= 6:
              ch['index'] = round(statistics.median(ratios), 3); ch['indexN'] = len(ratios)
      for pid, m in pmed.items():
          for ci, ch in enumerate(chains):
              if (ci, pid) in observed or 'index' not in ch: continue
              # A price for a chain that was never seen selling the product is
              # only worth showing when the country median rests on at least
              # two observations; one sighting (possibly a mislabelled or
              # premium pack) must not be spread over every chain.
              if cnt[pid] < 2: continue
              prices.append([pid, ci, round(m * ch['index'], 4), cnt[pid], newest[pid], 2])
      doc = {'country': cc, 'currency': currency, 'generated': TODAY.isoformat(),
             'source': 'Open Prices (Open Food Facts), ODbL 1.0, https://prices.openfoodfacts.org',
             'unit': 'price per kg, per litre or per piece (see the product); columns: productId, chain, price, n, newest, kind (0 observed, 1 observed on offer only, 2 estimated from chain price level)',
             'chains': chains, 'prices': prices}
      json.dump(doc, open(os.path.join(OUT, f'ref_{cc}.json'), 'w'), separators=(',', ':'), ensure_ascii=False)
      prods = {p[0] for p in prices}
      summary[cc] = (len(data), len(chains), len(prods), len(prices))
      print(f'{cc}: obs={len(data)} chains={len(chains)} products={len(prods)} rows={len(prices)}')

json.dump(summary, open(os.path.join(OUT, '_summary.json'), 'w'))
if args.report_unmatched:
    json.dump([[cc, t, n] for (cc, t), n in UNMATCHED.most_common(4000)], open(args.report_unmatched, 'w'), ensure_ascii=False)
