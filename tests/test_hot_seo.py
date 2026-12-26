"""Hot at the maker -> SEO priority (ADR 0012)."""
from datetime import date

from src.analysis import hot_seo, seo_loop

TODAY = date(2027, 1, 10)


def _row(sku, **kw):
    r = {"sku": sku, "name": sku.upper(), "verdict": "PUSH", "weeks_selling": 4, "sold": 40, "early": False,
         "url_key": sku}
    r.update(kw)
    return r


def _ev(key, impr=300, pos=12.0):
    return {"url": f"https://www.alphabet-trains.com/{key}.html", "asset_type": "product", "gsc_impressions": impr,
            "top_queries": [{"query": f"{key} toy", "impressions": impr, "position": pos}]}


def test_qualifying_product_is_prioritised_with_reason():
    out = hot_seo.priority([_row("a")], [], [_ev("a")], {"a": 120.0}, TODAY)
    assert [r["sku"] for r in out["priority"]] == ["a"]
    r = out["priority"][0]
    assert r["query"] == "a toy" and r["position"] == 12.0 and "40 sold over 4 weeks" in r["reason"]


def test_each_gate_lists_the_reason_instead_of_hiding():
    rows = [_row("early", early=True), _row("oneoff", verdict="ONE-OFF"), _row("off", verdict="TURN ON"),
            _row("thin", weeks_selling=2), _row("loser"), _row("quiet"), _row("deep"), _row("nopage", url_key="zz"),
            _row("already", verdict="ALREADY SELLING")]
    evs = [_ev("loser"), _ev("quiet", impr=20), _ev("deep", pos=45.0)]
    push = [{"at": "2027-01-05T09:00:00", "items": [{"sku": "oneoff"}, {"sku": "off"}]}]   # pushed, then went bad
    out = hot_seo.priority(rows, push, evs, {"loser": -15.0}, TODAY)
    why = {r["sku"]: r["why"] for r in out["not_yet"]}
    assert out["priority"] == []
    assert "trend" in why["early"] and "ONE-OFF" in why["oneoff"] and "switched off" in why["off"]
    assert "2 week" in why["thin"] and "lost money" in why["loser"] and "20 times" in why["quiet"]
    assert "#45" in why["deep"] and "not found" in why["nopage"]
    assert "already" not in why          # not pushed and not PUSH: not a hot candidate at all


def test_pushed_item_counts_even_if_list_now_says_already_selling_but_expires():
    push = [{"at": "2027-01-02T10:00:00", "items": [{"sku": "b"}]}]
    rows = [_row("b", verdict="ALREADY SELLING")]
    assert hot_seo.priority(rows, push, [_ev("b")], {}, TODAY)["priority"][0]["pushed"] == "2027-01-02"
    old = [{"at": "2026-10-01T10:00:00", "items": [{"sku": "b"}]}]
    assert hot_seo.priority(rows, old, [_ev("b")], {}, TODAY)["priority"] == []
    undone = [{"at": "2027-01-02T10:00:00", "undone": True, "items": [{"sku": "b"}]}]
    assert hot_seo.priority(rows, undone, [_ev("b")], {}, TODAY)["priority"] == []


def test_unknown_margin_allowed_but_flagged():
    r = hot_seo.priority([_row("c")], [], [_ev("c")], {}, TODAY)["priority"][0]
    assert r["margin_known"] is False and "margin not known" in r["reason"]


def test_seo_loop_puts_hot_first_and_keeps_safety_blocks():
    state = {"experiments": []}
    hot = hot_seo.priority([_row("d"), _row("e")], [], [_ev("d", impr=60), _ev("e", impr=80)], {}, TODAY)["priority"]
    ctr = [{"url": "https://www.alphabet-trains.com/big.html", "query": "big", "impressions": 5000, "position": 4,
            "actual_ctr": 0.5, "asset_type": "category"}]
    revenue = {"https://www.alphabet-trains.com/e.html": 99.0}
    cands, funnel = seo_loop.select_candidates(ctr, [], state, revenue_by_url=revenue, hot_rows=hot, limit=5)
    assert cands[0]["url"].endswith("/d.html") and cands[0]["arm"] == "hot"
    assert not any(c["url"].endswith("/e.html") for c in cands)          # revenue hands-off still applies
    assert funnel["hot_rows_in"] == 2 and any("hot product" in k for k in funnel["rejections"])


def test_review_findings_dec26():
    # pushed item that fell off the top-25 list is listed, not hidden
    push = [{"at": "2027-01-05T09:00:00", "items": [{"sku": "gone"}]}]
    out = hot_seo.priority([], push, [], {}, TODAY)
    assert out["not_yet"][0]["sku"] == "gone" and "no longer" in out["not_yet"][0]["why"]
    # list built before url_key existed says so instead of 'page not found'
    out = hot_seo.priority([_row("old", url_key=None)], [], [_ev("old")], {}, TODAY)
    assert "Refresh list" in out["not_yet"][0]["why"]
