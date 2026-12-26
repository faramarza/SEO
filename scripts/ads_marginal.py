#!/usr/bin/env python3
"""READ-ONLY investigation before any Google Ads budget recommendation (Frank, Dec 25 2026).

    cd /var/www/seo && runuser -u www-data -- venv/bin/python scripts/ads_marginal.py

Answers, with the limits of each answer printed next to it:
  1. Is the contribution margin right? (name-train orders by letter count vs Frank's $5-9; cost basis mix)
  2. Month by month since Dec 2024: ad spend, Magento orders, contribution, profit after ads, new vs returning
     vs school/business buyers; same month last year (season)
  3. Marginal: extra contribution per extra ad dollar (across months, and same-month year over year), overall and
     for name trains (Ads product-level spend), excluding Nov-Dec
  4. By campaign (90 days) and by product (12 months): Ads-attributed profit after ad spend, money-losing products
  5. Conversion lag (how long after the click Ads records the purchase)
  6. What a 14-day +-25% test on Name Trains would cost, and whether it could detect anything
Writes data/ads_marginal.json. Changes nothing anywhere."""
import collections
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv, line_of  # noqa: E402

_load_dotenv()
from scripts.money_report import _ads_client  # noqa: E402
from scripts.order_profit import fetch_orders, load_awin  # noqa: E402
from src.analysis import ads_marginal as am  # noqa: E402
from src.analysis import profit_view as pv  # noqa: E402
from src.analysis.order_profit import order_profit  # noqa: E402

OUT = ROOT / "data" / "ads_marginal.json"
START = date(2024, 12, 1)


def q(svc, cid, query):
    return list(svc.search(customer_id=cid, query=query))


