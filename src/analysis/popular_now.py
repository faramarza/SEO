"""'Popular right now' line in category descriptions (docs/adr/0012, part 2). Pure.

For products that qualify in hot_seo.priority(), the Autopilot adds ONE short marked line at the end of up to two of
their category pages: "Popular right now: <a>Product</a>, <a>Product</a>." (names only: prices change). The line is
kept in a marked block so it can be updated or removed without touching anything else in the description; when a
product stops qualifying (cooled off, Undo of the push) it is taken out on the next run.
"""
from __future__ import annotations

import html as _html
import re

MARK_START = "<!-- governor-popular-now -->"
MARK_END = "<!-- /governor-popular-now -->"
MAX_PER_CATEGORY = 3
CATEGORIES_PER_PRODUCT = 2
WRITES_PER_RUN = 3
_BLOCK_RX = re.compile(re.escape(MARK_START) + r".*?" + re.escape(MARK_END), re.S)


def path_of(url: str) -> str:
    u = (url or "").split("?")[0].split("#")[0]
    if "://" in u:
        u = "/" + u.split("://", 1)[1].split("/", 1)[-1] if "/" in u.split("://", 1)[1] else "/"
    return u if u.startswith("/") else "/" + u


def build_block(items: list) -> str:
    """items [(path, name)] -> the marked line; '' when empty."""
    if not items:
        return ""
    links = ", ".join(f'<a href="{_html.escape(p, quote=True)}">{_html.escape(_html.unescape(n))}</a>'
                      for p, n in items)
    return f'{MARK_START}\n<p class="governor-popular-now">Popular right now: {links}.</p>\n{MARK_END}'


def current_paths(desc: str) -> list:
    m = _BLOCK_RX.search(desc or "")
    return re.findall(r'href="([^"]+)"', m.group(0)) if m else []


def get_block(desc: str) -> str:
    """The marked line as it stands (or ''), so other writers can keep it."""
    m = _BLOCK_RX.search(desc or "")
    return m.group(0) if m else ""


def set_block(desc: str, block: str) -> str:
    """Replace (or remove, when block is '') the marked line; everything else stays byte-for-byte."""
    base = _BLOCK_RX.sub("", desc or "").rstrip()
    if not block:
        return base
    return (base + "\n\n" + block) if base else block


def plan(priority: list, product_cats: dict, cat_info: dict, applied: dict, recent_paths: set) -> dict:
    """priority: hot_seo priority rows (sku, name, url, impressions). product_cats {sku: [category_id]}.
    cat_info {cid: {name, path, active, impressions}}. applied {cid: [paths in the block]} read from the LIVE page.
    recent_paths: category paths changed in the last 21 days (left alone, except removals and shrinking).
    -> {"writes": [{cid, items:[(path,name)]}], "removals": [cid], "skipped": [str]}"""
    want = {}
    for r in sorted(priority, key=lambda x: -(x.get("impressions") or 0)):
        cats = [c for c in product_cats.get(r["sku"], []) if (cat_info.get(c) or {}).get("active")]
        cats.sort(key=lambda c: -(cat_info[c].get("impressions") or 0))
        for c in cats[:CATEGORIES_PER_PRODUCT]:
            lst = want.setdefault(c, [])
            if len(lst) < MAX_PER_CATEGORY:
                lst.append((path_of(r["url"]), r.get("name") or r["sku"]))
    writes, removals, skipped = [], [], []
    recent = {(p or "").lower() for p in recent_paths or ()}
    for c, items in sorted(want.items(), key=lambda kv: -(cat_info[kv[0]].get("impressions") or 0)):
        now = applied.get(c) or []
        if [p for p, _ in items] == now:
            continue
        only_shrinks = bool(now) and set(p for p, _ in items) <= set(now)
        if (cat_info[c].get("path") or "").lower() in recent and not only_shrinks:
            skipped.append(f"{cat_info[c].get('name')}: changed in the last 3 weeks")
            continue
        if len(writes) >= WRITES_PER_RUN:
            skipped.append(f"{cat_info[c].get('name')}: waits for the next run ({WRITES_PER_RUN} pages per run)")
            continue
        writes.append({"cid": c, "items": items})
    for c, paths in (applied or {}).items():
        if paths and c not in want:
            removals.append(c)
    return {"writes": writes, "removals": removals, "skipped": skipped}
