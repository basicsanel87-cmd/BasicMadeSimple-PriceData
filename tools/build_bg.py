#!/usr/bin/env python3
"""Bulgaria: current shelf and promotion prices of the retail chains.

Source : Commission for Consumer Protection (KZP), "Колко струва" open data,
         https://kolkostruva.bg/opendata - one ZIP per day with one CSV per
         trader (settlement, store, article, article code, category, retail
         price, promotion price). Traders must report these prices under the
         euro introduction act (ЗВЕРБ, art. 55б).
         Terms (https://kzp.bg/bg/terms): the content of the KZP website may be
         used freely unless stated otherwise; we name the source.
Output : <out>/BG.part.json - chains of type "retailer", kind 3 (regular shelf
         price) and kind 4 (promotion price, valid on the day of the file).

Nothing is invented: a price exists only where a chain reported an article in
one of the KZP categories below and its package size (or a price per kg) can
be read from the article name.
"""
import argparse, collections, csv, datetime, glob, io, json, os, re, statistics, sys, zipfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pricelib import norm, lower_quartile, fetch, slug

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default='catalog')
ap.add_argument('--cache', default='work/bg_cache')
ap.add_argument('--out', default='work/parts')
ap.add_argument('--today', default=None)
ap.add_argument('--file', default=None, help='use this ZIP instead of downloading')
ap.add_argument('--max-age', type=int, default=4, help='days a file may be old')
ap.add_argument('--min-products', type=int, default=10)
ap.add_argument('--min-stores', type=int, default=15, help='smaller (local) chains are left out')
args = ap.parse_args()

TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json')))}
os.makedirs(args.cache, exist_ok=True)
os.makedirs(args.out, exist_ok=True)
URL = 'https://kolkostruva.bg/opendata_files/{}.zip'

# KZP category -> catalogue product. Categories whose articles do not match one
# catalogue product (cheese types without an equivalent, rakia, cigarettes,
# baby food, sausages of many kinds ...) are left out on purpose.
CATEGORY = {
    1: 'g_whitebread', 5: 'g_filo', 6: 'g_milk', 7: 'g_yogurt', 9: 'g_whitecheese', 12: 'g_butter',
    14: 'g_quark', 15: 'g_wholechicken', 16: 'g_chicken', 17: 'g_chickenleg', 18: 'g_porkshoulder',
    19: 'g_pork', 20: 'g_porkfilet', 21: 'g_porkneck', 25: 'g_mixedmince', 26: 'g_wiener',
    31: 'g_eggs', 32: 'g_eggs', 33: 'g_beans', 34: 'g_lentils', 35: 'g_rice', 36: 'g_pasta',
    37: 'g_spaghetti', 38: 'g_sugar', 39: 'g_salt', 40: 'g_flour', 42: 'g_sunfloweroil',
    43: 'g_oliveoil', 44: 'g_vinegar', 45: 'g_applevinegar', 48: 'g_cannedtomato',
    50: 'g_lemon', 51: 'g_orange', 52: 'g_banana', 53: 'g_apple', 54: 'g_tomato', 55: 'g_onion',
    56: 'g_carrot', 59: 'g_garlic', 60: 'g_mushroom', 61: 'g_potato', 66: 'g_biscuits',
    69: 'g_chocolate', 70: 'g_coffee', 73: 'g_water', 74: 'g_beer', 75: 'g_whitewine',
    76: 'g_redwine', 79: 'g_dishsoap', 81: 'g_toothpaste', 82: 'g_shampoo', 83: 'g_soap',
    85: 'g_toiletpaper',
}
# Sold by weight: the shelf price is per kg unless the name gives a fixed pack.
LOOSE = {15, 16, 17, 18, 19, 20, 21, 25, 50, 51, 52, 53, 54, 55, 56, 59, 60, 61}
# Words that make an article something else than the catalogue product.
EXCLUDE = {
    'g_milk': r'bez laktoza|lactose|kozi|ovce|soev|bademov|ovesen|kakao|sok',
    'g_yogurt': r'bez laktoza|kozi|ovce|plod|vanil|jagod|grck|grucki|protein|napitk|ajran|ajrjan|bifid',
    'g_whitecheese': r'kozi|ovce|bivol|bez laktoza|salam|krem',
    'g_quark': r'bez laktoza',
    'g_potato': r'sladk',
    'g_onion': r'presen|zelen',
    'g_tomato': r'cheri|sheri|cherry',
    'g_apple': r'sok',
    'g_coffee': r'kapsul|zrna|instant|3 v 1|3v1',
    'g_chicken': r'marinov|pane',
    'g_porkneck': r'marinov|s kost',
    'g_pork': r'gulas|marinov',
    'g_flour': r'bez gluten|pulnozurn|pelnozurn|celozurn|spelt|ruzh|ruzen|carevic|orizov',
    'g_beer': r'bezalkoh|0[.,]0%',
    'g_water': r'gazir|aroma|vkus|bebe',
    'g_rice': r'basmati|zhasmin|zasmin|div|cer',
    'g_chocolate': r'bonbon|kroasan',
    'g_eggs': r'perpelic|prepelic|bio',
}
EXCLUDE = {k: re.compile(v) for k, v in EXCLUDE.items()}
# Display names of the big chains; travel retail, wholesale, pharmacies and
# online shops are not supermarkets for a household comparison.
NAMES = {'кауфланд': 'Kaufland', 'лидл': 'Lidl', 'фантастико': 'Fantastico', 'бурлекс': 'CBA',
         't market': 'T Market', 'билла': 'BILLA', 'billa': 'BILLA', 'минимарт': 'Minimart',
         'дм българия': 'dm', 'kam': 'KAM', 'lilly': 'Lilly Drogerie', 'пацони': 'Patsoni', 'сибиес': 'CBS Market',
         'магазини дар': 'DAR', 'богат беден': 'Bogat Beden'}
