from datetime import date

from src.analysis import advice_grades as ag
from src.analysis import cross_checks as cc
from src.analysis import spend_test as st


def test_buyable_and_line_availability():
    assert cc.buyable(None, None)[0] is False
    assert cc.buyable({"status": 2}, {"in_stock": True})[1] == "turned off"
    assert cc.buyable({"status": 1}, {"in_stock": False, "qty": 0})[1] == "out of stock"
    assert cc.buyable({"status": 1}, {"in_stock": None})[0] is None
    prods = [{"sku": f"R{i}", "name": f"Rug {i}", "line": "Rugs", "contribution": 100 - i} for i in range(12)]
    status = {p["sku"]: {"status": 1} for p in prods}
    stock = {p["sku"]: {"in_stock": i >= 5, "qty": 3 if i >= 5 else 0} for i, p in enumerate(prods)}
    a = cc.line_availability(prods, status, stock)["Rugs"]
    assert a["top"] == 10 and a["buyable"] == 5 and a["share"] == 0.5


def test_raise_is_held_when_products_cannot_be_bought():
    avail = {"Rugs": {"top": 10, "buyable": 5, "not_buyable": ["Rug 1 (out of stock)"], "unknown": 0, "share": 0.5}}
    r = cc.check_ads_row({"campaign": "Carpets _PMAX", "line": "carpets", "action": "raise 20%", "why": "x"},
                         avail, {}, {"carpets": "Rugs"})
    assert r["action"] == "hold" and r["suggested_before_checks"] == "raise 20%" and "only 5 of the top 10" in r["why"]
    r = cc.check_ads_row({"line": "carpets", "action": "cut 20%", "why": "x"}, avail, {}, {"carpets": "Rugs"})
    assert r["action"] == "cut 20%" and r["checks"]


def test_rank_decisions():
    r = cc.rank_decisions([{"title": "a"}, {"title": "b", "dollars": 50}, {"title": "c", "dollars": 200}])
    assert [x["title"] for x in r] == ["c", "b", "a"]


def test_advice_log_and_grades():
    log = ag.log_advice([], [{"campaign": "NT", "line": "name_trains", "action": "hold", "budget": 40}], date(2027, 3, 1))
    assert len(ag.log_advice(log, [{"campaign": "NT", "action": "hold"}], date(2027, 3, 4))) == 1
    g = ag.grade(log[0], 41, 500, 650)
    assert g["decided"] == "kept" and g["followed"] and g["change"] == 150 and g["counted"]
    g2 = ag.grade(dict(log[0], date="2026-12-07"), 50, 500, 400)
    assert g2["decided"] == "raised" and not g2["followed"] and not g2["counted"]
    assert ag.track_record([g, g2]) == {"hold": {"graded": 1, "profit_up": 1}}


def test_spend_test_never_starts_in_the_peak():
    assert st.earliest_start(date(2026, 12, 24)) == date(2027, 1, 19)     # baseline Jan 5-18, test Jan 19-Feb 1
    p = st.plan("NT", "name_trains", 40, 30, date(2026, 12, 24))
    assert p["budget_test"] == 52 and p["baseline"] == ["2027-01-05", "2027-01-18"] and p["test"][1] == "2027-02-01"
    orders = {"2027-01-0%d" % d: 2 for d in range(1, 10)}
    ev = st.evaluate({"baseline": ["2027-01-01", "2027-01-04"], "test": ["2027-01-05", "2027-01-08"]},
                     orders, {k: 20 for k in orders}, {k: 5 for k in orders})
    assert ev["net_change"] == 0 and "no clear difference" in ev["orders_verdict"]


def test_blind_spot_parsers():
    from src.analysis import blind_spots as bs
    m = bs.merchant_issues([
        {"offerId": "A", "productAttributes": {"title": "Rug"}, "productStatus": {"itemLevelIssues": [
            {"severity": "DISAPPROVED", "description": "Missing GTIN", "attribute": "gtin"}]}},
        {"offerId": "B", "productStatus": {"itemLevelIssues": [{"severity": "DEMOTED", "code": "x"}]}},
        {"offerId": "C"}])
    assert m["ok"] == 1 and m["disapproved"][0]["offer_id"] == "A" and "gtin" in m["disapproved"][0]["issues"][0]
    b = bs.bing_summary([{"Query": "name train", "Clicks": 3, "Impressions": 90, "AvgImpressionPosition": 6}],
                        [{"Date": "/Date(1766534400000)/", "InIndex": 812, "CrawlErrors": 4}])
    assert b["clicks"] == 3 and b["in_index"] == 812 and b["crawl_date"] == "2025-12-24"


def test_decisions_and_spend_test_endpoints(tmp_path, monkeypatch):
    import json
    import web.app as app_mod
    (tmp_path / "profit_view.json").write_text(json.dumps({"built": "2026-12-24", "orders": 10, "estimated_orders": 0,
        "budget": {"campaigns": [{"campaign": "Name Trains PMAX-Real", "line": "name_trains", "action": "raise 20%",
                                  "why": "x", "cost": 800, "budget": 40}]}}))
    (tmp_path / "ads_tracking.json").write_text(json.dumps({"built": "2026-12-24", "verdict": {"level": "ok", "reasons": []}}))
    monkeypatch.setattr(app_mod, "DATA_PATH", tmp_path)
    c = app_mod.app.test_client()
    d = c.get("/api/decisions").get_json()["decisions"]
    assert d[0]["kind"] == "ads" and d[0]["dollars"] == 160
    r = c.post("/api/spend-test/plan", json={"campaign": "Name Trains PMAX-Real", "change_pct": 30}).get_json()
    assert r["success"] and r["test"]["budget_test"] == 52 and r["test"]["test"][0] >= "2027-01-19"
    assert "error" in c.post("/api/spend-test/plan", json={"campaign": "Name Trains PMAX-Real"}).get_json()
    assert c.post("/api/spend-test/cancel", json={"campaign": "Name Trains PMAX-Real"}).get_json()["success"]



def test_stop_rule():
    t = {"baseline": ["2027-01-05", "2027-01-18"], "test": ["2027-01-19", "2027-02-01"]}
    days = {f"2027-01-{d:02d}": d for d in range(5, 32)}
    base = {k: (2 if k <= "2027-01-18" else 0) for k in days}          # orders vanish in the test
    prof = {k: (40 if k <= "2027-01-18" else 5) for k in days}
    br = st.stop_check(t, base, prof, {}, date(2027, 1, 27))
    assert br and len(br["why"]) == 2
    assert st.stop_check(t, base, prof, {}, date(2027, 1, 22)) is None          # under 7 days in
    assert st.stop_check(t, {k: 2 for k in days}, {k: 40 for k in days}, {}, date(2027, 1, 27)) is None


def test_weekly_series_for_tracker():
    t = {"baseline": ["2027-01-05", "2027-01-18"], "test": ["2027-01-19", "2027-02-01"]}
    days = [date(2027, 1, 5) + __import__("datetime").timedelta(days=i) for i in range(28)]
    profit = {d.isoformat(): 30 for d in days}
    spend = {d.isoformat(): (40 if d < date(2027, 1, 19) else 25) for d in days}
    w = st.weekly_series(t, profit, spend, {}, date(2027, 1, 25))
    assert [x["phase"] for x in w["weeks"]] == ["baseline", "baseline", "test"]
    assert w["baseline_pace"] == -70 and w["stop_line"] == -120 and w["weeks"][2]["net"] == 35
