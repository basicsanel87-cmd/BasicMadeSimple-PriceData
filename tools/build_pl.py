#!/usr/bin/env python3
"""Poland: monthly average retail prices of selected consumer goods, from
Statistics Poland (GUS), Knowledge Databases (DBW), read through the public
key-less API (variable 303, section 740; licence CC BY 4.0, dane.gov.pl
dataset 2663).

Output : <out>/PL.part.json with one chain of type "national_average" and kind
         5 rows (PLN per kg, per litre or per piece), dated the last day of
         the newest published month (the average covers the whole month).

These are statistical averages over many shops, never the price of a shop.
"""
import argparse, datetime, json, os, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pricelib import UA

API = 'https://api-dbw.stat.gov.pl/api/variable/'
POLAND = 33617

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default=os.path.join(HERE, '..', 'catalog'))
ap.add_argument('--out', required=True)
ap.add_argument('--cache', default=None)
ap.add_argument('--today', default=None)
ap.add_argument('--max-age', type=int, default=5, help='oldest accepted month, in months')
ap.add_argument('--min-rows', type=int, default=10)
args = ap.parse_args()
TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()


def die(msg):
    print(f'build_pl: {msg}; nothing written', file=sys.stderr)
    sys.exit(1)


def get(path):
    req = urllib.request.Request(API + path, headers={'User-Agent': UA, 'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.loads(r.read(20_000_000))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None                        # month not published yet
        raise
    finally:
        time.sleep(1.5)


def month(year, m):
    d = get(f'variable-data-section?id-zmienna=303&id-przekroj=740&id-rok={year}&id-okres={246 + m}'
            '&ile-na-stronie=5000&numer-strony=0&lang=en')
    if not d or not d.get('data'):
        return None
    return {r['id-pozycja-2']: r['wartosc'] for r in d['data'] if r['id-pozycja-1'] == POLAND and r.get('wartosc')}


try:
    names = {p['id-pozycja']: p['nazwa-pozycja'].strip() for p in get('variable-section-position?id-przekroj=740&lang=en')}
    newest, prev, y, m = None, None, TODAY.year, TODAY.month
    for _ in range(args.max_age + 1):
        cur = month(y, m)
        if cur and newest is None:
            # the average covers the whole month: dated its last day
            newest, when = cur, datetime.date(y + m // 12, m % 12 + 1, 1) - datetime.timedelta(days=1)
        elif cur:
            prev = cur
            break
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
except Exception as e:
    die(f'download failed ({e})')
if newest is None:
    die(f'no month within {args.max_age} months')

products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mapping = json.load(open(os.path.join(args.catalog, 'avg_pl.json'), encoding='utf-8'))['items']
rows, notes = [], []
for pid, (pos, label, amount) in mapping.items():
    if pid not in products or amount <= 0:
        notes.append(f'{pid}: not in the catalogue'); continue
    if names.get(pos) != label:
        notes.append(f'{pid}: name of {pos} is "{names.get(pos)}", expected "{label}"'); continue
    value = newest.get(pos)
    if not value or value <= 0:
        notes.append(f'{pid}: no value'); continue
    if prev and prev.get(pos) and not 0.5 * prev[pos] <= value <= 2 * prev[pos]:
        notes.append(f'{pid}: {value} outside 0.5x..2x of the previous month ({prev[pos]})'); continue
    rows.append([pid, 0, round(value / amount, 4), 1, when.isoformat(), 5])
if len(rows) < args.min_rows:
    die(f'only {len(rows)} prices (expected at least {args.min_rows}); the layout may have changed\n' + '\n'.join(notes))

doc = {'country': 'PL', 'currency': 'PLN', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'pl_gus_dbw_303', 'name': 'Statistics Poland (GUS), DBW, Average retail prices of selected consumer goods',
                    'url': 'https://dbw.stat.gov.pl/', 'licence': 'CC BY 4.0 (dane.gov.pl, dataset 2663)',
                    'publisher': 'Statistics Poland (Glowny Urzad Statystyczny)'}],
       'chains': [{'id': 'avg_pl', 'name': 'Poland, national average', 'type': 'national_average', 'source': 0}],
       'prices': rows}
os.makedirs(args.out, exist_ok=True)
tmp = os.path.join(args.out, 'PL.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'PL.part.json'))
print(f'PL: {len(rows)} average prices of {when:%Y-%m}', file=sys.stderr)
for n in notes:
    print('skip', n, file=sys.stderr)
