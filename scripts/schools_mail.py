#!/usr/bin/env python3
"""Postcards to California preschools and daycare centers, sent through Lob (print and mail).

The Schools page calls preview(), send() and report(). Settings in /var/www/seo/.env:
    LOB_API_KEY=test_...          (a test_ key prints nothing: safe for trying; live_ mails for real)
    SCHOOLS_COUPON=SCHOOL25        (the code on the card; create it once in Magento)
    SCHOOLS_DISCOUNT=$25 off orders of $200 or more
    SCHOOLS_CARD_COST=0.85         (your Lob price per card incl. postage, for the results math)

The list: California Community Care Licensing facilities (state open data, ArcGIS service),
licensed day care, infant and combined centers. Every address mailed is remembered in
data/schools_mailed.json and never mailed twice.
"""
import json
import os
import sys
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()

import httpx  # noqa: E402

from src.analysis.schools import FROM_ADDRESS, lob_address, postcard, results, select_targets  # noqa: E402

FEATURES = ("https://services.arcgis.com/XLPEppdz2H9dOiqp/arcgis/rest/services/"
            "CDSS_CCL_Facilities/FeatureServer/0/query")
CACHE = ROOT / "data" / "schools_centers.json"
MAILED = ROOT / "data" / "schools_mailed.json"


def _settings():
    return {"key": os.environ.get("LOB_API_KEY", "").strip(),
            "code": os.environ.get("SCHOOLS_COUPON", "SCHOOL25").strip(),
            "discount": os.environ.get("SCHOOLS_DISCOUNT", "$25 off orders of $200 or more").strip(),
            "card_cost": float(os.environ.get("SCHOOLS_CARD_COST", "0.85") or 0.85)}


def centers(refresh=False):
    """All licensed child care centers in California (cached for 30 days)."""
    if CACHE.exists() and not refresh:
        c = json.loads(CACHE.read_text())
        if c.get("fetched", "") >= (date.today() - timedelta(days=30)).isoformat():
            return c["rows"]
    rows, offset = [], 0
    where = ("PROGRAM_TYPE='CHILD CARE' AND STATUS=3 AND FAC_TYPE_DESC IN "
             "('DAY CARE CENTER','INFANT CENTER','SINGLE CHILD CARE CE')")
    while True:
        r = httpx.get(FEATURES, params={"where": where, "outFields": "*", "f": "json",
                                        "resultOffset": offset, "resultRecordCount": 2000}, timeout=60)
        r.raise_for_status()
        feats = r.json().get("features") or []
        rows += [f["attributes"] for f in feats]
        if len(feats) < 2000:
            break
        offset += 2000
    CACHE.write_text(json.dumps({"fetched": date.today().isoformat(), "rows": rows}))
    return rows


def mailed():
    return json.loads(MAILED.read_text()) if MAILED.exists() else {"batches": []}


def preview(radius=50, min_capacity=30, limit=500):
    m = mailed()
    done = {x["id"] for b in m["batches"] if b.get("mode") == "live" for x in b["sent"]}   # test sends don't count
    t = select_targets(centers(), radius=float(radius), min_capacity=int(min_capacity), limit=int(limit),
                       mailed=frozenset(done))
    s = _settings()
    front, back = postcard(s["code"], s["discount"])
    return {"targets": t, "count": len(t), "est_cost": round(len(t) * s["card_cost"], 2),
            "mode": "test" if s["key"].startswith("test_") else "live" if s["key"] else "no key",
            "code": s["code"], "front": front, "back": back}


def send(radius=50, min_capacity=30, limit=500):
    """Send one batch. Remembers every card as it goes, so a stop midway is safe to resume."""
    s = _settings()
    if not s["key"]:
        raise RuntimeError("Add LOB_API_KEY to /var/www/seo/.env first.")
    p = preview(radius, min_capacity, limit)
    m = mailed()
    batch = {"id": uuid.uuid4().hex[:8], "date": date.today().isoformat(), "mode": p["mode"],
             "code": s["code"], "sent": [], "failed": []}
    m["batches"].append(batch)
    for t in p["targets"]:
        body = {"description": f"Schools {batch['id']}", "to": lob_address(t), "from": FROM_ADDRESS,
                "front": p["front"], "back": p["back"], "size": "4x6", "use_type": "marketing",
                "metadata": {"batch": batch["id"], "center": t["id"]}}
        try:
            r = httpx.post("https://api.lob.com/v1/postcards", json=body, auth=(s["key"], ""), timeout=60)
            if r.status_code >= 400:
                raise RuntimeError(r.text[:200])
            batch["sent"].append({"id": t["id"], "name": t["name"], "lob": r.json().get("id")})
        except Exception as e:
            batch["failed"].append({"id": t["id"], "name": t["name"], "error": str(e)[:200]})
            if len(batch["failed"]) >= 5 and not batch["sent"]:
                break                      # something is wrong (key, account): stop early
        tmp = MAILED.with_suffix(".tmp")
        tmp.write_text(json.dumps(m, indent=1))
        tmp.replace(MAILED)
    return {"batch": batch["id"], "mode": batch["mode"], "sent": len(batch["sent"]), "failed": batch["failed"][:5]}


def report():
    """Orders that used the code since the first live batch, against what the cards cost."""
    from src.data_sources.magento_client import MagentoClient
    from scripts.order_profit import fetch_orders
    from src.analysis.order_profit import order_profit
    s = _settings()
    live = [b for b in mailed()["batches"] if b["mode"] == "live" and b["sent"]]
    if not live:
        return {"cards": 0, "orders": 0, "note": "No live postcards sent yet."}
    start = min(b["date"] for b in live)
    mc = MagentoClient()
    end = (date.today() + timedelta(days=1)).isoformat()
    codes, page = {}, 1
    while True:
        data = mc._req("GET", mc._orders_date_query(start, end, exclude_canceled=True, page_size=100,
                                                     current_page=page)) or {}
        for o in data.get("items") or []:
            codes[o.get("increment_id")] = o.get("coupon_code") or ""
        if not data.get("items") or page * 100 >= int(data.get("total_count") or 0):
            break
        page += 1
    cfg = json.loads((ROOT / "config" / "defaults.json").read_text())
    try:
        carpets = json.loads((ROOT / "data" / "product_margins.json").read_text())["lines"]["carpets"]["skus"]
    except Exception:
        carpets = {}
    rows = []
    for o in fetch_orders(mc, start, end):
        if (codes.get(o["number"]) or "").upper() == s["code"].upper():
            r = order_profit(o, cfg, carpets, {})
            rows.append({"number": o["number"], "date": o["date"], "coupon_code": codes[o["number"]],
                         "revenue": r["revenue"], "profit": r["contribution"]})
    return dict(results(rows, s["code"], sum(len(b["sent"]) for b in live), s["card_cost"]), since=start)


if __name__ == "__main__":
    p = preview()
    print(f"{p['count']} centers, about ${p['est_cost']:,.2f}, mode: {p['mode']}")
    for t in p["targets"][:15]:
        print(f"  {t['capacity']:>4} kids  {t['miles']:>5} mi  {t['name'][:40]:40} {t['city']}")
