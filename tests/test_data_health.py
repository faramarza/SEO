from datetime import date

from src.analysis import ads_tracking as at
from src.analysis import data_health as dh

T = date(2026, 12, 24)


def test_check_actions():
    one = [{"name": "Purchase", "status": "ENABLED", "category": "PURCHASE", "counting": "MANY_PER_CLICK",
            "in_conversions": True, "always_default": False}]
    assert at.check_actions(one)[0][0] == "PASS"
    two = one + [dict(one[0], name="GA4 purchase")]
    assert at.check_actions(two)[0][0] == "FAIL"
    assert any(l == "FAIL" for l, _ in at.check_actions([dict(one[0], always_default=True)]))
    assert any(l == "WARN" for l, _ in at.check_actions([dict(one[0], counting="ONE_PER_CLICK")]))
    assert at.check_actions([])[0][0] == "FAIL"


def test_daily_and_value_basis_and_verdict():
    ads = {"2026-12-12": {"conv": 3, "value": 300}, "2026-12-13": {"conv": 5, "value": 500}}
    mag = {"2026-12-12": {"orders": 6, "charged": 660, "ex_tax": 630, "net": 600},
           "2026-12-13": {"orders": 4, "charged": 440, "ex_tax": 420, "net": 400}}
    d = at.daily_compare(ads, mag)
    assert d["single_days_above"] == ["2026-12-13"] and d["days_ads_above_orders"] == [] and d["capture"] == 0.8
    d = at.daily_compare({"2026-12-12": {"conv": 8, "value": 0}, "2026-12-13": {"conv": 8, "value": 0}}, mag)
    assert d["days_ads_above_orders"] == ["2026-12-12..2026-12-13"]
    b = at.value_basis(800, 8, mag)
    assert b["basis"].startswith("products only")
    v = at.verdict([("PASS", "x")], d, b, {"coverage": 0.95})
    assert v["level"] == "fail" and "double counting" in v["reasons"][0]
    assert at.local_day("2026-12-13 03:30:00", "America/Los_Angeles") == "2026-12-12"
    assert at.ga4_coverage(["1", "2"], {"1"})["coverage"] == 0.5


def test_gate_blocks_ads_advice_without_tracking_check():
    h = dh.checks({"ads_tracking": None, "awin_file_date": "2026-12-20",
                   "profit_view": {"built": "2026-12-23", "orders": 813, "estimated_orders": 126},
                   "money_report_built": "2026-12-24"}, T)
    lv = {x["key"]: x["level"] for x in h}
    assert lv == {"ads_tracking": "fail", "awin": "ok", "profit_view": "warn", "money_report": "ok", "ga4": "info",
                  "merchant": "info", "bing": "info"}
    g = dh.gate_budget({"campaigns": [{"campaign": "Name Trains", "action": "hold", "why": "x"}]}, h)
    assert g["gated"] and g["campaigns"][0]["action"] == "can't advise" and g["campaigns"][0]["suggested"] == "hold"


def test_gate_marks_low_confidence_on_warnings():
    h = dh.checks({"ads_tracking": {"built": "2026-12-24", "verdict": {"level": "ok", "reasons": []}},
                   "awin_file_date": "2026-11-24",
                   "profit_view": {"built": "2026-12-23", "orders": 100, "estimated_orders": 2},
                   "money_report_built": "2026-12-24"}, T)
    g = dh.gate_budget({"campaigns": [{"campaign": "Name Trains", "action": "hold", "why": "near"}]}, h)
    c = g["campaigns"][0]
    assert not g["gated"] and c["action"] == "hold" and c["confidence"] == "low" and "Awin" in c["why"]


def test_profit_view_api_is_gated(tmp_path, monkeypatch):
    import json
    import web.app as app_mod
    (tmp_path / "profit_view.json").write_text(json.dumps(
        {"built": "2026-12-23", "orders": 10, "estimated_orders": 0,
         "budget": {"campaigns": [{"campaign": "Name Trains PMAX-Real", "action": "hold", "why": "x"}]}}))
    monkeypatch.setattr(app_mod, "DATA_PATH", tmp_path)
    d = app_mod.app.test_client().get("/api/profit-view").get_json()
    assert d["budget"]["campaigns"][0]["action"] == "can't advise"      # no tracking check on file yet
    assert any(h["key"] == "ads_tracking" and h["level"] == "fail" for h in d["health"])
    assert app_mod.app.test_client().get("/api/data-health").status_code == 200



def test_missing_profile():
    orders = [{"number": "1", "payment_method": "braintree"}, {"number": "2", "payment_method": "paypal_express"},
              {"number": "3", "payment_method": "paypal_express"}]
    mp = at.missing_profile(orders, {"1"})
    assert [o["number"] for o in mp["missing"]] == ["2", "3"] and mp["payment_missing"] == {"paypal_express": 2}



def test_verdict_warns_when_one_payment_method_is_missed():
    prof = {"payment_missing": {"paypal_express": 4}, "payment_seen": {"paypal_express": 6, "stripe_payments": 60}}
    v = at.verdict([("PASS", "x")], {"days_ads_above_orders": []}, {}, {"coverage": 0.94, "profile": prof})
    assert v["level"] == "warn" and "paypal_express" in v["reasons"][0]
