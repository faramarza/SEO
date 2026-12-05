#!/usr/bin/env python3
"""In-stock alternatives on TAG Toys pages (TAG closed Nov 2026): related and up-sell
products from the same specific category (not age or brand groupings), similar price.
Usage: python3 -I scripts/tag_alternatives.py export.csv out.csv"""
import csv
import re
import sys
from collections import defaultdict

csv.field_size_limit(10 ** 9)
BROAD = re.compile(r'shop by brand|bestseller|new arrivals|montessori toys for|made in usa|^kids furniture$|'
                   r'^personalized toys$|^montessori toys$|gift|^stem toys$|^sensory toys$|educational', re.I)


def main(export_csv, out_csv):
    prods = {}
    for r in csv.DictReader(open(export_csv, encoding='utf-8')):
        if r['store_view_code']:
            continue
        cats = [c.strip().split('/', 1)[-1] for c in r['categories'].split(',') if c.strip()]
        brand = next((c.split('/', 1)[1] for c in cats if c.lower().startswith('shop by brand/')), '')
        try:
            price = float(r['special_price'] or 0) or float(r['price'] or 0)
        except ValueError:
            price = 0
        prods[r['sku']] = dict(sku=r['sku'], name=r['name'], type=r['product_type'], set=r['attribute_set_code'],
                               cats={c for c in cats if not BROAD.search(c)}, brand=brand, price=price,
                               on=r['product_online'] == '1', personal=bool(re.search(r'name|personali', r['name'], re.I)))
    tag = [p for p in prods.values() if p['brand'].lower() == 'tag toys' and p['on']]
    alt = [p for p in prods.values() if p['on'] and p['brand'].lower() != 'tag toys' and 'gift certificate' not in p['name'].lower()]
    members = defaultdict(set)
    for p in alt:
        for c in p['cats']:
            members[c].add(p['sku'])
    out = []
    for t in tag:
        pool = set().union(*[members[c] for c in t['cats']]) if t['cats'] else set()
        pool = {s for s in pool if prods[s]['personal'] == t['personal']}   # no name puzzles for a stacker

        def key(s):
            q = prods[s]
            ratio = q['price'] / t['price'] if t['price'] and q['price'] else 1
            return (-len(q['cats'] & t['cats']), abs(1 - ratio))
        rel = [s for s in sorted(pool, key=key)
               if not (t['price'] and prods[s]['price'] and not 0.4 <= prods[s]['price'] / t['price'] <= 2.5)][:6]
        if rel:
            out.append({'sku': t['sku'], 'product_type': t['type'], 'attribute_set_code': t['set'],
                        'related_skus': ','.join(rel), 'upsell_skus': ','.join(rel[:3])})
    w = csv.DictWriter(open(out_csv, 'w', newline=''), lineterminator='\n',
                       fieldnames=['sku', 'product_type', 'attribute_set_code', 'related_skus', 'upsell_skus'])
    w.writeheader()
    w.writerows(out)
    return out, prods, tag


if __name__ == '__main__':
    o, prods, tag = main(*sys.argv[1:3])
    print(len(tag), 'TAG pages;', len(o), 'get in-stock alternatives')
    for x in o[:3]:
        print('==', prods[x['sku']]['name'][:60])
        for s in x['related_skus'].split(','):
            print('    ', prods[s]['name'][:60])
