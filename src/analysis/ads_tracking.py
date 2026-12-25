"""Is Google Ads counting purchases right? Pure checks; scripts/ads_tracking_check.py feeds them live data.

Google Ads does not report order numbers back through its API, so an exact order-by-order match with Magento is not
possible from Ads itself. What can be checked:
  1. the purchase conversion actions (how many count, how they count, whether values are real);
  2. day by day, Ads purchases vs Magento orders (more Ads purchases than orders = double counting);
  3. which order total Ads' value matches (with or without shipping and tax);
  4. order numbers GA4 received vs Magento orders: the purchase tag's coverage. This is GA4's copy of the tag, so it is
     evidence about the tag, not proof about Ads (labelled as such)."""

PURCHASE = {"PURCHASE"}


def check_actions(actions: list) -> list:
    """actions: [{name, status, category, counting, in_conversions, always_default}]. -> [(level, text)]."""
    out = []
    buy = [a for a in actions if a.get("status") == "ENABLED" and a.get("category") in PURCHASE]
    counted = [a for a in buy if a.get("in_conversions")]
    if not counted:
        out.append(("FAIL", "No enabled purchase action is counted in Conversions: Ads reports no sales at all."))
    elif len(counted) > 1:
        out.append(("FAIL", f"{len(counted)} purchase actions are all counted in Conversions ("
                    + ", ".join(a["name"] for a in counted) + "): each order can be counted more than once."))
    else:
        out.append(("PASS", f"One purchase action counted in Conversions: {counted[0]['name']}."))
    other = [a for a in actions if a.get("status") == "ENABLED" and a.get("in_conversions")
             and a.get("category") not in PURCHASE]
    if other:
        out.append(("WARN", "Also counted in Conversions (their value is added to ROAS): "
                    + ", ".join(f"{a['name']} ({a.get('category')})" for a in other)))
    for a in counted:
        if a.get("counting") == "ONE_PER_CLICK":
            out.append(("WARN", f"'{a['name']}' counts ONE conversion per ad click: a second order from the same click "
                                "is not counted. Google's setting for purchases is 'Every'."))
        if a.get("always_default"):
            out.append(("FAIL", f"'{a['name']}' always uses a fixed default value, not the order total: "
                                "every ROAS figure is made up."))
    return out


def local_day(created_at_utc: str, tz: str) -> str:
    """Magento's created_at is UTC; Google Ads days are in the account's time zone. Bucket orders the way Ads does
    (first live run, Dec 24 2026: a UTC/Pacific mismatch moved evening orders to the next day and looked like
    double counting)."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    try:
        t = datetime.strptime(created_at_utc[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return t.astimezone(ZoneInfo(tz)).date().isoformat() if tz else t.date().isoformat()
    except (ValueError, KeyError, TypeError):
        return (created_at_utc or "")[:10]


def daily_compare(ads_days: dict, magento_days: dict) -> dict:
    """ads_days {date: {conv, value}} (by conversion date); magento_days {date: {orders, charged, net, ex_tax}}.
    Double counting is called only when Ads exceeds orders over TWO consecutive days by more than 1 (late-arriving
    conversions and fractional attribution can tip a single day over)."""
    days = sorted(set(ads_days) | set(magento_days))
    a = [(ads_days.get(d) or {}).get("conv", 0) for d in days]
    m = [(magento_days.get(d) or {}).get("orders", 0) for d in days]
    over_single = [d for i, d in enumerate(days) if a[i] > m[i] + 0.5]
    over = [f"{days[i]}..{days[i + 1]}" for i in range(len(days) - 1) if a[i] + a[i + 1] > m[i] + m[i + 1] + 1]
    conv = sum((ads_days.get(d) or {}).get("conv", 0) for d in days)
    value = sum((ads_days.get(d) or {}).get("value", 0) for d in days)
    orders = sum((magento_days.get(d) or {}).get("orders", 0) for d in days)
    return {"days": len(days), "ads_conversions": round(conv, 1), "ads_value": round(value, 2),
            "magento_orders": orders, "capture": round(conv / orders, 3) if orders else None,
            "days_ads_above_orders": over, "single_days_above": over_single,
            "per_day": [[d, round(a[i], 1), m[i]] for i, d in enumerate(days)]}


def value_basis(ads_value: float, ads_conv: float, magento_days: dict) -> dict:
    """Which order total does Ads' value per conversion look like? Compares averages only (an estimate)."""
    n = sum(d.get("orders", 0) for d in magento_days.values())
    if not ads_conv or not n:
        return {"basis": None, "note": "not enough data"}
    per = ads_value / ads_conv
    avgs = {"grand total (incl. shipping and tax)": sum(d["charged"] for d in magento_days.values()) / n,
            "total without tax (incl. shipping)": sum(d["ex_tax"] for d in magento_days.values()) / n,
            "products only (no shipping, no tax)": sum(d["net"] for d in magento_days.values()) / n}
    best = min(avgs, key=lambda k: abs(avgs[k] - per))
    return {"ads_value_per_conversion": round(per, 2), "magento_averages": {k: round(v, 2) for k, v in avgs.items()},
            "basis": best, "gap_pct": round((per - avgs[best]) / avgs[best] * 100, 1),
            "note": "ESTIMATE from averages: Ads counts only part of the orders, and which ones it counts can differ."}


