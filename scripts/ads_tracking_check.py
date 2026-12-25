#!/usr/bin/env python3
"""Read-only check of Google Ads purchase tracking against Magento orders (and GA4 order numbers).

    runuser -u www-data -- venv/bin/python scripts/ads_tracking_check.py            (since Dec 11 2026)
    ... --days 30

Writes data/ads_tracking.json (read by the data-health gate on Money This Week). Changes nothing anywhere."""
import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()
from scripts.money_report import _ads_client  # noqa: E402
from scripts.order_profit import fetch_orders  # noqa: E402
from src.analysis import ads_tracking as at  # noqa: E402

OUT = ROOT / "data" / "ads_tracking.json"
CLEAN_FROM = date(2026, 12, 11)     # cookie banner removed: tracking usable again


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=0)
    args = ap.parse_args()
    cfg = json.loads((ROOT / "config" / "defaults.json").read_text())
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=args.days) if args.days else CLEAN_FROM
    res = {"built": datetime.now().isoformat(timespec="minutes"), "window": [start.isoformat(), end.isoformat()],
           "errors": []}

    c = _ads_client(cfg)
    svc = c._client.get_service("GoogleAdsService")
    actions = []
    try:
        for r in svc.search(customer_id=c.customer_id, query="""
                SELECT conversion_action.name, conversion_action.status, conversion_action.category,
                       conversion_action.counting_type, conversion_action.include_in_conversions_metric,
                       conversion_action.value_settings.always_use_default_value
                FROM conversion_action"""):
            a = r.conversion_action
            actions.append({"name": a.name, "status": a.status.name, "category": a.category.name,
                            "counting": a.counting_type.name, "in_conversions": bool(a.include_in_conversions_metric),
                            "always_default": bool(a.value_settings.always_use_default_value)})
    except Exception as e:
        res["errors"].append(f"conversion actions: {str(e)[:200]}")
    tz = ""
    try:
        for r in svc.search(customer_id=c.customer_id, query="SELECT customer.time_zone FROM customer"):
            tz = r.customer.time_zone
    except Exception as e:
        res["errors"].append(f"account time zone: {str(e)[:200]}")
    res["time_zone"] = tz
    ads_days = {}
    try:
        for r in svc.search(customer_id=c.customer_id, query=f"""
                SELECT segments.date, metrics.conversions_by_conversion_date, metrics.conversions_value_by_conversion_date
                FROM customer WHERE segments.date BETWEEN '{start}' AND '{end}'"""):
            ads_days[r.segments.date] = {"conv": r.metrics.conversions_by_conversion_date,
                                         "value": r.metrics.conversions_value_by_conversion_date}
    except Exception as e:
        res["errors"].append(f"daily conversions: {str(e)[:200]}")

    from src.data_sources.magento_client import MagentoClient
    mc = MagentoClient()
    # Magento filters in UTC; fetch a day either side, then keep orders whose day in the Ads time zone is in the window
    # (first live run: 3 orders landed on Dec 10 Pacific and evening Dec 23 orders were missing).
    orders = [o for o in fetch_orders(mc, (start - timedelta(days=1)).isoformat(), (end + timedelta(days=2)).isoformat())
              if o["status"] not in ("canceled", "closed")]
    mdays = {}
    orders = [o for o in orders if start.isoformat() <= at.local_day(o.get("created_at") or o["date"], tz) <= end.isoformat()]
    for o in orders:
        d = mdays.setdefault(at.local_day(o.get("created_at") or o["date"], tz), {"orders": 0, "charged": 0.0, "ex_tax": 0.0, "net": 0.0})
        d["orders"] += 1
        d["charged"] += o["charged"]
        d["ex_tax"] += o["charged"] - o["tax"]
        d["net"] += sum(i["revenue"] for i in o["items"])

    ga4_ids = set()
    try:
        from scripts.sales_source import ga4_sources
        ga4_ids = set(ga4_sources(start, end))
    except BaseException as e:      # ga4_sources exits when credentials are missing
        res["errors"].append(f"GA4 order numbers: {str(e)[:200]}")

    res["actions"] = actions
    res["action_findings"] = at.check_actions(actions) if actions else [("FAIL", "Could not read conversion actions.")]
    res["daily"] = at.daily_compare(ads_days, mdays)
    res["value_basis"] = at.value_basis(res["daily"]["ads_value"], res["daily"]["ads_conversions"], mdays)
    res["ga4"] = at.ga4_coverage([o["number"] for o in orders], ga4_ids) if ga4_ids else {"coverage": None}
    if ga4_ids:
        res["missing_profile"] = at.missing_profile(orders, ga4_ids)
        res["ga4"]["profile"] = res["missing_profile"]
    res["verdict"] = at.verdict(res["action_findings"], res["daily"], res["value_basis"], res["ga4"])
    if not ads_days:     # no daily Ads data: the double-counting check had nothing to look at
        res["verdict"]["level"] = "fail"
        res["verdict"]["reasons"].append("No daily Ads conversion data could be read: tracking not verified.")
    if res["errors"]:
        res["verdict"]["level"] = "fail" if res["verdict"]["level"] == "fail" else "warn"
        res["verdict"]["reasons"].append("Part of the check could not run: " + "; ".join(res["errors"]))
    OUT.write_text(json.dumps(res, indent=1))

    print(f"Window {start} to {end} ({res['daily']['days']} days)")
    for lv, t in res["action_findings"]:
        print(f"{lv}: {t}")
    d = res["daily"]
    print(f"Ads purchases {d['ads_conversions']} vs Magento orders {d['magento_orders']} "
          f"(Ads counts {d['capture']:.0%} of ALL orders; organic, email and direct orders are not Ads')"
          if d["capture"] is not None else "No orders in the window")
    print(f"Days in the Ads account time zone ({tz or 'unknown'}). Per day, Ads purchases / Magento orders: "
          + ", ".join(f"{x[0][5:]} {x[1]}/{x[2]}" for x in d["per_day"]))
    print("Two-day windows where Ads counted MORE purchases than orders: " + (", ".join(d["days_ads_above_orders"]) or "none")
          + (f" (single days over: {', '.join(d['single_days_above'])})" if d["single_days_above"] else ""))
    b = res["value_basis"]
    if b.get("basis"):
        print(f"Ads value per purchase ${b['ads_value_per_conversion']}; Magento averages: "
              + "; ".join(f"{k} ${v}" for k, v in b["magento_averages"].items())
              + f" -> closest: {b['basis']} (ESTIMATE)")
    g = res["ga4"]
    if g.get("coverage") is not None:
        print(f"Purchase tag reached GA4 for {g['seen_by_ga4']} of {g['orders']} orders ({g['coverage']:.0%})"
              + (f"; missing e.g. {', '.join(g['missing'][:10])}" if g["missing"] else ""))
    mp = res.get("missing_profile")
    if mp and mp["missing"]:
        print("Orders the tag never reported to GA4 (times are UTC; GA4 can take 24-48 hours to show the newest days):")
        for o in mp["missing"]:
            print(f"  {o['number']}  {o['created_at']}  {o['status']}  payment={o['payment_method']}  store={o['store_id']}"
                  f"  virtual={o['is_virtual']}  types={','.join(o['product_types'])}  ${o['charged']:.2f}")
        print(f"  Payment methods, reported orders: {mp['payment_seen']}")
        print(f"  Payment methods, missing orders:  {mp['payment_missing']}")
        print(f"  Store, reported: {mp['store_seen']}  missing: {mp['store_missing']}")
    print("Google Ads does not report order numbers through its API, so an order-by-order Ads match is not possible.")
    print(f"VERDICT: {res['verdict']['level'].upper()}")
    for r in res["verdict"]["reasons"]:
        print(" - " + r)


if __name__ == "__main__":
    main()
