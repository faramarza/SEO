"""'Popular right now' line on categories of hot products (ADR 0012 part 2)."""
import json
from datetime import date

import web.app as app_mod
from src.analysis import popular_now as pn


def test_block_replaces_and_removes_without_touching_the_rest():
    desc = "<p>Our tables.</p><!-- governor-related-links --><div>x</div><!-- /governor-related-links -->"
    b = pn.build_block([("/a.html", "A & B"), ("/b.html", "C")])
    once = pn.set_block(desc, b)
    assert once.startswith(desc) and 'href="/a.html">A &amp; B</a>' in once
    assert pn.current_paths(once) == ["/a.html", "/b.html"]
    twice = pn.set_block(once, pn.build_block([("/c.html", "D")]))
    assert pn.current_paths(twice) == ["/c.html"] and twice.count(pn.MARK_START) == 1
    assert pn.set_block(twice, "") == desc


def test_path_of():
    assert pn.path_of("https://www.alphabet-trains.com/x/y.html?z=1") == "/x/y.html"
    assert pn.path_of("y.html") == "/y.html"


def _prio(sku, impr):
    return {"sku": sku, "name": sku.upper(), "url": f"https://s.com/{sku}.html", "impressions": impr}


def test_plan_limits_and_order():
    prio = [_prio(f"p{i}", 100 - i) for i in range(5)]
    cats = {f"p{i}": ["10", "20", "30"] for i in range(5)}
    info = {"10": {"name": "A", "path": "/a.html", "active": True, "impressions": 500},
            "20": {"name": "B", "path": "/b.html", "active": True, "impressions": 900},
            "30": {"name": "C", "path": "/c.html", "active": False, "impressions": 9999}}
    p = pn.plan(prio, cats, info, {}, set())
    assert [w["cid"] for w in p["writes"]] == ["20", "10"]               # most-seen first, inactive skipped
    assert all(len(w["items"]) == 3 for w in p["writes"])                # max 3 per page
    assert p["writes"][0]["items"][0] == ("/p0.html", "P0")


def test_plan_skips_unchanged_recent_and_removes_stale():
    prio = [_prio("a", 50)]
    info = {"10": {"name": "A", "path": "/a-cat.html", "active": True, "impressions": 1},
            "20": {"name": "B", "path": "/b-cat.html", "active": True, "impressions": 2}}
    p = pn.plan(prio, {"a": ["10", "20"]}, info, {"10": ["/a.html"], "99": ["/old.html"]}, {"/b-cat.html"})
    assert p["writes"] == [] and p["removals"] == ["99"] and "3 weeks" in p["skipped"][0]


class FakeMC:
    def __init__(self):
        self.desc = {11: "<p>Sensory tables.</p>"}
        self.writes = []

    def category_by_url_key(self, k):
        return {"id": 305}

    def product_category_links(self, sku):
        return [{"category_id": 11, "position": 0}, {"category_id": 305, "position": 0}, {"category_id": 2, "position": 0}], 4, "simple"

    def category_raw(self, cid):
        return {"name": "Sensory Tables", "is_active": True, "level": 3,
                "custom_attributes": [{"attribute_code": "url_path", "value": "sensory-tables"}]}

    def _attr(self, obj, code):
        return next((a["value"] for a in obj.get("custom_attributes") or [] if a["attribute_code"] == code), None)

    def scoped_description(self, kind, cid):
        return {"store": self.desc[cid], "global": self.desc[cid], "override": False}

    def update_category_description(self, cid, new):
        self.writes.append(cid)
        self.desc[cid] = new


def test_worker_writes_logs_and_undo(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "DATA_PATH", tmp_path)
    monkeypatch.setattr(app_mod, "_POPULAR", tmp_path / "popular_now.json")
    monkeypatch.setattr(app_mod, "_GOV_CHANGES", tmp_path / "governor_changes.json")
    fake = FakeMC()
    monkeypatch.setattr("src.data_sources.magento_client.MagentoClient", lambda *a, **k: fake)
    monkeypatch.setattr(app_mod, "_hot_seo_priority", lambda results=None: {"priority": [
        {"sku": "g1", "name": "Sensory Table", "url": "https://s.com/sensory-table.html", "impressions": 300,
         "query": "sensory table"}]})
    monkeypatch.setattr("scripts.link_sources.list_posts", lambda mc: [
        {"name": "Best sensory tables for preschool", "url_key": "best-sensory-tables",
         "content": "<p>A sensory table invites play. Our sensory table picks follow.</p>"}])
    (tmp_path / "latest_evaluation.json").write_text(json.dumps({"results": []}))
    st = {"log": []}
    done = app_mod._ap_popular_now(st, date(2027, 1, 11), set())
    assert fake.writes == [11] and pn.current_paths(fake.desc[11]) == ["/sensory-table.html"]
    assert done and "sensory-tables.html" in done[0]
    ch = json.loads((tmp_path / "governor_changes.json").read_text())
    assert ch[-1]["type"] == "links" and ch[-1]["undo"]["endpoint"] == "/api/popular/undo"
    state = json.loads((tmp_path / "popular_now.json").read_text())
    assert state["applied"]["11"] == ["/sensory-table.html"]
    jobs = list(state["blog_jobs"].values())
    assert jobs and jobs[0]["post"] == "Best sensory tables for preschool" and "/sensory-table.html" in jobs[0]["paste"]
    # second run: nothing changed, nothing written
    app_mod._ap_popular_now(st, date(2027, 1, 18), set())
    assert fake.writes == [11]
    # undo removes the line and keeps it off
    r = app_mod.app.test_client().post("/api/popular/undo", json={"cid": "11"})
    assert r.get_json()["success"] and pn.current_paths(fake.desc[11]) == [] and fake.desc[11] == "<p>Sensory tables.</p>"
    app_mod._ap_popular_now(st, date(2027, 1, 25), set())
    assert pn.current_paths(fake.desc[11]) == []


