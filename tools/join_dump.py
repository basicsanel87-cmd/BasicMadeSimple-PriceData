#!/usr/bin/env python3
"""Joins the official Open Prices daily dumps into one file per country.

Input : prices.jsonl.gz, locations.jsonl.gz, products.jsonl.gz from
        https://prices.openfoodfacts.org/data/ (ODbL 1.0, regenerated daily).
Output: <out>/<CC>.json - a list of price records, each with the few fields of
        its product and shop that the reference builder needs.
Only fields needed for chain-level reference prices are kept.
"""
import argparse, collections, gzip, json, os

ap = argparse.ArgumentParser()
ap.add_argument('--dump', required=True, help='directory with the three .jsonl.gz files')
ap.add_argument('--out', required=True)
args = ap.parse_args()


def lines(name):
    with gzip.open(os.path.join(args.dump, name), 'rt', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)


LOC_KEYS = ('osm_name', 'osm_brand', 'osm_tag_value', 'osm_address_country_code',
            'osm_id', 'osm_address_postcode')
locations = {}
for l in lines('locations.jsonl.gz'):
    if l.get('type') != 'OSM' or not l.get('osm_address_country_code'):
        continue
    locations[l['id']] = {k: l.get(k) for k in LOC_KEYS}

PROD_KEYS = ('code', 'product_name', 'product_quantity', 'product_quantity_unit', 'quantity', 'categories_tags')
products = {}
for p in lines('products.jsonl.gz'):
    products[p['id']] = {k: p.get(k) for k in PROD_KEYS}

PRICE_KEYS = ('id', 'type', 'category_tag', 'price', 'price_is_discounted', 'price_per', 'currency', 'date')
by_country = collections.defaultdict(list)
total = skipped = 0
for pr in lines('prices.jsonl.gz'):
    total += 1
    loc = locations.get(pr.get('location_id'))
    if not loc or pr.get('duplicate_of') is not None:
        skipped += 1
        continue
    rec = {k: pr.get(k) for k in PRICE_KEYS}
    rec['location'] = loc
    if pr.get('type') != 'CATEGORY':
        rec['product'] = products.get(pr.get('product_id')) or {}
    by_country[loc['osm_address_country_code'].upper()].append(rec)

os.makedirs(args.out, exist_ok=True)
for cc, recs in sorted(by_country.items()):
    with open(os.path.join(args.out, f'{cc}.json'), 'w', encoding='utf-8') as f:
        json.dump(recs, f, ensure_ascii=False, separators=(',', ':'))
print(f'prices {total}, without usable shop/duplicates {skipped}, countries {len(by_country)}')
print(', '.join(f'{c}:{len(r)}' for c, r in sorted(by_country.items(), key=lambda x: -len(x[1]))[:40]))
