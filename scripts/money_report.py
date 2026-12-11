#!/usr/bin/env python3
"""Build the weekly money report (Governor page "Money This Week").

    /var/www/seo/venv/bin/python scripts/money_report.py        (builds and saves it)

Runs every Monday from cron; the page also has a "Rebuild now" button.
Read-only everywhere: Magento orders, GA4 sources, Google Ads spend (last 7 days),
the latest Awin export uploaded on the page. Saves data/money_report.json.
"""
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv, line_of  # noqa: E402

_load_dotenv()

from scripts.order_profit import fetch_orders, load_awin  # noqa: E402
from src.analysis import money_report as mr  # noqa: E402
from src.analysis.order_profit import order_profit, summarize  # noqa: E402

MONEY_DIR = ROOT / "data" / "money"
REPORT = ROOT / "data" / "money_report.json"
AWIN_FILE = MONEY_DIR / "awin_latest.csv"


def ad_spend(cfg, days=7):
    """(spend $, reason if unavailable) from the Google Ads API, read-only."""
    ads = cfg.get("data_sources", {}).get("google_ads", {})
    if not ads.get("customer_id"):
        return None, "Google Ads not configured"
    try:
        from src.data_sources.google_ads_client import GoogleAdsClient
        p = Path(ads.get("config_path", "google-ads.yaml"))
        c = GoogleAdsClient(credentials_path=str(p if p.is_absolute() else ROOT / p),
                            customer_id=ads.get("customer_id"),
                            login_customer_id=ads.get("login_customer_id"),
                            brand_terms=ads.get("brand_terms", []))
        camps = c.fetch_campaign_summary(days=days)
        if not camps:
            return None, c._last_error or "no campaign data"
        return sum(x.cost for x in camps.values()), None
    except Exception as e:
        return None, str(e)


def _ads_client(cfg):
    ads = cfg.get("data_sources", {}).get("google_ads", {})
    from src.data_sources.google_ads_client import GoogleAdsClient
    p = Path(ads.get("config_path", "google-ads.yaml"))
    c = GoogleAdsClient(credentials_path=str(p if p.is_absolute() else ROOT / p), customer_id=ads.get("customer_id"),
                        login_customer_id=ads.get("login_customer_id"), brand_terms=ads.get("brand_terms", []))
    if not ads.get("customer_id") or not c._init_client():
        raise RuntimeError(getattr(c, "_last_error", "") or "Google Ads not configured")
    return c


def ads_by_month(cfg, today, months=13):
    """{YYYY-MM: {cost, value}} and the last 7 days' {cost, conversions}, from the Ads API (read-only)."""
    c = _ads_client(cfg)
    svc = c._client.get_service("GoogleAdsService")
    start = date(today.year - 1, today.month, 1).isoformat()
    out = {}
    for r in svc.search(customer_id=c.customer_id, query=f"""
            SELECT segments.month, metrics.cost_micros, metrics.conversions_value FROM customer
            WHERE segments.date BETWEEN '{start}' AND '{today.isoformat()}'"""):
        m = r.segments.month[:7]
        x = out.setdefault(m, {"cost": 0.0, "value": 0.0})
        x["cost"] += r.metrics.cost_micros / 1e6
        x["value"] += r.metrics.conversions_value
    week = {"cost": 0.0, "conversions": 0.0}
    for r in svc.search(customer_id=c.customer_id, query=f"""
            SELECT metrics.cost_micros, metrics.conversions FROM customer
            WHERE segments.date BETWEEN '{(today - timedelta(days=7)).isoformat()}' AND '{today.isoformat()}'"""):
        week["cost"] += r.metrics.cost_micros / 1e6
        week["conversions"] += r.metrics.conversions
    return out, week


