"""Profit view (plan approved by Frank, Dec 23 2026): three January numbers, all from Magento orders and the
Google Ads API, never GA4.

  pareto        which products made the profit in the last 12 months (contribution after product cost,
                vendor fees, card fee and Awin commission), which ones lose money
  repeat        how many customers order again, and how soon
  budget_card   per campaign, last 30 days: Ads' own ROAS against the line's break-even, how much of the real
                orders Ads can see, and a raise / hold / fix-tracking / cut suggestion. Suggestion only:
                Frank changes budgets.

Pure functions; scripts/profit_view.py does the I/O.
"""
from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import date

CARD_FEE = 0.03


def pareto(results: list, line_of) -> dict:
    """results: order_profit() dicts (with 'lines'). Product rows sorted by contribution, with the running share
    of total contribution, and the products that lost money. Cost basis is reported so estimates are visible."""
    prod = defaultdict(lambda: {"name": "", "orders": 0, "revenue": 0.0, "contribution": 0.0, "estimated": 0})
    for r in results:
        if r.get("basis") in ("canceled", "refunded"):
            continue
        lines = r.get("lines") or []
        rev_total = sum(l["revenue"] for l in lines) or 1.0
        # order-level costs (card fee, commission, per-order vendor fees inside cost) shared by revenue share
        vendor_fees = max(0.0, (r.get("cost") or 0) - sum(l["cost"] for l in lines))   # drop-ship/shipping per order
        order_extra = vendor_fees + (r.get("card_fee") or 0) + (r.get("commission") or 0)
        # shipping the customer paid minus partial refunds: order revenue vs the sum of its lines (review, Dec 25)
        if "revenue" in r:
            order_extra -= (r["revenue"] or 0) - sum(l["revenue"] for l in lines)
        for l in lines:
            p = prod[l.get("base_sku") or l.get("sku") or l.get("name")]
            p["name"] = l.get("name") or p["name"]
            p["orders"] += 1
            p["revenue"] += l["revenue"]
            share = l["revenue"] / rev_total
            p["contribution"] += l["revenue"] - l["cost"] - order_extra * share
            p["estimated"] += 0 if (l.get("basis") or "").startswith("exact") else 1
    rows = [{"sku": k, **v, "line": line_of(v["name"]), "revenue": round(v["revenue"], 2),
             "contribution": round(v["contribution"], 2),
             "margin_pct": round(v["contribution"] / v["revenue"] * 100, 1) if v["revenue"] else None}
            for k, v in prod.items()]
    rows.sort(key=lambda x: -x["contribution"])
    total = sum(r["contribution"] for r in rows if r["contribution"] > 0) or 1.0
    run = 0.0
    for r in rows:
        if r["contribution"] > 0:
            run += r["contribution"]
        r["cum_share"] = round(run / total * 100, 1)
    n80 = next((i + 1 for i, r in enumerate(rows) if r["cum_share"] >= 80), len(rows))
    by_line = defaultdict(lambda: {"revenue": 0.0, "contribution": 0.0, "products": 0})
    for r in rows:
        b = by_line[r["line"]]
        b["revenue"] += r["revenue"]
        b["contribution"] += r["contribution"]
        b["products"] += 1
    return {"products": rows, "products_for_80pct": n80, "products_sold": len(rows),
            "losers": [r for r in rows if r["contribution"] < 0],
            "by_line": sorted(({"line": k, "revenue": round(v["revenue"], 2), "contribution": round(v["contribution"], 2),
                                "products": v["products"]} for k, v in by_line.items()), key=lambda x: -x["contribution"])}


def repeat_stats(orders: list) -> dict:
    """orders: [{customer (hashed id), date 'YYYY-MM-DD', status, lines}] -> repeat rate and days to 2nd order."""
    by_cust = defaultdict(list)
    for o in orders:
        if not o.get("customer") or (o.get("status") or "").lower() == "canceled":
            continue
        by_cust[o["customer"]].append(o)
    n = len(by_cust)
    repeaters = {c: sorted(os_, key=lambda o: o["date"]) for c, os_ in by_cust.items() if len(os_) >= 2}
    gaps = [(date.fromisoformat(os_[1]["date"]) - date.fromisoformat(os_[0]["date"])).days for os_ in repeaters.values()]
    second = defaultdict(int)
    for os_ in repeaters.values():
        for line in {l for l in (os_[1].get("line_names") or [])}:
            second[line] += 1
    return {"customers": n, "repeat_customers": len(repeaters),
            "repeat_pct": round(len(repeaters) / n * 100, 1) if n else 0.0,
            "orders_from_repeaters_pct": round(sum(len(v) for v in repeaters.values())
                                               / max(1, sum(len(v) for v in by_cust.values())) * 100, 1),
            "median_days_to_second": statistics.median(gaps) if gaps else None,
            "second_order_lines": sorted(second.items(), key=lambda x: -x[1])[:8]}


LINE_OF_CAMPAIGN = (("name train", "name_trains"), ("montessori", "montessori"), ("carpet", "carpets"),
                    ("rug", "carpets"))


PARETO_LINE = {"name_trains": "Name trains", "carpets": "Rugs"}


