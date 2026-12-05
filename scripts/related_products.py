#!/usr/bin/env python3
"""Related products for non-rug live products. Name trains get the add-ons buyers want
(the wall mount that fits, track sets, the alphabet set). Everything else gets up to 6 live
products from its most specific shared category, same brand and similar price first.
TAG Toys (closed) and gift certificates are never linked. Usage:
    python3 -I scripts/related_products.py export.csv rugs_all_in_one.csv out.csv"""
import csv
import re
import sys
from collections import defaultdict

csv.field_size_limit(10 ** 9)
BROAD = re.compile(r'shop by brand|bestseller|new arrivals|montessori toys for (\d|toddlers|infants|1 year)|made in usa|'
                   r'^kids furniture$|^personalized toys$|^montessori toys$|gift', re.I)
TRAIN = re.compile(r'(\d+)[- ]letter[- ]name[- ]train', re.I)
WALL = {n: s for n, s in zip(range(4, 13), ['10944', '10945', '10946', '10947', '10948', '10949', '10950', '10951', '10952'])}
TRACKS = ['8-straight-track', '11110', '11120', '11130', 'alphabet-train-set']


def main(export_csv, rugs_csv, out_csv, n=6):
    rugs = {r['sku'] for r in csv.DictReader(open(rugs_csv))}
    prods = {}
    for r in csv.DictReader(open(export_csv, encoding='utf-8')):
        if r['store_view_code'] or r['product_online'] != '1' or r['sku'] in rugs:
            continue
        cats = [c.strip().split('/', 1)[-1] for c in r['categories'].split(',') if c.strip()]
        brand = next((c.split('/', 1)[1] for c in cats if c.lower().startswith('shop by brand/')), '')
        if brand.lower() == 'tag toys' or 'gift certificate' in r['name'].lower():
            continue
        try:
            price = float(r['special_price'] or r['price'] or 0) or float(r['price'] or 0)
        except ValueError:
            price = 0
        prods[r['sku']] = {'sku': r['sku'], 'name': r['name'], 'type': r['product_type'], 'set': r['attribute_set_code'],
                           'cats': set(cats), 'brand': brand, 'price': price}
    members = defaultdict(set)
    for p in prods.values():
        for c in p['cats']:
            members[c].add(p['sku'])
    out = []
    for p in prods.values():
        m = TRAIN.search(p['sku'])
        if m:   # name trains: the add-ons that fit
            letters = int(m.group(1))
            rel = [WALL[letters + 2]] if letters + 2 in WALL else []
            rel += [s for s in TRACKS if s != p['sku']]
            rel = [s for s in rel if s in prods]
        else:
            specific = sorted((c for c in p['cats'] if not BROAD.search(c) and len(members[c]) > 1), key=lambda c: len(members[c]))
            if not specific:
                continue
            pool = set()
            for c in specific[:2]:
                pool |= members[c]
            pool.discard(p['sku'])

            def score(s):
                q = prods[s]
                ratio = (q['price'] / p['price']) if p['price'] and q['price'] else 1
                return (-(len(q['cats'] & p['cats'])), q['brand'] != p['brand'], abs(1 - ratio))
            rel = [s for s in sorted(pool, key=score)
                   if not (p['price'] and prods[s]['price'] and not 0.4 <= prods[s]['price'] / p['price'] <= 2.5)][:n]
        if rel:
            out.append({'sku': p['sku'], 'product_type': p['type'], 'attribute_set_code': p['set'], 'related_skus': ','.join(rel)})
    w = csv.DictWriter(open(out_csv, 'w', newline=''), fieldnames=['sku', 'product_type', 'attribute_set_code', 'related_skus'],
                       lineterminator='\n')
    w.writeheader()
    w.writerows(out)
    return out, prods


if __name__ == '__main__':
    o, prods = main(*sys.argv[1:4])
    print(len(o), 'of', len(prods), 'live products get related products')
    for r in o:
        if r['sku'] in ('5-letter-name-train', 'G6704', 'WB0688', 'HW-RNS', 'ESC8') or r['sku'].startswith('G670'):
            print('==', prods[r['sku']]['name'][:55], f"${prods[r['sku']]['price']:.0f}")
            for s in r['related_skus'].split(','):
                print('    ', prods[s]['name'][:60], f"${prods[s]['price']:.0f}")