def orders_by_month(mc, today):
    from scripts.sales_by_line import fetch_items
    items, _ = fetch_items(mc, date(today.year - 1, today.month, 1).isoformat(),
                           (today + timedelta(days=1)).isoformat(), max_orders=100000)
    m = {}
    for it in items:
        x = m.setdefault(it["month"], {"ids": set(), "revenue": 0.0})
        x["ids"].add(it["order_id"])
        x["revenue"] += it["revenue"]
    return {k: {"orders": len(v["ids"]), "revenue": v["revenue"]} for k, v in m.items()}


def ga4_vs_gsc(cfg, today):
    """(GA4 organic sessions, Search Console clicks) for the same 7 days, ending 3 days ago."""
    end, start = today - timedelta(days=3), today - timedelta(days=9)
    from google.analytics.data_v1beta import BetaAnalyticsDataClient
    from google.analytics.data_v1beta.types import (DateRange, Dimension, Filter, FilterExpression, Metric,
                                                    RunReportRequest)
    from google.oauth2 import service_account
    g = cfg.get("data_sources", {}).get("ga4", {})
    creds = service_account.Credentials.from_service_account_file(
        g.get("credentials_path"), scopes=["https://www.googleapis.com/auth/analytics.readonly"])
    rep = BetaAnalyticsDataClient(credentials=creds).run_report(RunReportRequest(
        property=f"properties/{g.get('property_id')}",
        date_ranges=[DateRange(start_date=start.isoformat(), end_date=end.isoformat())],
        dimensions=[Dimension(name="sessionDefaultChannelGroup")], metrics=[Metric(name="sessions")],
        dimension_filter=FilterExpression(filter=Filter(field_name="sessionDefaultChannelGroup",
                                                        string_filter=Filter.StringFilter(value="Organic Search")))))
    ga = sum(int(r.metric_values[0].value) for r in rep.rows)
    from src.data_sources.gsc_client import GSCClient
    s = cfg.get("data_sources", {}).get("gsc", {})
    cl = GSCClient(site_url=s.get("property_url", ""), credentials_path=s.get("credentials_path"))
    rows = cl._query_all_rows(cl._get_service(), {"startDate": start.isoformat(), "endDate": end.isoformat(),
                                                  "dimensions": ["date"]})
    return ga, int(sum(r.get("clicks", 0) for r in rows))


def order_statuses(mc, numbers):
    out = {}
    for n in numbers:
        q = ("/orders?searchCriteria[filterGroups][0][filters][0][field]=increment_id"
             f"&searchCriteria[filterGroups][0][filters][0][value]={quote(str(n))}"
             "&searchCriteria[pageSize]=1&fields=items[increment_id,status]")
        try:
            for o in (mc._req("GET", q) or {}).get("items") or []:
                out[str(o.get("increment_id"))] = o.get("status") or ""
        except Exception:
            pass
    return out


def last_stock_updates():
    d = ROOT / "data" / "stock_updates"
    last = {"Guidecraft stock": None, "Whitney Brothers stock": None, "Carpets for Kids stock": None}
    names = {"guidecraft": "Guidecraft stock", "whitney": "Whitney Brothers stock", "carpets": "Carpets for Kids stock"}
    for p in d.glob("*.json") if d.exists() else []:
        try:
            x = json.loads(p.read_text())
        except Exception:
            continue
        if x.get("status") == "applied" and x.get("vendor") in names:
            k = names[x["vendor"]]
            if not last[k] or x["applied"] > last[k]:
                last[k] = x["applied"]
    return last