def measured_margins(pareto_result: dict) -> dict:
    """{campaign line: kept share AFTER card fee and commission} from 12 months of real orders (Pareto by line).
    Dec 23 2026: the config said name trains keep 27% (break-even ROAS 4.17); real orders say 18.4% (5.43)."""
    by = {b["line"]: b for b in (pareto_result or {}).get("by_line", [])}
    out = {}
    for line, name in PARETO_LINE.items():
        b = by.get(name)
        if b and b["revenue"] > 1000:      # a losing line keeps its negative margin (never the config's)
            out[line] = round(b["contribution"] / b["revenue"], 3)
    return out


def holiday_window(start: str, end: str) -> bool:
    """True when the window overlaps the gift peak (Nov 20 - Dec 24): not a basis for January budgets."""
    from datetime import date as _d
    s, e = _d.fromisoformat(start), _d.fromisoformat(end)
    for y in {s.year, e.year}:
        if s <= _d(y, 12, 24) and e >= _d(y, 11, 20):
            return True
    return False


def budget_card(campaigns: list, margins: dict, ads_conversions: float, magento_orders: int,
                measured: dict | None = None, holiday: bool = False) -> dict:
    """campaigns (last 30 days): [{campaign, status, budget, cost, conversions, value, primary_status?}].
    margins: {line: margin}. Rule (stated on the page): Ads undercounts orders, so Ads' own ROAS is a FLOOR.
      floor >= 1.2 x break-even            -> raise 20% (profitable even on Ads' undercount)
      floor < break-even, capture < 70%    -> fix tracking first (can't judge on half the orders)
      floor < break-even, capture >= 70%   -> cut 20%
      otherwise                             -> hold
    """
    capture = (ads_conversions / magento_orders) if magento_orders else None
    rows = []
    for c in campaigns:
        if not c.get("cost"):
            continue
        line = next((ln for key, ln in LINE_OF_CAMPAIGN if key in (c.get("campaign") or "").lower()), None)
        mm = (measured or {}).get(line)
        m = margins.get(line)
        if mm is not None and mm <= 0:
            rows.append({**c, "line": line, "roas": round(c["value"] / c["cost"], 2) if c.get("cost") else None,
                         "break_even": None, "basis": f"measured {mm:.1%} kept, 12 months of orders",
                         "action": "check line margin",
                         "why": f"this product line LOSES money before ads ({mm:.1%} of revenue over 12 months): "
                                "no amount of ad spend makes it profitable until costs or prices change"})
            continue
        if mm:      # real orders, card fee and commission already taken off
            be, basis = round(1 / mm, 2), f"measured {mm:.1%} kept, 12 months of orders"
        else:
            be = round(1 / (m - CARD_FEE), 2) if m and m > CARD_FEE else None
            basis = f"config margin {m:.0%}, not yet measured" if m else "no margin"
        roas = round(c["value"] / c["cost"], 2) if c.get("cost") else None
        if be is None or roas is None:
            act, why = "hold", "no margin on file for this campaign's product line"
        elif roas >= 1.2 * be:
            act, why = "raise 20%", f"Ads' own ROAS {roas} already beats break-even {be}, and Ads undercounts orders"
        elif roas < be and capture is not None and capture < 0.7:
            act, why = "check tracking first", (f"ROAS {roas} under break-even {be}; Ads counts only {capture:.0%} of "
                                               f"ALL orders (some came from search, email or direct, so not all of "
                                               f"that is missing), so check the Ads purchase tag before cutting")
        elif roas < be:
            act, why = "cut 20%", f"ROAS {roas} under break-even {be} with tracking mostly working"
        else:
            act, why = "hold", f"ROAS {roas} near break-even {be}"
        if holiday and act == "raise 20%":
            act, why = "hold", why + "; but these 30 days are the Christmas peak: re-judge on January orders"
        budget_use = round(c["cost"] / 30 / c["budget"] * 100) if c.get("budget") else None
        if budget_use is not None and budget_use < 25:
            why += f"; spends only {budget_use}% of its daily budget ({c.get('primary_status') or 'cause unknown'})"
        rows.append({**c, "line": line, "roas": roas, "break_even": be, "basis": basis, "action": act, "why": why,
                     "budget_use_pct": budget_use})
    return {"capture": round(capture, 2) if capture is not None else None, "campaigns": rows, "holiday": holiday}



def daily_line(results: list, line_of) -> dict:
    """{line: {date: {orders, profit}}} from order_profit() dicts; an order's profit is split across its lines by
    revenue share (same rule as pareto). Dates are Magento's (UTC). Pure."""
    out = {}
    for r in results:
        if r.get("basis") in ("canceled", "refunded"):
            continue
        lines = r.get("lines") or []
        tot = sum(l["revenue"] for l in lines) or 1.0
        seen = set()
        for l in lines:
            ln = line_of(l.get("name"))
            d = out.setdefault(ln, {}).setdefault(r.get("date"), {"orders": 0, "profit": 0.0})
            d["profit"] += (r.get("contribution") or 0) * l["revenue"] / tot
            if ln not in seen:
                d["orders"] += 1
                seen.add(ln)
    return out


def window_sum(series: dict, start: str, end: str, key=None) -> float:
    return sum((v[key] if key else v) for d, v in series.items() if start <= d <= end)
