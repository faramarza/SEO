#!/usr/bin/env python3
"""Rug filter values (size group, shape, color, theme) from rug names, for the Magento
layered-navigation attributes rug_size, shape, rug_color, rug_theme. Usage:
    python3 -I scripts/rug_filter_values.py export.csv import.csv review.csv
Themes and colors come from the product NAME only (descriptions were too noisy)."""
import csv, sys, re, collections, html
csv.field_size_limit(10**9)
src, out_imp, out_rev = sys.argv[1:4]
out_dim = sys.argv[4] if len(sys.argv) > 4 else None   # exact sizes for Google's size field
THEMES = [
 ('Alphabet & Letters', r'\balphabet|\balpha\b|\babc\b|\bletters?\b|phonic|\ba-z\b|rhyme'),
 ('Numbers & Counting', r'\bnumbers?\b|counting|\b123\b|\bmath'),
 ('Maps & Geography', r'\bmaps?\b|\busa\b|\bworld\b|\bstates\b|continent|geograph|america\b|canad'),
 ('Nature & Trees', r'\btrees?\b|\bleaf|\bleaves\b|forest|nature|garden|flower|dahlia|branch|woodland|mountain|meadow|acres|\bwood\b|pebbles|\bpond\b|tropical'),
 ('Animals', r'animal|\bzoo\b|\bfarm|\bbugs?\b|butterfl|\bdino|\bbirds?\b|\bowls?\b|\bbears?\b|\bfish|safari|jungle|caterpillar|bee\b|honeycomb'),
 ('Ocean & Water', r'\bocean|\bsea\b|\bbeach|\bwater\b|\blake\b|\briver|pacific'),
 ('Space & Stars', r'\bspace\b|spaced out|\bstars?\b|planet|galaxy|\bmoon'),
 ('Seating Rows & Squares', r'seating|\brows?\b|squares|circle ?time|\bsit\b|\bseats\b'),
 ('Faith-Based', r'faith|\bgod\b|bible|\bnoah|christian|jesus|prayer|blessing|commission|spiritual'),
 ('Calming & Sensory', r'\bcalm|sensory|\bpeace|tranquil|\bsubtle\b|soothing|comforting'),
 ('Town & Transportation', r'\btown\b|\broads?\b|\bcity\b|neighborhood|cruisin|vehicle|\bcars?\b|\btrains?\b|traffic|driv|transportation|wheels|speedway|race|railroad|autos'),
 ('Reading & Literacy', r'\bread|\bbooks?\b|library|\bstory|literacy|dewey|chalk'),
 ('Shapes & Patterns', r'\bshapes?\b|rainbow|geometric|\bstripes?\b|\bblocks\b|\bcircles\b|pattern|\bdots?\b|microdots|squared|morocco|patchwork|ripples'),
 ('Calendar & Seasons', r'season|holiday|christmas|weather|calendar|celebrations?'),
 ('Bilingual', r'bilingual|spanish|espa'),
 ('Learning & STEM', r'\bstea?m\b|early learning|learn &|learning carpet|multi-subject|educational|music'),
 ('Health & Safety', r'\bwash|germs|sanitiz|safety'),
 ('Kindness & Community', r'\bkind\b|hands together|welcome|inspirational|positive'),
]
COLORS = [('Blue', r'\bblue|navy|\bteal\b|\baqua|pacific|midnight'), ('Green', r'\bgreen|\bsage\b|\bmint\b|\blime|emerald'),
 ('Tan & Beige', r'\btan\b|beige|\bsand\b|\bnatural\b|cream|ivory'), ('Gray', r'\bgr[ae]y\b|charcoal|slate'),
 ('Red', r'\bred\b|burgundy|crimson|cranberry'), ('Black', r'\bblack\b'), ('Brown', r'\bbrown|chocolate|walnut'),
 ('Pink', r'\bpink|\brose\b'), ('Purple', r'purple|lavender|violet'), ('Yellow', r'yellow|\bgold'), ('Orange', r'\borange\b')]

def feet(m):
    ft = float(m.group(1)); inch = float(m.group(2) or 0); return ft + inch/12
DIM = re.compile(r"(\d{1,2}(?:\.\d+)?)\s*(?:ft|feet|foot|')\s*(?:(\d{1,2})\s*(?:in|\"|'')?)?\s*[xX×]\s*(\d{1,2}(?:\.\d+)?)\s*(?:ft|feet|foot|')?\s*(?:(\d{1,2})\s*(?:in|\"))?", re.I)
BARE = re.compile(r"\b(\d{1,2})\s*[xX×]\s*(\d{1,2})\b")
ROUNDD = re.compile(r"(\d{1,2})\s*(?:ft|feet|foot|')\s*(?:(\d{1,2})\s*in)?\s*(?:round|circle|diameter)", re.I)

def dims(text):
    m = DIM.search(text)
    if m:
        a = float(m.group(1)) + float(m.group(2) or 0)/12
        b = float(m.group(3)) + float(m.group(4) or 0)/12
        return sorted([a, b])
    m = ROUNDD.search(text)
    if m:
        d = float(m.group(1)) + float(m.group(2) or 0)/12; return [d, d]
    m = BARE.search(text)
    if m:
        a, b = sorted([float(m.group(1)), float(m.group(2))])
        if 2 <= a <= 13 and 3 <= b <= 16: return [a, b]
    return None

