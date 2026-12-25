from datetime import date

from src.analysis import ap_report as rp

T = date(2026, 12, 25)
LOG = [{"at": "2026-12-23T00:06", "worker": "links", "ok": True, "message": "Added 8 link(s) on /montessori-toys.html"},
       {"at": "2026-12-24T06:31", "worker": "content", "ok": False, "message": "Draft left: /montessori-mirrors.html shows a CMS block"},
       {"at": "2026-12-25T06:31", "worker": "content", "ok": False, "message": "Draft left: /kids-chairs.html shows a CMS block"},
       {"at": "2026-12-25T06:40", "worker": "content", "ok": False, "message": "Draft left: /x.html shows a CMS block"}]
CH = [{"id": "G1", "auto": True, "date": "2026-11-01", "pages": ["https://alphabet-trains.com/a.html"], "type": "links"},
      {"id": "G2", "auto": True, "date": "2026-11-20", "pages": ["/a.html"], "type": "links"},
      {"id": "G3", "auto": True, "date": "2026-12-23", "pages": ["/b.html"], "type": "links", "undone": True},
      {"id": "G4", "auto": True, "date": "2026-12-24", "pages": ["/c.html"], "type": "content"}]
GR = {"G1": {"verdict": "DID NOT WORK", "before": {"position": 9}, "after": {"position": 14}},
      "G2": {"verdict": "DID NOT WORK", "before": {"position": 10}, "after": {"position": 15}}}


def test_report_counts_and_outcomes():
    r = rp.build(LOG, CH, GR, [{"status": "applied", "created_at": "2026-12-22"}], [], "7d", T)
    assert r["actions"] == {"links": 1} and r["failures"] == {"content": 3}
    assert r["outcomes"] == {"undone": 1, "waiting for its 6-week grade": 1} and r["changes_made"] == 2
    a = rp.build(LOG, CH, GR, [], [], "all", T)
    assert a["outcomes"]["DID NOT WORK"] == 2 and a["weeks"][0]["changes"] == 1   # starts at the first active week


def test_self_feeding():
    assert rp.avoid_pages(CH, GR) == {"/a.html": "2 changes graded DID NOT WORK"}
    assert rp.fail_streaks(LOG) == {"content": 3}
    imp = rp.improvements(LOG, {"links"}, rp.avoid_pages(CH, GR),
                          [{"name": "Bing", "level": "info", "text": "BLOCKED: not connected"}], T)
    assert imp[0]["what"].startswith("content: Draft left: <page> shows a CMS block") and imp[0]["times"] == 3
    assert any("paused" in i["what"] for i in imp) and any("Bing" in i["what"] for i in imp)



def test_report_endpoint(tmp_path, monkeypatch):
    import web.app as app_mod
    monkeypatch.setattr(app_mod, "DATA_PATH", tmp_path)
    c = app_mod.app.test_client()
    r = c.get("/api/autopilot/report?period=30d").get_json()
    assert "weeks" in r and "improvements" in r
    assert c.get("/api/autopilot/report?period=bad").status_code == 400