SKIP = re.compile(r'метро|metro|лагардер|дюфри|travel free|аптек|фарм|douglas|bricolage|ebag|емаг|gstroy|ds home|jumbo|alexfish', re.I)

SIZE = re.compile(r'(?:(\d{1,2})\s*[xх]\s*)?(\d+(?:[.,]\d+)?)\s*(kg|gr|g|ml|l|lt)\b')
FACTOR = {'kg': 1.0, 'g': 0.001, 'gr': 0.001, 'l': 1.0, 'lt': 1.0, 'ml': 0.001}
APPROX = re.compile(r'(~|\bok\b|\bok\.|okolo)\s*\d')
COUNT = re.compile(r'(\d{1,3})\s*(?:br|broja|ruloni|rolki)\b')
EGG_SIZE = re.compile(r'\b(?:xl|l|m|s)\s?(\d{1,2})\b')


def chain_name(filename):
    base = os.path.basename(filename)[:-4]
    base = re.sub(r'_\d+$', '', base)
    low = base.lower()
    for key, name in NAMES.items():
        if low.startswith(key):
            return name
    base = re.sub(r'\s*\(.*$', '', base).strip()
    return base.title() if base.isupper() else base


def num(s):
    try:
        return float((s or '').strip().replace(',', '.'))
    except ValueError:
        return None


def unit_price(cat, pid, name, price):
    """Price per kg / l / piece, or None when the article name does not say."""
    t = norm(name)
    unit = products[pid]['unit']
    if unit == 'piece':
        m = COUNT.search(t) or (EGG_SIZE.search(t) if pid == 'g_eggs' else None)
        if not m:
            return None
        n = int(m.group(1))
        return price / n if 1 <= n <= 60 else None
    sizes = list(SIZE.finditer(t))
    if cat in LOOSE:
        if APPROX.search(t):
            return None                      # weighed pack of about x kg: price per pack or per kg is unclear
        if not sizes:
            return price                     # "Банани кг", "Свинска плешка": priced per kg
        last = sizes[-1]
        if last.group(2) in ('1',) and last.group(3) == 'kg' and not last.group(1):
            return price
    if not sizes:
        return None
    m = sizes[-1]
    size = float(m.group(2).replace(',', '.')) * FACTOR[m.group(3)] * (int(m.group(1)) if m.group(1) else 1)
    if size <= 0:
        return None
    if unit == 'kg' and m.group(3) in ('l', 'lt', 'ml') and pid not in ('g_yogurt',):
        return None
    return price / size


def locate():
    if args.file:
        d = re.search(r'(\d{4}-\d{2}-\d{2})', os.path.basename(args.file))
        return args.file, datetime.date.fromisoformat(d.group(1)) if d else TODAY
    for back in range(0, args.max_age + 1):
        day = TODAY - datetime.timedelta(days=back)
        dest = os.path.join(args.cache, f'{day.isoformat()}.zip')
        if os.path.exists(dest) and zipfile.is_zipfile(dest):
            return dest, day
        try:
            fetch(URL.format(day.isoformat()), dest, max_bytes=200_000_000)
            if zipfile.is_zipfile(dest):
                return dest, day
        except Exception as e:
            print(f'BG: {day} not available ({e})', file=sys.stderr)
        if os.path.exists(dest):
            os.remove(dest)
    return None, None


