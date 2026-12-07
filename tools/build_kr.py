#!/usr/bin/env python3
"""South Korea: shelf prices of supermarket chains from the Korea Consumer Agency.

Source : Korea Consumer Agency (한국소비자원), price information portal 참가격
         (www.price.go.kr), published as file data "생필품 가격 정보" on the
         public data portal: https://www.data.go.kr/data/15083256/fileData.do
         Terms on that page: 이용허락범위 "제한 없음" (no restrictions), 비용부과 free;
         "파일데이터는 로그인 없이 다운로드를 통해 이용하실 수 있습니다".
         One CSV per month (two survey days), columns
         상품명, 조사일, 판매가격, 판매업소, 제조사 (really the store type), 세일여부, 원플러스원.
Access : no key and no login, but the portal serves the file through a short
         session: page (session cookie) -> file id -> download check -> file.
         If the portal asks for a CAPTCHA (download limit) the script stops with
         a message and does NOT try to get around it; a file already in --cache
         is used instead.
Output : <out>/KR.part.json - chains of type "retailer", kind 3 rows (price per
         kg, per litre or per piece in KRW).

Method : a store belongs to a chain by the prefix of its name (catalog/map_kr.json),
         convenience stores are ignored. A product is priced only if a keyword
         rule matches the product name and the pack size in the last bracket
         of the name converts to the catalogue unit. Rows flagged as sale
         (세일여부 = Y) or 1+1 are not used for the regular price (blank flags,
         "not collected", count as regular). Per chain and product the price is
         the median over the products of each product's median (a row stands for one store and survey day); prices more than 4x above or below the median of
         the same product (over all rows, then over all chains) are dropped and
         listed in <cache>/kr_rejects.tsv.
Nothing is invented: a row exists only where real survey prices exist.
"""
import argparse, collections, csv, datetime, http.cookiejar, json, os, re, statistics, sys, time, urllib.parse, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pricelib import UA

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default='catalog')
ap.add_argument('--cache', default='work/kr_cache', help='folder for the downloaded CSV file')
ap.add_argument('--out', default='work/parts')
ap.add_argument('--today', default=None)
ap.add_argument('--no-download', action='store_true', help='use the newest file already in --cache')
ap.add_argument('--max-age', type=int, default=100, help='refuse data whose newest survey day is older than this many days')
ap.add_argument('--min-products', type=int, default=10)
ap.add_argument('--min-obs', type=int, default=2, help='rows needed for one chain price')
ap.add_argument('--min-stores', type=int, default=2, help='stores needed for one chain price')
ap.add_argument('--sales', action='store_true',
                help='also write kind 4 rows for rows flagged as sale; the file has no end date, so they are valid '
                     'until the next survey day (14 days after the survey) and only written if that day is not over')
args = ap.parse_args()

TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
PAGE = 'https://www.data.go.kr/data/15083256/fileData.do'
HOST = 'https://www.data.go.kr'
products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mp = json.load(open(os.path.join(args.catalog, 'map_kr.json'), encoding='utf-8'))
os.makedirs(args.cache, exist_ok=True)
os.makedirs(args.out, exist_ok=True)


def die(msg):
    print('build_kr: ' + msg, file=sys.stderr)
    sys.exit(1)


chains = [dict(c, _any=[re.compile(x) for x in c['any']]) for c in mp['chains']]
store_types = set(mp['store_types'])
rules = []
for r in mp['rules']:
    pids = r.get('pids') or [r['pid']]
    for pid in pids:
        if pid not in products:
            die(f'rule for unknown product {pid}')
    rules.append(dict(r, _pids=pids, _any=[re.compile(x) for x in r['any']], _none=[re.compile(x) for x in r['none']]))


