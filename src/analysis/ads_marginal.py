"""Marginal profitability of Google Ads (Frank, Dec 25 2026: before any budget recommendation, investigate marginal
profit by campaign, product and customer segment; objective = ABSOLUTE contribution profit after ad spend).

Pure functions; scripts/ads_marginal.py feeds them live data. Everything here is OBSERVATIONAL: month-to-month
relations between spend and profit are confounded (season, prices, products, organic demand, tracking breaks), so
they bound the answer, they do not prove incrementality. Only a controlled test does that."""
import math
from statistics import median

PEAK_MONTHS = (11, 12)            # gift peak; excluded from slopes
BROKEN_TRACKING = ("2026-03", "2026-07", "2026-08", "2026-10", "2026-11")   # Ads-reported value unusable (CLAUDE.md)


def ols(xs: list, ys: list) -> dict:
    """Least-squares slope with its standard error. n<4 -> None."""
    n = len(xs)
    if n < 4:
        return {"n": n, "slope": None, "se": None}
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if not sxx:
        return {"n": n, "slope": None, "se": None}
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    a = my - b * mx
    resid = sum((y - a - b * x) ** 2 for x, y in zip(xs, ys))
    se = math.sqrt(resid / (n - 2) / sxx) if n > 2 else None
    return {"n": n, "slope": round(b, 3), "se": round(se, 3) if se is not None else None,
            "intercept": round(a, 2)}


def monthly_table(spend: dict, orders: list) -> list:
    """spend {YYYY-MM: $}; orders [{date, contribution, customer_new: bool, org_buyer: bool}] (non-canceled).
    -> rows per month: spend, orders, contribution, profit_after_ads, new/returning/org split."""
    rows = {}
    for o in orders:
        m = (o.get("date") or "")[:7]
        r = rows.setdefault(m, {"month": m, "orders": 0, "contribution": 0.0, "new": 0, "returning": 0, "org": 0,
                                "contribution_new": 0.0})
        r["orders"] += 1
        r["contribution"] += o.get("contribution") or 0
        if o.get("customer_new"):
            r["new"] += 1
            r["contribution_new"] += o.get("contribution") or 0
        else:
            r["returning"] += 1
        r["org"] += bool(o.get("org_buyer"))
    for m in set(spend) | set(rows):
        r = rows.setdefault(m, {"month": m, "orders": 0, "contribution": 0.0, "new": 0, "returning": 0, "org": 0,
                                "contribution_new": 0.0})
        r["spend"] = round(spend.get(m, 0.0), 2)
        r["contribution"] = round(r["contribution"], 2)
        r["contribution_new"] = round(r["contribution_new"], 2)
        r["profit_after_ads"] = round(r["contribution"] - r["spend"], 2)
    return sorted(rows.values(), key=lambda r: r["month"])


def marginal_estimates(table: list, current_month: str) -> dict:
    """Two observational estimates of 'extra contribution per extra ad dollar', both excluding Nov-Dec and the
    current (partial) month: (1) slope across months, (2) same month year over year (removes month-of-year season).
    Marginal profit per extra $1 = slope - 1 (the dollar itself)."""
    use = [r for r in table if int(r["month"][5:7]) not in PEAK_MONTHS and r["month"] != current_month
           and r.get("spend", 0) > 0]
    a = ols([r["spend"] for r in use], [r["contribution"] for r in use])
    by = {r["month"]: r for r in table}
    pairs = []
    for r in use:
        prev = by.get(f"{int(r['month'][:4]) - 1}-{r['month'][5:]}")
        if prev and prev.get("spend") and abs(r["spend"] - prev["spend"]) >= 100:
            pairs.append({"month": r["month"], "d_spend": round(r["spend"] - prev["spend"], 2),
                          "d_contribution": round(r["contribution"] - prev["contribution"], 2),
                          "ratio": round((r["contribution"] - prev["contribution"]) / (r["spend"] - prev["spend"]), 2) + 0.0})
    b = ols([p["d_spend"] for p in pairs], [p["d_contribution"] for p in pairs])
    return {"across_months": a, "year_over_year": b, "yoy_pairs": pairs,
            "yoy_median_ratio": median([p["ratio"] for p in pairs]) if pairs else None,
            "months_used": [r["month"] for r in use]}


def product_rows(ads_products: list, margin_of) -> list:
    """ads_products [{item_id, title, cost, conversions, value}] (Ads attribution); margin_of(item) -> kept share
    of revenue after all costs, or None. -> rows with attributed profit after ads. Attribution, not incrementality."""
    out = []
    for p in ads_products:
        m = margin_of(p)
        prof = round(p["value"] * m - p["cost"], 2) if m is not None else None
        out.append({**p, "margin": m, "attributed_profit_after_ads": prof,
                    "flag": ("spend, no sales" if p["cost"] >= 50 and p["conversions"] < 0.5 else
                             "loses money even on Ads' credit" if prof is not None and prof < 0 and p["cost"] >= 50
                             else "")})
    return sorted(out, key=lambda r: (r["attributed_profit_after_ads"] is None, r["attributed_profit_after_ads"] or 0))


def segments(orders: list) -> dict:
    """New vs returning vs organisation buyers: orders, contribution, average contribution per order, and how much
    later orders a first-time buyer brings within the data (repeat value per new customer)."""
    seg = {}
    for o in orders:
        for k in (["new"] if o.get("customer_new") else ["returning"]) + (["org"] if o.get("org_buyer") else []):
            s = seg.setdefault(k, {"orders": 0, "contribution": 0.0})
            s["orders"] += 1
            s["contribution"] += o.get("contribution") or 0
    for s in seg.values():
        s["contribution"] = round(s["contribution"], 2)
        s["per_order"] = round(s["contribution"] / s["orders"], 2) if s["orders"] else None
    firsts = {o["customer"] for o in orders if o.get("customer_new") and o.get("customer")}
    later = sum(o.get("contribution") or 0 for o in orders if not o.get("customer_new") and o.get("customer") in firsts)
    seg["repeat_value_per_new_customer"] = round(later / len(firsts), 2) if firsts else None
    return seg


def test_power(daily_orders: float, days: int, change_pct: float, orders_per_spend_elasticity: float) -> dict:
    """Can a test of this size tell anything? Expected order change vs the smallest change a 2-sigma Poisson test
    can see, comparing two windows of `days`."""
    base = daily_orders * days
    expected = base * change_pct / 100 * orders_per_spend_elasticity
    detectable = 2 * math.sqrt(2 * base) if base else None
    return {"baseline_orders": round(base, 1), "expected_change": round(expected, 1),
            "detectable_change": round(detectable, 1) if detectable else None,
            "powered": bool(detectable and abs(expected) >= detectable)}
