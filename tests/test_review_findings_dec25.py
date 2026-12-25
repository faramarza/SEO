"""Regression tests for the independent review of the money code (Dec 25 2026). One test per finding."""
from datetime import date

from src.analysis import ads_tracking as at
from src.analysis import cross_checks as cc
from src.analysis import order_profit as op
from src.analysis import profit_view as pv
from src.analysis import spend_test as st


def test_1_spend_test_without_line_data_is_no_data_not_a_verdict():
    t = {"baseline": ["2027-01-05", "2027-01-18"], "test": ["2027-01-19", "2027-02-01"]}
    r = st.evaluate(t, {}, {}, {"2027-01-20": 50})
    assert r["net_change"] is None and r["verdict"].startswith("no data")


def test_1_plan_refuses_mixed_line_campaign(tmp_path, monkeypatch):
    import json
    import web.app as app_mod
    (tmp_path / "profit_view.json").write_text(json.dumps({"budget": {"campaigns": [
        {"campaign": "Montessori Toys PMAX", "line": "montessori", "action": "hold", "budget": 10, "cost": 200}]}}))
    monkeypatch.setattr(app_mod, "DATA_PATH", tmp_path)
    r = app_mod.app.test_client().post("/api/spend-test/plan", json={"campaign": "Montessori Toys PMAX"})
    assert r.status_code == 400 and "several product lines" in r.get_json()["error"]


def test_2_pareto_keeps_shipping_charged_and_partial_refunds():
    r = {"basis": "exact", "revenue": 70.0, "cost": 23.0, "card_fee": 3.3, "commission": 0.0,     # 100 + 10 ship - 40 refund
         "lines": [{"sku": "NT5", "name": "5 Letter Name Train", "revenue": 100.0, "cost": 10.0, "basis": "exact"}]}
    p = pv.pareto([r], lambda n: "Name trains")
    assert p["products"][0]["contribution"] == round(70 - 23 - 3.3, 2)   # same as order-level contribution


def test_2_6_pareto_groups_by_real_sku():
    rs = [{"basis": "exact", "revenue": 40.0, "cost": 20.0, "card_fee": 1, "commission": 0,
           "lines": [{"sku": s, "base_sku": "6-letter-name-train", "name": "6 Letter Name Train", "revenue": 40.0,
                      "cost": 20.0, "basis": "exact"}]} for s in ("6-letter-name-train-11120", "6-letter-name-train")]
    p = pv.pareto(rs, lambda n: "Name trains")
    assert len(p["products"]) == 1 and p["products"][0]["orders"] == 2


def test_3_losing_line_keeps_negative_margin_and_is_never_raised():
    m = pv.measured_margins({"by_line": [{"line": "Rugs", "revenue": 20000, "contribution": -500}]})
    assert m["carpets"] == -0.025
    card = pv.budget_card([{"campaign": "Carpets _PMAX", "cost": 300, "conversions": 3, "value": 1080, "budget": 10}],
                          {"carpets": 0.364}, 3, 4, measured=m)
    assert card["campaigns"][0]["action"] == "check line margin"


def test_4_5_unknown_stock_is_not_buyable_and_in_stock_flag_wins_over_qty():
    assert cc.buyable({"status": 1}, {"in_stock": True, "qty": 0})[0] is True      # stock not tracked / backorders
    prods = [{"sku": f"S{i}", "name": f"P{i}", "line": "Rugs", "contribution": 10} for i in range(10)]
    stock = {f"S{i}": ({"in_stock": True} if i < 2 else {"in_stock": None}) for i in range(10)}
    a = cc.line_availability(prods, {p["sku"]: {"status": 1} for p in prods}, stock)["Rugs"]
    assert a["share"] == 0.2


def test_7_raise_on_mixed_line_campaign_is_marked_unchecked():
    r = cc.check_ads_row({"campaign": "Montessori Toys PMAX", "line": "montessori", "action": "raise 20%", "why": "x"},
                         {}, {}, pv.PARETO_LINE)
    assert r["confidence"] == "low" and "could not be checked" in r["checks"][0]


def test_9_other_counted_actions_warn():
    acts = [{"name": "Purchase", "status": "ENABLED", "category": "PURCHASE", "counting": "MANY_PER_CLICK",
             "in_conversions": True}, {"name": "Add to cart", "status": "ENABLED", "category": "ADD_TO_CART",
                                       "in_conversions": True}]
    assert any(l == "WARN" and "Add to cart" in t for l, t in at.check_actions(acts))


def test_10_profit_change_within_noise_is_not_called_a_result():
    days = [f"2027-01-{d:02d}" for d in range(5, 32)] + [f"2027-02-0{d}" for d in range(1, 2)]
    profit = {d: (100 if i % 2 else 20) for i, d in enumerate(days)}
    t = {"baseline": ["2027-01-05", "2027-01-18"], "test": ["2027-01-19", "2027-02-01"]}
    r = st.evaluate(t, {d: 1 for d in days}, dict(profit, **{"2027-01-19": profit["2027-01-19"] + 5}), {})
    assert "within normal day-to-day noise" in r["verdict"]


def test_11_unpaid_orders_and_tax_in_refunds():
    o = {"number": "1", "status": "pending_payment", "items": [{"sku": "x", "name": "Rug", "revenue": 100}], "charged": 100}
    assert op.order_profit(o, {}, {}, {})["contribution"] == 0.0
    o2 = {"number": "2", "status": "complete", "charged": 108, "refunded": 54, "tax_refunded": 4,
          "items": [{"sku": "x", "name": "Classroom Rug", "revenue": 100, "qty": 1}]}
    r = op.order_profit(o2, {"paid_search": {"card_fee": 0.03}}, {}, {})
    assert r["revenue"] == 50.0      # 100 - (54 - 4 tax)
