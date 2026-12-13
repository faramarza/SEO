import json
from datetime import datetime, timedelta

import pytest

from src.analysis import reddit_helper as rh

SERPER = {"organic": [
    {"title": "Gift ideas for my 3 year old nephew? : r/GiftIdeas",
     "link": "https://www.reddit.com/r/GiftIdeas/comments/1abc23x/gift_ideas_for_my_3_year_old_nephew/",
     "snippet": "Something personal, not plastic..."},
    {"title": "Need Advice on Productive Activities for Active Boys : r/ECEProfessionals",
     "link": "https://www.reddit.com/r/ECEProfessionals/comments/1xzsy2o/x/", "snippet": "rolling on the carpet"},
    {"title": "Not a thread", "link": "https://www.reddit.com/r/Teachers/wiki/index"}]}


def test_parse_and_merge_offers():
    a = rh.parse_results(SERPER, ["name_train"])
    b = rh.parse_results(SERPER, ["name_puzzle"])
    assert len(a) == 2 and a[0]["id"] == "1abc23x" and a[0]["title"] == "Gift ideas for my 3 year old nephew?"
    c = rh.candidates(a + b, seen=set())
    gift = [t for t in c if t["id"] == "1abc23x"][0]
    assert gift["offers"] == ["name_puzzle", "name_train"]
    assert rh.candidates(a, seen={"1abc23x", "1xzsy2o"}) == []


@pytest.mark.parametrize("title,ok", [
    # the junk Frank saw on Dec 13: vents, news, staffing
    ("Favorite teacher hack for keeping your sanity", False),
    ("Does anyone else feel like ratio sucks for closing ? How ...", False),
    ("started a new job and i hate it. i want to quit.", False),
    ("So pissed at a new licensing rule!", False),
    ("Misogyny and Early Education", False),
    ("VPK Ratios", False),
    ("Neighboring district closed last week until after ...", False),
    # real requests
    ("Holiday Gifts for Guides", True),
    ("Best gift ideas for 3yo that don't take up space?", True),
    ("Looking for a durable classroom rug", True),
    ("What should I get my granddaughter for her first birthday", True),
])
def test_looks_like_request(title, ok):
    assert rh.looks_like_request({"title": title}) is ok


def test_prompt_has_facts_and_mode():
    t = {"sub": "GiftIdeas", "title": "gift?", "snippet": "help", "offers": ["name_train"]}
    p = rh.user_prompt(t, False)
    assert "Maple Landmark" in p and "Do NOT mention the store" in p and "classroom" not in p
    assert "Full disclosure" in rh.user_prompt(t, True)


def test_clean_reply():
    text = ("A name puzzle is a nice keepsake. My kids loved ours. Full disclosure: I run a small toy shop "
            "(Alphabet Trains), so I'm biased. See https://alphabet-trains.com/x.html for options.")
    warm = rh.clean_reply(text, mention=False)
    assert "Alphabet Trains" not in warm and "http" not in warm and "loved" not in warm
    assert "Full disclosure" in rh.clean_reply(text, mention=True)


def test_visible_hides_nonfits_old_and_skipped():
    now = datetime(2026, 12, 13, 12, 0)
    f = lambda d: (now - timedelta(days=d)).isoformat(timespec="minutes")
    threads = [{"id": "a", "status": "new", "fits": True, "found": f(1)},
               {"id": "b", "status": "new", "fits": False, "found": f(1)},
               {"id": "c", "status": "new", "fits": True, "found": f(20)},
               {"id": "d", "status": "skipped", "fits": True, "found": f(1)},
               {"id": "e", "status": "posted", "fits": True, "found": f(40)}]
    assert [t["id"] for t in rh.visible(threads, now)] == ["a", "e"]


def test_link_has_utm():
    assert rh.link_for("classroom_rug").startswith("https://alphabet-trains.com/classroom-rugs.html?utm_source=reddit")
    assert rh.link_for("nope") == ""


app_mod = pytest.importorskip("web.app")


def test_find_keeps_only_fits(monkeypatch, tmp_path):
    monkeypatch.setattr(app_mod, "_RD_FILE", tmp_path / "rd.json")
    monkeypatch.setattr(app_mod, "_serper_search", lambda q: SERPER if "3 year old" in q else {"organic": []})
    monkeypatch.setattr(app_mod, "_reddit_body", lambda url: "")
    monkeypatch.setattr(app_mod, "_llm_json", lambda s, p, c, max_tokens=700: (
        {"fits": True, "offer": "name_train", "why": "asks for a personal gift for a 3 year old",
         "reply": "A wooden name train is a nice keepsake. Full disclosure: I run a small toy shop (Alphabet Trains)."},
        None) if "nephew" in p else ({"fits": False, "offer": "", "reply": ""}, None))
    c = app_mod.app.test_client()
    with c.session_transaction() as s:
        s["logged_in"] = True
        s["user"] = "t"
    r = c.post("/api/reddit/find")
    if r.status_code in (302, 401):
        pytest.skip("login wall")
    assert r.get_json()["new"] == 1
    d = json.loads((tmp_path / "rd.json").read_text())
    assert d["threads"][0]["draft"] == "A wooden name train is a nice keepsake."   # store line off by default
    assert d["threads"][0]["link"].startswith("https://alphabet-trains.com/name-trains.html")
    assert "1xzsy2o" not in d["rejected"]            # never judged: title is not a request
    shown = c.get("/api/reddit").get_json()["threads"]
    assert [t["id"] for t in shown] == ["1abc23x"]
    assert c.post("/api/reddit/find").get_json()["new"] == 0
    c.post("/api/reddit/mark", json={"id": "1abc23x", "status": "posted", "draft": "edited"})
    d = json.loads((tmp_path / "rd.json").read_text())
    assert d["threads"][0]["status"] == "posted" and d["threads"][0]["draft"] == "edited"
