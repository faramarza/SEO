"""Data-health gate (Dec 24 2026, Frank approved): every money recommendation shows how far its inputs can be trusted,
and Governor refuses to advise when an input it depends on is broken or missing. Pure; web/app.py gathers the facts.

Levels: ok, warn (advice shown, marked low confidence), fail (no advice: "can't advise" with the reason), info."""
from datetime import date

ADS_TRACKING_MAX_DAYS = 14
AWIN_MAX_DAYS = 14
PROFIT_VIEW_MAX_DAYS = 8
MONEY_REPORT_MAX_DAYS = 2
ESTIMATED_COST_WARN = 0.10


def _age(iso, today: date):
    try:
        return (today - date.fromisoformat(str(iso)[:10])).days
    except (TypeError, ValueError):
        return None


def facts_from_files(data_dir) -> dict:
    """The same inputs web/app.py shows, read from data/ (so the advice log records what the page showed)."""
    import json
    from pathlib import Path

    def _j(name):
        try:
            return json.loads((Path(data_dir) / name).read_text())
        except (OSError, ValueError):
            return None
    mr = _j("money_report.json") or {}
    return {"ads_tracking": _j("ads_tracking.json"), "profit_view": _j("profit_view.json"),
            "merchant_status": _j("merchant_status.json"), "bing": _j("bing.json"),
            "awin_file_date": mr.get("awin_file_date"), "money_report_built": mr.get("built") or mr.get("generated_at")}


def checks(facts: dict, today: date) -> list:
    """facts: {ads_tracking: dict|None, awin_file_date, profit_view: dict|None, money_report_built}.
    -> [{key, name, level, text, affects}]"""
    out = []
    at = facts.get("ads_tracking")
    if not at:
        out.append({"key": "ads_tracking", "name": "Google Ads purchase tracking", "level": "fail", "affects": ["ads"],
                    "text": "Not checked yet. Run: runuser -u www-data -- venv/bin/python scripts/ads_tracking_check.py"})
    else:
        age = _age(at.get("built"), today)
        v = at.get("verdict") or {}
        lvl = v.get("level") or "fail"
        txt = "; ".join(v.get("reasons") or []) or "Purchase counting, values and tag coverage checked: no problem found."
        if age is None or age > ADS_TRACKING_MAX_DAYS:
            lvl = "fail" if lvl == "fail" else "warn"
            txt = f"Last checked {age if age is not None else '?'} days ago (re-run weekly; the Autopilot does). " + txt
        out.append({"key": "ads_tracking", "name": "Google Ads purchase tracking", "level": lvl, "text": txt,
                    "affects": ["ads"]})
    age = _age(facts.get("awin_file_date"), today)
    out.append({"key": "awin", "name": "Awin commissions (export)", "affects": ["ads", "profit"],
                "level": "warn" if age is None or age > AWIN_MAX_DAYS else "ok",
                "text": ("No Awin export uploaded: commissions are not taken off profit." if age is None else
                         f"Export is {age} days old" + (": newer affiliate orders have no commission taken off, so their "
                                                         "profit is overstated. Upload a fresh export on this page."
                                                         if age > AWIN_MAX_DAYS else "."))})
    pvw = facts.get("profit_view")
    if not pvw:
        out.append({"key": "profit_view", "name": "Measured margins (profit view)", "level": "fail",
                    "affects": ["ads", "profit"], "text": "Not built yet: break-even points are unknown."})
    else:
        age = _age(pvw.get("built"), today)
        n, est = pvw.get("orders") or 0, pvw.get("estimated_orders")
        lvl, txt = "ok", f"Built {age} days ago from {n} orders."
        if age is None or age > PROFIT_VIEW_MAX_DAYS:
            lvl, txt = "warn", f"Built {age} days ago: rebuild (the Autopilot does weekly)."
        if est is not None and n and est / n > ESTIMATED_COST_WARN:
            lvl = "warn"
            txt += (f" {est} of {n} orders ({est / n:.0%}) use estimated costs because no vendor price is on file "
                    "for some items: their margins are approximate.")
        out.append({"key": "profit_view", "name": "Measured margins (profit view)", "level": lvl, "text": txt,
                    "affects": ["ads", "profit"]})
    age = _age(facts.get("money_report_built"), today)
    out.append({"key": "money_report", "name": "Orders and ad spend (money report)", "affects": ["profit"],
                "level": "ok" if age is not None and age <= MONEY_REPORT_MAX_DAYS else "warn",
                "text": f"Built {age} days ago." if age is not None else "Not built yet."})
    ms = facts.get("merchant_status")
    if not ms or ms.get("status") == "blocked":
        out.append({"key": "merchant", "name": "Merchant Center product status", "level": "info", "affects": [],
                    "text": "BLOCKED: not connected yet (needs your Merchant Center ID and a read-only user added once)."})
    else:
        bad = len(ms.get("disapproved") or [])
        out.append({"key": "merchant", "name": "Merchant Center product status", "affects": [],
                    "level": "fail" if ms.get("status") == "error" else "warn" if bad else "ok",
                    "text": ms.get("reason") if ms.get("status") == "error" else
                    f"{ms.get('products')} products checked {ms.get('built', '')[:10]}: {bad} refused by Google, "
                    f"{len(ms.get('demoted') or [])} demoted."})
    bg = facts.get("bing")
    if not bg or bg.get("status") == "blocked":
        out.append({"key": "bing", "name": "Bing search (ChatGPT leans on it)", "level": "info", "affects": [],
                    "text": "BLOCKED: not connected yet (needs a free Bing Webmaster Tools API key once)."})
    else:
        out.append({"key": "bing", "name": "Bing search (ChatGPT leans on it)", "affects": [],
                    "level": "fail" if bg.get("status") == "error" else "ok",
                    "text": bg.get("reason") if bg.get("status") == "error" else
                    f"{bg.get('in_index')} pages in Bing's index; {bg.get('clicks')} clicks / {bg.get('impressions')} "
                    f"impressions (checked {bg.get('built', '')[:10]})."})
    out.append({"key": "ga4", "name": "GA4", "level": "info", "affects": [],
                "text": "Not used for money decisions (broken Oct 26-Dec 10 2026, plus fake hits). Magento orders are the yardstick."})
    return out


def gate_budget(budget: dict, health: list) -> dict:
    """Apply the gate to the ads budget card: a failed input it depends on -> "can't advise"; a warning -> the
    suggestion stays, marked low confidence with the reason."""
    if not budget:
        return budget
    deps = [h for h in health if "ads" in h.get("affects", [])]
    fails = [h for h in deps if h["level"] == "fail"]
    warns = [h for h in deps if h["level"] == "warn"]
    rows = []
    for c in budget.get("campaigns") or []:
        c = dict(c)
        if fails:
            c["suggested"] = c.get("action")
            c["action"] = "can't advise"
            c["why"] = "Input broken or missing: " + "; ".join(f"{h['name']}: {h['text']}" for h in fails)
            c["confidence"] = "none"
        elif warns:
            c["why"] = (c.get("why") or "") + ". LOW CONFIDENCE: " + "; ".join(h["name"] for h in warns)
            c["confidence"] = "low"
        else:
            c["confidence"] = "normal"
        rows.append(c)
    return {**budget, "campaigns": rows, "gated": bool(fails)}
