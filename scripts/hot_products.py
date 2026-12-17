#!/usr/bin/env python3
"""Hot at the maker: build the list from the saved weekly vendor files, and Push / Undo.

    cd /var/www/seo && venv/bin/python scripts/hot_products.py      (prints the list)

The Stock Update page calls build(), push() and undo(). Push, per item:
  1. turns it on if it is off AND the Whitney margin check says it pays (25%+);
     other makers' items that are off are left off and reported
  2. moves it to position 0 (first) in every category it is in
  3. adds it to the "Trending Now" category (url key trending-now) if that exists
  4. sets the governor_trending Yes/No flag (the feed sends it to Google as custom_label_0)
Everything changed is recorded in data/hot_pushes.json, and undo() restores it exactly.
"""
import json
import sys
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()

from src.analysis.vendor_trends import hot_list, item_trends, snapshots_by_vendor  # noqa: E402

STOCK_DIR = ROOT / "data" / "stock_updates"
CACHE = ROOT / "data" / "stock_snapshots.json"
LIST = ROOT / "data" / "hot_list.json"
PUSHES = ROOT / "data" / "hot_pushes.json"
TRENDING_KEY = "trending-now"
PARSE_VERSION = 2               # Dec 17 2026: Guidecraft Excel files are now read as Guidecraft
SKIP_CATEGORIES = {1, 2}        # Magento root categories


def _save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    tmp.replace(path)


def load_snapshots():
    """Every uploaded vendor file, parsed once and cached: [(created, vendor, {sku: qty})]."""
    from src.analysis.vendor_stock import parse
    cache = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    if cache.get("_version") != PARSE_VERSION:     # parser changed: re-read every file
        cache = {"_version": PARSE_VERSION}
    out = []
    for plan in sorted(STOCK_DIR.glob("*.json")) if STOCK_DIR.exists() else []:
        try:
            p = json.loads(plan.read_text())
        except Exception:
            continue
        pid = p.get("id") or plan.stem
        if pid not in cache:
            raw = next((STOCK_DIR / f"{pid}{s}" for s in (".xlsx", ".csv") if (STOCK_DIR / f"{pid}{s}").exists()), None)
            if not raw:
                continue
            try:
                vendor, rows = parse(str(raw), p.get("filename") or raw.name)
            except Exception:
                continue
            cache[pid] = {"created": p.get("created", ""), "vendor": vendor,
                          "qty": {r["sku"]: float(r.get("qty") or 0) for r in rows}}
        c = cache[pid]
        if p.get("rows_in_file") and len(p.get("not_in_store") or []) >= p["rows_in_file"]:
            continue    # nothing in the file matched the store: wrong vendor/format, not a real snapshot
        out.append((c["created"], c["vendor"], c["qty"]))
    _save(CACHE, cache)
    return out


def build():
    """Compute the list and save it for the page. Returns the saved dict."""
    from src.data_sources.magento_client import MagentoClient
    from scripts.sales_by_line import fetch_items
    snaps = snapshots_by_vendor(load_snapshots())
    from src.analysis.vendor_trends import CAPPED_VENDORS
    trends = {v: item_trends(s, capped=v in CAPPED_VENDORS) for v, s in snaps.items()}
    skus = sorted({k for t in trends.values() for k in t})
    mc = MagentoClient()
    store = mc.products_status(skus) if skus else {}
    first = min((s[0][0] for s in snaps.values() if s), default=date.today().isoformat())
    items, _ = fetch_items(mc, first, (date.today() + timedelta(days=1)).isoformat())
    ours = {}
    for it in items:
        ours[it["sku"]] = ours.get(it["sku"], 0) + it["qty"]
    rows = hot_list(trends, ours, store, snaps)
    out = {"built": datetime.now().isoformat(timespec="minutes"),
           "files": {v: [d for d, _ in s] for v, s in snaps.items()}, "rows": rows}
    _save(LIST, out)
    return out


def _whitney_ok(mc, sku):
    """True if the Whitney margin check says this disabled product pays (25%+)."""
    from src.analysis.enable_check import evaluate, load_costs
    cfg = json.loads((ROOT / "config" / "defaults.json").read_text())
    costs, rules = load_costs(cfg)
    if sku not in costs:
        return False
    res = evaluate(mc.products_status([sku]), mc.get_stock([sku]), costs, rules)
    return any(r["sku"] == sku for r in res["turn_on"])


