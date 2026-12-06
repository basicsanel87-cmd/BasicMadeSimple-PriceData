#!/usr/bin/env python3
"""Japan: regional average retail prices of Tokyo (23 wards), Statistics Bureau.

Source : Statistics Bureau of Japan (Ministry of Internal Affairs and
         Communications), Retail Price Survey, dynamics (小売物価統計調査
         動向編), table 2 "Retail prices of principal items, Tokyo Ku-area"
         (主要品目の東京都区部小売価格), monthly Excel files published on e-Stat
         https://www.e-stat.go.jp/stat-search/files?toukei=00200571
         Licence: Government of Japan Standard Terms of Use (version 2.0),
         compatible with CC BY 4.0; commercial use allowed, source must be
         named and edited data must be marked as edited (see ATTRIBUTION.txt).
         The files are downloaded without login and without the e-Stat API
         (no appId needed): the file list is a plain HTML page and every file
         has a "file-download?statInfId=..." address that changes every month,
         so the newest ones are read from the list page each time.
Output : <out>/JP.part.json with one chain "Japan, Tokyo 23 wards average
         (Statistics Bureau)" of type regional_average, kind 6 rows (price per
         kg, per litre or per piece, JPY, tax included).

The prices are averages of the shops surveyed in the 23 wards of Tokyo (prices
of defined "basic brands" in supermarkets, specialist shops and others). They
are never the price of a particular shop and not a national average.

Rules (safety):
 * a catalogue product is priced only by an explicit rule in catalog/avg_jp.json
   (item code + item name + the pack the price is quoted for + its amount in
   kg, l or piece); nothing is matched by similarity;
 * the item name and the price unit found in the file must equal the rule,
   otherwise the row is dropped (the Bureau changed the item);
 * only the newest month of the file is used; an item without a number for that
   month (seasonal item, "-", "...") gets no row, a value is never carried over;
 * a unit price outside the plausible range of its unit, or more than a factor
   2 away from the previous month, is rejected (logged);
 * if the list page, a file or its layout is not as expected, the script stops
   with a message and writes nothing.
"""
import argparse, datetime, html, io, json, os, re, sys, time, unicodedata, urllib.parse, urllib.request, zipfile
import xml.etree.ElementTree as ET
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pricelib import UA

HOST = 'https://www.e-stat.go.jp'
INDEX_URL = HOST + '/stat-search/files?page=1&layout=datalist&toukei=00200571&tstat=000000680001&cycle=1'
TABLE_TITLE = '東京都区部小売価格'          # "Table 2: retail prices of principal items, Tokyo Ku-area"
FOOD_FILES = ('1001', '1101')               # the two files with food: items 1001-2183 and 1101-9183
PLAUSIBLE = {'kg': (30.0, 60000.0), 'l': (30.0, 30000.0), 'piece': (1.0, 3000.0)}   # JPY per unit
MAX_STEP = 2.0                              # largest accepted month-to-month factor

ap = argparse.ArgumentParser()
ap.add_argument('--catalog', default='catalog')
ap.add_argument('--out', default='work/parts')
ap.add_argument('--cache', default=None, help='folder for the downloaded list pages and Excel files (also used with --no-download)')
ap.add_argument('--no-download', action='store_true', help='use the files already in --cache')
ap.add_argument('--today', default=None)
ap.add_argument('--max-age-days', type=int, default=100, help='refuse data whose month began longer ago than this')
ap.add_argument('--min-products', type=int, default=25)
args = ap.parse_args()

TODAY = datetime.date.fromisoformat(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()


def die(msg):
    print(f'JP: {msg}', file=sys.stderr)
    sys.exit(1)


def nfkc(s):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', s or ''))


products = {p['id']: p for p in json.load(open(os.path.join(args.catalog, 'products.json'), encoding='utf-8'))}
rules = {k: v for k, v in json.load(open(os.path.join(args.catalog, 'avg_jp.json'), encoding='utf-8')).items() if not k.startswith('_')}
for pid, r in rules.items():
    assert pid in products and products[pid]['unit'] == r['unit'] and r['unit'] in PLAUSIBLE and r['amount'] > 0, pid
if args.cache:
    os.makedirs(args.cache, exist_ok=True)
os.makedirs(args.out, exist_ok=True)


# ------------------------------------------------------------------ download
def get(url, name, max_bytes=20_000_000, tries=3):
    """One GET per file; the answer is kept in --cache. With --no-download only the cache is read."""
    path = os.path.join(args.cache, name) if args.cache else None
    if args.no_download:
        if not path or not os.path.exists(path):
            die(f'--no-download but {name} is not in the cache')
        return open(path, 'rb').read()
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA})
            with urllib.request.urlopen(req, timeout=120) as r:
                raw = r.read(max_bytes + 1)
            if len(raw) > max_bytes:
                die(f'{url}: file too large')
            if path:
                with open(path, 'wb') as f:
                    f.write(raw)
            return raw
        except Exception as e:                       # network or HTTP error: try again, then stop
            last = e
            time.sleep(3 * (i + 1))
    die(f'cannot download {url}: {last}')


