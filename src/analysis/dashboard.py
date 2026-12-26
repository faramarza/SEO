"""Dashboard numbers (page /business; docs/adr/0011). Pure functions over Magento order profit, Google Ads spend and Search Console
rows. Magento is the source of truth for orders and profit; GA4 is never read here."""
from __future__ import annotations

from datetime import date, timedelta


def week_start(d: str) -> str:
    """Monday of the ISO week holding YYYY-MM-DD."""
    x = date.fromisoformat(d[:10])
    return (x - timedelta(days=x.weekday())).isoformat()


def weekly_table(orders: list, spend_by_week: dict) -> list:
    """orders [{date, contribution, org_buyer}] (non-canceled); spend_by_week {Monday: $}.
    -> [{week, orders, contribution, spend, profit_after_ads, org}] sorted by week."""
    rows = {}
    for o in orders:
        w = week_start(o["date"])
        r = rows.setdefault(w, {"week": w, "orders": 0, "contribution": 0.0, "org": 0})
        r["orders"] += 1
        r["contribution"] += o.get("contribution") or 0
        r["org"] += bool(o.get("org_buyer"))
    for w in set(spend_by_week) | set(rows):
        r = rows.setdefault(w, {"week": w, "orders": 0, "contribution": 0.0, "org": 0})
        r["spend"] = round(spend_by_week.get(w, 0.0), 2)
        r["contribution"] = round(r["contribution"], 2)
        r["profit_after_ads"] = round(r["contribution"] - r["spend"], 2)
    return sorted(rows.values(), key=lambda r: r["week"])


def monthly_by_line(orders: list, line_of) -> dict:
    """{month: {line: contribution}}; an order's contribution is split across its lines by revenue share
    (same rule as profit_view.pareto). Contribution is BEFORE ads."""
    out = {}
    for o in orders:
        if o.get("basis") in ("canceled", "refunded"):
            continue
        lines = o.get("lines") or []
        tot = sum(l["revenue"] for l in lines) or 1.0
        m = out.setdefault(o["date"][:7], {})
        for l in lines:
            ln = line_of(l.get("name"))
            m[ln] = round(m.get(ln, 0.0) + (o.get("contribution") or 0) * l["revenue"] / tot, 2)
    return out


def _sum(rows, key):
    return round(sum(r.get(key) or 0 for r in rows), 2)


def tiles(weekly: list, today: date) -> dict:
    """Last COMPLETE week and the last 4 complete weeks, each against the same weeks one year earlier (364 days,
    so weekdays line up), plus the week so far. A week with no row counts as zero."""
    by = {r["week"]: r for r in weekly}
    this_monday = today - timedelta(days=today.weekday())
    last = [(this_monday - timedelta(days=7 * i)).isoformat() for i in range(1, 5)]   # newest first

    def pick(weeks, shift=0):
        return [by.get((date.fromisoformat(w) - timedelta(days=shift)).isoformat(), {}) for w in weeks]

    def block(weeks):
        now, ly = pick(weeks), pick(weeks, 364)
        return {"from": weeks[-1], "to": (date.fromisoformat(weeks[0]) + timedelta(days=6)).isoformat(),
                **{k: _sum(now, k) for k in ("orders", "profit_after_ads", "spend", "contribution", "org")},
                "last_year": {k: _sum(ly, k) for k in ("orders", "profit_after_ads", "spend", "contribution", "org")},
                "last_year_has_data": any(ly)}
    cur = by.get(this_monday.isoformat(), {})
    return {"last_week": block(last[:1]), "last_4_weeks": block(last),
            "week_so_far": {"from": this_monday.isoformat(), "days": today.weekday() + 1,
                            "orders": cur.get("orders", 0), "profit_after_ads": cur.get("profit_after_ads", 0),
                            "spend": cur.get("spend", 0)}}


def yoy_weeks(weekly: list, today: date, n: int = 26) -> list:
    """Last n complete weeks with the same week one year earlier, for the this-year vs last-year chart."""
    by = {r["week"]: r for r in weekly}
    this_monday = today - timedelta(days=today.weekday())
    out = []
    for i in range(n, 0, -1):
        w = this_monday - timedelta(days=7 * i)
        a, b = by.get(w.isoformat(), {}), by.get((w - timedelta(days=364)).isoformat(), {})
        out.append({"week": w.isoformat(), "profit_after_ads": a.get("profit_after_ads", 0),
                    "orders": a.get("orders", 0), "ly_profit_after_ads": b.get("profit_after_ads"),
                    "ly_orders": b.get("orders")})
    return out


def weekly_positions(rows: list) -> list:
    """rows [{date, impressions, position}] for one search query (Search Console, by day) ->
    [{week, position, impressions}]: impression-weighted average position per week."""
    acc = {}
    for r in rows:
        if not r.get("impressions"):
            continue
        a = acc.setdefault(week_start(r["date"]), [0.0, 0])
        a[0] += r["position"] * r["impressions"]
        a[1] += r["impressions"]
    return [{"week": w, "position": round(s / n, 1), "impressions": n} for w, (s, n) in sorted(acc.items())]


def changes_for(changes: list, query: str, page: str) -> list:
    """Governor changes whose queries include this search or whose pages include this page."""
    q, p = (query or "").lower(), (page or "").lower()
    out = []
    for c in changes or []:
        qs = [str(x).lower() for x in c.get("queries") or []]
        ps = [str(x).lower() for x in c.get("pages") or []]
        if q in qs or (p and any(p in x for x in ps)):
            out.append({"date": c.get("date"), "change": str(c.get("change") or c.get("type") or "")[:120],
                        "undone": bool(c.get("undone"))})
    return out
