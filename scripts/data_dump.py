#!/usr/bin/env python3
"""One file with everything needed for a full year-over-year analysis, so the work
is done on real numbers, not guesses. Read-only. No customer names or emails.

    cd /var/www/seo && venv/bin/python scripts/data_dump.py

Writes data/governor_dump_<date>.json with:
  sales    - Magento orders by month and product line, 36 months; top products,
             last 12 months vs the 12 before
  gsc      - Search Console clicks/impressions/position by month (16 months);
             queries and pages, Oct 1 to today vs the same days a year ago
  ga4      - sessions, users, purchases and revenue by month and channel, 25 months
Each part is independent: if one fails, the rest is still written.
"""
import collections
import json
import sys
import traceback
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv, fetch_items, line_of  # noqa: E402

_load_dotenv()


def _config():
    from web.app import load_config
    return load_config()


def sales(today):
    from src.data_sources.magento_client import MagentoClient
    mc = MagentoClient()
    start = date(today.year - 3, today.month, 1)
    items, n = fetch_items(mc, start.isoformat(), (today + timedelta(days=1)).isoformat(), max_orders=100000)
    months = collections.defaultdict(lambda: collections.defaultdict(lambda: [set(), 0.0, 0.0]))
    for it in items:
        r = months[it["month"]][line_of(it["name"])]
        r[0].add(it["order_id"])
        r[1] += it["qty"]
        r[2] += it["revenue"]
    by_month = {m: {line: {"orders": len(v[0]), "units": round(v[1], 1), "revenue": round(v[2], 2)}
                    for line, v in lines.items()} for m, lines in sorted(months.items())}
    orders_month = collections.defaultdict(set)
    for it in items:
        orders_month[it["month"]].add(it["order_id"])
    cut = (today - timedelta(days=365)).isoformat()[:7]
    cut2 = (today - timedelta(days=730)).isoformat()[:7]
    prod = collections.defaultdict(lambda: {"name": "", "now": 0.0, "before": 0.0, "units_now": 0.0, "units_before": 0.0})
    for it in items:
        p = prod[it["sku"]]
        p["name"] = it["name"]
        if it["month"] >= cut:
            p["now"] += it["revenue"]
            p["units_now"] += it["qty"]
        elif it["month"] >= cut2:
            p["before"] += it["revenue"]
            p["units_before"] += it["qty"]
    top = sorted(prod.items(), key=lambda x: -(x[1]["now"] + x[1]["before"]))[:80]
    return {"orders_scanned": n,
            "orders_by_month": {m: len(s) for m, s in sorted(orders_month.items())},
            "by_month_and_line": by_month,
            "top_products_12m_vs_prior_12m": [{"sku": s, "name": p["name"], "revenue_12m": round(p["now"], 2),
                                               "revenue_prior_12m": round(p["before"], 2),
                                               "units_12m": p["units_now"], "units_prior_12m": p["units_before"]}
                                              for s, p in top]}


