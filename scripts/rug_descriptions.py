#!/usr/bin/env python3
"""Rewrite rug product descriptions from the Carpets for Kids price sheet: the maker's own
copy, a "How it helps children learn" section inferred from the rug's design (theme),
an "At a glance" block and the maker's classroom features. Facts come only from the
sheet and our rug attributes; learning benefits are worded as reasonable support
("helps", "invites"), never promises. Usage:
    python3 -I scripts/rug_descriptions.py pricesheet.tsv export.csv rugs_all_in_one.csv out.csv [skip_skus]
Rugs missing from the price sheet are skipped (no manufacturer data to write from)."""
import csv
import html
import re
import sys

csv.field_size_limit(10 ** 9)

BENEFITS = {
    'Alphabet & Letters': [
        "Letter recognition every day: children see, point to and name letters during circle time and group lessons.",
        "Invites easy phonics games, like finding the letter your name starts with or a word that begins with each letter."],
    'Numbers & Counting': [
        "Builds number sense: children can find, name and count numbers while they sit and play.",
        "Supports counting and number-order games right on the floor."],
    'Maps & Geography': [
        "Introduces geography in a hands-on way: places, directions and the world around them.",
        "Sparks questions about where people live and how places connect, a natural start for social studies."],
    'Nature & Trees': [
        "Brings nature indoors and opens conversations about plants, seasons and the outdoors.",
        "Natural colors help make a calm, welcoming spot for reading and group time."],
    'Animals': [
        "Builds vocabulary as children name animals, talk about where they live and act out their sounds and movements.",
        "Friendly animals make an easy conversation starter for shy or new students."],
    'Ocean & Water': ["Invites talk about ocean life and water, an easy bridge to early science and new vocabulary."],
    'Space & Stars': ["Sparks curiosity about planets, stars and the sky, a fun way into early science."],
    'Seating Rows & Squares': [
        "Gives every child a defined spot, which makes circle time smoother and cuts down on disputes over space.",
        "Helps with routines and transitions: children can sit by color, row or spot when the teacher calls them."],
    'Calming & Sensory': ["Soft, soothing colors help create a calm area for reading, quiet time and self-regulation."],
    'Shapes & Patterns': [
        "Supports shape, color and pattern recognition, and simple sorting games like \"stand on a blue square\"."],
    'Reading & Literacy': ["Turns any corner into an inviting reading spot that encourages story time and a love of books."],
    'Town & Transportation': [
        "Encourages pretend play with toy cars and figures, building storytelling, cooperation and social skills.",
        "Opens easy conversations about community helpers, roads and safety."],
    'Faith-Based': ["Brings Bible stories and faith values into Sunday school, church nurseries and faith-based classrooms."],
    'Kindness & Community': [
        "Supports social-emotional learning: a daily reminder to talk about kindness, sharing and working together."],
    'Health & Safety': ["Reinforces healthy routines like handwashing, placed right where the habit happens."],
    'Bilingual': ["Shows English and Spanish side by side, supporting dual-language learners and their classmates."],
    'Learning & STEM': ["Invites early STEM talk across science, technology, engineering, art and math."],
    'Caring for the Earth': ["Opens conversations about caring for the earth: recycling, plants, animals and each other."],
    'Calendar & Seasons': ["Supports daily calendar routines: days, months, seasons and weather."],
    'Solid Colors': [
        "A clean, solid-color base defines a reading or play area without visual clutter, so lessons and materials take center stage."],
}
FALLBACK = ["Defines a welcoming space for circle time, reading and play."]
SEATING = re.compile(r'seating|seats?\b|organized seating', re.I)
# learning topics named in the maker's own title, copy or keywords (adds to our theme tags)
MAKER_TOPICS = [('Alphabet & Letters', r'alphabet|\bletters?\b|a to z|\babc\b|phonics'),
                ('Numbers & Counting', r'\bnumbers?\b|counting|\bmath'),
                ('Maps & Geography', r'\bmaps?\b|geograph|continent|\bstates\b'),
                ('Reading & Literacy', r'literacy|\breading\b|\bbooks?\b'),
                ('Kindness & Community', r'diversity|kindness|\bkind\b'),
                ('Shapes & Patterns', r'\bshapes?\b'),
                ('Caring for the Earth', r'environment|recycl|planet a hug')]


def esc(s):
    return html.escape(s, quote=False)


def clean_copy(text):
    """The maker's description, trimmed to complete sentences, without cross-sell lines."""
    t = re.sub(r'\s+', ' ', (text or '')).strip()
    sents = re.split(r'(?<=[.!?])\s+', t)
    keep = [s for s in sents if re.search(r'[.!?]$', s) and not re.search(r'for a great combination|sold separately', s, re.I)]
    return ' '.join(keep)


def warranty(long_txt, short_txt):
    m = re.search(r'((?:\d+-Year|Lifetime) Limited Abrasive Wear Warranty)', long_txt or '') or \
        re.search(r'((?:\d+-Year|Lifetime) Limited Abrasive Wear Warranty)', short_txt or '')
    return m.group(1) if m else ''