def test_blog_job_status_endpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "_POPULAR", tmp_path / "p.json")
    (tmp_path / "p.json").write_text(json.dumps({"blog_jobs": {"k": {"status": "open"}}}))
    c = app_mod.app.test_client()
    assert c.post("/api/popular/blog-job", json={"key": "k", "status": "pasted"}).get_json()["success"]
    assert c.post("/api/popular/blog-job", json={"key": "k", "status": "bad"}).status_code == 400
    assert c.post("/api/popular/undo", json={"cid": "abc"}).status_code == 400


def _setup(tmp_path, monkeypatch, prio):
    monkeypatch.setattr(app_mod, "DATA_PATH", tmp_path)
    monkeypatch.setattr(app_mod, "_POPULAR", tmp_path / "popular_now.json")
    monkeypatch.setattr(app_mod, "_GOV_CHANGES", tmp_path / "governor_changes.json")
    fake = FakeMC()
    monkeypatch.setattr("src.data_sources.magento_client.MagentoClient", lambda *a, **k: fake)
    monkeypatch.setattr(app_mod, "_hot_seo_priority", lambda results=None: {"priority": prio})
    monkeypatch.setattr("scripts.link_sources.list_posts", lambda mc: [])
    (tmp_path / "latest_evaluation.json").write_text(json.dumps({"results": []}))
    return fake


P1 = {"sku": "g1", "name": "Sensory Table", "url": "https://s.com/sensory-table.html", "impressions": 300,
      "query": "sensory table"}


def test_review_autopilot_page_undo_works_and_marks_change(tmp_path, monkeypatch):
    fake = _setup(tmp_path, monkeypatch, [P1])
    app_mod._ap_popular_now({"log": []}, date(2027, 1, 11), set())
    ch = json.loads((tmp_path / "governor_changes.json").read_text())[-1]
    monkeypatch.setattr(app_mod, "_ap_internal",
                        lambda m, ep, payload: app_mod.app.test_client().post(ep, json=payload).get_json())
    r = app_mod.app.test_client().post("/api/autopilot/undo", json={"undo": ch["undo"]}).get_json()
    assert r["success"] and pn.current_paths(fake.desc[11]) == []
    assert json.loads((tmp_path / "governor_changes.json").read_text())[-1]["undone"]


def test_review_plans_from_live_page_not_record(tmp_path, monkeypatch):
    fake = _setup(tmp_path, monkeypatch, [P1])
    # record claims the line is there, but a revert wiped it: the run must put it back
    (tmp_path / "popular_now.json").write_text(json.dumps({"applied": {"11": ["/sensory-table.html"]}}))
    app_mod._ap_popular_now({"log": []}, date(2027, 1, 11), set())
    assert pn.current_paths(fake.desc[11]) == ["/sensory-table.html"]
    # product stops qualifying: line comes off, earlier change entry is superseded (no grading of gone links)
    monkeypatch.setattr(app_mod, "_hot_seo_priority", lambda results=None: {"priority": []})
    app_mod._ap_popular_now({"log": []}, date(2027, 1, 18), set())
    assert pn.current_paths(fake.desc[11]) == []
    ch = json.loads((tmp_path / "governor_changes.json").read_text())
    assert ch[0]["superseded"] and ch[0]["undone"] == "2027-01-18"


def test_review_interlink_revert_keeps_live_line():
    original = "<p>Text.</p>"
    live = pn.set_block("<p>Text.</p><!-- governor-related-links -->x<!-- /governor-related-links -->",
                        pn.build_block([("/now.html", "Now")]))
    restored = pn.set_block(original, pn.get_block(live))
    assert pn.current_paths(restored) == ["/now.html"] and "related-links" not in restored


def test_review_names_not_double_escaped_and_shrink_allowed_on_recent_page():
    assert ">A &amp; B<" in pn.build_block([("/a.html", "A &amp; B")])
    info = {"10": {"name": "A", "path": "/Cat.html", "active": True, "impressions": 1}}
    p = pn.plan([_prio("a", 9)], {"a": ["10"]}, info, {"10": ["/a.html", "/old.html"]}, {"/cat.html"})
    assert p["writes"] and p["writes"][0]["items"] == [("/a.html", "A")]     # shrinking a recent page is allowed
    p = pn.plan([_prio("a", 9), _prio("b", 8)], {"a": ["10"], "b": ["10"]}, info, {"10": ["/a.html"]}, {"/CAT.html"})
    assert p["writes"] == []                                                 # growing it is not (case-insensitive)


def test_review2_superseded_entries_not_graded():
    from src.analysis import scheduled_checks as sc
    e = [{"id": "G1", "check": "2027-01-01", "superseded": True}, {"id": "G2", "check": "2027-01-01"}]
    assert [x["id"] for x in sc.due_entries(e, {}, date(2027, 2, 1))] == ["G2"]