path, day = locate()
if path is None:
    sys.exit('BG: no current KZP file - nothing written')
if (TODAY - day).days > args.max_age:
    sys.exit(f'BG: newest file {day} is too old - nothing written')

# chain -> pid -> sku -> {'reg': [...], 'promo': [...], 'stores': n}
data = collections.defaultdict(lambda: collections.defaultdict(dict))
stores = collections.defaultdict(set)
with zipfile.ZipFile(path) as z:
    for member in z.namelist():
        if not member.lower().endswith('.csv') or SKIP.search(member):
            continue
        name = chain_name(member)
        text = z.read(member).decode('utf-8-sig', 'replace')
        reader = csv.reader(io.StringIO(text, newline=''))
        try:
            for row in reader:
                if len(row) < 7:
                    continue
                stores[name].add(row[1].strip())
                cat = row[4].strip().strip('"').strip()
                if not cat.isdigit() or int(cat) not in CATEGORY:
                    continue
                cat = int(cat)
                pid = CATEGORY[cat]
                ex = EXCLUDE.get(pid)
                if ex and ex.search(norm(row[2])):
                    continue
                reg, promo = num(row[5]), num(row[6])
                if not reg or reg <= 0 or reg > 500:
                    continue
                up = unit_price(cat, pid, row[2], reg)
                if not up:
                    continue
                sku = row[3].strip() or norm(row[2])
                rec = data[name][pid].setdefault(sku, {'reg': [], 'promo': [], 'name': row[2].strip()})
                rec['reg'].append(up)
                if promo and 0 < promo < reg * 0.98:
                    rec['promo'].append(up * promo / reg)
        except csv.Error as e:
            print(f'BG: {member}: stopped at a broken line ({e})', file=sys.stderr)

# per chain and product: typical regular unit price per article (median over
# stores), then the lower quartile over the chain's articles (cheap standard
# article rather than premium); plausibility against all chains.
pooled = collections.defaultdict(list)
for ch in data.values():
    for pid, skus in ch.items():
        pooled[pid] += [statistics.median(s['reg']) for s in skus.values()]
med = {pid: statistics.median(v) for pid, v in pooled.items() if len(v) >= 5}

valid_to = (day + datetime.timedelta(days=1)).isoformat()
out_chains, prices = [], []
for name in sorted(data, key=lambda n: -len(stores[n])):
    if len(stores[name]) < args.min_stores or re.search(r'\b(е?оод|ад|ет)$', name.lower()):
        continue                      # small chains, or a company name without a shop brand
    rows = []
    for pid, skus in data[name].items():
        if pid not in med:
            continue
        good = {k: s for k, s in skus.items() if 0.4 * med[pid] <= statistics.median(s['reg']) <= 2.5 * med[pid]}
        if not good:
            continue
        reg = lower_quartile([statistics.median(s['reg']) for s in good.values()])
        sale = None
        for s in good.values():
            # a chain-wide promotion: most of the stores that list the article have it
            if len(s['promo']) >= max(1, 0.5 * len(s['reg'])):
                sp, rp = statistics.median(s['promo']), statistics.median(s['reg'])
                # only a real saving: below the chain's usual price of the product
                if 0.4 * med[pid] <= sp < reg * 0.98 and (sale is None or sp < sale[0]):
                    sale = (sp, rp)
        rows.append((pid, reg, len(good), sale))
    if len(rows) < args.min_products:
        continue
    cidx = len(out_chains)
    out_chains.append({'id': slug(name), 'name': name, 'type': 'retailer', 'source': 0})
    for pid, reg, n, sale in rows:
        prices.append([pid, cidx, round(reg, 4), n, day.isoformat(), 3])
        if sale:
            prices.append([pid, cidx, round(sale[0], 4), n, day.isoformat(), 4, valid_to, round(sale[1], 4)])

doc = {'country': 'BG', 'currency': 'EUR', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'kzp_kolkostruva', 'name': 'Комисия за защита на потребителите – „Колко струва“ (kolkostruva.bg), отворени данни',
                    'url': 'https://kolkostruva.bg/opendata', 'licence': 'free use with source (kzp.bg/bg/terms)',
                    'publisher': 'Комисия за защита на потребителите'}],
       'chains': out_chains, 'prices': prices}
json.dump(doc, open(os.path.join(args.out, 'BG.part.json'), 'w'), ensure_ascii=False, separators=(',', ':'))
print(f'BG: file of {day}, {len(out_chains)} chains, {len(prices)} rows, '
      f'{sum(1 for p in prices if p[5] == 4)} promotion rows')