def main():
    cfg = json.loads((ROOT / "config" / "defaults.json").read_text())
    today = date.today()
    res = {"built": today.isoformat(), "errors": [], "limits": []}
    try:
        carpets = json.loads((ROOT / "data" / "product_margins.json").read_text())["lines"]["carpets"]["skus"]
    except Exception:
        carpets = {}
        res["limits"].append("No Carpets for Kids price data: rugs use the line margin.")
    awin = ROOT / "data" / "money" / "awin_latest.csv"
    commissions = load_awin(awin) if awin.exists() else {}
    from src.data_sources.magento_client import MagentoClient
    mc = MagentoClient()
    raw = [o for o in fetch_orders(mc, START.isoformat(), (today + timedelta(days=1)).isoformat())
           if (o["status"] or "").lower() != "canceled"]
    raw.sort(key=lambda o: o.get("created_at") or o["date"])
    seen, orders = set(), []
    for o in raw:
        r = order_profit(o, cfg, carpets, commissions)
        cust = o.get("customer") or ""
        orders.append({**r, "date": o["date"], "customer": cust, "org_buyer": o.get("org_buyer"),
                       "customer_new": bool(cust) and cust not in seen, "items": o["items"]})
        if cust:
            seen.add(cust)
    res["limits"].append(f"'New customer' = first order since {START} (earlier history not read), so Dec 2024-Feb "
                         "2025 overstate new customers.")
    res["limits"].append("Awin commissions only for orders in the uploaded Awin export; older ones are not subtracted.")

    # 1. margin check: name-train-only orders by letter count
    by_letters = collections.defaultdict(list)
    for o in orders:
        names = [i["name"] for i in o["items"]]
        if names and all(line_of(n) == "Name trains" for n in names) and len(names) == 1 and o.get("basis") != "refunded":
            m = re.search(r"(\d+)\s*Letter", names[0], re.I)
            if m:
                by_letters[int(m.group(1))].append(o["contribution"])
    res["margin_check"] = {k: {"orders": len(v), "median_contribution": round(sorted(v)[len(v) // 2], 2)}
                           for k, v in sorted(by_letters.items()) if v}
    bases = collections.Counter(o.get("basis") for o in orders)
    res["cost_basis"] = dict(bases)
    pareto = pv.pareto([o for o in orders if o["date"] >= (today - timedelta(days=365)).isoformat()], line_of)
    line_margin = {b["line"]: round(b["contribution"] / b["revenue"], 3) for b in pareto["by_line"] if b["revenue"]}
    res["line_margins_12m"] = line_margin
    sku_margin = {str(p["sku"]).lower(): (p["contribution"] / p["revenue"]) for p in pareto["products"] if p["revenue"]}

    c = _ads_client(cfg)
    svc, cid = c._client.get_service("GoogleAdsService"), c.customer_id
    # Spend per campaign per month: the account also holds OTHER businesses' campaigns (first run, Dec 25 2026:
    # Varagh, patio furniture, dentist...). Only campaigns whose name matches config ads_scope count as ours.
    import re as _re
    ours = _re.compile((cfg.get("ads_scope") or {}).get("our_campaigns_regex") or
                       r"name.?train|montessori|carpet|rug|alphabet|storybook|stool|guidecraft|toy|smart shop|"
                       r"shopping|pmax|catch all|lk \||retargeting|sales-display|np search|campaign #1", _re.I)
    spend, other_spend = collections.defaultdict(float), collections.defaultdict(lambda: collections.defaultdict(float))
    try:
        for r in q(svc, cid, f"SELECT campaign.name, segments.month, metrics.cost_micros FROM campaign "
                             f"WHERE segments.date BETWEEN '{START}' AND '{today}'"):
            cost = r.metrics.cost_micros / 1e6
            if ours.search(r.campaign.name):
                spend[r.segments.month[:7]] += cost
            elif cost:
                other_spend[r.campaign.name][r.segments.month[:7]] += cost
    except Exception as e:
        res["errors"].append(f"monthly spend: {str(e)[:200]}")
    res["other_business_spend"] = {k: {m: round(v, 2) for m, v in sorted(d.items())} for k, d in other_spend.items()}

    # Week by week (feeds the Dashboard): same campaign filter as the monthly spend.
    from src.analysis import dashboard as dash
    wspend = collections.defaultdict(float)
    try:
        for r in q(svc, cid, f"SELECT campaign.name, segments.week, metrics.cost_micros FROM campaign "
                             f"WHERE segments.date BETWEEN '{START}' AND '{today}'"):
            if ours.search(r.campaign.name):
                wspend[r.segments.week[:10]] += r.metrics.cost_micros / 1e6
    except Exception as e:
        res["errors"].append(f"weekly spend: {str(e)[:200]}")
    res["weekly"] = dash.weekly_table(orders, dict(wspend))
    res["monthly_by_line"] = dash.monthly_by_line(orders, line_of)

    # 2. monthly table + season
    table = am.monthly_table(dict(spend), orders)
    res["monthly"] = table
    res["marginal_all"] = am.marginal_estimates(table, today.isoformat()[:7])

    # 3/4. product-level Ads spend (12 months, and by month for the name-train line)
    prod, line_spend = {}, collections.defaultdict(lambda: collections.defaultdict(float))
    try:
        for r in q(svc, cid, f"""SELECT segments.month, segments.product_item_id, segments.product_title,
                   metrics.cost_micros, metrics.conversions, metrics.conversions_value FROM shopping_performance_view
                   WHERE segments.date BETWEEN '{START}' AND '{today}'"""):
            t = r.segments.product_title or ""
            line_spend[line_of(t)][r.segments.month[:7]] += r.metrics.cost_micros / 1e6
            if r.segments.month[:7] >= (today - timedelta(days=365)).isoformat()[:7]:
                p = prod.setdefault(r.segments.product_item_id, {"item_id": r.segments.product_item_id, "title": t[:80],
                                                                 "cost": 0.0, "conversions": 0.0, "value": 0.0})
                p["cost"] += r.metrics.cost_micros / 1e6
                p["conversions"] += r.metrics.conversions
                p["value"] += r.metrics.conversions_value
    except Exception as e:
        res["errors"].append(f"product spend: {str(e)[:200]}")
    for p in prod.values():
        for k in ("cost", "conversions", "value"):
            p[k] = round(p[k], 2)

    def margin_of(p):
        return sku_margin.get(str(p["item_id"]).lower(), line_margin.get(line_of(p["title"])))
    res["products"] = am.product_rows(list(prod.values()), margin_of)
    res["limits"].append("Product and campaign profit use ADS-ATTRIBUTED sales (who Ads gives credit to), not "
                         "incremental sales: some of those buyers would have bought anyway, others are missed.")
    nt_orders = [{**o, "contribution": sum(o["contribution"] * (l["revenue"] / (sum(x["revenue"] for x in o["lines"]) or 1))
                                           for l in o["lines"] if line_of(l["name"]) == "Name trains")}
                 for o in orders if any(line_of(l["name"]) == "Name trains" for l in o.get("lines") or [])]
    nt_table = am.monthly_table(dict(line_spend.get("Name trains", {})), nt_orders)
    res["name_trains_monthly"] = nt_table
    other_orders = [{**o, "contribution": o["contribution"] - x["contribution"]} for o, x in
                    zip([o for o in orders if any(line_of(l["name"]) == "Name trains" for l in o.get("lines") or [])],
                        nt_orders)] + [o for o in orders if not any(line_of(l["name"]) == "Name trains"
                                                                       for l in o.get("lines") or [])]
    other_line_spend = collections.defaultdict(float)
    for ln, by_m in line_spend.items():
        if ln != "Name trains":
            for m, v in by_m.items():
                other_line_spend[m] += v
    res["marginal_other_products"] = am.marginal_estimates(am.monthly_table(dict(other_line_spend), other_orders),
                                                           today.isoformat()[:7])
    last12 = [o for o in orders if o["date"] >= (today - timedelta(days=365)).isoformat()]
    res["segments_12m"] = am.segments(last12)
    res["marginal_name_trains"] = am.marginal_estimates(nt_table, today.isoformat()[:7])

    # campaigns, 90 days
    s90 = (today - timedelta(days=90)).isoformat()
    camps = {}
    try:
        for r in q(svc, cid, f"""SELECT campaign.name, campaign_budget.amount_micros, metrics.cost_micros,
                   metrics.conversions, metrics.conversions_value FROM campaign
                   WHERE segments.date BETWEEN '{s90}' AND '{today}'"""):
            x = camps.setdefault(r.campaign.name, {"campaign": r.campaign.name, "budget": r.campaign_budget.amount_micros / 1e6,
                                                   "cost": 0.0, "conversions": 0.0, "value": 0.0})
            x["cost"] += r.metrics.cost_micros / 1e6
            x["conversions"] += r.metrics.conversions
            x["value"] += r.metrics.conversions_value
    except Exception as e:
        res["errors"].append(f"campaigns: {str(e)[:200]}")
    for x in camps.values():
        line = next((ln for key, ln in pv.LINE_OF_CAMPAIGN if key in x["campaign"].lower()), None)
        m = line_margin.get(pv.PARETO_LINE.get(line or "", ""))
        x.update(cost=round(x["cost"], 2), value=round(x["value"], 2), conversions=round(x["conversions"], 1),
                 margin=m, attributed_profit_after_ads=round(x["value"] * m - x["cost"], 2) if m else None,
                 roas=round(x["value"] / x["cost"], 2) if x["cost"] else None)
    res["campaigns_90d"] = sorted(camps.values(), key=lambda x: -x["cost"])

    # 5. conversion lag
    lag = collections.defaultdict(float)
    try:
        for r in q(svc, cid, f"""SELECT segments.conversion_lag_bucket, metrics.conversions FROM campaign
                   WHERE segments.date BETWEEN '{s90}' AND '{today}'"""):
            lag[r.segments.conversion_lag_bucket.name] += r.metrics.conversions
    except Exception as e:
        res["errors"].append(f"conversion lag: {str(e)[:200]}")
    res["conversion_lag_90d"] = {k: round(v, 1) for k, v in sorted(lag.items())}

    # 6. test cost and power (Name Trains, non-peak 2026 months)
    ntc = next((x for x in res["campaigns_90d"] if "name train" in x["campaign"].lower()), None)
    calm = [r for r in nt_table if r["month"].startswith("2026") and int(r["month"][5:]) <= 10]
    daily_orders = (sum(r["orders"] for r in calm) / (len(calm) * 30.4)) if calm else 0
    res["test"] = {"daily_orders_name_trains_2026_jan_oct": round(daily_orders, 2),
                   "budget_now": ntc["budget"] if ntc else None,
                   "spend_change_14d_at_25pct": round(0.25 * (ntc["cost"] / 90) * 14, 2) if ntc else None,
                   "power_if_orders_move_half_as_much_as_spend": am.test_power(daily_orders, 14, 25, 0.5),
                   "power_if_orders_move_as_much_as_spend": am.test_power(daily_orders, 14, 25, 1.0),
                   "power_28_days_full_elasticity": am.test_power(daily_orders, 28, 25, 1.0)}
    res["limits"].append("Month-to-month relations are observational (season, products, prices, organic demand and "
                         "tracking breaks move together with spend): they bound the answer, only a test proves it.")
    OUT.write_text(json.dumps(res, indent=1, default=str))
    report(res)


def report(r):
    print("=== 1. Margin check: name-train-only orders, contribution by letter count (Frank: about $5-9) ===")
    for k, v in r["margin_check"].items():
        print(f"  {k} letters: {v['orders']} orders, median ${v['median_contribution']}")
    print(f"  Cost basis of all orders: {r['cost_basis']}")
    print(f"  Kept share by line, last 12 months: {r['line_margins_12m']}")
    print("=== 2. Month by month (spend = all Google Ads; contribution before ads; P/A = profit after ads) ===")
    print("  month    spend   orders  new  ret  org  contribution   P/A")
    for x in r["monthly"]:
        print(f"  {x['month']}  {x['spend']:7.0f}  {x['orders']:5d}  {x['new']:4d} {x['returning']:4d} {x['org']:4d}"
              f"  {x['contribution']:10.0f}  {x['profit_after_ads']:7.0f}")
    if r.get("other_business_spend"):
        print("=== 0. Spend in this Ads account on campaigns that are NOT Alphabet Trains (left out of every number) ===")
        for k, d in r["other_business_spend"].items():
            print(f"  {k}: " + ", ".join(f"{m} ${v:.0f}" for m, v in d.items()))
    print("=== 2b. Customer segments, last 12 months ===")
    for k, v in (r.get("segments_12m") or {}).items():
        print(f"  {k}: {v}")
    for key, label in (("marginal_all", "ALL products"), ("marginal_name_trains", "NAME TRAINS (Ads spend on name-train products)"),
                       ("marginal_other_products", "EVERYTHING EXCEPT NAME TRAINS (Ads spend on those products)")):
        m = r[key]
        a, b = m["across_months"], m["year_over_year"]
        print(f"=== 3. Marginal, {label}, Nov-Dec and the current month excluded ===")
        print(f"  Across {a['n']} months: each extra ad $1 went with ${a['slope']} more contribution (+- {a['se']})"
              + (f" -> marginal profit per extra $1: ${a['slope'] - 1:.2f}" if a["slope"] is not None else ""))
        print(f"  Same month vs last year, {b['n']} pairs: slope ${b['slope']} (+- {b['se']}); median ratio "
              f"{m['yoy_median_ratio']}")
        for p in m["yoy_pairs"]:
            print(f"    {p['month']}: spend {p['d_spend']:+.0f}, contribution {p['d_contribution']:+.0f} (ratio {p['ratio']})")
    print("=== 4a. Campaigns, last 90 days (Ads-attributed) ===")
    for x in r["campaigns_90d"]:
        print(f"  {x['campaign']}: spend ${x['cost']}, ROAS {x['roas']}, margin {x['margin']}, "
              f"attributed profit after ads ${x['attributed_profit_after_ads']}")
    print("=== 4b. Products, 12 months (Ads-attributed): worst 15 ===")
    for p in r["products"][:15]:
        print(f"  {p['item_id']} {p['title'][:50]}: spend ${p['cost']}, conv {p['conversions']}, value ${p['value']}, "
              f"profit after ads ${p['attributed_profit_after_ads']} {p['flag']}")
    print("=== 5. Conversion lag (last 90 days, conversions by days after the click) ===")
    print("  " + ", ".join(f"{k}: {v}" for k, v in r["conversion_lag_90d"].items()))
    print("=== 6. Name Trains test, size and power ===")
    for k, v in r["test"].items():
        print(f"  {k}: {v}")
    print("=== Limits ===")
    for x in r["limits"]:
        print("  - " + x)
    for e in r["errors"]:
        print("  ERROR " + e)


if __name__ == "__main__":
    main()
