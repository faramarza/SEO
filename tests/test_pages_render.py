"""Every page must render (Dec 25 2026: a '{{' inside page JavaScript broke the Autopilot page with a 500,
and the unit tests never opened the page)."""
import pytest

import web.app as app_mod

PAGES = [r.rule for r in app_mod.app.url_map.iter_rules()
         if "GET" in r.methods and not r.arguments and not r.rule.startswith(("/api/", "/static", "/feeds/", "/logout"))]


@pytest.mark.parametrize("path", PAGES)
def test_page_renders(path, tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "DATA_PATH", tmp_path)
    r = app_mod.app.test_client().get(path)
    assert r.status_code < 500, f"{path} answered {r.status_code}"


def test_dec26_tracking_compares_same_days(tmp_path, monkeypatch):
    """GSC 28 days vs GA4 since the clean date must not read as CRITICAL (Frank, Dec 26)."""
    import json
    import os
    from datetime import datetime, date
    monkeypatch.setattr(app_mod, "DATA_PATH", tmp_path)
    monkeypatch.setenv("GA4_CLEAN_FROM", "2026-12-11")
    rows = [{"url": f"https://s.com/p{i}.html", "asset_type": "product", "gsc_clicks": 56, "gsc_impressions": 900,
             "ga4_sessions": 26} for i in range(10)]
    rows.append({"url": "https://s.com/tiny.html", "asset_type": "product", "gsc_clicks": 5, "ga4_sessions": 0})
    f = tmp_path / "latest_evaluation.json"
    f.write_text(json.dumps({"results": rows}))
    t = datetime(2026, 12, 24, 12).timestamp()
    os.utime(f, (t, t))
    s = app_mod.app.test_client().get("/api/data-quality").get_json()["summary"]
    assert s["ga4_days"] == 13 and s["status"] == "healthy" and 0.9 < s["site_ratio"] < 1.1
    assert s["zero_sessions"] == 0          # 5 clicks over 28 days is too few to judge
