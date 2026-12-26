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


ADVICE_LOG = ROOT / "data" / "advice_log.json"
ADVICE_GRADES = ROOT / "data" / "advice_grades.json"
SPEND_TESTS = ROOT / "data" / "spend_tests.json"


def _j(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def campaign_spend_daily(cfg, start, end):
    """{campaign: {date: cost}} from the Ads API (read-only)."""
    from scripts.money_report import _ads_client
    c = _ads_client(cfg)
    svc = c._client.get_service("GoogleAdsService")
    out = {}
    for r in svc.search(customer_id=c.customer_id, query=f"""
            SELECT campaign.name, segments.date, metrics.cost_micros FROM campaign
            WHERE segments.date BETWEEN '{start}' AND '{end}'"""):
        out.setdefault(r.campaign.name, {})[r.segments.date] = r.metrics.cost_micros / 1e6
    return out


def _steps_4_to_6(cfg, today, mc, out, results, camps, notes):
    """Step 4 cross-checks on the ads card, step 5 advice log + grades, step 6 spend tests (Dec 24 2026)."""
    from src.analysis import advice_grades as ag
    from src.analysis import cross_checks as cc
    from src.analysis import spend_test as stt
    # 4. can the line's best products be bought?
    tops = {}
    for p in out["pareto"]["products"]:
        if (p.get("contribution") or 0) > 0 and len(tops.setdefault(p["line"], [])) < cc.TOP_N:
            tops[p["line"]].append(p)
    skus = [p["sku"] for v in tops.values() for p in v]
    avail = cc.line_availability([p for v in tops.values() for p in v], mc.products_status(skus), mc.get_stock(skus))
    out["availability"] = avail
    long_lead = (cfg.get("cross_checks") or {}).get("long_lead") or {}
    if out.get("budget"):
        out["budget"]["campaigns"] = [cc.check_ads_row(r, avail, long_lead, pv.PARETO_LINE)
                                      for r in out["budget"]["campaigns"]]
    # 5. log this week's advice, grade advice that is 28+ days old
    budgets = {c["campaign"]: c.get("budget") for c in camps}
    from src.analysis import data_health as dh
    facts = dh.facts_from_files(ROOT / "data")
    facts["profit_view"] = {"built": today.isoformat(), "orders": out.get("orders"),
                            "estimated_orders": out.get("estimated_orders")}
    shown = dh.gate_budget(out.get("budget") or {}, dh.checks(facts, today))   # what the page will show
    log = ag.log_advice(_j(ADVICE_LOG, []), shown.get("campaigns") or [], today)
    ADVICE_LOG.write_text(json.dumps(log, indent=1))
    grades = _j(ADVICE_GRADES, [])
    done = {(g["campaign"], g["date"]) for g in grades}
    due = [e for e in log if (e["campaign"], e["date"]) not in done
           and (today - date.fromisoformat(e["date"])).days >= ag.WAIT_DAYS]
    dl = pv.daily_line(results, line_of)
    spend = {}
    if due:
        first = min(date.fromisoformat(e["date"]) for e in due) - timedelta(days=ag.WAIT_DAYS)
        spend = campaign_spend_daily(cfg, first.isoformat(), today.isoformat())
    for e in due:
        d0 = date.fromisoformat(e["date"])
        b0, b1 = (d0 - timedelta(days=ag.WAIT_DAYS)).isoformat(), (d0 - timedelta(days=1)).isoformat()
        a0, a1 = d0.isoformat(), (d0 + timedelta(days=ag.WAIT_DAYS - 1)).isoformat()
        series = dl.get(pv.PARETO_LINE.get(e.get("line") or "", ""))
        sp = spend.get(e["campaign"], {})
        nb = na = None
        if series:
            nb = pv.window_sum(series, b0, b1, "profit") - pv.window_sum(sp, b0, b1)
            na = pv.window_sum(series, a0, a1, "profit") - pv.window_sum(sp, a0, a1)
        grades.append(ag.grade(e, budgets.get(e["campaign"]), nb, na))
    ADVICE_GRADES.write_text(json.dumps(grades, indent=1))
    out["advice"] = {"logged": len(log), "graded": grades[-20:], "track_record": ag.track_record(grades)}
    # 6. spend tests: confirm the budget change, judge finished tests
    tests = _j(SPEND_TESTS, [])
    if any(t.get("status") in ("planned", "running", "done") for t in tests):
        first = min(date.fromisoformat(t["baseline"][0]) for t in tests if t.get("status") in ("planned", "running"))
        spend = campaign_spend_daily(cfg, first.isoformat(), today.isoformat())
    for t in tests:
        if t.get("status") == "planned" and today.isoformat() >= t["test"][0]:
            now = budgets.get(t["campaign"])
            if now and abs(now - t["budget_test"]) <= 0.05 * t["budget_test"]:
                t["status"], t["confirmed_on"] = "running", today.isoformat()
                if today.isoformat() > t["test"][0]:   # seen late (weekly run): days before today may be old budget
                    t["test"] = [today.isoformat(), (today + timedelta(days=stt.DAYS - 1)).isoformat()]
                    t["note"] = "Budget change first seen " + today.isoformat() + ": the test window starts then."
            else:
                t["note"] = (f"Test was due to start {t['test'][0]} but the daily budget is still ${now}; set it to "
                             f"${t['budget_test']} in Google Ads (the test window moves only when you re-plan it).")
        if t.get("status") == "running" and today.isoformat() <= t["test"][1]:
            series = dl.get(pv.PARETO_LINE.get(t.get("line") or "", ""), {})
            br = stt.stop_check(t, {d: v["orders"] for d, v in series.items()},
                                {d: v["profit"] for d, v in series.items()}, spend.get(t["campaign"], {}), today)
            t.setdefault("checks", []).append(br or {"date": today.isoformat(), "why": []})
            last2 = t["checks"][-2:]
            if len(last2) == 2 and all(c["why"] for c in last2) and not t.get("stop_alerted"):
                t["stop_alerted"] = today.isoformat()
                try:
                    from scripts.scheduled_checks import notify
                    notify("spend_test_stop", t["campaign"] + today.isoformat(),
                           f"STOP RULE hit two weeks running for {t['campaign']}: {'; '.join(last2[-1]['why'])}. "
                           f"Agreed action: set the daily budget back to ${t['budget_before']} in Google Ads.",
                           severity="critical")
                except Exception as ex:
                    notes.append(f"spend-test stop bell failed: {ex}")
            now = budgets.get(t["campaign"])
            if not now or abs(now - t["budget_test"]) > 0.05 * t["budget_test"]:
                t["budget_changed_during_test"] = today.isoformat()
                t["note"] = (f"The daily budget is ${now} on {today}, not the test's ${t['budget_test']}: "
                             "the result will be marked unreliable.")
        if t.get("status") == "running" and today.isoformat() > t["test"][1]:
            series = dl.get(pv.PARETO_LINE.get(t.get("line") or "", ""), {})
            t["result"] = stt.evaluate(t, {d: v["orders"] for d, v in series.items()},
                                       {d: v["profit"] for d, v in series.items()}, spend.get(t["campaign"], {}))
            if t.get("budget_changed_during_test"):
                t["result"]["verdict"] = "UNRELIABLE (budget changed during the test): " + t["result"]["verdict"]
            t["status"] = "done"
            try:
                from scripts.scheduled_checks import notify
                notify("spend_test", t["campaign"] + t["test"][0],
                       f"Ad spend test finished for {t['campaign']}: {t['result']['verdict']}. Set the budget you "
                       "want in Google Ads (Governor never changes budgets).", severity="info")
            except Exception as ex:
                notes.append(f"spend-test bell failed: {ex}")
    for t in tests:
        if t.get("status") in ("planned", "running", "done"):
            series = dl.get(pv.PARETO_LINE.get(t.get("line") or "", ""), {})
            t["weekly"] = stt.weekly_series(t, {d: v["profit"] for d, v in series.items()}, spend.get(t["campaign"], {}),
                                            {d: v["orders"] for d, v in series.items()}, today)
    SPEND_TESTS.write_text(json.dumps(tests, indent=1))
    out["spend_tests"] = tests
    out["campaign_budgets"] = budgets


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
        from src.analysis.order_profit import UNPAID
        recent = [o for o in orders if s <= o["date"] <= e and (o["status"] or "").lower() not in ("canceled",) + UNPAID]
        margins = {k: v.get("margin") for k, v in ((cfg.get("paid_search") or {}).get("product_lines") or {}).items()}
        out["budget"] = pv.budget_card(camps, margins, sum(c["conversions"] for c in camps), len(recent),
                                       measured=pv.measured_margins(out["pareto"]), holiday=pv.holiday_window(s, e))
        out["budget"].update(window=[s, e], magento_orders=len(recent),
                             ads_conversions=round(sum(c["conversions"] for c in camps), 1))
    except Exception as ex:
        notes.append(f"Google Ads unavailable: {str(ex)[:200]}")
        camps = []
    try:
        _steps_4_to_6(cfg, today, mc, out, results, camps, notes)
    except Exception as ex:
        notes.append(f"Cross-checks / advice grading / spend tests failed: {str(ex)[:200]}")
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
