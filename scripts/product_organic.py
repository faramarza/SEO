#!/usr/bin/env python3
"""Real data, no guessing: for each product, how people find it on Google today and who
wins its searches. Read-only.

    cd /var/www/seo && venv/bin/python scripts/product_organic.py            (the PUSH / TURN ON items on the hot list)
    ... scripts/product_organic.py G99970 G6481                               (any SKUs)

Per product:
  1. Search Console, last 16 weeks: the searches our product page already shows up for
     (impressions, clicks, average position). No impressions = Google doesn't show the page.
  2. Monthly US searches (DataForSEO) for the product name and for those searches.
  3. Google's top 10 today (Serper) for the product name: who is there, and are we.
     One day's snapshot, not an average.
Writes data/product_organic.csv.
"""
import csv
import json
import sys
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()

OWN = "alphabet-trains.com"
OUT = ROOT / "data" / "product_organic.csv"


def hot_skus():
    p = ROOT / "data" / "hot_list.json"
    rows = json.loads(p.read_text()).get("rows", []) if p.exists() else []
    return [r["sku"] for r in rows if r.get("verdict") in ("PUSH", "TURN ON")]


def product(mc, sku):
    d = mc._req("GET", f"/products/{quote(sku, safe='')}") or {}
    attrs = {a["attribute_code"]: a.get("value") for a in d.get("custom_attributes") or []}
    key = attrs.get("url_key") or ""
    return {"sku": sku, "name": d.get("name") or sku, "url": f"https://{OWN}/{key}.html" if key else ""}


def search_name(name):
    """The name a shopper would type: drop our own decorations after a dash/comma."""
    n = name.replace("®", "").replace("™", "")
    for sep in (" - ", " – ", ". "):
        n = n.split(sep)[0]
    return " ".join(n.split()).lower()


def gsc_queries(cl, svc, url, start, end):
    rows = cl._query_all_rows(svc, {
        "startDate": start.isoformat(), "endDate": end.isoformat(), "dimensions": ["query"],
        "dimensionFilterGroups": [{"filters": [{"dimension": "page", "operator": "equals", "expression": url}]}]})
    out = [{"query": r["keys"][0], "impr": r.get("impressions", 0), "clicks": r.get("clicks", 0),
            "pos": r.get("position", 0)} for r in rows]
    return sorted(out, key=lambda r: -r["impr"])


def main():
    from web.app import load_config
    from src.data_sources.gsc_client import GSCClient
    from src.data_sources.magento_client import MagentoClient
    from src.data_sources.serp_client import fetch_serp
    from scripts.line_demand import search_volumes

    skus = [a for a in sys.argv[1:] if a.strip()] or hot_skus()
    if not skus:
        sys.exit("No SKUs given and no PUSH/TURN ON items on the hot list. Usage: product_organic.py SKU [SKU ...]")
    mc = MagentoClient()
    g = load_config().get("data_sources", {}).get("gsc", {})
    cl = GSCClient(site_url=g.get("property_url", ""), credentials_path=g.get("credentials_path"))
    svc = cl._get_service()
    if svc is None:
        sys.exit("Search Console not configured")
    end = date.today() - timedelta(days=3)
    start = end - timedelta(weeks=16)

    items = []
    for sku in skus:
        p = product(mc, sku)
        p["term"] = search_name(p["name"])
        p["gsc"] = gsc_queries(cl, svc, p["url"], start, end) if p["url"] else []
        items.append(p)
    vols = search_volumes([p["term"] for p in items] + [q["query"] for p in items for q in p["gsc"][:5]])

    rows_out = []
    for p in items:
        print(f"\n## {p['sku']}  {p['name']}\n   page: {p['url'] or '(no url found)'}")
        v = (vols.get(p["term"]) or {}).get("volume", 0)
        print(f"   \"{p['term']}\": {v:,} searches/month (US)")
        tot_i = sum(q["impr"] for q in p["gsc"])
        tot_c = sum(q["clicks"] for q in p["gsc"])
        print(f"   Search Console {start} to {end}: {tot_i:,} impressions, {tot_c} clicks on this page")
        for q in p["gsc"][:5]:
            qv = (vols.get(q["query"].lower()) or {}).get("volume", "?")
            print(f"     {q['query'][:50]:<50} impr {q['impr']:>5}  clicks {q['clicks']:>3}  pos {q['pos']:>5.1f}  "
                  f"searches/mo {qv}")
            rows_out.append([p["sku"], p["name"], p["url"], "gsc", q["query"], q["impr"], q["clicks"],
                             round(q["pos"], 1), qv, ""])
        serp = fetch_serp(p["term"]) or {}
        res = (serp.get("organic_results") or [])[:10]
        if not res:
            print("   Google top 10: not fetched (Serper key missing or daily quota used)")
        else:
            ours = next((r["position"] for r in res if urlparse(r["url"]).netloc.lower().removeprefix("www.") == OWN), None)
            sites = [urlparse(r["url"]).netloc.lower().removeprefix("www.") for r in res]
            print(f"   Google top 10 today for \"{p['term']}\": us = {ours if ours else 'not in top 10'}")
            print("     " + ", ".join(f"{i + 1}. {s}" for i, s in enumerate(sites)))
            rows_out.append([p["sku"], p["name"], p["url"], "serp", p["term"], "", "", ours or "", v,
                             " | ".join(sites)])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["sku", "name", "url", "source", "search", "impressions", "clicks", "position",
                    "searches_per_month", "top10_sites"])
        w.writerows(rows_out)
    print(f"\nSaved {OUT}")


if __name__ == "__main__":
    main()
