"""Missed-run detection (Frank's priority, Dec 25 2026; autonomous-execution standard 11): a job that did not run,
or a run that hangs, must alarm, never look like a healthy result. Pure; web/app.py gathers the facts hourly.

Inside Governor this catches late or stuck jobs while the app is up. If the whole app is down nothing inside it can
alarm, so /health is also read from outside (GitHub Actions, .github/workflows/watchdog.yml)."""
from datetime import datetime, timedelta

HEARTBEAT_MAX = timedelta(hours=2)     # the scheduler ticks hourly
STUCK_AFTER = timedelta(hours=3)       # an Autopilot run still "running" after this is stuck
DAILY_GRACE = timedelta(hours=8)       # daily run due after 6:00; late if none by the next day 14:00
WEEKLY_GRACE = timedelta(days=1)


def _dt(s):
    try:
        return datetime.fromisoformat(str(s)[:19])
    except (TypeError, ValueError):
        return None


def check(now: datetime, heartbeat, ap_state: dict, ap_status: dict, refresh_every: dict, enabled: bool) -> list:
    """-> [{job, status: ok|pending|late|stuck|missing|off, last, detail}]"""
    out = []
    hb = _dt(heartbeat)
    if hb is None or now - hb > HEARTBEAT_MAX:
        out.append({"job": "scheduler heartbeat", "status": "late" if hb else "missing", "last": heartbeat,
                    "detail": "The hourly background scheduler has not ticked for over 2 hours: no Autopilot, no "
                              "checkout alarm. Restart the seo service and check the app log."})
    else:
        out.append({"job": "scheduler heartbeat", "status": "ok", "last": heartbeat, "detail": ""})
    if not enabled:
        out.append({"job": "autopilot", "status": "off", "last": None, "detail": "Autopilot is switched off."})
        return out
    last = (ap_state.get("last_run") or {})
    a = _dt(last.get("autopilot"))
    # Expected: a finished run on or after yesterday 06:00 once today's grace has passed.
    expected_since = datetime.combine(now.date(), datetime.min.time()) + timedelta(hours=6)
    if now < expected_since + DAILY_GRACE:
        expected_since -= timedelta(days=1)          # today's run may still be pending: only demand yesterday's
    if a is None or a < expected_since:
        out.append({"job": "autopilot", "status": "late" if a else "missing", "last": last.get("autopilot"),
                    "detail": f"No finished Autopilot run since {expected_since:%b %d %H:%M}. Click Run now on the "
                              "Autopilot page; if it fails, check the app log."})
    else:
        out.append({"job": "autopilot", "status": "ok", "last": last.get("autopilot"), "detail": ""})
    st_at = _dt((ap_status or {}).get("at"))
    if (ap_status or {}).get("state") == "running" and st_at and now - st_at > STUCK_AFTER:
        out.append({"job": "autopilot run", "status": "stuck", "last": ap_status.get("at"),
                    "detail": f"An Autopilot run has said '{ap_status.get('phase')}' since {st_at:%b %d %H:%M}. "
                              "Restart the seo service (the lock clears) and click Run now."})
    for key, days in sorted(refresh_every.items()):
        d = _dt(last.get(key))                      # stored as a date: counts from that midnight
        limit = timedelta(days=2) if days < 7 else timedelta(days=days) + WEEKLY_GRACE
        if d is None:   # added since the last run: the next Autopilot run does it; not an alarm by itself
            out.append({"job": key, "status": "pending", "last": None,
                        "detail": f"Not run yet (expected every {days} day(s)); runs with the next Autopilot pass."})
        elif now - d > limit:
            out.append({"job": key, "status": "late", "last": last.get(key),
                        "detail": f"Last run {d:%b %d}; expected every {days} day(s)."})
        else:
            out.append({"job": key, "status": "ok", "last": last.get(key), "detail": ""})
    return out


def problems(results: list) -> list:
    return [r for r in results if r["status"] in ("late", "stuck", "missing")]