def month_links(page):
    """[(year, month, url)] of the month pages of the file list, newest first."""
    found = {}
    for m in re.finditer(r'<a [^>]*href="([^"]+)"[^>]*>\s*(\d{1,2})月\s*</a>', page):
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(html.unescape(m.group(1))).query)
        y = q.get('year', [''])[0]
        if re.fullmatch(r'\d{4}0', y) and q.get('month'):
            found[(int(y[:4]), int(m.group(2)))] = urllib.parse.urljoin(HOST + '/', html.unescape(m.group(1)))
    return [(y, mo, u) for (y, mo), u in sorted(found.items(), reverse=True)]


def tokyo_food_files(page):
    """{first item code: download url} of the Tokyo Ku-area food tables on a month page."""
    out = {}
    for blk in re.split(r'<article class="stat-dataset_list-item">', page)[1:]:
        if TABLE_TITLE not in blk:
            continue
        t = re.search(r'class="stat-link_text[^>]*>\s*「(\d{4}) ', blk)
        d = re.search(r'file-download\?statInfId=(\d+)(?:&amp;|&)fileKind=0"', blk)
        if t and d and t.group(1) in FOOD_FILES:
            out[t.group(1)] = f'{HOST}/stat-search/file-download?statInfId={d.group(1)}&fileKind=0'
    return out


# ------------------------------------------------------------------ xlsx (zip + xml, stdlib only)
NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
RELNS = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'


def col_index(ref):
    n = 0
    for c in re.match(r'[A-Z]+', ref).group(0):
        n = n * 26 + ord(c) - 64
    return n - 1


def read_sheet(raw):
    """First worksheet of an .xlsx as a list of {column index: text}."""
    z = zipfile.ZipFile(io.BytesIO(raw))
    if sum(i.file_size for i in z.infolist()) > 100_000_000:
        die('xlsx unexpectedly large when unpacked')
    shared = []
    if 'xl/sharedStrings.xml' in z.namelist():
        for si in ET.fromstring(z.read('xl/sharedStrings.xml')).findall(NS + 'si'):
            shared.append(''.join(t.text or '' for t in si.iter(NS + 't')))
    wb = ET.fromstring(z.read('xl/workbook.xml'))
    rels = {r.get('Id'): r.get('Target') for r in ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))}
    target = rels[wb.find(NS + 'sheets')[0].get(RELNS + 'id')].lstrip('/')
    sheet = ET.fromstring(z.read(target if target.startswith('xl/') else 'xl/' + target))
    rows = []
    for r in sheet.iter(NS + 'row'):
        row = {}
        for c in r.findall(NS + 'c'):
            v = c.find(NS + 'v')
            t = c.get('t')
            if t == 'inlineStr':
                val = ''.join(x.text or '' for x in c.iter(NS + 't'))
            elif v is None or v.text is None:
                continue
            elif t == 's':
                val = shared[int(v.text)]
            else:
                val = v.text
            row[col_index(c.get('r'))] = val
        rows.append(row)
    return rows


def parse_table(rows, label):
    """{item code: {'name', 'unit', 'series': {(year, month): float}}} of one Tokyo Ku-area table."""
    if not any(TABLE_TITLE in v for r in rows[:15] for v in r.values()):
        die(f'{label}: title "{TABLE_TITLE}" not found in the first rows (layout changed?)')
    code_row = name_row = unit_row = None
    for r in rows:
        head = r.get(11, '')
        if head.startswith('銘柄符号'):
            code_row = r
        elif head.startswith('品目'):
            name_row = r
        elif head.startswith('単位'):
            unit_row = r
    if not (code_row and name_row and unit_row):
        die(f'{label}: header rows (item code, item, unit) not found (layout changed?)')
    items = {}
    for i, code in code_row.items():
        if i >= 12 and re.fullmatch(r'\d{4}', code.strip()):
            items[i] = {'code': code.strip(), 'name': nfkc(name_row.get(i, '')), 'unit': nfkc(unit_row.get(i, '')), 'series': {}}
    n_months = 0
    for r in rows:
        m = re.fullmatch(r'(\d{4})年(\d{1,2})月', r.get(9, '').strip())
        if not m:
            continue
        n_months += 1
        key = (int(m.group(1)), int(m.group(2)))
        for i, it in items.items():
            v = r.get(i, '').strip()
            if re.fullmatch(r'\d+(\.\d+)?', v):
                it['series'][key] = float(v)
    if not items or not n_months:
        die(f'{label}: no items or no monthly rows found (layout changed?)')
    return {it['code']: it for it in items.values()}