# ------------------------------------------------------------------ download
def fetch_file():
    """Returns the path of the newest monthly CSV; downloads it if it is not in the cache."""
    cached = sorted(f for f in os.listdir(args.cache) if f.startswith('kr_FILE_') and f.endswith('.csv'))
    if args.no_download:
        if not cached:
            die('--no-download but no kr_FILE_*.csv in the cache')
        return os.path.join(args.cache, cached[-1])
    try:
        jar = http.cookiejar.CookieJar()
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        hdr = {'User-Agent': UA, 'Referer': PAGE, 'X-Requested-With': 'XMLHttpRequest'}

        def call(url, data=None, timeout=120):
            req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode() if data else None, headers=hdr)
            return op.open(req, timeout=timeout)

        html = call(PAGE).read().decode('utf-8', 'replace')                 # also gives the session cookie
        m = re.search(r'id="publicDataDetailPk"[^>]*value="([^"]+)"', html)
        if not m:
            raise RuntimeError('the data set page has changed (no publicDataDetailPk)')
        info = json.loads(call(HOST + '/tcs/dss/selectFileDataDownload.do', {
            'publicDataDetailPk': m.group(1), 'publicDataPk': '15083256', 'atchFileId': '', 'fileDetailSn': '1',
            'publicDataTyCode': 'PR0051'}).read().decode('utf-8'))
        if info.get('status') is not True or not info.get('atchFileId'):
            raise RuntimeError(f'no file id from the portal: {str(info)[:200]}')
        fid, sn = info['atchFileId'], info.get('fileDetailSn') or '1'
        dest = os.path.join(args.cache, f'kr_{fid}_{sn}.csv')
        if os.path.exists(dest):
            return dest                                                     # already have this month: no new download
        chk = json.loads(call(HOST + '/cmm/cmm/check-limit.json', {'atchFileId': fid, 'fileDetailSn': sn}).read().decode('utf-8'))
        if chk.get('needCaptcha'):
            raise RuntimeError('data.go.kr asks for a CAPTCHA (download limit reached); not bypassed')
        name = (info.get('fileDataRegistVO') or {}).get('dataNm') or 'file'
        url = HOST + '/cmm/cmm/fileDownload.do?' + urllib.parse.urlencode({'atchFileId': fid, 'fileDetailSn': sn, 'dataNm': name})
        size = 0
        with call(url, timeout=300) as resp, open(dest + '.part', 'wb') as f:
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                size += len(chunk)
                if size > 150_000_000:
                    raise RuntimeError('file too large')
                f.write(chunk)
        if size < 100_000:
            raise RuntimeError(f'downloaded file is only {size} bytes')
        os.replace(dest + '.part', dest)
        return dest
    except Exception as e:
        if cached:
            print(f'build_kr: WARNING download failed ({e}); using the cached file {cached[-1]}', file=sys.stderr)
            return os.path.join(args.cache, cached[-1])
        die(f'cannot get the file from data.go.kr: {e}')


path = fetch_file()
raw = open(path, 'rb').read()
for enc in ('utf-8-sig', 'cp949'):
    try:
        text = raw.decode(enc)
        break
    except UnicodeDecodeError:
        continue
else:
    die('the file is neither UTF-8 nor CP949')
del raw
rd = csv.reader(text.splitlines())
header = next(rd)
need = ['상품명', '조사일', '판매가격', '판매업소', '제조사', '세일여부', '원플러스원']
if header[:7] != need:
    die(f'unexpected columns {header}')

# ------------------------------------------------------------------ pack sizes
WEIGHT = re.compile(r'(\d+(?:\.\d+)?)(kg|g|ml|l)(?:[*x×](\d+)(?:개입|개|캔|팩|병|입)?)?', re.I)
COUNT = re.compile(r'(\d+)(개입|개|캔|팩|봉|롤|매|입|세트|구|장)(?:[*x×](\d+)(?:개입|입|개)?)?')


def pack(name, want, rule):
    """Pack size in the catalogue unit (kg, l, pieces) from the last bracket of a product name, or None."""
    groups = re.findall(r'\(([^()]*)\)', name)
    if not groups:
        return None
    g = groups[-1]
    if '~' in g:                                      # a range such as 200~400g is not a pack size
        return None
    s = g.split(',')[-1].replace(' ', '')
    if want == 'piece' and rule.get('each'):
        return 1 if WEIGHT.fullmatch(s) or COUNT.fullmatch(s) else None
    m = WEIGHT.fullmatch(s)
    if m:
        amount = float(m.group(1)) * (int(m.group(3)) if m.group(3) else 1)
        u = m.group(2).lower()
        if want == 'kg' and u in ('kg', 'g'):
            return amount * (1.0 if u == 'kg' else 0.001)
        if want == 'l' and u in ('l', 'ml'):
            return amount * (1.0 if u == 'l' else 0.001)
        return None
    if want == 'piece':
        m = COUNT.fullmatch(s)
        if m:
            n = int(m.group(1)) * (int(m.group(3)) if m.group(3) else 1)
            return n if 1 <= n <= 1000 else None
    return None


