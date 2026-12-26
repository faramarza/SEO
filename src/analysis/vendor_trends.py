"""What sells at the maker: units sold per item across ALL the maker's dealers, read from
the weekly stock files we already upload. Pure functions.

A drop in the maker's quantity between two files = units sold (by anyone). Rises are
restocks and are ignored, so totals are a floor. Placeholder quantities (e.g. 2000 on
a Carpets for Kids item) are ignored. Numbers are never capped (Dec 17 2026: a cap made
Guidecraft items tie at the cap). Instead each item shows in how many of the weeks it sold:
an item that sold in only one week (one school buying 30 rugs) is ONE-OFF, not PUSH.
"""
from __future__ import annotations

from datetime import date

PLACEHOLDER_QTY = 1000      # a maker showing 1000+ of one item is a placeholder, not stock
MIN_SNAPSHOTS = 3           # fewer files than this: too early to call anything a trend


def snapshots_by_vendor(snaps: list) -> dict:
    """[(date_iso, vendor, {sku: qty})] -> {vendor: [(date, {sku: qty}), ...]} oldest first,
    one file per vendor per day (the last one that day wins)."""
    out = {}
    for d, vendor, qty in sorted(snaps, key=lambda s: s[0]):
        day = d[:10]
        lst = out.setdefault(vendor, [])
        if lst and lst[-1][0] == day:
            lst[-1] = (day, qty)
        else:
            lst.append((day, qty))
    return out


def item_trends(series: list) -> dict:
    """series: [(date, {sku: qty})] for one maker -> {sku: {...}} with units sold, weeks,
    per week, recent vs earlier rate, current qty."""
    if len(series) < 2:
        return {}
    skus = set().union(*(q.keys() for _, q in series))
    first, last = date.fromisoformat(series[0][0]), date.fromisoformat(series[-1][0])
    weeks = max((last - first).days / 7.0, 1.0)
    mid = len(series) // 2
    out = {}
    for sku in skus:
        sold = early = late = 0.0
        selling = gaps = 0
        biggest = 0.0
        prev_d, prev_q = None, None
        for i, (d, q) in enumerate(series):
            cur = q.get(sku)
            if cur is None:
                prev_d, prev_q = d, None
                continue
            if prev_q is not None and prev_q < PLACEHOLDER_QTY:
                gaps += 1
            if prev_q is not None and prev_q < PLACEHOLDER_QTY and cur < prev_q:
                drop = prev_q - cur
                selling += 1
                biggest = max(biggest, drop)
                sold += drop
                if i <= mid:
                    early += drop
                else:
                    late += drop
            prev_d, prev_q = d, cur
        now = series[-1][1].get(sku)
        if sold <= 0:
            continue
        out[sku] = {"sku": sku, "sold": round(sold), "weeks": round(weeks, 1),
                    "per_week": round(sold / weeks, 2), "rising": late > early and late >= 2,
                    "weeks_selling": selling, "weeks_seen": gaps, "biggest_week": round(biggest),
                    "spike": selling >= 2 and biggest >= 0.5 * sold and biggest >= 5,
                    "qty_now": now, "selling_out": now is not None and now <= 2}
    return out


def hot_list(trends_by_vendor: dict, ours: dict, store: dict, snapshots: dict, top: int = 25) -> list:
    """Rank items by units sold at the maker; attach our own sales and store status.
    ours: {sku: units we sold in the same period}; store: {sku: {"status", "name", "price"}}.
    Only items in our store are listed. Verdict per item:
      PUSH        sells well at the maker, we rarely sell it, it's on and in stock at the maker
      TURN ON     sells well at the maker but is switched off in our store
      SELLING OUT nearly gone at the maker: don't push
      ONE-OFF     all the sales came in a single week (one bulk order), out of 3+ weeks seen
    """
    rows = []
    for vendor, trends in trends_by_vendor.items():
        enough = len(snapshots.get(vendor) or []) >= MIN_SNAPSHOTS
        for sku, t in trends.items():
            s = store.get(sku)
            if not s:
                continue
            mine = ours.get(sku, 0)
            if t["selling_out"]:
                verdict = "SELLING OUT"
            elif t.get("weeks_seen", 0) >= 3 and t.get("weeks_selling", 0) <= 1:
                verdict = "ONE-OFF"
            elif int(s.get("status") or 1) != 1:
                verdict = "TURN ON"
            elif mine * 3 < t["sold"]:
                verdict = "PUSH"
            else:
                verdict = "ALREADY SELLING"
            rows.append(dict(t, vendor=vendor, name=s.get("name", ""), price=s.get("price"), url_key=s.get("url_key"),
                             ours=mine, verdict=verdict, early=not enough))
    rows.sort(key=lambda r: (r["verdict"] not in ("PUSH", "TURN ON"), -r["sold"]))
    return rows[:top]
