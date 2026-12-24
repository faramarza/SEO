"""Build data/profit_view.json: product profit (Pareto), repeat buying, and the ads budget card.
Read-only toward Magento and Google Ads. Run weekly by the Autopilot, or by hand:

    cd /var/www/seo && venv/bin/python scripts/profit_view.py
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.sales_by_line import _load_dotenv, line_of  # noqa: E402

_load_dotenv()
from scripts.order_profit import fetch_orders, load_awin  # noqa: E402
from src.analysis import profit_view as pv  # noqa: E402
from src.analysis.order_profit import order_profit  # noqa: E402

OUT = ROOT / "data" / "profit_view.json"
AWIN_FILE = ROOT / "data" / "money" / "awin_latest.csv"


def campaigns_30d(cfg, today):
    from scripts.money_report import _ads_client
    c = _ads_client(cfg)
    svc = c._client.get_service("GoogleAdsService")
    start, end = (today - timedelta(days=30)).isoformat(), (today - timedelta(days=1)).isoformat()
    rows = {}
    for r in svc.search(customer_id=c.customer_id, query=f"""
            SELECT campaign.name, campaign.status, campaign_budget.amount_micros, metrics.cost_micros,
                   metrics.conversions, metrics.conversions_value
            FROM campaign WHERE segments.date BETWEEN '{start}' AND '{end}'"""):
        x = rows.setdefault(r.campaign.name, {"campaign": r.campaign.name, "status": r.campaign.status.name,
                                              "budget": round(r.campaign_budget.amount_micros / 1e6, 2),
                                              "cost": 0.0, "conversions": 0.0, "value": 0.0})
        x["cost"] += r.metrics.cost_micros / 1e6
        x["conversions"] += r.metrics.conversions
        x["value"] += r.metrics.conversions_value
    try:   # why a campaign is limited (e.g. the rugs campaign spending $11 in 30 days)
        for r in svc.search(customer_id=c.customer_id, query="""
                SELECT campaign.name, campaign.primary_status, campaign.primary_status_reasons FROM campaign
                WHERE campaign.status = 'ENABLED'"""):
            if r.campaign.name in rows:
                reasons = ", ".join(x.name for x in r.campaign.primary_status_reasons)
                rows[r.campaign.name]["primary_status"] = f"{r.campaign.primary_status.name}: {reasons}".strip(": ")
    except Exception:
        pass
    return list(rows.values()), start, end


def build(today=None):
    today = today or date.today()
    cfg = json.loads((ROOT / "config" / "defaults.json").read_text())
    try:
        carpets = json.loads((ROOT / "data" / "product_margins.json").read_text())["lines"]["carpets"]["skus"]
    except Exception:
        carpets = {}
    commissions = load_awin(AWIN_FILE) if AWIN_FILE.exists() else {}
    from src.data_sources.magento_client import MagentoClient
    mc = MagentoClient()
    notes = []
    orders = fetch_orders(mc, (today - timedelta(days=365)).isoformat(), (today + timedelta(days=1)).isoformat())
    results = [dict(order_profit(o, cfg, carpets, commissions), date=o["date"], customer=o.get("customer")) for o in orders]
    est = sum(1 for r in results if r.get("basis") in ("estimated", "assumed"))
    if est:
        notes.append(f"{est} of {len(results)} orders use estimated costs (no vendor price for some items).")
    out = {"built": datetime.now().isoformat(timespec="minutes"), "window": [(today - timedelta(days=365)).isoformat(),
                                                                          today.isoformat()],
           "pareto": pv.pareto(results, line_of),
           "repeat": pv.repeat_stats([{"customer": o.get("customer"), "date": o["date"], "status": o["status"],
                                       "line_names": [line_of(i["name"]) for i in o["items"]]} for o in orders]),
           "notes": notes, "orders": len(results), "estimated_orders": est}
    out["pareto"]["products"] = out["pareto"]["products"][:150]
    try:
        camps, s, e = campaigns_30d(cfg, today)
        recent = [o for o in orders if s <= o["date"] <= e and (o["status"] or "").lower() != "canceled"]
        margins = {k: v.get("margin") for k, v in ((cfg.get("paid_search") or {}).get("product_lines") or {}).items()}
        out["budget"] = pv.budget_card(camps, margins, sum(c["conversions"] for c in camps), len(recent),
                                       measured=pv.measured_margins(out["pareto"]), holiday=pv.holiday_window(s, e))
        out["budget"].update(window=[s, e], magento_orders=len(recent),
                             ads_conversions=round(sum(c["conversions"] for c in camps), 1))
    except Exception as ex:
        notes.append(f"Google Ads unavailable: {str(ex)[:200]}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=1))
    return out


if __name__ == "__main__":
    r = build()
    p, rp = r["pareto"], r["repeat"]
    print(f"Profit view built: {p['products_sold']} products sold, {p['products_for_80pct']} make 80% of profit, "
          f"{len(p['losers'])} lost money; repeat customers {rp['repeat_pct']}%.")
    for n in r["notes"]:
        print("  note:", n)