# ------------------------------------------------------------------ rows
name_cache = {}


def classify(name):
    if name not in name_cache:
        out = []
        for r in rules:
            if any(p.search(name) for p in r['_any']) and not any(p.search(name) for p in r['_none']):
                for pid in r['_pids']:
                    amount = pack(name, products[pid]['unit'], r)
                    if amount and amount > 0 and amount >= r.get('min', 0) and all(pid != q for q, _ in out):
                        out.append((pid, amount))
        name_cache[name] = out
    return name_cache[name]


store_chain = {}


def chain_of(store, stype):
    # Since the Nov 2026 file, column 5 holds the manufacturer instead of the store
    # type, so it is not used as a filter any more. The chain patterns match only
    # supermarkets and department stores (convenience stores like 이마트24 excluded).
    if store not in store_chain:
        store_chain[store] = next((c['id'] for c in chains if any(p.search(store) for p in c['_any'])), None)
    return store_chain[store]


obs = collections.defaultdict(list)     # (chain, pid) -> [(unit price, date, store, sale flag, name)]
n_rows = n_chain = 0
newest_all = ''
for row in rd:
    if len(row) < 7:
        continue
    name, day, price, store, stype, sale, one = (c.strip() for c in row[:7])
    n_rows += 1
    newest_all = max(newest_all, day)
    ch = chain_of(store, stype)
    if ch is None or one == 'Y':
        continue
    n_chain += 1
    items = classify(name)
    if not items:
        continue
    try:
        p = float(price)
    except ValueError:
        continue
    if p <= 0:
        continue
    for pid, amount in items:
        obs[(ch, pid)].append((p / amount, day, store, sale == 'Y', name))
if not n_rows:
    die('the file has no rows')
try:
    age = (TODAY - datetime.date.fromisoformat(newest_all)).days
except ValueError:
    die(f'unreadable survey day {newest_all!r}')
if age > args.max_age:
    die(f'newest survey day is {newest_all} ({age} days old): data are stale')
if not obs:
    die('no product matched: the product names or the file layout have changed')

def price_of(lst):
    """Median over the products (names) of the median of each product: a pack that is surveyed in many
    stores does not outweigh the others, and one dear specialty pack does not stand for the chain."""
    by_name = collections.defaultdict(list)
    for o in lst:
        by_name[o[4]].append(o[0])
    return statistics.median(statistics.median(v) for v in by_name.values())


# ------------------------------------------------------------------ plausibility
rejects = []
regular = collections.defaultdict(list)           # pid -> unit prices of regular rows, all chains
for (ch, pid), lst in obs.items():
    regular[pid] += [o[0] for o in lst if not o[3]]
pmed = {pid: statistics.median(v) for pid, v in regular.items() if len(v) >= 5}
rows_reg, rows_sale = collections.defaultdict(dict), collections.defaultdict(dict)
for (ch, pid), lst in obs.items():
    if pid not in pmed:
        continue
    keep_r, keep_s = [], []
    for o in lst:
        if 0.25 * pmed[pid] <= o[0] <= 4 * pmed[pid]:
            (keep_s if o[3] else keep_r).append(o)
        else:
            rejects.append((ch, pid, o[4], o[2], round(o[0], 2), 'row vs median %.2f' % pmed[pid]))
    if len(keep_r) >= args.min_obs and len({o[2] for o in keep_r}) >= args.min_stores:
        rows_reg[ch][pid] = keep_r
        if len(keep_s) >= args.min_obs and len({o[2] for o in keep_s}) >= args.min_stores:
            rows_sale[ch][pid] = keep_s
cross = collections.defaultdict(list)
for ch, d in rows_reg.items():
    for pid, lst in d.items():
        cross[pid].append(price_of(lst))
