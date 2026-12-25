from datetime import datetime

from src.analysis import watchdog as wd

RE = {"money_report": 1, "profit_view": 7, "bing": 7}


def _st(**last):
    return {"last_run": last}


def test_healthy():
    now = datetime(2026, 12, 25, 10, 0)
    r = wd.check(now, "2026-12-25T09:30:00", _st(autopilot="2026-12-25T06:31", money_report="2026-12-25",
                                                profit_view="2026-12-24", bing="2026-12-24"), {}, RE, True)
    assert wd.problems(r) == []


def test_missed_daily_run_and_dead_scheduler():
    now = datetime(2026, 12, 25, 16, 0)        # past 14:00 and no run today
    r = wd.check(now, "2026-12-25T12:00:00", _st(autopilot="2026-12-24T06:31", money_report="2026-12-24",
                                                profit_view="2026-12-24"), {}, RE, True)
    p = {x["job"]: x["status"] for x in wd.problems(r)}
    assert p == {"scheduler heartbeat": "late", "autopilot": "late"}
    assert {x["job"]: x["status"] for x in r}["bing"] == "pending"


def test_before_grace_only_yesterday_is_required():
    now = datetime(2026, 12, 25, 9, 0)
    r = wd.check(now, "2026-12-25T08:59:00", _st(autopilot="2026-12-24T06:31"), {}, {}, True)
    assert wd.problems(r) == []


def test_stuck_run_and_late_weekly():
    now = datetime(2026, 12, 25, 12, 0)
    r = wd.check(now, "2026-12-25T11:30:00", _st(autopilot="2026-12-25T06:31", profit_view="2026-12-15"),
                 {"state": "running", "phase": "refreshing profit_view.py", "at": "2026-12-25T07:00:00"},
                 {"profit_view": 7}, True)
    p = {x["job"]: x["status"] for x in wd.problems(r)}
    assert p == {"autopilot run": "stuck", "profit_view": "late"}


def test_autopilot_off_is_not_an_alarm():
    r = wd.check(datetime(2026, 12, 25, 12), "2026-12-25T11:30:00", {}, {}, RE, False)
    assert wd.problems(r) == [] and r[1]["status"] == "off"


def test_health_endpoint_is_public_and_bell_dedupes(tmp_path, monkeypatch):
    import json
    import web.app as app_mod
    monkeypatch.setattr(app_mod, "DATA_PATH", tmp_path)
    monkeypatch.setattr(app_mod, "NOTIFICATIONS_PATH", tmp_path / "n.json")
    d = app_mod.app.test_client().get("/health").get_json()
    assert d["ok"] is False and {"job": "scheduler heartbeat", "status": "missing"} in d["problems"]
    assert "detail" not in json.dumps(d)          # no business detail on the public endpoint
    app_mod._watchdog_alert()
    app_mod._watchdog_alert()
    notes = json.loads((tmp_path / "n.json").read_text())
    assert len([n for n in notes if n["type"] == "watchdog"]) == len({n["message"] for n in notes})
