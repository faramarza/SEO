"""Paid Search rebuilt on real data (Dec 23 2026)."""
from src.analysis import paid_live as pl


def test_totals_and_tracking_gap():
    camps = pl.campaign_table([{"campaign": "Name Trains PMAX-Real", "cost": 600, "value": 900, "conversions": 10},
                               {"campaign": "Carpets", "cost": 200, "value": 0, "conversions": 0}])
    assert camps[0]["roas"] == 1.5 and camps[1]["roas"] == 0.0
    t = pl.totals(camps, {"count": 50, "revenue": 4000})
    assert t["spend"] == 800 and t["spend_per_order"] == 16 and t["tracking_gap"] is True


def test_wasted_terms_needs_cost_and_zero_conversions():
    terms = [{"term": "Free Name Train Printable", "campaign": "S", "cost": 10, "clicks": 4, "conversions": 0},
             {"term": "free name train printable", "campaign": "S", "cost": 8, "clicks": 3, "conversions": 0},
             {"term": "name train", "campaign": "S", "cost": 90, "clicks": 40, "conversions": 3},
             {"term": "wooden toys", "campaign": "S", "cost": 5, "clicks": 2, "conversions": 0}]
    w = pl.wasted_terms(terms)
    assert [x["term"] for x in w] == ["free name train printable"] and w[0]["cost"] == 18


def test_organic_overlap():
    terms = [{"term": "alphabet trains", "cost": 30, "clicks": 12}, {"term": "name train", "cost": 50, "clicks": 20}]
    gsc = {"alphabet trains": {"position": 1.2, "clicks": 40}, "name train": {"position": 6.0, "clicks": 30}}
    o = pl.organic_overlap(terms, gsc)
    assert [x["term"] for x in o] == ["alphabet trains"]


def test_keyword_ideas_drop_junk():
    rows = [{"query": "any other ideas?", "clicks": 5}, {"query": "8letters.net", "clicks": 3},
            {"query": "2.5", "clicks": 3}, {"query": "personalized wooden stools", "clicks": 3, "page": "/s.html"},
            {"query": "name train", "clicks": 9}, {"query": "kids", "clicks": 9},
            {"query": "wooden name puzzle", "clicks": 1}]
    ideas = pl.keyword_ideas(rows, ad_terms={"name train"})
    assert [i["query"] for i in ideas] == ["personalized wooden stools"]


def test_keyword_ideas_skip_blog_pages():
    rows = [{"query": "dance games for kids", "clicks": 9, "page": "https://x.com/blog/51-dance"},
            {"query": "wooden name puzzle", "clicks": 7, "page": "https://x.com/wooden-name-puzzles.html"}]
    assert [i["query"] for i in pl.keyword_ideas(rows, set())] == ["wooden name puzzle"]
