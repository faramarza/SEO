"""Money-page link priority (ADR 0013)."""
import json
from datetime import date

import web.app as app_mod
from src.analysis import money_links as ml

B = "https://alphabet-trains.com"


def _r(path, kind, pos, impr, out=()):
    return {"url": B + path, "asset_type": kind, "gsc_position": pos, "gsc_impressions": impr,
            "page_metadata": {"title": path, "internal_outlinks": [{"target_url": B + t} for t in out]}}


RESULTS = [
    _r("/montessori-mirrors.html", "category", 10.3, 4931),
    _r("/name-trains.html", "category", 7.3, 12565),
    _r("/tiny.html", "category", 9.0, 100),
    _r("/top.html", "category", 2.0, 9000),
    _r("/blog/x", "blog", 9.0, 11580),
] + [_r(f"/p{i}.html", "product", 3, 10, out=["/name-trains.html"]) for i in range(40)]


def test_weak_pages_need_demand_position_and_few_links():
    weak = ml.weak_money_pages(RESULTS)
    assert [w["path"] for w in weak] == ["/montessori-mirrors.html"]      # name-trains has 40 links, others fail
    assert weak[0]["inlinks"] == 0 and weak[0]["position"] == 10.3


def test_prioritize_moves_money_jobs_first_and_their_links_first():
    weak = ml.weak_money_pages(RESULTS)
    groups = [{"source_url": B + "/a.html", "links": [{"target_url": B + "/blog/x"}]},
              {"source_url": B + "/b.html", "links": [{"target_url": B + "/blog/y"},
                                                      {"target_url": B + "/montessori-mirrors.html"}]}]
    out = ml.prioritize(groups, weak)
    assert out[0]["source_url"].endswith("/b.html") and out[0]["money_page"]
    assert out[0]["links"][0]["target_url"].endswith("/montessori-mirrors.html")
    assert out[1]["source_url"].endswith("/a.html")


def test_blog_jobs_only_from_blog_sources_and_outreach_order():
    weak = ml.weak_money_pages(RESULTS)
    groups = [{"source_type": "blog", "source_title": "Mirror play", "source_url": B + "/blog/m",
               "links": [{"target_url": B + "/montessori-mirrors.html", "anchor": "Montessori mirrors"}]},
              {"source_type": "category", "source_url": B + "/c.html",
               "links": [{"target_url": B + "/montessori-mirrors.html", "anchor": "x"}]}]
    jobs = ml.blog_paste_jobs(groups, weak)
    assert len(jobs) == 1 and jobs[0]["paste"] == '<p>See our <a href="/montessori-mirrors.html">Montessori mirrors</a>.</p>'
    pros = [{"domain": "a", "target_url": B + "/x.html"}, {"domain": "b", "target_url": B + "/montessori-mirrors.html"}]
    assert [p["domain"] for p in ml.outreach_order(pros, weak)] == ["b", "a"]


def test_worker_writes_jobs_expires_and_keeps_hot_jobs(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "DATA_PATH", tmp_path)
    monkeypatch.setattr(app_mod, "_POPULAR", tmp_path / "popular_now.json")
    (tmp_path / "latest_evaluation.json").write_text(json.dumps({"results": RESULTS}))
    monkeypatch.setattr(app_mod, "_ta_interlink_plan", lambda: {"groups": [
        {"source_type": "blog", "source_title": "Mirror play", "source_url": B + "/blog/m",
         "links": [{"target_url": B + "/montessori-mirrors.html", "anchor": "Montessori mirrors"}]}]})
    (tmp_path / "popular_now.json").write_text(json.dumps({"blog_jobs": {"g1|/blog/z": {"sku": "g1", "status": "open"}}}))
    st = {"log": []}
    app_mod._ap_money_blog_jobs(st, date(2027, 1, 11))
    jobs = json.loads((tmp_path / "popular_now.json").read_text())["blog_jobs"]
    money = [j for j in jobs.values() if j.get("kind") == "money"]
    assert len(money) == 1 and money[0]["status"] == "open" and jobs["g1|/blog/z"]["status"] == "open"
    d = app_mod.app.test_client().get("/api/money-links").get_json()
    assert d["weak"][0]["path"] == "/montessori-mirrors.html" and len(d["blog_jobs"]) == 1   # money jobs only
    # the page moves up: its job expires, the hot-product job is untouched
    moved = [dict(r) for r in RESULTS]
    moved[0]["gsc_position"] = 3.0
    (tmp_path / "latest_evaluation.json").write_text(json.dumps({"results": moved}))
    app_mod._ap_money_blog_jobs(st, date(2027, 1, 18))
    jobs = json.loads((tmp_path / "popular_now.json").read_text())["blog_jobs"]
    assert [j["status"] for j in jobs.values() if j.get("kind") == "money"] == ["expired"]
    assert jobs["g1|/blog/z"]["status"] == "open"


def test_review_money_page_waits_21_days_after_new_links():
    weak = ml.weak_money_pages(RESULTS)
    groups = [{"source_url": B + "/b.html", "links": [{"target_url": B + "/montessori-mirrors.html"}]}]
    assert ml.prioritize(groups, weak, {"/montessori-mirrors.html"}) == []      # no new links to it anywhere yet
    mixed = [{"source_url": B + "/c.html", "links": [{"target_url": B + "/montessori-mirrors.html"},
                                                     {"target_url": B + "/blog/x"}]}]
    out = ml.prioritize(mixed, weak, {"/montessori-mirrors.html"})
    assert [lk["target_url"] for lk in out[0]["links"]] == [B + "/blog/x"]


def test_review_stale_or_missing_evaluation_alarms_and_changes_nothing(tmp_path, monkeypatch):
    import os
    monkeypatch.setattr(app_mod, "DATA_PATH", tmp_path)
    monkeypatch.setattr(app_mod, "_POPULAR", tmp_path / "popular_now.json")
    jobs = {"money|/blog/m|/montessori-mirrors.html": {"kind": "money", "product": "/montessori-mirrors.html",
                                                        "status": "open"}}
    (tmp_path / "popular_now.json").write_text(json.dumps({"blog_jobs": jobs}))
    st = {"log": []}
    logged = []
    monkeypatch.setattr("src.analysis.autopilot.log", lambda s, w, m, ok=True, *a: logged.append((m, ok)))
    app_mod._ap_money_blog_jobs(st, date(2027, 1, 11))                      # no evaluation at all
    assert logged[-1][1] is False and "no Search Console evaluation" in logged[-1][0]
    f = tmp_path / "latest_evaluation.json"
    f.write_text(json.dumps({"results": RESULTS}))
    old = f.stat().st_mtime - 40 * 86400
    os.utime(f, (old, old))
    app_mod._ap_money_blog_jobs(st, date(2027, 1, 11))                      # 40 days old
    assert logged[-1][1] is False and "35 days" in logged[-1][0]
    assert json.loads((tmp_path / "popular_now.json").read_text())["blog_jobs"] == jobs   # nothing expired
