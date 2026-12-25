#!/usr/bin/env python3
"""READ-ONLY: should Governor rewrite product descriptions? (Frank, Dec 25 2026)

    cd /var/www/seo && runuser -u www-data -- venv/bin/python scripts/product_desc_check.py

1. Search Console, last 90 days: how much Google visibility PRODUCT pages get, vs category pages.
2. Candidates: product pages at positions 8-20 with 100+ impressions (better copy could matter there).
3. For each candidate (max 40 searches): is a sentence of our description found word for word on other sites
   (= maker's stock text shared by dealers), and how many of our own products share the same text.
Writes data/product_desc_check.json. Changes nothing."""
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()
from src.analysis import desc_check as dc  # noqa: E402

OUT = ROOT / "data" / "product_desc_check.json"
MAX_SEARCHES = 40


def main():
    import httpx
    from web.app import load_config
    from src.data_sources.gsc_client import GSCClient
    from src.data_sources.magento_client import MagentoClient
    g = load_config().get("data_sources", {}).get("gsc", {})
    gsc = GSCClient(site_url=g.get("property_url", ""), credentials_path=g.get("credentials_path"))
    pages = gsc.get_page_data(days=90)
    if not pages:
        sys.exit("Search Console returned nothing (not configured?)")
    mc = MagentoClient()
    prods = list(mc.iter_all_products(page_size=200, only_visible=True))
    by_path = {}
    for p in prods:
        key = mc._attr(p, "url_key")
        if key and int(p.get("status") or 0) == 1:
            by_path[f"/{key}.html"] = {"sku": p["sku"], "name": p.get("name", ""),
                                       "description": mc._attr(p, "description") or ""}
    prod_pages, cat_impr = [], 0
    for url, m in pages.items():
        path = urlparse(url).path
        if path in by_path:
            prod_pages.append({"url": url, "path": path, **by_path[path], "impressions": m["impressions"],
                               "clicks": m["clicks"], "position": round(m["position"], 1)})
        elif path.endswith(".html") and "/blog/" not in path:
            cat_impr += m["impressions"]
    dup_in_store = dc.same_text_in_store(list(by_path.values()))
    cands = dc.candidates(prod_pages)
    key = os.environ.get("SERPER_API_KEY")
    rows, searches = [], 0
    for c in cands:
        probe = dc.probe_sentence(c["description"])
        others, examples = None, []
        if probe and key and searches < MAX_SEARCHES:
            searches += 1
            try:
                r = httpx.post("https://google.serper.dev/search", timeout=30, headers={"X-API-KEY": key},
                               json={"q": f'"{probe}" -site:alphabet-trains.com', "num": 10})
                hosts = {urlparse(o["link"]).netloc.replace("www.", "") for o in r.json().get("organic", [])}
                others, examples = len(hosts), sorted(hosts)[:4]
            except Exception as e:
                examples = [f"search failed: {str(e)[:60]}"]
        rows.append({"sku": c["sku"], "name": c["name"][:70], "path": c["path"], "impressions": c["impressions"],
                     "clicks": c["clicks"], "position": c["position"], "words": len(dc.text(c["description"]).split()),
                     "other_sites": others, "examples": examples, "same_text_in_store": dup_in_store.get(c["sku"], 0)})
    s = dc.summary(prod_pages, cands, rows)
    s["category_and_other_page_impressions"] = cat_impr
    OUT.write_text(json.dumps({"summary": s, "candidates": rows}, indent=1))

    print("=== Search Console, last 90 days ===")
    print(f"  Product pages with impressions: {s['product_pages_seen']}; {s['product_impressions']:,} impressions, "
          f"{s['product_clicks']:,} clicks")
    print(f"  Category and other non-blog pages: {cat_impr:,} impressions")
    print(f"  Candidates (position 8-20, 100+ impressions): {s['candidates']} pages, "
          f"{s['candidate_impressions']:,} impressions")
    print(f"  ...of which our description text is found word for word on 2+ other sites: "
          f"{s['candidates_with_copied_text']} pages, {s['copied_text_impressions']:,} impressions")
    print("=== Candidates (most impressions first) ===")
    print("  impr  clicks  pos   words other-sites same-in-store  product")
    for r in rows:
        print(f"  {r['impressions']:5d} {r['clicks']:6d} {r['position']:5.1f} {r['words']:6d} "
              f"{str(r['other_sites']):>11} {r['same_text_in_store']:>13}   {r['name']} ({', '.join(r['examples'][:3])})")
    print(f"Searches used: {searches} (cap {MAX_SEARCHES}).")


if __name__ == "__main__":
    main()
