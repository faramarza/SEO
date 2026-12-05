#!/usr/bin/env python3
"""Related products for rugs: the same design in its other sizes (grouped by the maker's
title on the Carpets for Kids price sheet), then up to 4 other live rugs sharing the
first theme, same size group first. Usage:
    python3 -I scripts/rug_related.py pricesheet.tsv export.csv rugs_all_in_one.csv out.csv"""
import csv
import re
import sys
from collections import defaultdict

csv.field_size_limit(10 ** 9)


def main(sheet_tsv, export_csv, rugs_csv, out_csv, max_similar=4, max_total=10):
    title = {}
    hdr = None
    for line in open(sheet_tsv, encoding='utf-8').read().split('\n'):
        c = line.split('\t')
        if len(c) > 3 and c[2] == 'SKU':
            hdr = c
            continue
        if hdr and len(c) > 3 and c[2].strip():
            # design family: maker title without color/size words after a dash
            title[c[2].strip()] = re.sub(r'\s*[-,].*$', '', c[3].strip()).lower()
    live = {r['sku'] for r in csv.DictReader(open(export_csv, encoding='utf-8'))
            if not r['store_view_code'] and r['product_online'] == '1'}
    rugs = [r for r in csv.DictReader(open(rugs_csv)) if r['sku'] in live]
    fam, by_theme = defaultdict(list), defaultdict(list)
    for r in rugs:
        if r['sku'] in title:
            fam[title[r['sku']]].append(r['sku'])
        first = (r['rug_theme'] or '').split(',')[0]
        if first:
            by_theme[first].append(r)
    out = []
    for r in rugs:
        rel = [s for s in fam.get(title.get(r['sku'], '\0'), []) if s != r['sku']]
        first = (r['rug_theme'] or '').split(',')[0]
        same_fam = set(fam.get(title.get(r['sku'], '\0'), []))
        cands = [x for x in by_theme.get(first, []) if x['sku'] != r['sku'] and x['sku'] not in same_fam]
        cands.sort(key=lambda x: (x['rug_size'] != r['rug_size'], x['sku']))
        seen_fam = set()
        for x in cands:
            f = title.get(x['sku'], x['sku'])
            if f in seen_fam:
                continue          # one size per other design, so suggestions stay varied
            seen_fam.add(f)
            rel.append(x['sku'])
            if len(seen_fam) >= max_similar:
                break
        rel = rel[:max_total]
        if rel:
            out.append({'sku': r['sku'], 'product_type': r['product_type'], 'attribute_set_code': r['attribute_set_code'],
                        'related_skus': ','.join(rel)})
    w = csv.DictWriter(open(out_csv, 'w', newline=''), fieldnames=['sku', 'product_type', 'attribute_set_code', 'related_skus'],
                       lineterminator='\n')
    w.writeheader()
    w.writerows(out)
    return out, len(rugs)


if __name__ == '__main__':
    o, n = main(*sys.argv[1:5])
    print(len(o), 'of', n, 'live rugs get related rugs; average', round(sum(len(x['related_skus'].split(',')) for x in o) / max(len(o), 1), 1))
