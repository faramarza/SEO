"""Step 4 (Dec 24 2026, Frank approved): no recommendation reaches Frank without being checked against whether the
products can be bought (enabled + in stock) and how long they take to arrive. Pure functions; callers fetch data.

Also builds ONE ranked list of open decisions for Money This Week: dollars at stake first, then the rest."""

TOP_N = 10                 # judge a line by its top products by 12-month profit
MIN_BUYABLE_SHARE = 0.7    # a raise needs at least 70% of those buyable


def buyable(status_row: dict | None, stock_row: dict | None) -> tuple:
    """(True/False/None, reason). None = can't tell (stock not readable)."""
    if not status_row:
        return False, "not in the store"
    if int(status_row.get("status") or 0) != 1:
        return False, "turned off"
    if not stock_row or stock_row.get("in_stock") is None:
        return None, "stock unknown"
    if not stock_row.get("in_stock") or (stock_row.get("qty") is not None and stock_row["qty"] <= 0):
        return False, "out of stock"
    return True, "buyable"


def line_availability(products: list, status: dict, stock: dict) -> dict:
    """products: Pareto rows [{sku, name, line, contribution}] (sorted by profit). -> {line: {...}}."""
    by = {}
    for p in products:
        if (p.get("contribution") or 0) <= 0:
            continue
        b = by.setdefault(p["line"], [])
        if len(b) < TOP_N:
            b.append(p)
    out = {}
    for line, rows in by.items():
        ok, bad, unk = 0, [], 0
        for p in rows:
            v, why = buyable(status.get(p["sku"]), stock.get(p["sku"]))
            if v:
                ok += 1
            elif v is None:
                unk += 1
            else:
                bad.append(f"{p['name'][:50]} ({why})")
        known = ok + len(bad)
        out[line] = {"top": len(rows), "buyable": ok, "not_buyable": bad, "unknown": unk,
                     "share": round(ok / known, 2) if known else None}
    return out


def check_ads_row(row: dict, avail: dict, long_lead: dict, pareto_line: dict) -> dict:
    """Downgrade a 'raise' when the line's best products can't be bought or ship slowly. Cuts and holds pass."""
    row = dict(row)
    line = pareto_line.get(row.get("line") or "")
    notes = []
    a = avail.get(line) if line else None
    if a and a["share"] is not None and a["share"] < MIN_BUYABLE_SHARE:
        notes.append(f"only {a['buyable']} of the top {a['top']} {line} products can be bought now: "
                     + "; ".join(a["not_buyable"][:4]))
    if line and line in (long_lead or {}):
        notes.append(f"{line}: {long_lead[line]}")
    if notes:
        row["checks"] = notes
        if (row.get("action") or "").startswith("raise"):
            row["suggested_before_checks"] = row["action"]
            row["action"] = "hold"
            row["why"] = (row.get("why") or "") + ". HELD BY CROSS-CHECK: " + "; ".join(notes)
    return row


def rank_decisions(items: list) -> list:
    """items: [{kind, title, detail, dollars (monthly $ at stake or None), confidence, page}].
    Dollars first (largest first), then the rest in their given order. Pure."""
    with_d = sorted([i for i in items if i.get("dollars")], key=lambda i: -i["dollars"])
    return with_d + [i for i in items if not i.get("dollars")]
