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