def build(today=None):
    today = today or date.today()
    cfg = json.loads((ROOT / "config" / "defaults.json").read_text())
    try:
        carpets = json.loads((ROOT / "data" / "product_margins.json").read_text())["lines"]["carpets"]["skus"]
    except Exception:
        carpets = {}
    awin_rows = mr.load_awin_rows(AWIN_FILE) if AWIN_FILE.exists() else []
    commissions = load_awin(AWIN_FILE) if AWIN_FILE.exists() else {}
    from src.data_sources.magento_client import MagentoClient
    mc = MagentoClient()
    if not mc.configured:
        raise RuntimeError("Magento not configured")
    start = today - timedelta(days=14)
    orders = fetch_orders(mc, start.isoformat(), (today + timedelta(days=1)).isoformat())
    results = [dict(order_profit(o, cfg, carpets, commissions), date=o["date"], items=o["items"]) for o in orders]
    this, prev = mr.week_split(results, today)
    notes = []
    try:
        from scripts.sales_source import ga4_sources, label
        sources = {k: label(v) for k, v in ga4_sources(today - timedelta(days=7), today).items()}
    except Exception as e:
        sources, _ = {}, notes.append(f"GA4 sources unavailable: {e}")
    spend, why = ad_spend(cfg, 7)
    if spend is None:
        notes.append(f"Google Ads spend unavailable: {why}")
    if not awin_rows:
        notes.append("No Awin export uploaded yet: commissions are not subtracted and the approval list is empty.")
    live = [r for r in this if r["basis"] != "canceled"]
    by_line = summarize(live, lambda r: "Refunded" if r["basis"] == "refunded" else
                        (line_of(max(r["items"], key=lambda i: i["revenue"])["name"]) if r["items"] else "Other"))
    pending = [r for r in awin_rows if (r.get("commission_status") or "").strip() == "0"]
    statuses = order_statuses(mc, sorted({(r.get("extra") or "").strip() for r in pending}))
    plan_file = ROOT / "data" / "product_demand_plan.json"
    plan_date = None
    if plan_file.exists():
        try:
            plan_date = json.loads(plan_file.read_text()).get("generated", "")[:10]
        except Exception:
            pass
    monthly, alarms = [], []
    try:
        from src.analysis.ads_vs_orders import monthly_table, tracking_alarms
        ads_m, week_ads = ads_by_month(cfg, today)
        monthly = monthly_table(ads_m, orders_by_month(mc, today))
        try:
            ga, gsc = ga4_vs_gsc(cfg, today)
        except Exception as e:
            ga, gsc = None, None
            notes.append(f"GA4 vs Search Console check unavailable: {e}")
        alarms = tracking_alarms(len(live), week_ads["cost"], week_ads["conversions"], ga, gsc)
        if alarms:
            try:
                from scripts.scheduled_checks import notify
                notify("tracking_alarm", today.isoformat(), "Tracking problem: " + " ".join(alarms), severity="warning")
            except Exception:
                pass
    except Exception as e:
        notes.append(f"Monthly ads vs orders unavailable: {e}")
    report = {
        "monthly": monthly,
        "tracking_alarms": alarms,
        "built": datetime.now().isoformat(timespec="minutes"),
        "week": [(today - timedelta(days=7)).isoformat(), today.isoformat()],
        "this_week": mr.totals(this), "last_week": mr.totals(prev),
        "by_line": [{"line": k, "orders": n, "revenue": rv, "profit": c, "margin_pct": m}
                    for k, n, rv, c, m in by_line],
        "ads": mr.ads_line(this, sources, spend),
        "awin": mr.awin_due(awin_rows, statuses, today),
        "awin_file_date": datetime.fromtimestamp(AWIN_FILE.stat().st_mtime).date().isoformat() if AWIN_FILE.exists() else None,
        "stale": mr.stale({**last_stock_updates(),
                           "Awin export": datetime.fromtimestamp(AWIN_FILE.stat().st_mtime).date().isoformat()
                           if AWIN_FILE.exists() else None,
                           "Demand plan (Start Here)": plan_date}, today,
                          max_days=7) ,
        "notes": notes,
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=1))
    return report


if __name__ == "__main__":
    r = build()
    t = r["this_week"]
    print(f"Money report built: {t['orders']} orders, ${t['revenue']:,.2f} paid, ${t['profit']:,.2f} profit before ads.")
    for n in r["notes"]:
        print("  note:", n)
