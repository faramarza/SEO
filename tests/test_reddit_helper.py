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
    ("Holiday Gifts for Guides", False),
    ("Best gift ideas for 3yo that don't take up space?", True),
    ("Looking for a durable classroom rug", True),
    ("What should I get my granddaughter for her first birthday", True),
])
def test_looks_like_request(title, ok):
    assert rh.looks_like_request({"title": title}) is ok


def test_prompt_has_facts_and_reads_the_twist():
    t = {"sub": "GiftIdeas", "title": "gift?", "snippet": "help", "offers": ["name_train"]}
    p = rh.user_prompt(t)
    assert "Maple Landmark" in p and "PARENTS would hate" in p and "classroom_rug" not in p
    assert "things we do NOT sell" in p and "Full disclosure" not in p


def test_disclosure_added_by_governor_not_ai():
    out = rh.clean_reply("A name puzzle is nice. A play tent is fun.", mention=True)
    assert out.endswith(rh.DISCLOSURE) and out.count("Full disclosure") == 1


def test_worth_judging_frank_dec13_case():
    # r/Gifts: title cut by Google, post unreadable, 6 days old, 1.3K comments
    t = {"title": "What's a gift that a 3 and 6 year old would love but their ...", "body": ""}
    assert rh.worth_judging(t)[0] is False
    t = {"title": "Gift for my 3 year old niece?", "body": "", "age_days": 6}
    assert rh.worth_judging(t)[0] is False
    t = {"title": "Gift for my 3 year old niece?", "body": "x", "age_days": 1, "comments": 1300}
    assert rh.worth_judging(t)[0] is False
    t = {"title": "Gift for my 3 year old niece?", "body": "", "age_days": 1, "comments": 20}
    assert rh.worth_judging(t)[0] is True


def test_age_and_ad_check():
    assert rh.age_days("6 days ago") == 6 and rh.age_days("5 hours ago") == 0 and rh.age_days("") is None
    assert rh.ours_named("A name train, a name puzzle, or wooden train sets.") == ["name_train", "name_puzzle", "wooden_trains"]
    assert rh.ours_named("A name puzzle or a play tent.") == ["name_puzzle"]
    old = rh.parse_results({"organic": [{"title": "Gift ideas?", "date": "6 days ago",
                                         "link": "https://www.reddit.com/r/Gifts/comments/1yesmik/x/"}]}, ["name_train"])
    assert rh.candidates(old, set()) == []


def test_clean_reply():
    text = ("A name puzzle is a nice keepsake. My kids loved ours. Full disclosure: I run a small toy shop "
            "(Alphabet Trains), so I'm biased. See https://alphabet-trains.com/x.html for options.")
    warm = rh.clean_reply(text, mention=False)
    assert "Alphabet Trains" not in warm and "http" not in warm and "loved" not in warm
    assert "Full disclosure" in rh.clean_reply(text, mention=True)


def test_visible_hides_nonfits_old_and_skipped():
    now = datetime(2026, 12, 13, 12, 0)
    f = lambda d: (now - timedelta(days=d)).isoformat(timespec="minutes")
    threads = [{"id": "a", "status": "new", "fits": True, "found": f(1), "v": 4},
               {"id": "old_rules", "status": "new", "fits": True, "found": f(1)},
               {"id": "b", "status": "new", "fits": False, "found": f(1)},
               {"id": "c", "status": "new", "fits": True, "found": f(20), "v": 4},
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
    monkeypatch.setattr(app_mod, "_reddit_read", lambda url: {"body": "Something personal, not plastic, for my nephew who is 3.", "comments": 12, "age_days": 1})
    monkeypatch.setattr(app_mod, "_llm_json", lambda s, p, c, max_tokens=700: (
        {"fits": True, "offer": "name_train", "why": "asks for a personal gift for a 3 year old", "wants": "personal gift, 3yo",
         "asking": True, "wants_to_buy": True, "recipient": "child", "recipient_age_years": 3,
         "reply": "A wooden name train is a nice keepsake. A kids' cookbook works too. Full disclosure: I run a small toy shop (Alphabet Trains)."},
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
    assert d["threads"][0]["draft"] == "A wooden name train is a nice keepsake. A kids' cookbook works too."  # store line off
    assert d["threads"][0]["link"].startswith("https://alphabet-trains.com/name-trains.html")
    assert "1xzsy2o" not in d["rejected"]            # never judged: title is not a request
    shown = c.get("/api/reddit").get_json()["threads"]
    assert [t["id"] for t in shown] == ["1abc23x"]
    assert c.post("/api/reddit/find").get_json()["new"] == 0
    c.post("/api/reddit/mark", json={"id": "1abc23x", "status": "posted", "draft": "edited"})
    d = json.loads((tmp_path / "rd.json").read_text())
    assert d["threads"][0]["status"] == "posted" and d["threads"][0]["draft"] == "edited"


@pytest.mark.parametrize("offer,judged,ok", [
    # Frank, Dec 13: name train for frail elderly parents
    ("name_train", {"asking": True, "wants_to_buy": True, "recipient": "adult", "recipient_age_years": None}, False),
    # Frank, Dec 13: "The birthday gift our family made from five different cities" (sharing, not asking)
    ("story_book", {"asking": False, "recipient": "child", "recipient_age_years": 4}, False),
    ("name_train", {"asking": True, "wants_to_buy": True, "recipient": "child", "recipient_age_years": 0.4}, False),   # 5 month old
    ("name_train", {"asking": True, "wants_to_buy": True, "recipient": "child", "recipient_age_years": 3}, True),
    ("name_puzzle", {"asking": True, "wants_to_buy": True, "recipient": "child", "recipient_age_years": None}, True),
    ("classroom_rug", {"asking": True, "wants_to_buy": True, "recipient": "adult"}, False),                            # teacher gift
    ("classroom_rug", {"asking": True, "wants_to_buy": True, "recipient": "classroom"}, True),
])
def test_audience_rules(offer, judged, ok):
    assert rh.audience_ok(offer, judged)[0] is ok


def test_sharing_title_is_not_a_request():
    assert rh.looks_like_request({"title": "The birthday gift our family made from five different cities"}) is False
    assert rh.looks_like_request({"title": "What are we getting our frail parents for Christmas?"}) is True


def test_v4_needs_buy_intent_and_respects_christmas_cutoff():
    from datetime import date
    # Dec 23 2026: "how do I clean my train set" / "when to use a step stool" are not purchases
    assert rh.audience_ok("wooden_trains", {"asking": True, "wants_to_buy": False, "recipient": "child",
                                            "recipient_age_years": 4})[0] is False
    assert rh.audience_ok("name_train", {"asking": True, "wants_to_buy": True, "recipient": "child",
                                         "recipient_age_years": 4})[0] is True
    assert rh.too_late_for_holiday("Last-minute Christmas gift for a little one", date(2026, 12, 19))
    assert not rh.too_late_for_holiday("Last-minute Christmas gift", date(2026, 12, 10))
    assert not rh.too_late_for_holiday("Birthday gift for a 3 year old", date(2026, 12, 19))
    assert "wants_to_buy" in rh.user_prompt({"sub": "x", "title": "t", "snippet": "s", "offers": ["name_train"]})