cmed = {pid: statistics.median(v) for pid, v in cross.items() if len(v) >= 3}
for ch, d in rows_reg.items():
    for pid in list(d):
        m = price_of(d[pid])
        if pid in cmed and not 0.25 * cmed[pid] <= m <= 4 * cmed[pid]:
            del d[pid]
            rows_sale[ch].pop(pid, None)
            rejects.append((ch, pid, '', '', round(m, 2), 'chain price vs chain median %.2f' % cmed[pid]))

# ------------------------------------------------------------------ chain scope
region_of = {}
for kw, region in mp['store_region']:
    region_of[kw] = region
stores_of = collections.defaultdict(set)
for (ch, pid), lst in obs.items():
    for o in lst:
        stores_of[ch].add(o[2])


def scope_of(ch):
    areas = set()
    for s in stores_of[ch]:
        reg = next((v for k, v in region_of.items() if k in s), None)
        if reg is None:
            return None
        areas |= set(mp['regions'][reg])
    return sorted(areas)


out_chains, prices, log, trace = [], [], [], []
for c in chains:
    ch = c['id']
    d = rows_reg.get(ch, {})
    if len(d) < args.min_products:
        log.append(f'{ch}: dropped ({len(d)} products)')
        continue
    scope = None
    if c.get('scope') == 'regional':
        scope = scope_of(ch)
        if not scope:
            log.append(f'{ch}: dropped (a store has no region in map_kr.json)')
            continue
    idx = len(out_chains)
    n_obs = n_sale = 0
    for pid in sorted(d):
        lst = d[pid]
        up = price_of(lst)
        newest = max(o[1] for o in lst)
        prices.append([pid, idx, round(up, 2), len(lst), newest, 3])
        trace.append((ch, pid, round(up, 2), len(lst), len({o[2] for o in lst}), '; '.join(sorted({o[4] for o in lst}))[:300]))
        n_obs += len(lst)
        sl = rows_sale[ch].get(pid)
        if args.sales and sl:
            valid_to = datetime.date.fromisoformat(max(o[1] for o in sl)) + datetime.timedelta(days=14)
            sp = price_of(sl)
            if valid_to >= TODAY and sp < 0.98 * up:
                prices.append([pid, idx, round(sp, 2), len(sl), max(o[1] for o in sl), 4, valid_to.isoformat(), round(up, 2)])
                n_sale += 1
    entry = {'id': ch, 'name': c['name'], 'type': 'retailer', 'obs': n_obs, 'source': 0}
    if scope:
        entry['scope'] = scope
    out_chains.append(entry)
    log.append(f'{ch}: {len(d)} products, {len({o[2] for lst in d.values() for o in lst})} stores, {n_obs} rows' + (f', {n_sale} sale rows' if n_sale else '')
               + (f', scope {scope}' if scope else ''))

if not prices:
    die('no chain has enough prices')
with open(os.path.join(args.cache, 'kr_rejects.tsv'), 'w', encoding='utf-8') as f:
    for r in rejects:
        f.write('\t'.join(map(str, r)) + '\n')
with open(os.path.join(args.cache, 'kr_rows.tsv'), 'w', encoding='utf-8') as f:
    for t in trace:
        f.write('\t'.join(map(str, t)) + '\n')

doc = {'country': 'KR', 'currency': 'KRW', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'kr_kca_price_info', 'name': 'Korea Consumer Agency, price information of daily necessities (참가격), via data.go.kr 15083256',
                    'url': 'https://www.data.go.kr/data/15083256/fileData.do',
                    'licence': 'Public data portal (data.go.kr): 이용허락범위 제한 없음 (no restrictions)',
                    'publisher': 'Korea Consumer Agency (한국소비자원)'}],
       'chains': out_chains, 'prices': prices}
tmp = os.path.join(args.out, 'KR.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'KR.part.json'))
print('\n'.join(log))
print(f'KR: {len(out_chains)} chains, {len(prices)} rows, {len({r[0] for r in prices})} products, {len(rejects)} rejects; '
      f'{n_rows} survey rows ({n_chain} in chains) from {os.path.basename(path)}, newest survey day {newest_all}')