def build(sheet, attrs, capacity):
    title = sheet['title']
    copy = clean_copy(sheet['description'])
    themes = [t for t in (attrs.get('rug_theme') or '').split(',') if t]
    maker = f"{title} {sheet['description']} {sheet['keywords']}"
    themes = [t for t, p in MAKER_TOPICS if re.search(p, maker, re.I) and t not in themes] + themes
    if 'Caring for the Earth' in themes:
        themes = [t for t in themes if t != 'Space & Stars']   # "planet" here means the Earth
    bens = []
    for t in themes:
        for b in BENEFITS.get(t, []):
            if b not in bens:
                bens.append(b)
    if SEATING.search(sheet['keywords'] + ' ' + title) and 'Seating Rows & Squares' not in themes:
        bens += BENEFITS['Seating Rows & Squares'][:1]
    if len(bens) < 2:
        bens.append("Defines a clear, welcoming space for circle time, reading and group activities.")
    bens = bens[:4]
    size = re.sub(r'(\d)(ft|in)\b', r'\1 \2', sheet['size'])
    lines = []
    lead = copy or f"The {title} rug from Carpets for Kids brings color and a sense of place to any classroom or playroom."
    lines.append(f"<p>{esc(lead)}</p>")
    lines.append("<h2>How it helps children learn</h2>")
    lines.append("<ul>" + "".join(f"<li>{esc(b)}</li>" for b in bens) + "</ul>")
    glance = [f"Size: {esc(size)}"]
    if attrs.get('rug_color') and attrs['rug_color'] != 'Multicolor':
        glance.append(f"Main color: {esc(attrs['rug_color'])}")
    if capacity:
        glance.append(f"Seats: {esc(capacity)} children")
    if sheet['collection']:
        glance.append(f"Collection: {esc(sheet['collection'])} by Carpets for Kids")
    lines.append("<h2>At a glance</h2>")
    lines.append("<ul>" + "".join(f"<li>{g}</li>" for g in glance) + "</ul>")
    feats = []
    m = re.search(r'(\d+X) Stain Protection', sheet['f1'])
    if m:
        feats.append(f"Up to {m.group(1)} stain protection (True Stain Blocker): cleans with hot water only, safe for kids")
    if 'KIDply' in sheet['f4']:
        feats.append("KIDply backing helps the rug lie flat without wrinkling or creasing")
    if 'Edge Warranty' in sheet['f2']:
        feats.append("No Fault Edge Warranty on the serged edge")
    w = warranty(sheet['f3'], sheet['f3s'])
    if w:
        feats.append(w)
    feats.append("Made in the USA. For indoor classroom and home use.")
    lines.append('<p>Not sure which size fits your class? See our <a href="/classroom-rug-size-guide">classroom rug size guide</a>.</p>')
    lines.append("<h2>Built for classrooms</h2>")
    lines.append("<ul>" + "".join(f"<li>{esc(f)}</li>" for f in feats) + "</ul>")
    return "\n".join(lines)


def main(sheet_tsv, export_csv, rugs_csv, out_csv, skip=''):
    skip = set(skip.split(',')) if skip else set()
    sheet, hdr = {}, None
    for line in open(sheet_tsv, encoding='utf-8').read().split('\n'):
        c = line.split('\t')
        if len(c) > 3 and c[2] == 'SKU':
            hdr = c
            continue
        if hdr and len(c) > 33 and c[2].strip():
            sheet[c[2].strip()] = {'title': c[3].strip(), 'size': c[6].strip(), 'keywords': c[11].strip(),
                                   'description': c[16], 'f1': c[17], 'f2': c[21], 'f3': c[25], 'f3s': c[27],
                                   'f4': c[29], 'collection': c[33].strip()}
    cap = {}
    for r in csv.DictReader(open(export_csv, encoding='utf-8')):
        if not r['store_view_code']:
            m = re.search(r'(?:^|,)student_capacity=([^,]*)', r.get('additional_attributes') or '')
            if m and m.group(1).strip():
                cap[r['sku']] = m.group(1).strip()
    out, skipped = [], []
    for r in csv.DictReader(open(rugs_csv)):
        if r['sku'] in skip or r['sku'] not in sheet:
            skipped.append(r['sku'])
            continue
        out.append({'sku': r['sku'], 'product_type': r['product_type'], 'attribute_set_code': r['attribute_set_code'],
                    'description': build(sheet[r['sku']], r, cap.get(r['sku']))})
    w = csv.DictWriter(open(out_csv, 'w', newline=''), fieldnames=['sku', 'product_type', 'attribute_set_code', 'description'],
                       lineterminator='\n')
    w.writeheader()
    w.writerows(out)
    return out, skipped


if __name__ == '__main__':
    o, s = main(*sys.argv[1:6])
    print(len(o), 'descriptions written;', len(s), 'skipped (not on the price sheet or recently rewritten)')
