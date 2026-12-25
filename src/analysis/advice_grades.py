"""Step 5 (Dec 24 2026, Frank approved): grade Governor's own money advice like SEO changes are graded.

Each weekly ads-card suggestion is logged. 28 days later Governor reads what Frank actually did (the campaign's daily
budget then vs at the advice: +10% = raised, -10% = cut, else kept; no need to ask him) and what happened: the line's
profit from Magento orders minus that campaign's ad spend, 28 days after vs 28 days before. Windows touching the gift
peak (Nov 20-Jan 4) are graded but NOT counted in the track record (season, not advice). Pure."""
from datetime import date, timedelta

WAIT_DAYS = 28
PEAK = ((11, 20), (1, 4))


def in_peak(start: date, end: date) -> bool:
    d = start
    while d <= end:
        if (d.month, d.day) >= PEAK[0] or (d.month, d.day) <= PEAK[1]:
            return True
        d += timedelta(days=1)
    return False


def log_advice(log: list, rows: list, today: date) -> list:
    """Add this week's rows (one per campaign per 6 days)."""
    last = {}
    for e in log:
        last[e["campaign"]] = max(last.get(e["campaign"], ""), e["date"])
    for r in rows:
        prev = last.get(r.get("campaign"))
        if prev and (today - date.fromisoformat(prev)).days < 6:
            continue
        log.append({"date": today.isoformat(), "campaign": r.get("campaign"), "line": r.get("line"),
                    "action": r.get("action"), "roas": r.get("roas"), "break_even": r.get("break_even"),
                    "budget": r.get("budget"), "confidence": r.get("confidence")})
    return log


def decision(budget_then, budget_now) -> str:
    if not budget_then or budget_now is None:
        return "unknown"
    ch = (budget_now - budget_then) / budget_then
    return "raised" if ch >= 0.1 else "cut" if ch <= -0.1 else "kept"


FOLLOWED = {"raise 20%": "raised", "cut 20%": "cut", "hold": "kept", "check tracking first": "kept",
            "can't advise": "kept", "check line margin": "kept"}


def grade(entry: dict, budget_now, net_before: float | None, net_after: float | None) -> dict:
    """net = line profit - campaign spend for the window. -> entry + decision/followed/change/counted."""
    d0 = date.fromisoformat(entry["date"])
    dec = decision(entry.get("budget"), budget_now)
    g = dict(entry, decided=dec, followed=(FOLLOWED.get(entry.get("action")) == dec) if dec != "unknown" else None,
             graded_on=(d0 + timedelta(days=WAIT_DAYS)).isoformat())
    if net_before is None or net_after is None:
        g.update(change=None, counted=False, note="no profit data for this campaign's product line")
        return g
    g["change"] = round(net_after - net_before, 2)
    g["counted"] = not in_peak(d0 - timedelta(days=WAIT_DAYS), d0 + timedelta(days=WAIT_DAYS))
    if not g["counted"]:
        g["note"] = "window touches the gift peak: shown, not counted in the track record"
    return g


def track_record(grades: list) -> dict:
    """For followed advice that counts: how often profit after ads went up. By action."""
    out = {}
    for g in grades:
        if not g.get("counted") or not g.get("followed") or g.get("change") is None:
            continue
        a = out.setdefault(g["action"], {"graded": 0, "profit_up": 0})
        a["graded"] += 1
        a["profit_up"] += g["change"] > 0
    return out
