#!/usr/bin/env python3
"""Replace the size stated in a rug's NAME with the manufacturer's 2027 size, keeping the
product's current url_key so its web address never changes. Usage:
    python3 -I scripts/rug_name_fix.py export.csv rug_name_size_mismatch.csv out.csv"""
import csv, re, sys
csv.field_size_limit(10 ** 9)
N = r"\d{1,2}(?:\.\d+)?"
SIZE = re.compile(rf"{N}\s*(?:ft|feet|')(?:\s*\d{{1,2}}\s*(?:in|\"))?\s*[xX]\s*{N}(?:\s*(?:ft|feet|'))?(?:\s*\d{{1,2}}\s*(?:in|\"))?(?:\s*Feet)?"
                  rf"|\b{N}\s*[xX]\s*{N}(?:ft)?\b")


def compact(size):
    s = re.sub(r"\s*(Rectangle|Oval|Round|Runner)$", "", size)
    return s.replace(" ft", "ft").replace(" in", "in")


def main(export, mismatch, out):
    mm = {r['sku']: r for r in csv.DictReader(open(mismatch))}
    exp = {r['sku']: r for r in csv.DictReader(open(export, encoding='utf-8'))
           if r['sku'] in mm and not r['store_view_code']}
    rows, skipped = [], []
    for sku, m in mm.items():
        name = exp[sku]['name'].strip()
        hits = list(SIZE.finditer(name))
        if len(hits) != 1:
            skipped.append(sku)
            continue
        h = hits[0]
        new = name[:h.start()] + compact(m['manufacturer_size_2027']) + name[h.end():]
        new = re.sub(r"(\d(?:ft|in))(?=[A-Za-z])", r"\1 ", new)
        new = re.sub(r"\s{2,}", " ", new).strip()
        rows.append({'sku': sku, 'name': new, 'url_key': exp[sku]['url_key'], 'old': name})
    w = csv.DictWriter(open(out, 'w', newline=''), fieldnames=['sku', 'name', 'url_key'], extrasaction='ignore')
    w.writeheader()
    w.writerows(rows)
    return rows, skipped


if __name__ == "__main__":
    rows, skipped = main(*sys.argv[1:4])
    print(len(rows), "renamed;", len(skipped), "skipped (no size in the name)")
    for r in rows:
        if re.search(r"\.\d|in\.", r['name']) or '6x8' in r['old'] or '4.5' in r['old']:
            print("  ", r['old'], "->", r['name'])
