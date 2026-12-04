#!/usr/bin/env python3
"""Correct rug size group, shape, color and exact dimensions from the Carpets for Kids
price sheet (manufacturer data beats sizes parsed from our product names), and list
rugs whose NAME states a different size than the manufacturer. Usage:
    python3 -I scripts/rug_values_from_pricesheet.py pricesheet.tsv current_import.csv out_dir
pricesheet.tsv is the sheet dumped to tab-separated text (SKU col 2, COLOR col 5,
size & shape col 6). Writes: rug_filters_cfk.csv, rug_dimensions_cfk.csv (additional_attributes
format), rug_name_size_mismatch.csv."""
import csv, re, sys, os
src, cur_path, out = sys.argv[1:4]
COLOR = {'BLUE': 'Blue', 'LIGHT BLUE': 'Blue', 'DARK BLUE': 'Blue', 'TEAL': 'Blue', 'TEAL BLUE': 'Blue',
         'GREEN': 'Green', 'LIGHT GREEN': 'Green', 'TAN': 'Tan & Beige', 'BROWN': 'Brown', 'GRAY': 'Gray',
         'RED': 'Red', 'BLACK': 'Black', 'MULTI': 'Multicolor'}
SHAPE = {'Rectangle': 'Rectangle', 'Oval': 'Oval', 'Round': 'Circle', 'Semi-Circle': 'Semi-circle', 'Runner': 'Runner'}  # Frank's Shape options


def parse(s):
    """'7ft 6in x 12ft Rectangle' -> ([7.5, 12], 'Rectangle'); '6ft Round' -> ([6, 6], 'Round')."""
    s = s.strip()
    m = re.match(r"(\d+)ft(?:\s*(\d+)in)?\s*x\s*(\d+)ft(?:\s*(\d+)in)?\s*(.*)", s)
    if m:
        a = int(m.group(1)) + int(m.group(2) or 0) / 12
        b = int(m.group(3)) + int(m.group(4) or 0) / 12
        return sorted([a, b]), m.group(5).strip()
    m = re.match(r"(\d+)ft(?:\s*(\d+)in)?\s*(Round|Semi-Circle|Corner)", s)
    if m:
        d = int(m.group(1)) + int(m.group(2) or 0) / 12
        return [d, d], m.group(3)
    return None, s


def nice(s):
    """Readable size text with NO commas (additional_attributes splits on commas)."""
    m = re.match(r"Set of (\d+),\s*(\d+)\s*in\s*(Squares|Rounds)", s, re.I)
    if m:
        return f"Set of {m.group(1)} {m.group(3).lower()} ({m.group(2)} in each)"
    return re.sub(r"(\d)(ft|in)\b", r"\1 \2", s).replace(",", "")


def bucket(d):
    """Same size groups as scripts/rug_filter_values.py."""
    lo, hi = d
    if lo <= 4.5 and hi >= 9: return ''
    if hi <= 5.5: return '3x5 and smaller'
    if hi <= 6.6: return '4x6'
    if hi <= 8.6: return '5x8'
    if hi <= 9.9: return '6x9'
    if hi <= 12.4 and lo <= 7.9: return '7x10 to 7x12'
    if hi <= 12.4 and lo <= 8.6: return '8x10 to 8x12'
    return 'Larger than 8x12'


sheet = {}
hdr = None
for line in open(src, encoding='utf-8').read().split('\n'):
    c = line.split('\t')
    if len(c) > 3 and c[2] == 'SKU':
        hdr = c
        continue
    if hdr and len(c) > 6 and c[2].strip():
        sheet[c[2].strip()] = (c[5].strip(), c[6].strip())
cur = {r['sku']: r for r in csv.DictReader(open(cur_path))}
filters, dims, mism = [], [], []
for sku, r in cur.items():
    if sku not in sheet:
        continue
    color_raw, size_raw = sheet[sku]
    d, kind = parse(size_raw)
    new = dict(r)
    if d and kind not in ('Runner',):
        new['rug_size'] = bucket(d)
    elif kind == 'Runner':
        new['rug_size'] = ''
    if kind in SHAPE:
        new['shape'] = SHAPE[kind]
    elif re.search(r'\bSquares\b', size_raw):
        new['shape'] = 'Square Mat'      # seating square kits
    if color_raw in COLOR:
        new['rug_color'] = COLOR[color_raw]
    if size_raw:
        dims.append([sku, 'rug_dimensions=' + nice(size_raw if not d or kind in ('Runner', 'Corner', 'Semi-Circle')
                                                     else size_raw.rsplit(' ', 1)[0] if kind in ('Rectangle', 'Oval') else size_raw)])
    if any(new[k] != r[k] for k in ('rug_size', 'shape', 'rug_color')):
        filters.append({k: new[k] for k in ('sku', 'rug_size', 'shape', 'rug_color')})
    cur[sku] = new
w = csv.DictWriter(open(os.path.join(out, 'rug_filters_cfk.csv'), 'w', newline=''), fieldnames=['sku', 'rug_size', 'shape', 'rug_color'])
w.writeheader(); w.writerows(filters)
w = csv.writer(open(os.path.join(out, 'rug_dimensions_cfk.csv'), 'w', newline=''), lineterminator='\n')
w.writerow(['sku', 'additional_attributes']); w.writerows(dims)
# rugs whose product NAME states a different size than the manufacturer
name_dim = re.compile(r"(\d{1,2})\s*(?:ft|')\s*(?:(\d{1,2})\s*in)?\s*[xX]\s*(\d{1,2})\s*(?:ft|')?\s*(?:(\d{1,2})\s*in)?|\b(\d{1,2})\s*[xX]\s*(\d{1,2})\b")
rev = {r['sku']: r for r in csv.DictReader(open(os.path.join(os.path.dirname(cur_path), '..', 'rug_filters_review_2026-12-04.csv')))} \
    if os.path.exists(os.path.join(os.path.dirname(cur_path), '..', 'rug_filters_review_2026-12-04.csv')) else {}
for sku, (color_raw, size_raw) in sheet.items():
    if sku not in rev or not rev[sku].get('dimensions_ft'):
        continue
    d, kind = parse(size_raw)
    if not d:
        continue
    ours = [float(x) for x in rev[sku]['dimensions_ft'].split(' x ')]
    if abs(d[0] - ours[0]) > 0.05 or abs(d[1] - ours[1]) > 0.05:
        mism.append([sku, rev[sku]['name'], rev[sku]['online'], nice(size_raw)])
w = csv.writer(open(os.path.join(out, 'rug_name_size_mismatch.csv'), 'w', newline=''))
w.writerow(['sku', 'name_in_store', 'enabled', 'manufacturer_size_2027']); w.writerows(sorted(mism, key=lambda x: x[2] != 'yes'))
print('filters changed:', len(filters), ' dimensions:', len(dims), ' name/size mismatches:', len(mism),
      '(enabled:', sum(1 for x in mism if x[2] == 'yes'), ')')
