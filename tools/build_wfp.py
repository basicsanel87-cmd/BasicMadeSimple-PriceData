#!/usr/bin/env python3
"""Egypt, Ecuador, Indonesia, Türkiye, India, Cambodia: retail prices of staple foods from the WFP food price database (HDX).

Source : World Food Programme (WFP) "Food Prices" data sets on the Humanitarian Data Exchange,
         one per country, read through the public CKAN API without a key:
           https://data.humdata.org/api/3/action/package_show?id=wfp-food-prices-for-egypt  (-ecuador, -indonesia)
         Original sources: Egypt CAPMAS / IDSC (Agriprice), Ecuador INEC and MAG (SIPA),
         Indonesia PIHPS Nasional (Bank Indonesia) and BPS.
Licence: Creative Commons Attribution for Intergovernmental Organisations (CC BY-IGO 3.0,
         https://creativecommons.org/licenses/by/3.0/igo/): "Share ... for any purpose, even
         commercially. Adapt ... for any purpose, even commercially." The script reads the
         licence field of every data set and stops if it is not "cc-by-igo".
Output : <out>/EG.part.json, EC.part.json, ID.part.json - one chain each (catalog/avg_<cc>.json says
         which: national_average kind 5 for Egypt and Indonesia, regional_average kind 6 for Ecuador),
         price per kg, per litre or per piece.

Method : rows of type Retail and flag "actual" of the commodity/unit listed in catalog/avg_<cc>.json.
         Per commodity: newest month with at least min_markets markets, value = median over the
         markets of that month (Ecuador: the two cities), n = number of markets, newestDate = the
         date of the row (the 15th of the month). Values older than --max-age-months (6) are dropped,
         and a value outside 0.5x..2x of the median of the previous 12 months of the same series is
         rejected (log on stderr). Nothing is invented. Prices are market averages, never the price
         of a particular shop. All requested countries succeed or nothing is written
         (run with --only EG to build one country).
"""
import argparse, collections, csv, datetime, io, json, os, statistics, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pricelib import UA

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default=os.path.join(HERE, '..', 'catalog'))
ap.add_argument('--out', required=True)
ap.add_argument('--cache', default=None, help='folder where the downloaded CSV files are kept')
ap.add_argument('--today', default=None)
ap.add_argument('--only', default='EG,EC,ID,TR,IN,KH')
ap.add_argument('--max-age-months', type=int, default=6)
ap.add_argument('--min-rows', type=int, default=5)
args = ap.parse_args()
TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
CKAN = 'https://data.humdata.org/api/3/action/package_show?id='
products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}


def die(msg):
    print(f'build_wfp: {msg}; nothing written', file=sys.stderr)
    sys.exit(1)


def get(url, accept='*/*', limit=120_000_000):
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': accept})
    last = None
    for i in range(3):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                raw = r.read(limit + 1)
            if len(raw) > limit:
                raise RuntimeError('file too large')
            return raw
        except Exception as e:
            last = e
            import time; time.sleep(3 * (i + 1))
    die(f'download of {url} failed ({last})')


def months_old(d):
    return (TODAY.year - d.year) * 12 + TODAY.month - d.month