# ------------------------------------------------------------------ find and read the newest files
index = get(INDEX_URL, 'index.html').decode('utf-8', 'replace')
months = month_links(index)
if not months:
    die('no month links on the e-Stat file list page (page layout changed?)')
files = {}
used = None
for y, mo, url in months[:3]:                         # newest month; an incomplete month falls back to the one before
    page = get(url, f'list_{y}{mo:02d}.html').decode('utf-8', 'replace')
    files = tokyo_food_files(page)
    if set(files) == set(FOOD_FILES):
        used = (y, mo, url)
        break
if not used:
    die('the Tokyo Ku-area food tables are not on any of the 3 newest month pages')

tables = {}
for first, url in sorted(files.items()):
    raw = get(url, f'tokyo_{first}_{used[0]}{used[1]:02d}.xlsx')
    if raw[:2] != b'PK':
        die(f'{url}: not an Excel file')
    tables.update(parse_table(read_sheet(raw), f'file {first}'))

newest = max(k for t in tables.values() for k in t['series'])
month_start = datetime.date(newest[0], newest[1], 1)
if (TODAY - month_start).days > args.max_age_days:
    die(f'newest month in the files is {newest[0]}-{newest[1]:02d}, older than {args.max_age_days} days; source stale')
previous = (newest[0] - (newest[1] == 1), 12 if newest[1] == 1 else newest[1] - 1)

# ------------------------------------------------------------------ map
rows_out, rejects, skipped = [], [], 0
for pid, r in sorted(rules.items()):
    it = tables.get(r['code'])
    if not it:
        skipped += 1
        continue
    if not it['name'].startswith(nfkc(r['label'])) or not it['unit'].startswith(f'({nfkc(r["pack"])})'):
        rejects.append(f'{pid}: item {r["code"]} is now "{it["name"]} {it["unit"]}", rule expects "{r["label"]} ({r["pack"]})"; dropped')
        continue
    value = it['series'].get(newest)
    if value is None:
        skipped += 1                                  # not surveyed or no price this month: no row
        continue
    price = value / r['amount']
    lo, hi = PLAUSIBLE[r['unit']]
    if not lo <= price <= hi:
        rejects.append(f'{pid}: {price:.2f} JPY per {r["unit"]} outside {lo}..{hi}; dropped')
        continue
    before = it['series'].get(previous)
    if before and not before / MAX_STEP <= value <= before * MAX_STEP:
        rejects.append(f'{pid}: {value} vs {before} the month before; dropped')
        continue
    rows_out.append([pid, 0, round(price, 2), 1, month_start.isoformat(), 6])

for line in rejects:
    print('reject:', line, file=sys.stderr)
if args.cache:
    with open(os.path.join(args.cache, 'rejects_jp.txt'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(rejects) + '\n')
if len(rows_out) < args.min_products:
    die(f'only {len(rows_out)} products priced (< {args.min_products}); source changed?')

src = [{'id': 'jp_stat_kouri',
        'name': 'Statistics Bureau of Japan, Retail Price Survey (dynamics), Table 2: retail prices of principal items, Tokyo Ku-area (tax included)',
        'url': 'https://www.e-stat.go.jp/stat-search/files?toukei=00200571',
        'licence': 'Government of Japan Standard Terms of Use (version 2.0), compatible with CC BY 4.0',
        'publisher': 'Statistics Bureau, Ministry of Internal Affairs and Communications, Japan'}]
chains = [{'id': 'avg_jp_tokyo', 'name': 'Japan, Tokyo 23 wards average (Statistics Bureau)', 'type': 'regional_average', 'source': 0}]
doc = {'country': 'JP', 'currency': 'JPY', 'generated': TODAY.isoformat(), 'sources': src, 'chains': chains, 'prices': rows_out}
tmp = os.path.join(args.out, 'JP.part.json.tmp')
with open(tmp, 'w', encoding='utf-8') as f:
    json.dump(doc, f, ensure_ascii=False, separators=(',', ':'))
os.replace(tmp, os.path.join(args.out, 'JP.part.json'))
print(f'JP: month {newest[0]}-{newest[1]:02d} (list page {used[0]}-{used[1]:02d}), {len(tables)} items read, '
      f'{len(rows_out)} products priced, {skipped} without a price this month, {len(rejects)} rejects')
