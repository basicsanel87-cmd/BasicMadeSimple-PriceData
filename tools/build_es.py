#!/usr/bin/env python3
"""Spain: monthly average prices paid by households, from the food consumption
panel of the Ministry of Agriculture, Fisheries and Food (MAPA, "Panel de
consumo alimentario en hogares", workbook by region, national columns).

MAPA legal notice: the information "puede ser utilizada sin necesidad de
autorizacion expresa, siempre que se cite la fuente" (reuse under Ley 37/2007).

Output : <out>/ES.part.json with one chain of type "national_average" and kind
         5 rows (EUR per kg, litre or piece), dated the last day of the newest
         month in the workbook (the average covers the whole month).

The value is what households paid on average for a product group in that
month (value divided by volume). It is a statistic, never the price of a shop.
"""
import argparse, datetime, html, io, json, os, re, sys, urllib.request, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from pricelib import UA

SITE = 'https://www.mapa.gob.es'
LIST = SITE + '/es/alimentacion/temas/consumo-tendencias/panel-de-consumo-alimentario/series-anuales'
MONTHS = ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic']

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default=os.path.join(HERE, '..', 'catalog'))
ap.add_argument('--out', required=True)
ap.add_argument('--cache', default=None)
ap.add_argument('--today', default=None)
ap.add_argument('--max-age', type=int, default=6, help='oldest accepted month, in months')
ap.add_argument('--min-rows', type=int, default=15)
args = ap.parse_args()
TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()


def die(msg):
    print(f'build_es: {msg}; nothing written', file=sys.stderr)
    sys.exit(1)


def get(url, limit):
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read(limit)


def sheet_rows(z, shared, part, cols):
    for row in re.findall(r'<row[^>]*>(.*?)</row>', z.read(part).decode('utf-8'), re.S):
        vals = {}
        for ref, attrs, body in re.findall(r'<c r="([A-Z]+)\d+"([^>]*?)(?:/>|>(.*?)</c>)', row, re.S):
            if ref in cols:
                v = re.search(r'<v>([^<]*)</v>', body or '')
                if v:
                    vals[ref] = shared[int(v.group(1))] if 't="s"' in attrs else v.group(1)
        if vals:
            yield vals


def read(raw):
    """-> {row name: average price} of the national block of one month sheet (first occurrence wins)."""
    z = zipfile.ZipFile(io.BytesIO(raw))
    shared = [html.unescape(''.join(re.findall(r'<t[^>]*>([^<]*)</t>', si)))
              for si in re.findall(r'<si>(.*?)</si>', z.read('xl/sharedStrings.xml').decode('utf-8'), re.S)]
    rels = dict(re.findall(r'<Relationship[^>]*Id="([^"]+)"[^>]*Target="([^"]+)"', z.read('xl/_rels/workbook.xml.rels').decode('utf-8')))
    names = re.findall(r'<sheet[^>]*name="([^"]+)"[^>]*r:id="([^"]+)"', z.read('xl/workbook.xml').decode('utf-8'))
    out = []
    for name, rid in names:
        part = 'xl/' + rels[rid].lstrip('/').replace('xl/', '', 1)
        rows = list(sheet_rows(z, shared, part, ('A', 'B', 'E')))
        if not any('ESPA' in r.get('B', '') for r in rows[:6]) or not any('PRECIO MEDIO' in r.get('E', '') for r in rows[:6]):
            raise ValueError(f'sheet "{name}": national price column not where expected')
        prices = {}
        for r in rows:
            try:
                prices.setdefault(r['A'].strip(), float(r['E']))
            except (KeyError, ValueError):
                pass
        out.append(prices)
    return out


try:
    page = get(LIST, 2_000_000).decode('utf-8', 'replace')
    found = []
    for href, y, m in re.findall(r'href="(/es/dam/jcr:[^"]*/(\d{4})([a-z]{3})-datos-mensuales-panel-consumo-hogares-ccaa[^"]*\.xlsx)"', page):
        if m in MONTHS:
            found.append((int(y), MONTHS.index(m) + 1, href))
    if not found:
        die('no monthly workbook linked on the MAPA page')
    y, m, href = max(found)
    raw = get(SITE + href, 40_000_000)
    if args.cache:
        os.makedirs(args.cache, exist_ok=True)
        open(os.path.join(args.cache, 'panel.xlsx'), 'wb').write(raw)
    months = read(raw)
except SystemExit:
    raise
except Exception as e:
    die(f'download failed or unexpected workbook ({e})')
if len(months) != m:
    die(f'workbook of month {m} has {len(months)} sheets')
if (TODAY.year - y) * 12 + TODAY.month - m > args.max_age:
    die(f'newest month {y}-{m:02d} is too old')
newest, prev = months[-1], months[-2] if len(months) > 1 else {}
# the average covers the whole month: dated its last day
when = (datetime.date(y + m // 12, m % 12 + 1, 1) - datetime.timedelta(days=1)).isoformat()

products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
mapping = json.load(open(os.path.join(args.catalog, 'avg_es.json'), encoding='utf-8'))['items']
rows, notes = [], []
for pid, (name, amount) in mapping.items():
    if pid not in products or amount <= 0:
        notes.append(f'{pid}: not in the catalogue'); continue
    value = newest.get(name)
    if not value or value <= 0:
        notes.append(f'{pid}: row "{name}" missing'); continue
    if prev.get(name) and not 0.5 * prev[name] <= value <= 2 * prev[name]:
        notes.append(f'{pid}: {value:.2f} outside 0.5x..2x of the previous month ({prev[name]:.2f})'); continue
    rows.append([pid, 0, round(value / amount, 4), 1, when, 5])
if len(rows) < args.min_rows:
    die(f'only {len(rows)} prices (expected at least {args.min_rows}); the layout may have changed\n' + '\n'.join(notes))

doc = {'country': 'ES', 'currency': 'EUR', 'generated': TODAY.isoformat(),
       'sources': [{'id': 'es_mapa_panel_hogares', 'name': 'MAPA (Ministerio de Agricultura, Pesca y Alimentación), Panel de consumo alimentario en hogares, average price paid by households',
                    'url': LIST, 'licence': 'MAPA legal notice: free use with the source cited (Ley 37/2007)',
                    'publisher': 'Ministerio de Agricultura, Pesca y Alimentación'}],
       'chains': [{'id': 'avg_es', 'name': 'Spain, national average (household panel)', 'type': 'national_average', 'source': 0}],
       'prices': rows}
os.makedirs(args.out, exist_ok=True)
tmp = os.path.join(args.out, 'ES.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'ES.part.json'))
print(f'ES: {len(rows)} average prices of {y}-{m:02d}', file=sys.stderr)
for n in notes:
    print('skip', n, file=sys.stderr)
