#!/usr/bin/env python3
"""Austria: national median retail prices of food from STATISTIK AUSTRIA "Preisradar".

Source : STATISTIK AUSTRIA, Preisradar, https://www.statistik.at/preisradar/ (monthly
         prices of about 100 food products, from January 2023). One small JSON per
         product, no key, no login: https://www.statistik.at/preisradar/data/ep/<id>.json
         (list of products: .../data/ep/products.json). Each file holds monthly
         "rangeData" [ms, min, max], "medianData" [ms, median] and "meanData" [ms, mean]
         in EUR per pack as named in the product title (e.g. "Langkornreis (1000 Gramm)").
Licence: STATISTIK AUSTRIA terms of use (allgemeine Geschaeftsbedingungen / Rechtlicher
         Hinweis): "Unter Angabe der Quelle STATISTIK AUSTRIA ist es bei korrekter
         Wiedergabe gestattet, Inhalte fuer kommerzielle und nicht-kommerzielle Zwecke zu
         vervielfaeltigen, verbreiten und oeffentlich zugaenglich zu machen. Bei
         auszugsweiser Verwendung oder sonstiger Veraenderung von Dateninhalten ... ist ein
         Hinweis anzubringen, dass die verwendeten Inhalte bearbeitet wurden."
         (https://www.statistik.at/ueber-uns/aufgaben-und-grundsaetze/rechtsgrundlagen/allgemeine-geschaeftsbedingungen);
         STATISTIK AUSTRIA open.data is CC BY 4.0 (https://data.statistik.gv.at/web/?page=terms),
         credit "Datenquelle: Statistik Austria - data.statistik.gv.at".
Output : <out>/AT.part.json - one chain "avg_at" of type "national_average" with kind 5 rows
         (EUR per kg, per litre or per piece; the value is the monthly median over shops).

Nothing is invented: a row exists only where the product file has a median for the newest
month, the German title is exactly the one listed in catalog/avg_at.json (so the pack
size cannot silently change), the pack converts to the catalogue unit, the value is at
most 3 months old and lies within 0.5x..2x of the median of the 12 previous months
(rejects are logged on stderr). newestDate is the first day of the month of the value.
"""
import argparse, datetime, json, os, statistics, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pricelib import UA

BASE = 'https://www.statistik.at/preisradar/data/ep/'

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default=os.path.join(HERE, '..', 'catalog'))
ap.add_argument('--out', required=True)
ap.add_argument('--cache', default=None, help='folder where the downloaded JSON files are kept')
ap.add_argument('--today', default=None)
ap.add_argument('--max-age', type=int, default=3, help='oldest accepted month, in months')
ap.add_argument('--min-rows', type=int, default=40)
args = ap.parse_args()
TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()


def die(msg):
    print(f'build_at: {msg}; nothing written', file=sys.stderr)
    sys.exit(1)


def get(pid):
    req = urllib.request.Request(BASE + pid + '.json', headers={'User-Agent': UA, 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read(5_000_000)
    except Exception as e:
        return None, f'download of {pid} failed ({e})'
    if args.cache:
        os.makedirs(args.cache, exist_ok=True)
        open(os.path.join(args.cache, pid + '.json'), 'wb').write(raw)
    try:
        doc = json.loads(raw)
        if doc['productId'] != pid:
            raise ValueError('product id differs')
        return doc, None
    except Exception as e:
        return None, f'unexpected answer for {pid} ({e})'


def month(ms):
    d = datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc)
    return d.year, d.month


products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mapping = json.load(open(os.path.join(args.catalog, 'avg_at.json'), encoding='utf-8'))['items']
rows, notes = [], []
for pid, (eid, title, amount, unit) in mapping.items():
    pr = products.get(pid)
    if not pr or pr['unit'] != unit or amount <= 0:
        notes.append(f'{pid}: catalogue unit differs from mapping'); continue
    doc, err = get(eid)
    if err:
        notes.append(f'{pid}: {err}'); continue
    if doc.get('productTitle_de') != title:
        notes.append(f'{pid}: title changed to "{doc.get("productTitle_de")}" (expected "{title}")'); continue
    try:
        pts = sorted((month(ms), float(v)) for ms, v in doc['price']['medianData'] if isinstance(v, (int, float)) and v > 0)
    except Exception:
        notes.append(f'{pid}: no median series'); continue
    if not pts:
        notes.append(f'{pid}: empty series'); continue
    (y, m), value = pts[-1]
    age = (TODAY.year - y) * 12 + TODAY.month - m
    if age > args.max_age or age < -1:
        notes.append(f'{pid}: newest value {y}-{m:02d} too old or in the future'); continue
    hist = [v for _, v in pts[-13:-1]]
    if len(hist) >= 3 and not 0.5 * statistics.median(hist) <= value <= 2 * statistics.median(hist):
        notes.append(f'{pid}: {value} outside 0.5x..2x of the previous months ({statistics.median(hist)})'); continue
    rows.append([pid, 0, round(value / amount, 4), 1, f'{y}-{m:02d}-01', 5])
if len(rows) < args.min_rows:
    die(f'only {len(rows)} prices (expected at least {args.min_rows}); the layout may have changed\n' + '\n'.join(notes))

out = {'country': 'AT', 'currency': 'EUR', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'at_statistik_preisradar', 'name': 'STATISTIK AUSTRIA, Preisradar (monthly food prices)',
                    'url': 'https://www.statistik.at/preisradar/',
                    'licence': 'STATISTIK AUSTRIA terms of use: commercial and non-commercial reuse permitted with the source "STATISTIK AUSTRIA" and a note if the content was edited; open.data: CC BY 4.0',
                    'publisher': 'STATISTIK AUSTRIA'}],
       'chains': [{'id': 'avg_at', 'name': 'Austria, national median price', 'type': 'national_average', 'source': 0}],
       'prices': rows}
os.makedirs(args.out, exist_ok=True)
tmp = os.path.join(args.out, 'AT.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(out, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'AT.part.json'))
print(f'AT: {len(rows)} median prices', file=sys.stderr)
for n in notes:
    print('skip', n, file=sys.stderr)
