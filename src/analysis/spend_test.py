"""Step 6 (Dec 24 2026, Frank approved): test an ad budget change instead of reading a ratio.

Plan: the 14 days before the start are the baseline (budget as it is), then 14 days at the new budget. Frank changes
the budget in Google Ads; Governor confirms the change from the Ads API, then judges on Magento orders and line
profit minus that campaign's spend. Tests never start inside the gift peak (Nov 20-Jan 4): demand, shipping cutoffs
and the post-Christmas slump would be measured instead of the ads. Pure."""
import math
from datetime import date, timedelta

DAYS = 14
BLACKOUT = ((11, 20), (1, 4))


def in_blackout(d: date) -> bool:
    return (d.month, d.day) >= BLACKOUT[0] or (d.month, d.day) <= BLACKOUT[1]


def earliest_start(today: date) -> date:
    """First day whose 14-day baseline AND 14-day test both sit outside Nov 20-Jan 4: the baseline must be normal
    weeks too, or the test compares January with Christmas."""
    d = today
    while any(in_blackout(d + timedelta(days=k)) for k in range(-DAYS, DAYS)):
        d += timedelta(days=1)
    return d


def plan(campaign: str, line: str, budget: float, change_pct: float, today: date) -> dict:
    s = earliest_start(today)
    return {"campaign": campaign, "line": line, "budget_before": budget,
            "budget_test": round(budget * (1 + change_pct / 100), 2), "change_pct": change_pct,
            "baseline": [(s - timedelta(days=DAYS)).isoformat(), (s - timedelta(days=1)).isoformat()],
            "test": [s.isoformat(), (s + timedelta(days=DAYS - 1)).isoformat()], "status": "planned"}


def evaluate(t: dict, orders: dict, profit: dict, spend: dict) -> dict:
    """orders/profit/spend: {date: number} for the line / campaign. -> verdict with the numbers."""
    def tot(series, w):
        d, e, x = date.fromisoformat(w[0]), date.fromisoformat(w[1]), 0.0
        while d <= e:
            x += series.get(d.isoformat(), 0)
            d += timedelta(days=1)
        return x
    if not orders:
        return {"verdict": "no data: no orders found for this campaign's product line, so nothing can be judged",
                "net_change": None, "orders_verdict": "no data"}
    b, s = t["baseline"], t["test"]
    ob, ot = tot(orders, b), tot(orders, s)
    nb, nt = tot(profit, b) - tot(spend, b), tot(profit, s) - tot(spend, s)
    z = (ot - ob) / math.sqrt(ot + ob) if ot + ob else 0
    if abs(z) < 2:
        v = "no clear difference in orders (could be chance)"
    else:
        v = "orders rose" if z > 0 else "orders fell"
    def daily(w):
        d, e, x = date.fromisoformat(w[0]), date.fromisoformat(w[1]), []
        while d <= e:
            k = d.isoformat()
            x.append(profit.get(k, 0) - spend.get(k, 0))
            d += timedelta(days=1)
        return x
    base_days = daily(b)
    mean = sum(base_days) / len(base_days)
    sd = math.sqrt(sum((v - mean) ** 2 for v in base_days) / max(1, len(base_days) - 1))
    noise = 2 * sd * math.sqrt(2 * len(base_days))
    if abs(nt - nb) < noise:
        v_profit = f"profit after ads changed by ${nt - nb:+.0f}, within normal day-to-day noise (about +-${noise:.0f})"
    else:
        v_profit = f"profit after ads went {'UP' if nt > nb else 'DOWN'} by ${abs(nt - nb):.0f} (beyond noise of +-${noise:.0f})"
    return {"orders_before": ob, "orders_test": ot, "net_before": round(nb, 2), "net_test": round(nt, 2),
            "noise": round(noise, 2),
            "spend_before": round(tot(spend, b), 2), "spend_test": round(tot(spend, s), 2),
            "net_change": round(nt - nb, 2), "orders_verdict": v, "verdict": f"{v_profit} over {DAYS} days; {v}"}


STOP_PROFIT_PER_WEEK = 50      # Frank, Dec 25 2026: go back if profit after ads runs > $50/week below baseline pace
STOP_ORDERS_DROP = 0.40        # ... or the line's orders fall more than 40%


def stop_check(t: dict, orders: dict, profit: dict, spend: dict, today: date) -> dict | None:
    """While a test runs (7+ days in): compare test-to-date weekly pace with the baseline's. -> breach or None."""
    s0 = date.fromisoformat(t["test"][0])
    days = (min(today, date.fromisoformat(t["test"][1])) - s0).days
    if days < 7:
        return None

    def tot(series, d0, n):
        return sum(series.get((d0 + timedelta(days=i)).isoformat(), 0) for i in range(n))
    b0 = date.fromisoformat(t["baseline"][0])
    bn = (date.fromisoformat(t["baseline"][1]) - b0).days + 1
    base_net = (tot(profit, b0, bn) - tot(spend, b0, bn)) / bn * 7
    test_net = (tot(profit, s0, days) - tot(spend, s0, days)) / days * 7
    base_ord = tot(orders, b0, bn) / bn
    test_ord = tot(orders, s0, days) / days
    why = []
    if test_net < base_net - STOP_PROFIT_PER_WEEK:
        why.append(f"profit after ads ${test_net:.0f}/week vs baseline ${base_net:.0f}/week")
    if base_ord and test_ord < base_ord * (1 - STOP_ORDERS_DROP):
        why.append(f"orders {test_ord * 7:.1f}/week vs baseline {base_ord * 7:.1f}/week")
    return {"date": today.isoformat(), "why": why} if why else None



def weekly_series(t: dict, profit: dict, spend: dict, orders: dict, today: date) -> dict:
    """Week-by-week profit after ads for the baseline and the test (for the tracker chart), the baseline weekly pace
    and the stop line (pace minus STOP_PROFIT_PER_WEEK). Weeks after today are left out. Pure."""
    def weeks(w, tag):
        d, e, out = date.fromisoformat(w[0]), date.fromisoformat(w[1]), []
        while d <= e and d <= today:
            end = min(d + timedelta(days=6), e, today)
            n = (end - d).days + 1
            ks = [(d + timedelta(days=i)).isoformat() for i in range(n)]
            net = sum(profit.get(k, 0) for k in ks) - sum(spend.get(k, 0) for k in ks)
            out.append({"phase": tag, "from": d.isoformat(), "days": n, "net": round(net * 7 / n, 2),
                        "orders": round(sum(orders.get(k, 0) for k in ks) * 7 / n, 1)})
            d += timedelta(days=7)
        return out
    base = weeks(t["baseline"], "baseline")
    pace = round(sum(w["net"] for w in base) / len(base), 2) if base else None
    return {"weeks": base + weeks(t["test"], "test"), "baseline_pace": pace,
            "stop_line": round(pace - STOP_PROFIT_PER_WEEK, 2) if pace is not None else None}
