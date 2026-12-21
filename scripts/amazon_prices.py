#!/usr/bin/env python3
"""Are we more expensive than Amazon? Per product: our live price vs the Amazon price that
Google Shopping shows, plus OUR cost floor, so a price is never matched below cost. Read-only.

    cd /var/www/seo && venv/bin/python scripts/amazon_prices.py                  (Carpets for Kids rugs we sell, top 60 by price)
    ... scripts/amazon_prices.py 3802 4556                                        (any SKUs)
    ... scripts/amazon_prices.py --all                                            (every rug with a known cost; uses many searches)

Why: the site promises "Best Price Guarantee: found it cheaper? We'll beat the price by 10%"
and Amazon sold rug 3802 for $459.95 while we asked $481.95 (Dec 21 2026).

How a match is accepted: Google Shopping result from Amazon whose title contains the
maker's item number as a whole word (e.g. "Carpets for Kids 3802 ..."). Anything else is
reported as "no Amazon match", never guessed.
Cost floor = (dealer cost + freight) / (1 - 3% card fee) from data/product_margins.json
(Carpets for Kids 2027 price sheet + seasonal freight card). Below it, a sale loses money.
Writes data/amazon_prices.csv. Changes nothing in the store.
"""
import csv
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()

import httpx  # noqa: E402

CARD_FEE = 0.03
OUT = ROOT / "data" / "amazon_prices.csv"
CACHE = ROOT / "data" / "amazon_prices_cache.json"
CACHE_DAYS = 3


def money(v):
    m = re.search(r"[\d,]+(?:\.\d+)?", str(v or ""))
    return float(m.group(0).replace(",", "")) if m else None


def amazon_offer(items, sku):
    """First Google Shopping result sold on Amazon whose title names the item number. Pure."""
    rx = re.compile(rf"(?<![\d.]){re.escape(sku)}(?![\d.])")
    for it in items or []:
        src = (it.get("source") or "").lower()
        if "amazon" in src and rx.search(it.get("title") or ""):
            p = money(it.get("price"))
            if p:
                return {"price": p, "title": it.get("title", ""), "link": it.get("link", "")}
    return None


def load_costs(data: dict) -> dict:
    """data/product_margins.json -> {sku: {cost, shipping, ...}} across every product line.
    The file is {"lines": {"carpets": {"skus": {...}}, ...}} (scripts/ingest_pricesheet.py).
    Dec 21 2026: the first version read a top-level "skus" key, found nothing, checked 0 rugs. Pure."""
    out = {}
    for line in (data.get("lines") or {}).values():
        out.update(line.get("skus") or {})
    out.update(data.get("skus") or {})
    return out


def floor_price(m):
    """Lowest price that doesn't lose money (cost + freight + card fee). Pure."""
    if not m or m.get("cost") is None:
        return None
    return round((float(m["cost"]) + float(m.get("shipping") or 0)) / (1 - CARD_FEE), 2)


def verdict(ours, amazon, floor):
    """What to do for one product. Pure."""
    if amazon is None:
        return "no Amazon match"
    if ours <= amazon:
        return "OK: we are not higher"
    if floor is not None and amazon < floor:
        return f"CAN'T MATCH: Amazon is ${floor - amazon:,.2f} below our cost floor"
    return f"MATCH: lower to ${amazon:,.2f} (now ${ours - amazon:,.2f} higher)"


def shopping(q, key, cache):
    hit = cache.get(q)
    if hit and time.time() - hit["at"] < CACHE_DAYS * 86400:
        return hit["items"]
    r = httpx.post("https://google.serper.dev/shopping", timeout=30,
                   headers={"X-API-KEY": key, "Content-Type": "application/json"}, json={"q": q, "gl": "us"})
    if r.status_code != 200:
        raise RuntimeError(f"Serper shopping error {r.status_code}: {r.text[:150]}")
    items = r.json().get("shopping") or []
    cache[q] = {"at": time.time(), "items": items}
    return items


def main():
    from src.data_sources.magento_client import MagentoClient
    key = os.environ.get("SERPER_API_KEY", "")
    if not key:
        sys.exit("SERPER_API_KEY not set in .env")
    mp = ROOT / "data" / "product_margins.json"
    margins = load_costs(json.loads(mp.read_text())) if mp.exists() else {}
    src = str(mp)
    if not margins:   # shipped with the code (config/), so no file copying is needed on Governor
        cp = ROOT / "config" / "carpets_costs_2027.json"
        margins = load_costs(json.loads(cp.read_text())) if cp.exists() else {}
        src = str(cp)
    print(f"Costs on file: {len(margins)} SKUs ({src})")
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    mc = MagentoClient()
    if args:
        skus = args
    else:
        skus = list(margins)
    store = mc.products_status(skus) if skus else {}
    skus = [s for s in skus if s in store and int(store[s].get("status") or 1) == 1]
    if not skus:
        sys.exit("No products to check: no costs on file and no SKUs given, or none of them are enabled in the store.")
    if not args and "--all" not in sys.argv:
        skus = sorted(skus, key=lambda s: -float(store[s].get("price") or 0))[:60]
    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    rows = []
    print(f"{'sku':<9}{'ours':>10}{'amazon':>10}{'floor':>10}  verdict / product")
    for s in skus:
        ours = float(store[s].get("price") or 0)
        try:
            offer = amazon_offer(shopping(f"Carpets for Kids {s}", key, cache), s)
        except Exception as e:
            print(f"{s:<9} lookup failed: {e}")
            continue
        fl = floor_price(margins.get(s))
        amz = offer["price"] if offer else None
        v = verdict(ours, amz, fl)
        print(f"{s:<9}{ours:>10,.2f}{(f'{amz:,.2f}' if amz else '-'):>10}{(f'{fl:,.2f}' if fl else '?'):>10}  "
              f"{v}  | {store[s].get('name', '')[:50]}")
        rows.append([s, store[s].get("name", ""), ours, amz or "", fl or "", v, (offer or {}).get("link", "")])
    CACHE.write_text(json.dumps(cache))
    with OUT.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["sku", "name", "our_price", "amazon_price", "cost_floor", "verdict", "amazon_link"])
        w.writerows(rows)
    n_match = sum(1 for r in rows if r[5].startswith("MATCH"))
    n_cant = sum(1 for r in rows if r[5].startswith("CAN'T"))
    print(f"\n{len(rows)} checked: {n_match} can be matched, {n_cant} Amazon below our cost, "
          f"{sum(1 for r in rows if r[5].startswith('no Amazon'))} no Amazon match. Saved {OUT}")
    print("Floor '?' = no cost on file for that SKU. Nothing in the store was changed.")


if __name__ == "__main__":
    main()
