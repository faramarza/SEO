#!/usr/bin/env python3
"""Alt text (image labels) for live products whose main, small or thumbnail image has none:
the product name. Each image's existing path is repeated so Magento only sets the label
(no re-upload). Usage:
    python3 -I scripts/image_alt_text.py export.csv out.csv [name_fix.csv]"""
import csv
import sys

csv.field_size_limit(10 ** 9)


def main(export_csv, out_csv, name_fix=None):
    new_names = {r['sku']: r['name'] for r in csv.DictReader(open(name_fix))} if name_fix else {}
    moved = {r['sku'] for r in csv.DictReader(open(name_fix.replace('rug_name_fix', 'rugs_all_in_one')))} if name_fix else set()
    cols = ['sku', 'product_type', 'attribute_set_code', 'base_image', 'base_image_label', 'small_image',
            'small_image_label', 'thumbnail_image', 'thumbnail_image_label']
    out = []
    for r in csv.DictReader(open(export_csv, encoding='utf-8')):
        if r['store_view_code'] or r['product_online'] != '1':
            continue
        name = (new_names.get(r['sku']) or r['name']).strip()
        aset = 'Default' if r['sku'] in moved else r['attribute_set_code']   # rugs moved off Migration_Default
        row, need = {'sku': r['sku'], 'product_type': r['product_type'], 'attribute_set_code': aset}, False
        for img in ('base_image', 'small_image', 'thumbnail_image'):
            if r[img].strip() and not r[img + '_label'].strip():
                row[img], row[img + '_label'], need = r[img].strip(), name, True
        if need:
            out.append(row)
    w = csv.DictWriter(open(out_csv, 'w', newline=''), fieldnames=cols, lineterminator='\n')
    w.writeheader()
    w.writerows(out)
    return out


if __name__ == '__main__':
    o = main(*sys.argv[1:4])
    print(len(o), 'live products get alt text')