def push(skus):
    from src.data_sources.magento_client import MagentoClient
    mc = MagentoClient()
    hot = {r["sku"]: r for r in (json.loads(LIST.read_text())["rows"] if LIST.exists() else [])}
    trending = mc.category_by_url_key(TRENDING_KEY)
    rec = {"id": uuid.uuid4().hex[:10], "at": datetime.now().isoformat(timespec="seconds"), "items": []}
    pushes = json.loads(PUSHES.read_text()) if PUSHES.exists() else []
    pushes.append(rec)
    for sku in skus:
        it = {"sku": sku, "name": (hot.get(sku) or {}).get("name", ""), "done": [], "notes": [],
              "enabled": False, "positions": {}, "trending_added": False, "flag_set": False}
        try:
            links, set_id, type_id = mc.product_category_links(sku)
            status = int((mc.products_status([sku]).get(sku) or {}).get("status") or 1)
            if status != 1:
                if (hot.get(sku) or {}).get("vendor") == "whitney" and _whitney_ok(mc, sku):
                    mc.set_status(sku, True, set_id, type_id)
                    it["enabled"] = True
                    it["done"].append("turned on")
                else:
                    it["notes"].append("left off: no margin check for this maker, or under 25%")
            for l in links:
                if l["category_id"] in SKIP_CATEGORIES or (trending and l["category_id"] == trending["id"]):
                    continue
                if l["position"] != 0:
                    mc.set_category_position(l["category_id"], sku, 0)
                    it["positions"][str(l["category_id"])] = l["position"]
            if it["positions"]:
                it["done"].append(f"first in {len(it['positions'])} categories")
            if trending and not any(l["category_id"] == trending["id"] for l in links):
                mc.set_category_position(trending["id"], sku, 0)
                it["trending_added"] = True
                it["done"].append("added to Trending Now")
            elif not trending:
                it["notes"].append("no Trending Now category yet")
            try:
                mc.set_trending_flag(sku, True, set_id, type_id)
                it["flag_set"] = True
                it["done"].append("ads tag on")
            except Exception as e:
                it["notes"].append(f"ads tag not set ({str(e)[:80]})")
        except Exception as e:
            it["notes"].append(f"stopped: {str(e)[:150]}")
        rec["items"].append(it)
        _save(PUSHES, pushes)       # saved after every item, so Undo always knows what changed
    return rec


def undo(push_id):
    from src.data_sources.magento_client import MagentoClient
    mc = MagentoClient()
    pushes = json.loads(PUSHES.read_text()) if PUSHES.exists() else []
    rec = next((p for p in pushes if p["id"] == push_id and not p.get("undone")), None)
    if not rec:
        return {"error": "Nothing to undo for that push."}
    trending = mc.category_by_url_key(TRENDING_KEY)
    problems = []
    for it in rec["items"]:
        sku = it["sku"]
        try:
            _, set_id, type_id = mc.product_category_links(sku)
            for cat, pos in it.get("positions", {}).items():
                mc.set_category_position(int(cat), sku, int(pos))
            if it.get("trending_added") and trending:
                mc.remove_from_category(trending["id"], sku)
            if it.get("flag_set"):
                mc.set_trending_flag(sku, False, set_id, type_id)
            if it.get("enabled"):
                mc.set_status(sku, False, set_id, type_id)
        except Exception as e:
            problems.append(f"{sku}: {str(e)[:120]}")
    rec["undone"] = datetime.now().isoformat(timespec="seconds")
    _save(PUSHES, pushes)
    return {"undone": len(rec["items"]), "problems": problems}


if __name__ == "__main__":
    r = build()
    print("Files per maker:", {v: len(d) for v, d in r["files"].items()})
    for x in r["rows"]:
        print(f"{x['verdict']:15} {x['sku']:14} sold {x['sold']:>3} at maker ({x['per_week']}/wk), "
              f"ours {x['ours']:>3}  {x['name'][:50]}" + ("  [early]" if x["early"] else ""))