def build(cc):
    m = json.load(open(os.path.join(args.catalog, f'avg_{cc.lower()}.json'), encoding='utf-8'))
    pkg = json.loads(get(CKAN + m['dataset'], 'application/json'))
    if not pkg.get('success'):
        die(f'{cc}: CKAN answered without success')
    pkg = pkg['result']
    if pkg.get('license_id') != 'cc-by-igo':
        die(f'{cc}: data set licence is "{pkg.get("license_id")}", expected cc-by-igo; check the terms first')
    res = [r for r in pkg['resources'] if (r.get('format') or '').upper() == 'CSV' and 'food_prices' in (r.get('url') or '').lower() and 'market' not in (r.get('name') or '').lower()]
    if not res:
        die(f'{cc}: no food price CSV resource found')
    raw = get(res[0]['url'])
    if args.cache:
        os.makedirs(args.cache, exist_ok=True)
        open(os.path.join(args.cache, f'wfp_{cc}.csv'), 'wb').write(raw)
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig')))
    need = {'date', 'market', 'commodity', 'unit', 'priceflag', 'pricetype', 'currency', 'price'}
    if not need <= set(reader.fieldnames or []):
        die(f'{cc}: columns missing: {sorted(need - set(reader.fieldnames or []))}')
    wanted = collections.defaultdict(list)                       # (commodity, unit) -> pids
    for pid, (com, unit, amount, cunit) in m['items'].items():
        pr = products.get(pid)
        if not pr or pr['unit'] != cunit or amount <= 0:
            die(f'{cc}: {pid} does not match the catalogue unit')
        wanted[(com, unit)].append(pid)
    # 'actual' = observed price; 'aggregate' = monthly average of observed weekly prices (Cambodia).
    # Imputed or forecast values are never used.
    flags = set(m.get('priceflags', ['actual']))
    series = collections.defaultdict(lambda: collections.defaultdict(list))   # (commodity, unit) -> date -> prices
    for r in reader:
        if r['date'].startswith('#') or r['pricetype'] != m['pricetype'] or r['priceflag'] not in flags:
            continue
        key = (r['commodity'], r['unit'])
        if key not in wanted:
            continue
        if r['currency'] != m['currency']:
            die(f'{cc}: currency {r["currency"]} instead of {m["currency"]}')
        try:
            v = float(r['price'])
            d = datetime.date.fromisoformat(r['date'])
        except ValueError:
            continue
        if v > 0 and d <= TODAY:
            series[key][d].append(v)
    rows, notes = [], []
    for (com, unit), pids in wanted.items():
        ser = series.get((com, unit))
        if not ser:
            notes.append(f'{pids}: no data for "{com}" ({unit})'); continue
        ok = sorted(d for d, v in ser.items() if len(v) >= m['min_markets'])
        if not ok:
            notes.append(f'{pids}: fewer than {m["min_markets"]} markets'); continue
        d = ok[-1]
        if months_old(d) > args.max_age_months:
            notes.append(f'{pids}: newest value {d} too old'); continue
        val = statistics.mean(ser[d]) if len(ser[d]) <= 2 else statistics.median(ser[d])
        hist = [statistics.mean(ser[x]) if len(ser[x]) <= 2 else statistics.median(ser[x]) for x in ok[-13:-1]]
        if len(hist) >= 3 and not 0.5 * statistics.median(hist) <= val <= 2 * statistics.median(hist):
            notes.append(f'{pids}: {val} outside 0.5x..2x of the previous months ({statistics.median(hist)})'); continue
        for pid in pids:
            amount = m['items'][pid][2]
            rows.append([pid, 0, round(val / amount, 4), len(ser[d]), d.isoformat(), m['chain']['kind']])
    if len(rows) < args.min_rows:
        die(f'{cc}: only {len(rows)} prices (expected at least {args.min_rows}); the data set layout may have changed\n' + '\n'.join(notes))
    s = m['source']
    doc = {'country': cc, 'currency': m['currency'], 'generated': TODAY.isoformat(),
           'sources': [{'id': s['id'], 'name': s['name'], 'url': s['url'],
                        'licence': 'Creative Commons Attribution for Intergovernmental Organisations 3.0 (CC BY-IGO), https://creativecommons.org/licenses/by/3.0/igo/',
                        'publisher': s['publisher']}],
           'chains': [{'id': m['chain']['id'], 'name': m['chain']['name'], 'type': m['chain']['type'], 'source': 0}],
           'prices': sorted(rows)}
    return doc, notes, pkg.get('last_modified')


docs = {}
for cc in [c.strip().upper() for c in args.only.split(',') if c.strip()]:
    docs[cc] = build(cc)
os.makedirs(args.out, exist_ok=True)
for cc, (doc, notes, mod) in docs.items():
    tmp = os.path.join(args.out, f'{cc}.part.json.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(tmp, os.path.join(args.out, f'{cc}.part.json'))
    print(f'{cc}: {len(doc["prices"])} prices (data set updated {mod})', file=sys.stderr)
    for n in notes:
        print('skip', n, file=sys.stderr)