def ga4_coverage(order_numbers: list, ga4_ids: set) -> dict:
    nums = [str(x) for x in order_numbers if x]
    seen = [x for x in nums if x in ga4_ids]
    return {"orders": len(nums), "seen_by_ga4": len(seen),
            "coverage": round(len(seen) / len(nums), 3) if nums else None,
            "missing": [x for x in nums if x not in ga4_ids][:40]}


def verdict(actions_findings: list, daily: dict, basis: dict, ga4: dict) -> dict:
    """One status for the data-health gate: ok / warn / fail, with the reasons."""
    reasons, level = [], "ok"
    for lv, t in actions_findings:
        if lv == "FAIL":
            level = "fail"
            reasons.append(t)
        elif lv == "WARN" and level == "ok":
            level = "warn"
            reasons.append(t)
    if daily.get("days_ads_above_orders"):
        level = "fail"
        reasons.append(f"Ads counted more purchases than Magento had orders over {len(daily['days_ads_above_orders'])} "
                       "two-day window(s): likely double counting.")
    if basis.get("basis") and basis["basis"].startswith("grand total"):
        level = "fail" if level == "fail" else "warn"
        reasons.append("Ads' purchase value looks like the grand total incl. shipping and tax (estimate): Ads ROAS "
                       "is overstated against product profit.")
    mp = ga4.get("profile") or {}
    for pm, n_miss in (mp.get("payment_missing") or {}).items():
        n = n_miss + (mp.get("payment_seen") or {}).get(pm, 0)
        if n >= 10 and n_miss / n > 0.2:          # watch PayPal (Dec 24 2026: 2 of 5 PayPal orders missed)
            level = "fail" if level == "fail" else "warn"
            reasons.append(f"The tag missed {n_miss} of {n} orders paid with {pm}: that checkout path may skip the "
                           "thank-you page where the tag fires (a developer fix).")
    cov = ga4.get("coverage")
    if cov is not None and cov < 0.8:
        level = "fail" if level == "fail" else "warn"
        reasons.append(f"The purchase tag reached GA4 for only {cov:.0%} of Magento orders: the tag is missing orders.")
    return {"level": level, "reasons": reasons}


def missing_profile(orders: list, ga4_ids: set) -> dict:
    """What the orders the tag never reported have in common, against the ones it did report. Pure.
    orders: [{number, created_at, status, payment_method, store_id, is_virtual, product_types, charged}]."""
    from collections import Counter
    seen = [o for o in orders if str(o.get("number")) in ga4_ids]
    miss = [o for o in orders if str(o.get("number")) not in ga4_ids]

    def share(group, key):
        c = Counter(str(o.get(key)) for o in group)
        return {k: v for k, v in c.most_common()}
    return {"missing": [{k: o.get(k) for k in ("number", "created_at", "status", "payment_method", "store_id",
                                                 "is_virtual", "product_types", "charged")} for o in miss],
            "payment_seen": share(seen, "payment_method"), "payment_missing": share(miss, "payment_method"),
            "store_seen": share(seen, "store_id"), "store_missing": share(miss, "store_id")}
