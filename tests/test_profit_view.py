"""Profit view (Dec 23 2026 plan)."""
from src.analysis import profit_view as pv


def _r(lines, cost_extra=0.0, card=1.0, basis="exact"):
    return {"basis": basis, "lines": lines, "cost": sum(l["cost"] for l in lines) + cost_extra, "card_fee": card,
            "commission": 0.0}


def test_pareto_shares_order_costs_and_flags_losers():
    rs = [_r([{"sku": "A", "name": "5 Letter Name Train", "revenue": 40.0, "cost": 18.0, "basis": "exact"}], 13.0, 1.2),
          _r([{"sku": "B", "name": "Classroom Rug", "revenue": 400.0, "cost": 250.0, "basis": "exact"}], 0, 12.0),
          _r([{"sku": "C", "name": "3 Letter Name Train", "revenue": 30.0, "cost": 18.0, "basis": "exact"}], 13.0, 0.9)]
    p = pv.pareto(rs, lambda n: "Rugs" if "Rug" in n else "Name trains")
    assert p["products"][0]["sku"] == "B" and p["products"][0]["contribution"] == 138.0
    assert [x["sku"] for x in p["losers"]] == ["C"]       # 30 - 18 - 13 - 0.9
    assert p["products_for_80pct"] == 1


def test_repeat_stats():
    o = [{"customer": "a", "date": "2026-01-01", "status": "complete", "line_names": ["Name trains"]},
         {"customer": "a", "date": "2026-03-02", "status": "complete", "line_names": ["Rugs"]},
         {"customer": "b", "date": "2026-02-01", "status": "complete", "line_names": ["Rugs"]},
         {"customer": "c", "date": "2026-02-01", "status": "canceled", "line_names": ["Rugs"]}]
    r = pv.repeat_stats(o)
    assert r["customers"] == 2 and r["repeat_customers"] == 1 and r["repeat_pct"] == 50.0
    assert r["median_days_to_second"] == 60 and r["second_order_lines"] == [("Rugs", 1)]


def test_budget_card_rules():
    m = {"name_trains": 0.27, "montessori": 0.352, "carpets": 0.364}
    camps = [{"campaign": "Name Trains PMAX-Real", "budget": 40, "cost": 829, "conversions": 60, "value": 4452},
             {"campaign": "Montessori Toys PMAX", "budget": 10, "cost": 200, "conversions": 10, "value": 500},
             {"campaign": "Carpets _PMAX", "budget": 10, "cost": 11, "conversions": 0, "value": 0}]
    b = pv.budget_card(camps, m, 77, 151)
    acts = {r["campaign"]: r["action"] for r in b["campaigns"]}
    assert acts["Name Trains PMAX-Real"] == "raise 20%"           # 5.37 vs break-even 4.17
    assert acts["Montessori Toys PMAX"] == "check tracking first"   # 2.5 < 3.09, capture 51%
    assert "4% of its daily budget" in next(r["why"] for r in b["campaigns"] if r["campaign"].startswith("Carpets"))


def test_measured_margin_and_holiday_change_the_call():
    m = {"name_trains": 0.27}
    camps = [{"campaign": "Name Trains PMAX-Real", "budget": 40, "cost": 847.45, "conversions": 60, "value": 4449}]
    # Dec 23 2026: config said break-even 4.17 -> "raise"; real orders keep 18.4% -> break-even 5.43
    b = pv.budget_card(camps, m, 77.5, 148, measured={"name_trains": 0.184})
    r = b["campaigns"][0]
    assert r["break_even"] == 5.43 and r["action"] == "check tracking first"
    b2 = pv.budget_card([dict(camps[0], value=9000)], m, 77.5, 148, measured={"name_trains": 0.184}, holiday=True)
    assert b2["campaigns"][0]["action"] == "hold"
    assert pv.holiday_window("2026-11-23", "2026-12-22") and not pv.holiday_window("2027-01-05", "2027-02-03")
