#!/usr/bin/env python3
"""Cross-sells (cart: cheaper add-ons) and up-sells (product page: bigger or better) for all
live products. Usage:
    python3 -I scripts/cross_up_sells.py pricesheet.tsv export.csv rugs_all_in_one.csv out.csv"""
import csv
import re
import sys
from collections import defaultdict

csv.field_size_limit(10 ** 9)
BROAD = re.compile(r'shop by brand|bestseller|new arrivals|montessori toys for (\d|toddlers|infants|1 year)|made in usa|'
                   r'^kids furniture$|^personalized toys$|^montessori toys$|gift', re.I)
TRAIN = re.compile(r'(\d+)[- ]letter[- ]name[- ]train', re.I)
WALL = {n: s for n, s in zip(range(4, 13), ['10944', '10945', '10946', '10947', '10948', '10949', '10950', '10951', '10952'])}
SIZE_ORDER = ['3x5 and smaller', '4x6', '5x8', '6x9', '7x10 to 7x12', '8x10 to 8x12', 'Larger than 8x12']


def main(sheet_tsv, export_csv, rugs_csv, out_csv):
    fam_title, hdr = {}, None
    for line in open(sheet_tsv, encoding='utf-8').read().split('\n'):
        c = line.split('\t')
        if len(c) > 3 and c[2] == 'SKU':
            hdr = c
            continue
        if hdr and len(c) > 3 and c[2].strip():
            fam_title[c[2].strip()] = re.sub(r'\s*[-,].*$', '', c[3].strip()).lower()
    rugs = {r['sku']: r for r in csv.DictReader(open(rugs_csv))}
    prods = {}
    for r in csv.DictReader(open(export_csv, encoding='utf-8')):
        if r['store_view_code'] or r['product_online'] != '1':
            continue
        cats = [c.strip().split('/', 1)[-1] for c in r['categories'].split(',') if c.strip()]
        brand = next((c.split('/', 1)[1] for c in cats if c.lower().startswith('shop by brand/')), '')
        if brand.lower() == 'tag toys' or 'gift certificate' in r['name'].lower():
            continue
        try:
            price = float(r['special_price'] or 0) or float(r['price'] or 0)
        except ValueError:
            price = 0
        prods[r['sku']] = {'sku': r['sku'], 'type': r['product_type'], 'set': 'Default' if r['sku'] in rugs else r['attribute_set_code'],
                           'cats': set(cats), 'brand': brand, 'price': price}
    members = defaultdict(set)
    for p in prods.values():
        for c in p['cats']:
            members[c].add(p['sku'])
    live_rugs = {s: r for s, r in rugs.items() if s in prods}
    kits = [r for r in live_rugs.values() if r['shape'] == 'Square Mat' or re.search(r'Set of \d+', r.get('additional_attributes', ''))]
    fam = defaultdict(list)
    for s in live_rugs:
        if s in fam_title:
            fam[fam_title[s]].append(s)

    def same_cat_pool(p):
        specific = sorted((c for c in p['cats'] if not BROAD.search(c) and len(members[c]) > 1), key=lambda c: len(members[c]))
        pool = set()
        for c in specific[:2]:
            pool |= members[c]
        pool.discard(p['sku'])
        return pool

    out = []
    for p in prods.values():
        cross, up = [], []
        m = TRAIN.search(p['sku'])
        if m:
            letters = int(m.group(1))
            cross = [s for s in ([WALL.get(letters + 2)] + ['8-straight-track']) if s and s in prods]
        elif p['sku'] in live_rugs:
            r = live_rugs[p['sku']]
            theme = (r['rug_theme'] or '').split(',')[0]
            if p['sku'] not in {k['sku'] for k in kits}:
                k_same = [k['sku'] for k in kits if theme and theme in (k['rug_theme'] or '')]
                k_other = [k['sku'] for k in kits if k['sku'] not in k_same]
                cross = (k_same + k_other)[:3]
            if r['rug_size'] in SIZE_ORDER:
                bigger = [s for s in fam.get(fam_title.get(p['sku'], '\0'), [])
                          if live_rugs[s]['rug_size'] in SIZE_ORDER
                          and SIZE_ORDER.index(live_rugs[s]['rug_size']) > SIZE_ORDER.index(r['rug_size'])]
                up = sorted(bigger, key=lambda s: SIZE_ORDER.index(live_rugs[s]['rug_size']))[:3]
        else:
            pool = same_cat_pool(p)
            if p['price']:
                cheap = [s for s in pool if prods[s]['price'] and 0.15 <= prods[s]['price'] / p['price'] <= 0.6]
                dear = [s for s in pool if prods[s]['price'] and 1.1 <= prods[s]['price'] / p['price'] <= 2.0]
                key = lambda s: (-len(prods[s]['cats'] & p['cats']), prods[s]['brand'] != p['brand'], s)
                cross = sorted(cheap, key=key)[:3]
                up = sorted(dear, key=key)[:3]
        if cross or up:
            out.append({'sku': p['sku'], 'product_type': p['type'], 'attribute_set_code': p['set'],
                        'crosssell_skus': ','.join(cross), 'upsell_skus': ','.join(up)})
    w = csv.DictWriter(open(out_csv, 'w', newline=''), lineterminator='\n',
                       fieldnames=['sku', 'product_type', 'attribute_set_code', 'crosssell_skus', 'upsell_skus'])
    w.writeheader()
    w.writerows(out)
    return out, prods


if __name__ == '__main__':
    o, prods = main(*sys.argv[1:5])
    print(len(o), 'products;', sum(1 for r in o if r['crosssell_skus']), 'with cross-sells;',
          sum(1 for r in o if r['upsell_skus']), 'with up-sells')