def exact(d, round_=False):
    """'8 ft x 12 ft', '8 ft 4 in x 13 ft 4 in', '6 ft round': the real size for Google."""
    def f(x):
        ft, inch = int(x), round((x - int(x)) * 12)
        if inch == 12: ft, inch = ft + 1, 0
        return f"{ft} ft" + (f" {inch} in" if inch else "")
    lo, hi = d
    if round_ and abs(lo - hi) < 0.01: return f"{f(lo)} round"
    return f"{f(lo)} x {f(hi)}"


def bucket(d):
    lo, hi = d
    if lo <= 4.5 and hi >= 9: return ''   # runners (3ft x 12ft): no room-size group fits
    if hi <= 5.5: return '3x5 and smaller'
    if hi <= 6.6: return '4x6'
    if hi <= 8.6: return '5x8'
    if hi <= 9.9: return '6x9'
    if hi <= 12.4 and lo <= 7.9: return '7x10 to 7x12'
    if hi <= 12.4 and lo <= 8.6: return '8x10 to 8x12'
    return 'Larger than 8x12'

def strip(h): return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', html.unescape(h or '')))

imp, rev = [], []
stats = collections.Counter()
for r in csv.DictReader(open(src, encoding='utf-8')):
    if r['store_view_code']: continue
    nm = r['name'] or ''
    brand = (r.get('additional_attributes') or '').lower()
    is_rug = re.search(r'carpet|\brugs?\b', nm, re.I) or (re.search(r'\bmat\b', nm, re.I) and 'carpets for kids' in brand)
    if not is_rug or re.search(r'cube|cabinet|\bstep\b|haven|retreat|storage', nm, re.I): continue
    desc = strip(r['description'])[:2500]
    d = dims(nm); dsrc = 'name'
    if not d: d = dims(desc); dsrc = 'description' if d else ''
    size = bucket(d) if d else ''
    low = nm.lower()
    if re.search(r'\boval\b', low): shape = 'Oval'
    elif re.search(r'\bround\b|\bcircle (rug|carpet)\b|semi-?circle|half round', low): shape = 'Circle'
    elif d and abs(d[0]-d[1]) < 0.01: shape = 'Square'
    elif d: shape = 'Rectangle'
    else: shape = ''
    if not re.search(r'\boval\b|\bround\b', low) and re.search(r'\boval\b', desc[:400], re.I) and not d:
        shape = 'Oval'
    cols = [c for c, p in COLORS if re.search(p, nm, re.I)]
    color = cols[0] if len(cols) == 1 else ('Multicolor' if cols else '')
    csrc = 'name' if cols else ''
    themes = [t for t, p in THEMES if re.search(p, nm, re.I)]
    tsrc = 'name' if themes else ''
    if re.search(r'\bsolids?\b|mt st helens', low) or (not themes and (cols or re.search(r'plush|kidply|velvet', low))):
        themes = ['Solid Colors']; tsrc = 'solid (plain color rug)'
    if not color:
        color = 'Multicolor'; csrc = 'default: themed rug' if themes and themes != ['Solid Colors'] else 'default'
    gm = re.search(r'(?:^|,)color=([^,]*)', r.get('additional_attributes') or '')
    general = (gm.group(1).strip() if gm else '')
    if general.title() in ('Blue', 'Green', 'Red', 'Black', 'Gray', 'Brown', 'Pink', 'Purple', 'Yellow', 'Orange') \
            and not (general.title() == 'Green' and 'red' in low):
        color, csrc = general.title(), 'store color attribute'   # agree with the existing color, one answer for Google
    stats['size' if size else 'no size'] += 1; stats['theme' if themes else 'no theme'] += 1; stats['shape' if shape else 'no shape'] += 1
    stats['color:' + csrc.split(':')[0]] += 1
    imp.append({'sku': r['sku'], 'rug_size': size, 'shape': shape, 'rug_theme': ','.join(themes), 'rug_color': color,
                '_dim': exact(d, shape == 'Circle') if d else ''})
    rev.append({'sku': r['sku'], 'name': nm.strip(), 'online': 'yes' if r['product_online'] == '1' else 'no',
                'dimensions_ft': f"{d[0]:.2f} x {d[1]:.2f}" if d else '', 'size_from': dsrc, 'size_filter': size,
                'shape': shape, 'color': color, 'color_from': csrc, 'theme': ' | '.join(themes), 'theme_from': tsrc})
w = csv.DictWriter(open(out_imp, 'w', newline=''), fieldnames=['sku', 'rug_size', 'shape', 'rug_theme', 'rug_color'],
                   extrasaction='ignore'); w.writeheader(); w.writerows(imp)
if out_dim:
    # additional_attributes format: on this store a plain text-attribute column reported
    # success but saved nothing (Dec 4, 2026); this format saves.
    w = csv.writer(open(out_dim, 'w', newline=''), lineterminator='\n'); w.writerow(['sku', 'additional_attributes'])
    w.writerows([[x['sku'], 'rug_dimensions=' + x['_dim']] for x in imp if x['_dim']])
w = csv.DictWriter(open(out_rev, 'w', newline=''), fieldnames=list(rev[0])); w.writeheader(); w.writerows(rev)
print(len(imp), dict(stats))
print(collections.Counter(x['rug_size'] for x in imp).most_common())
print(collections.Counter(x['shape'] for x in imp).most_common())
print(collections.Counter(x['rug_color'] for x in imp).most_common())
print(collections.Counter(t for x in imp for t in x['rug_theme'].split(',') if t).most_common())
