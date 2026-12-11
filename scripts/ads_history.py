#!/usr/bin/env python3
"""Google Ads history straight from the API, so nobody takes screenshots. Read-only.

    cd /var/www/seo && venv/bin/python scripts/ads_history.py

Writes data/ads_history_<date>.json and prints a month-by-month table:
  campaigns  - every campaign (paused and removed too) by month since Jan 2024:
               cost, clicks, conversions, conversion value, ROAS, current budget
  products   - which products each campaign spent on, by quarter (top 40 per
               campaign and quarter), so moves like "name trains taken out of
               Montessori PMAX" show up with their effect
  changes    - the account's change log for the last 30 days (the API's limit;
               older history: Google Ads > Change history > Download)
"""
import collections
import json
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()


def client():
    from web.app import load_config
    from src.data_sources.google_ads_client import GoogleAdsClient
    ads = load_config().get("data_sources", {}).get("google_ads", {})
    path = ads.get("config_path", "google-ads.yaml")
    if not Path(path).is_absolute():
        path = str(ROOT / path)
    c = GoogleAdsClient(credentials_path=path, customer_id=ads.get("customer_id"),
                        login_customer_id=ads.get("login_customer_id"), brand_terms=ads.get("brand_terms", []))
    if not c._init_client():
        sys.exit(f"Google Ads connection failed: {getattr(c, '_last_error', '')}")
    return c


def rows(c, q):
    svc = c._client.get_service("GoogleAdsService")
    return list(svc.search(customer_id=c.customer_id, query=q))


def quarter(month):
    y, m = month[:4], int(month[5:7])
    return f"{y}-Q{(m - 1) // 3 + 1}"


def main():
    c = client()
    today = date.today()
    start, end = "2024-01-01", today.isoformat()
    out = {"generated": end, "campaigns": [], "products": [], "changes": [], "errors": {}}

    try:
        for r in rows(c, f"""
            SELECT campaign.id, campaign.name, campaign.status, campaign.advertising_channel_type,
                   campaign_budget.amount_micros, segments.month, metrics.cost_micros, metrics.clicks,
                   metrics.impressions, metrics.conversions, metrics.conversions_value
            FROM campaign WHERE segments.date BETWEEN '{start}' AND '{end}'"""):
            cost = r.metrics.cost_micros / 1e6
            if not cost and not r.metrics.impressions:
                continue
            out["campaigns"].append({
                "month": r.segments.month[:7], "campaign": r.campaign.name, "status": r.campaign.status.name,
                "type": r.campaign.advertising_channel_type.name,
                "budget_now": round(r.campaign_budget.amount_micros / 1e6, 2),
                "cost": round(cost, 2), "clicks": r.metrics.clicks, "impressions": r.metrics.impressions,
                "conversions": round(r.metrics.conversions, 1), "value": round(r.metrics.conversions_value, 2)})
    except Exception as e:
        out["errors"]["campaigns"] = str(e)[:800]

    try:
        prod = collections.defaultdict(lambda: [0.0, 0, 0.0, 0.0, ""])
        for r in rows(c, f"""
            SELECT campaign.name, segments.month, segments.product_item_id, segments.product_title,
                   metrics.cost_micros, metrics.clicks, metrics.conversions, metrics.conversions_value
            FROM shopping_performance_view WHERE segments.date BETWEEN '{start}' AND '{end}'"""):
            k = (r.campaign.name, quarter(r.segments.month), r.segments.product_item_id)
            p = prod[k]
            p[0] += r.metrics.cost_micros / 1e6
            p[1] += r.metrics.clicks
            p[2] += r.metrics.conversions
            p[3] += r.metrics.conversions_value
            p[4] = r.segments.product_title or p[4]
        groups = collections.defaultdict(list)
        for (camp, q, pid), p in prod.items():
            groups[(camp, q)].append({"campaign": camp, "quarter": q, "item_id": pid, "title": p[4][:80],
                                      "cost": round(p[0], 2), "clicks": p[1], "conversions": round(p[2], 1),
                                      "value": round(p[3], 2)})
        for k in sorted(groups):
            out["products"] += sorted(groups[k], key=lambda x: -(x["cost"] + x["value"]))[:40]
    except Exception as e:
        out["errors"]["products"] = str(e)[:800]

    try:
        since = (today - timedelta(days=29)).isoformat()
        until = (today + timedelta(days=1)).isoformat()
        for r in rows(c, f"""
            SELECT change_event.change_date_time, change_event.user_email, change_event.change_resource_type,
                   change_event.resource_change_operation, change_event.changed_fields, campaign.name
            FROM change_event WHERE change_event.change_date_time >= '{since}'
              AND change_event.change_date_time <= '{until}'
            ORDER BY change_event.change_date_time DESC LIMIT 500"""):
            e = r.change_event
            out["changes"].append({"when": e.change_date_time, "who": "user" if e.user_email else "system",
                                   "what": e.change_resource_type.name, "op": e.resource_change_operation.name,
                                   "fields": ", ".join(e.changed_fields.paths)[:200], "campaign": r.campaign.name})
    except Exception as e:
        out["errors"]["changes"] = str(e)[:800]

    path = ROOT / "data" / f"ads_history_{end}.json"
    path.write_text(json.dumps(out, indent=1))

    by_m = collections.defaultdict(lambda: collections.defaultdict(lambda: [0.0, 0.0]))
    for x in out["campaigns"]:
        by_m[x["month"]][x["campaign"]][0] += x["cost"]
        by_m[x["month"]][x["campaign"]][1] += x["value"]
    print("MONTH     TOTAL COST  ROAS   (campaign: cost / ROAS)")
    for m in sorted(by_m):
        cs = by_m[m]
        cost = sum(v[0] for v in cs.values())
        val = sum(v[1] for v in cs.values())
        parts = "; ".join(f"{n[:24]}: ${v[0]:,.0f}/{(v[1] / v[0]) if v[0] else 0:.1f}"
                          for n, v in sorted(cs.items(), key=lambda kv: -kv[1][0]) if v[0] >= 1)
        print(f"{m}  ${cost:>9,.0f}  {val / cost if cost else 0:>4.1f}   {parts}")
    for k, v in out["errors"].items():
        print(f"\n{k} part failed: {v}")
    print(f"\nSaved: {path}\nOn your Mac: scp 'Alpha:{path}' ~/Desktop/")


if __name__ == "__main__":
    main()
