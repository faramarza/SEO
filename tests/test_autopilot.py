"""Autopilot decisions (Dec 23 2026)."""
from datetime import date

from src.analysis import autopilot as ap


def test_recently_changed_covers_all_workers():
    ch = [{"date": "2026-12-20", "pages": ["/a.html"], "source_page": "/cat.html"},
          {"date": "2026-10-01", "pages": ["/old.html"]}]
    loop = [{"url": "https://alphabet-trains.com/t.html", "status": "applied", "applied_at": "2026-12-15T06:00"}]
    r = ap.recently_changed(ch, loop, date(2026, 12, 23))
    assert {"/a.html", "/cat.html", "/t.html"} <= r and "/old.html" not in r


def test_link_job_only_category_sources_and_non_product_targets():
    groups = [{"source_url": "https://x.com/blog/p", "source_type": "blog", "links": [{"target_url": "/c.html", "target_type": "category"}]},
              {"source_url": "https://x.com/cat.html", "source_type": "category",
               "links": [{"target_url": "/p.html", "target_type": "product", "anchor": "p"},
                         {"target_url": "/blog/g", "target_type": "blog", "anchor": "g", "target_title": "Best Wooden Toys"}]}]
    job = ap.pick_link_job(groups, set())
    assert job["source_url"].endswith("/cat.html") and [l["target_url"] for l in job["links"]] == ["/blog/g"]
    assert ap.pick_link_job(groups, {"/cat.html"}) is None


def test_undo_only_auto_changes_that_failed():
    ch = [{"id": "G1", "auto": True, "undo": {"endpoint": "/x"}}, {"id": "G2", "auto": True, "undo": {"endpoint": "/x"}},
          {"id": "G3", "undo": {"endpoint": "/x"}}]
    grades = {"G1": {"verdict": "DID NOT WORK"}, "G2": {"verdict": "WORKED"}, "G3": {"verdict": "DID NOT WORK"}}
    assert [c["id"] for c in ap.due_undos(ch, grades)] == ["G1"]


def test_content_published_only_when_untouched():
    assert ap.content_ok({"page": "/kids-chairs.html", "fixes": []})[0]
    assert not ap.content_ok({"page": "/x.html", "fixes": ["moved out a product"]})[0]
    assert not ap.content_ok({"page": "/x.html", "create": True, "fixes": []})[0]


def test_pause_needs_enough_grades():
    grades = {str(i): {"verdict": "DID NOT WORK", "type": "links"} for i in range(5)}
    assert ap.paused_kinds({"links": 0.6, "retitle": 0.6}, grades) == {"links"}


def test_autopilot_runs_with_everything_off(monkeypatch, tmp_path):
    import web.app as app_mod
    monkeypatch.setattr(ap, "STATE_PATH", tmp_path / "ap.json")
    monkeypatch.setenv("GOVERNOR_AUTOPILOT", "off")
    app_mod._run_autopilot(date(2026, 12, 23))     # kill switch: returns without touching anything
    assert not (tmp_path / "ap.json").exists()


def test_second_run_is_refused_while_one_holds_the_lock(tmp_path, monkeypatch):
    import fcntl
    import web.app as app_mod
    monkeypatch.setattr(app_mod, "_AP_LOCK", tmp_path / "ap.lock")
    with open(tmp_path / "ap.lock", "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        assert app_mod._ap_running() is True
        assert app_mod._run_autopilot(date(2026, 12, 23)) == "busy"
    assert app_mod._ap_running() is False


def test_links_from_shopping_pages_only_to_shopping_articles():
    g = [{"source_url": "https://x.com/montessori-toys.html", "source_type": "category", "links": [
        {"target_url": "/blog/Montessori-is-bad", "target_type": "blog", "target_title": "Is Real Montessori Schooling Bad"},
        {"target_url": "/blog/quotes", "target_type": "blog", "target_title": "Maria Montessori Quotes"},
        {"target_url": "/blog/busy", "target_type": "blog", "target_title": "What Is a Montessori Busy Board?"},
        {"target_url": "/blog/9m", "target_type": "blog", "target_title": "Best Montessori Toys for 9 Months Old Baby"}]}]
    assert [l["target_url"] for l in ap.pick_link_job(g, set())["links"]] == ["/blog/busy", "/blog/9m"]


def test_undone_change_frees_the_page():
    ch = [{"date": "2026-12-23", "pages": ["/a.html"], "source_page": "/cat.html", "undone": "2026-12-23"}]
    assert ap.recently_changed(ch, [], date(2026, 12, 23)) == set()



def test_outreach_ready_and_followups():
    inst = [{"id": 1, "school": "Sunny Montessori", "status": "drafted",
             "draft": {"to": "info@sunny.org", "subject": "Hi", "body": "Text"}},
            {"id": 2, "school": "Old School", "status": "contacted", "contacted_at": "2026-12-01T09:00:00"},
            {"id": 3, "school": "No Draft", "status": "researched"}]
    links = [{"domain": "teachblog.com", "target_url": "/classroom-rugs.html",
              "draft": {"subject": "S", "body": "B", "emails": ["ed@teachblog.com"], "drafted_at": "2026-12-24"}},
             {"domain": "done.com", "draft": {"subject": "S", "body": "B", "emails": ["x@done.com"]}},
             {"domain": "forum.com", "draft": {"subject": "S", "body": "B", "emails": []}}]
    status = {"done.com": {"status": "contacted", "at": "2026-12-20T10:00:00"}}
    r = ap.outreach_ready(inst, links, status)
    assert [(x["source"], x["to"]) for x in r] == [("school", "info@sunny.org"), ("link", "ed@teachblog.com")]
    assert ap.followups_due(inst, status, date(2026, 12, 24)) == ["Old School"]



def test_greeting_only_for_real_names():
    for junk in ["Bio", "Search", "Lead", "Lead Guide", "Meet Our Staff", "Head of School", "", None, "office@x.org"]:
        assert ap.person_first_name(junk) == ""
    assert ap.person_first_name("Wendie Smith") == "Wendie"
    assert ap.person_first_name("Jeff O'Brien") == "Jeff"


def test_school_draft_rejects_personalized_products(monkeypatch):
    import web.app as app_mod
    p = {"school": "Sunny Montessori", "org_type": "school", "state": "VA", "email": "info@sunny.org",
         "contact_confidence": "verified", "evidence": {"fact": "Serves ages 3-6", "url": "https://sunny.org"}}
    settings = {"mailing_address": "1 Main St\nDanville, CA"}
    monkeypatch.setattr(app_mod, "_llm_json", lambda *a, **k: ({"subject": "Hi", "body": "We sell name trains and step stools."}, None))
    d, err = app_mod._inst_generate_draft(p, settings, {})
    assert d is None and "not for schools" in err
    monkeypatch.setattr(app_mod, "_llm_json", lambda *a, **k: ({"subject": "Classroom rugs", "body": "We supply classroom rugs and furniture. May we send links?"}, None))
    d, err = app_mod._inst_generate_draft(p, settings, {})
    assert err is None and d["version"] == 3 and "Team" in d["body"]
