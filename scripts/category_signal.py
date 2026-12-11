#!/usr/bin/env python3
"""Does Google rank our CATEGORY for broad searches, or a random product page?
For each category: Search Console (last 16 weeks) for its broad searches, which page
gets the impressions, and at what position. Where a product page wins over the category
(confirmed from data, not assumed), build an import that adds one link back to the
category from every product in it. Read-only toward Magento (it only builds a file).

    cd /var/www/seo && venv/bin/python scripts/category_signal.py

Writes data/category_links_<date>.csv (import: Products, Add/Update). Rugs start from
docs/imports/rug_category_link_2026-12-11.csv so both link lines are kept.
"""
import csv
import re
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()

STORE = "alphabettrains"
CLUSTERS = [  # (category url key, link words, broad searches)
    ("classroom-rugs", "classroom rugs", ["classroom rugs", "classroom rug", "classroom carpet", "rugs for classroom",
                                          "rug for classroom", "carpet for classroom", "classroom carpet rug"]),
    ("sensory-toys", "sensory toys", ["sensory toys", "sensory toy", "toys for sensory development", "sensory toys for toddlers"]),
    ("montessori-toys", "Montessori toys", ["montessori toys", "montessori toy", "montessori educational toy",
                                            "montessori educational toys", "montessori education toys"]),
    ("alphabet-themed-carpets", "alphabet rugs", ["alphabet rug", "alphabet rugs", "alphabet carpet", "abc rug"]),
    ("playroom-carpets", "playroom rugs", ["playroom carpets", "playroom carpet", "carpet for playroom", "playroom rug",
                                           "playroom rugs", "kids rug"]),
    ("kids-chairs", "kids chairs", ["kids chair", "kids chairs", "childrens chair", "classroom chair"]),
    ("wooden-blocks", "wooden blocks", ["wooden blocks", "wooden building blocks", "childrens wooden blocks", "wooden blocks for kids"]),
    ("montessori-mirrors", "Montessori mirrors", ["montessori mirror", "montessori mirrors", "tummy time mirror", "infant mirror"]),
]
DONE = {"classroom-rugs"}            # link file already built (rug_category_link_2026-12-11.csv)
RUG_FILE = ROOT / "docs" / "imports" / "rug_category_link_2026-12-11.csv"


def gsc_pages(cl, svc, searches, start, end):
    pages = defaultdict(lambda: [0, 0.0])
    for q in searches:
        for r in cl._query_all_rows(svc, {"startDate": start, "endDate": end, "dimensions": ["page"],
                                          "dimensionFilterGroups": [{"filters": [{"dimension": "query", "operator": "equals",
                                                                                  "expression": q}]}]}):
            p = re.sub(r"\?.*$", "", r["keys"][0].replace("https://alphabet-trains.com", "")) or "/"
            pages[p][0] += r.get("impressions", 0)
            pages[p][1] += r.get("position", 0) * r.get("impressions", 0)
    return {p: (v[0], v[1] / v[0]) for p, v in pages.items() if v[0]}


def verdict(cat_path, pages):
    if not pages:
        return "NO DATA", None
    top = max(pages, key=lambda p: pages[p][0])
    cat = pages.get(cat_path)
    if top == cat_path:
        return "CATEGORY RANKS", top
    if not cat or pages[top][0] >= 2 * cat[0]:
        return "PRODUCT WINS", top
    return "MIXED", top


def link_html(url_key, words):
    return f'<p>Browse all <a href="/{url_key}.html">{words}</a>.</p>'


def main():
    from web.app import load_config
    from src.data_sources.gsc_client import GSCClient
    from src.data_sources.magento_client import MagentoClient
    g = load_config().get("data_sources", {}).get("gsc", {})
    cl = GSCClient(site_url=g.get("property_url", ""), credentials_path=g.get("credentials_path"))
    svc = cl._get_service()
    end = date.today() - timedelta(days=3)
    start, end = (end - timedelta(weeks=16)).isoformat(), end.isoformat()
    mc = MagentoClient()
    cats = {mc._attr(c, "url_key"): c for c in
            (mc._req("GET", "/categories/list?searchCriteria[pageSize]=3000") or {}).get("items") or []}
    # Attribute set per SKU from the product export (the API key can't read set names). Rugs were all
    # moved to Default on Dec 4. A product missing from this list is skipped, never guessed.
    setmap = {r["sku"]: r for r in csv.DictReader(open(ROOT / "config" / "sku_attribute_sets.csv"))}
    rug = {r["sku"]: r for r in csv.DictReader(open(RUG_FILE))} if RUG_FILE.exists() else {}
    desc = {}      # sku -> {"default": html, "store": html or None, "type": ..., "set": ...}
    changed = set()
    print(f"Search Console {start} to {end}\n")
    for key, words, searches in CLUSTERS:
        cat_path = f"/{key}.html"
        pages = gsc_pages(cl, svc, searches, start, end)
        v, top = verdict(cat_path, pages)
        cat = pages.get(cat_path)
        print(f"## {key}: {v}")
        for p, (imp, pos) in sorted(pages.items(), key=lambda kv: -kv[1][0])[:4]:
            print(f"   {p[:60]:60} impr {imp:>5}  pos {pos:5.1f}" + ("   <= category" if p == cat_path else ""))
        if not cat:
            print("   (category gets no impressions for these searches)")
        if v != "PRODUCT WINS" or key in DONE:
            print("   -> " + ("link file already built" if key in DONE and v == "PRODUCT WINS" else "no link file"))
            continue
        c = cats.get(key)
        if not c:
            print("   -> category not found in Magento")
            continue
        skus = [x.get("sku") for x in (mc._req("GET", f"/categories/{c['id']}/products") or []) if x.get("sku")]
        add = 0
        for sku in skus:
            if sku not in desc:
                if sku in rug:
                    desc[sku] = {"default": rug[sku]["description"], "store": None,
                                 "type": rug[sku]["product_type"], "set": rug[sku]["attribute_set_code"]}
                else:
                    try:
                        path = "/products/" + str(sku).replace("/", "%2F").replace(" ", "%20")
                        p0 = mc._req("GET", path, scope="all") or {}
                        p1 = mc._req("GET", path, scope=STORE) or {}
                    except Exception:
                        continue
                    d0, d1 = mc._attr(p0, "description"), mc._attr(p1, "description")
                    known = setmap.get(sku) or {}
                    desc[sku] = {"default": d0, "store": d1 if d1 and d1 != d0 else None,
                                 "type": known.get("product_type") or p0.get("type_id", "simple"),
                                 # keep the product's own attribute set: never move it by accident
                                 "set": known.get("attribute_set_code")}
                    if not desc[sku]["set"]:
                        del desc[sku]
                        continue
            h = link_html(key, words)
            d = desc[sku]
            if f"/{key}.html" in (d["store"] or d["default"] or ""):
                continue
            d["default"] = (d["default"] or "") + h
            if d["store"]:
                d["store"] += h
            changed.add(sku)
            add += 1
        print(f"   -> link added to {add} of {len(skus)} products in this category")
    out = ROOT / "data" / f"category_links_{date.today().isoformat()}.csv"
    with open(out, "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["sku", "store_view_code", "product_type", "attribute_set_code", "description"])
        for sku in sorted(changed):
            d = desc[sku]
            w.writerow([sku, "", d["type"], d["set"], d["default"]])
            if d["store"]:
                w.writerow([sku, STORE, d["type"], d["set"], d["store"]])
    print(f"\n{len(changed)} products to update -> {out}\nOn your Mac: scp 'Alpha:{out}' ~/Desktop/")


if __name__ == "__main__":
    main()