def gsc(today, cfg):
    from src.data_sources.gsc_client import GSCClient
    g = cfg.get("data_sources", {}).get("gsc", {})
    cl = GSCClient(site_url=g.get("property_url", ""), credentials_path=g.get("credentials_path"))
    svc = cl._get_service()
    if svc is None:
        return {"error": "Search Console not configured"}
    end = today - timedelta(days=2)
    rows = cl._query_all_rows(svc, {"startDate": (end - timedelta(days=486)).isoformat(),
                                    "endDate": end.isoformat(), "dimensions": ["date"]})
    m = collections.defaultdict(lambda: [0, 0, 0.0])
    for r in rows:
        k = r["keys"][0][:7]
        m[k][0] += r.get("clicks", 0)
        m[k][1] += r.get("impressions", 0)
        m[k][2] += r.get("position", 0) * r.get("impressions", 0)
    monthly = {k: {"clicks": v[0], "impressions": v[1], "avg_position": round(v[2] / v[1], 1) if v[1] else None}
               for k, v in sorted(m.items())}
    start_now = date(end.year, 10, 1) if end.month >= 10 else date(end.year - 1, 10, 1)
    start_then, end_then = date(start_now.year - 1, 10, 1), end.replace(year=end.year - 1)

    def dim(d, s, e, top):
        out = {}
        for r in cl._query_all_rows(svc, {"startDate": s.isoformat(), "endDate": e.isoformat(), "dimensions": [d]}):
            out[r["keys"][0]] = (r.get("clicks", 0), r.get("impressions", 0), round(r.get("position", 0), 1))
        return out

    def yoy(d, top):
        now, then = dim(d, start_now, end, top), dim(d, start_then, end_then, top)
        keys = sorted(set(now) | set(then), key=lambda k: -(now.get(k, (0, 0))[1] + then.get(k, (0, 0))[1]))[:top]
        return [{d: k, "clicks_now": now.get(k, (0,))[0], "impr_now": now.get(k, (0, 0))[1],
                 "pos_now": now.get(k, (0, 0, None))[2], "clicks_year_ago": then.get(k, (0,))[0],
                 "impr_year_ago": then.get(k, (0, 0))[1], "pos_year_ago": then.get(k, (0, 0, None))[2]}
                for k in keys]
    return {"monthly": monthly, "window_now": [start_now.isoformat(), end.isoformat()],
            "window_year_ago": [start_then.isoformat(), end_then.isoformat()],
            "queries_yoy": yoy("query", 400), "pages_yoy": yoy("page", 200)}


def ga4(today, cfg):
    from google.analytics.data_v1beta import BetaAnalyticsDataClient
    from google.analytics.data_v1beta.types import DateRange, Dimension, Metric, RunReportRequest
    from google.oauth2 import service_account
    g = cfg.get("data_sources", {}).get("ga4", {})
    creds = service_account.Credentials.from_service_account_file(
        g.get("credentials_path"), scopes=["https://www.googleapis.com/auth/analytics.readonly"])
    cl = BetaAnalyticsDataClient(credentials=creds)
    req = RunReportRequest(property=f"properties/{g.get('property_id')}",
                           date_ranges=[DateRange(start_date=date(today.year - 2, today.month, 1).isoformat(),
                                                  end_date=today.isoformat())],
                           dimensions=[Dimension(name="yearMonth"), Dimension(name="sessionDefaultChannelGroup")],
                           metrics=[Metric(name="sessions"), Metric(name="totalUsers"),
                                    Metric(name="ecommercePurchases"), Metric(name="purchaseRevenue")],
                           limit=10000)
    out = collections.defaultdict(dict)
    for r in cl.run_report(req).rows:
        ym, ch = r.dimension_values[0].value, r.dimension_values[1].value
        v = [x.value for x in r.metric_values]
        out[f"{ym[:4]}-{ym[4:]}"][ch] = {"sessions": int(v[0]), "users": int(v[1]),
                                         "purchases": int(float(v[2])), "revenue": round(float(v[3]), 2)}
    return {"by_month_and_channel": dict(sorted(out.items()))}


def main():
    today = date.today()
    cfg = _config()
    dump = {"generated": today.isoformat()}
    for name, fn in (("sales", lambda: sales(today)), ("gsc", lambda: gsc(today, cfg)), ("ga4", lambda: ga4(today, cfg))):
        print(f"Collecting {name}...", flush=True)
        try:
            dump[name] = fn()
        except Exception as e:
            dump[name] = {"error": f"{e}", "trace": traceback.format_exc()[-1500:]}
            print(f"  {name} failed: {e}")
    path = ROOT / "data" / f"governor_dump_{today.isoformat()}.json"
    path.write_text(json.dumps(dump, indent=1))
    print(f"\nDone: {path}\nOn your Mac: scp root@173.255.241.200:{path} ~/Desktop/")


if __name__ == "__main__":
    main()
