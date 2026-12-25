"""Autopilot report and self-feeding loop (Frank, Dec 25 2026: "I just want to know what's happening so we can
improve the tool over time. Can it be self feeding too?").

Report: what Autopilot did in a period, how its changes were graded, how reliable the runs were, week by week.
Self-feeding, kept inside the limits Frank already approved (ADR 0005, 0010):
  - a page whose Governor changes were graded DID NOT WORK twice is avoided by every worker (logged, visible);
  - a worker that fails three runs in a row rings the bell once;
  - patterns Governor cannot fix itself (the same skip reason again and again, a blocked integration, a paused kind
    of change) become an improvement list on the report, for Frank and the next Claude session.
It never widens what Autopilot may change. Pure functions; web/app.py reads the files."""
from collections import Counter
from datetime import date, datetime, timedelta

AVOID_AFTER_FAILS = 2
FAIL_STREAK = 3


def _d(s):
    try:
        return date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def period_start(period: str, today: date) -> date:
    return {"today": today, "7d": today - timedelta(days=6), "30d": today - timedelta(days=29)}.get(period, date(2000, 1, 1))


def build(log: list, changes: list, grades: dict, loop_exps: list, watchdog: list, period: str, today: date) -> dict:
    start = period_start(period, today)
    entries = [e for e in log or [] if (_d(e.get("at")) or date.min) >= start]
    did = Counter(e.get("worker") for e in entries if e.get("ok") is not False)
    failed = Counter(e.get("worker") for e in entries if e.get("ok") is False)
    mine = [c for c in changes or [] if c.get("auto") and (_d(c.get("date")) or date.min) >= start]
    outcome = Counter()
    graded_rows = []
    for c in mine:
        g = (grades or {}).get(c.get("id"))
        if c.get("undone"):
            outcome["undone"] += 1
        elif g and g.get("verdict") in ("WORKED", "DID NOT WORK", "UNCLEAR", "NO DATA"):
            outcome[g["verdict"]] += 1
            b, a = g.get("before") or {}, g.get("after") or {}
            graded_rows.append({"page": (c.get("pages") or [""])[0], "kind": c.get("type"), "verdict": g["verdict"],
                                "position": [b.get("position"), a.get("position")],
                                "clicks_per_day": [b.get("clicks_per_day"), a.get("clicks_per_day")]})
        else:
            outcome["waiting for its 6-week grade"] += 1
    titles = Counter(x.get("status") for x in loop_exps or [] if (_d(x.get("created_at")) or date.min) >= start)
    weeks = weekly(log, changes, grades, today)
    return {"period": period, "from": start.isoformat(), "to": today.isoformat(),
            "actions": dict(did), "failures": dict(failed), "changes_made": len(mine), "outcomes": dict(outcome),
            "graded": graded_rows[-30:], "title_experiments": dict(titles),
            "jobs_needing_attention": [w for w in watchdog or [] if w.get("status") in ("late", "stuck", "missing")],
            "weeks": weeks, "recent_failures": [e for e in entries if e.get("ok") is False][-10:]}


def weekly(log: list, changes: list, grades: dict, today: date, n: int = 12) -> list:
    """One row per week (Monday start): actions, failures, changes made, and the share graded WORKED."""
    rows = []
    monday = today - timedelta(days=today.weekday())
    for i in range(n - 1, -1, -1):
        s, e = monday - timedelta(weeks=i), monday - timedelta(weeks=i) + timedelta(days=6)
        es = [x for x in log or [] if s <= (_d(x.get("at")) or date.min) <= e]
        cs = [c for c in changes or [] if c.get("auto") and s <= (_d(c.get("date")) or date.min) <= e]
        v = [((grades or {}).get(c.get("id")) or {}).get("verdict") for c in cs]
        judged = [x for x in v if x in ("WORKED", "DID NOT WORK", "UNCLEAR")]
        rows.append({"week": s.isoformat(), "actions": sum(1 for x in es if x.get("ok") is not False),
                     "failures": sum(1 for x in es if x.get("ok") is False), "changes": len(cs),
                     "graded": len(judged), "worked": sum(1 for x in judged if x == "WORKED"),
                     "undone": sum(1 for c in cs if c.get("undone"))})
    while len(rows) > 1 and not (rows[0]["actions"] or rows[0]["failures"] or rows[0]["changes"]):
        rows.pop(0)       # no empty weeks before Autopilot existed
    return rows


# ---- self-feeding ---------------------------------------------------------------------------------------------

def avoid_pages(changes: list, grades: dict) -> dict:
    """{path: reason} for pages whose Governor changes were graded DID NOT WORK at least AVOID_AFTER_FAILS times."""
    import re
    bad = Counter()
    for c in changes or []:
        g = (grades or {}).get(c.get("id")) or {}
        if g.get("verdict") == "DID NOT WORK":
            for p in c.get("pages") or []:
                bad[re.sub(r"^https?://[^/]+", "", p).split("?")[0] or "/"] += 1
    return {p: f"{n} changes graded DID NOT WORK" for p, n in bad.items() if n >= AVOID_AFTER_FAILS}


def fail_streaks(log: list) -> dict:
    """{worker: streak} for workers whose last FAIL_STREAK runs all failed."""
    by = {}
    for e in log or []:
        by.setdefault(e.get("worker"), []).append(e.get("ok") is not False)
    return {w: FAIL_STREAK for w, oks in by.items() if len(oks) >= FAIL_STREAK and not any(oks[-FAIL_STREAK:])}


def improvements(log: list, paused: set, avoided: dict, health: list, today: date, days: int = 30) -> list:
    """What Governor cannot fix by itself, most frequent first: repeated skip/fail reasons, paused kinds of change,
    avoided pages, blocked inputs. Each item says who can act."""
    cut = today - timedelta(days=days)
    reasons = Counter()
    for e in log or []:
        if (_d(e.get("at")) or date.min) < cut:
            continue
        m = (e.get("message") or "").lower()
        if e.get("ok") is False or any(k in m for k in ("skipped", "blocked", "can't", "cannot", "failed", "no ")):
            key = _reason(e.get("message") or "")
            if key:
                reasons[(e.get("worker"), key)] += 1
    out = [{"what": f"{w}: {k}", "times": n, "who": "Claude (code) or Frank (data)"}
           for (w, k), n in reasons.most_common() if n >= 2]
    out += [{"what": f"Kind of change paused because it kept failing: {k}", "times": None,
             "who": "Claude: look at why, or leave paused"} for k in sorted(paused or [])]
    out += [{"what": f"Page avoided by all workers: {p} ({r})", "times": None, "who": "nothing needed; listed so you know"}
            for p, r in sorted((avoided or {}).items())]
    out += [{"what": f"Input {h['name']}: {h['text']}", "times": None, "who": "Frank (connect or refresh)"}
            for h in health or [] if h.get("level") in ("fail",) or (h.get("level") == "info" and "BLOCKED" in h.get("text", ""))]
    return out


def _reason(msg: str) -> str:
    """Strip page names and numbers so the same reason on different pages counts together."""
    import re
    m = re.sub(r"https?://\S+|/[\w\-./]+\.html", "<page>", msg)
    m = re.sub(r"\d+", "N", m)
    return m[:120].strip()
