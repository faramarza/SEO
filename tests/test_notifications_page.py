import json

import web.app as app_mod


def test_notifications_page_and_mark_one(tmp_path, monkeypatch):
    path = tmp_path / "n.json"
    path.write_text(json.dumps([
        {"type": "outreach_ready", "severity": "info", "message": "5 ready", "timestamp": "2026-12-24T08:18:00", "read": False},
        {"type": "unknown_kind", "severity": "warning", "message": "x", "timestamp": "2026-12-23T08:00:00", "read": False}]))
    monkeypatch.setattr(app_mod, "NOTIFICATIONS_PATH", path)
    c = app_mod.app.test_client()
    assert c.get("/notifications").status_code == 200
    d = c.get("/api/notifications").get_json()
    assert d["unread"] == 2 and d["notifications"][0]["page"] == "/autopilot" and "page" not in d["notifications"][1]
    assert c.post("/api/notifications/mark-one", json={"timestamp": "2026-12-24T08:18:00", "message": "5 ready"}).get_json()["success"]
    assert c.get("/api/notifications").get_json()["unread"] == 1
    assert c.post("/api/notifications/mark-one", json={"timestamp": "nope", "message": "5 ready"}).status_code == 404
    app_mod._save_notification({"type": "autopilot", "severity": "info", "message": "new"})
    n = json.loads(path.read_text())[0]
    assert n["timestamp"] and n["read"] is False
