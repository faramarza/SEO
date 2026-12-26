"""Dashboard numbers (src/analysis/dashboard.py) and the /api/business endpoint."""
from datetime import date

import web.app as app_mod
from src.analysis import dashboard as dash


def test_week_start_is_monday():
    assert dash.week_start("2026-12-27") == "2026-12-21"      # Sunday -> Monday before
    assert dash.week_start("2026-12-21") == "2026-12-21"


def test_weekly_table_joins_orders_and_spend():
    orders = [{"date": "2026-12-21", "contribution": 10, "org_buyer": True},
              {"date": "2026-12-23", "contribution": 5}]
    rows = dash.weekly_table(orders, {"2026-12-21": 12.0, "2026-12-14": 3.0})
    assert rows[0] == {"week": "2026-12-14", "orders": 0, "contribution": 0.0, "org": 0, "spend": 3.0,
                       "profit_after_ads": -3.0}
    assert rows[1]["orders"] == 2 and rows[1]["org"] == 1 and rows[1]["profit_after_ads"] == 3.0


def test_monthly_by_line_splits_by_revenue_and_skips_refunds():
    line_of = lambda n: "Name trains" if "train" in n else "Other"
    o = [{"date": "2026-11-02", "contribution": 30, "lines": [{"name": "train", "revenue": 20}, {"name": "x", "revenue": 10}]},
         {"date": "2026-11-03", "contribution": -40, "basis": "refunded", "lines": [{"name": "x", "revenue": 10}]}]
    assert dash.monthly_by_line(o, line_of) == {"2026-11": {"Name trains": 20.0, "Other": 10.0}}


def test_tiles_compare_same_weeks_last_year_and_skip_current_week():
    weekly = [{"week": "2026-12-14", "orders": 10, "profit_after_ads": 100, "spend": 50, "contribution": 150, "org": 1},
              {"week": "2025-12-15", "orders": 8, "profit_after_ads": 60, "spend": 40, "contribution": 100, "org": 0},
              {"week": "2026-12-21", "orders": 99, "profit_after_ads": 999, "spend": 0, "contribution": 999, "org": 0}]
    t = dash.tiles(weekly, date(2026, 12, 24))                # Thursday of the week of Dec 21
    assert t["last_week"]["profit_after_ads"] == 100 and t["last_week"]["last_year"]["profit_after_ads"] == 60
    assert t["last_4_weeks"]["orders"] == 10                  # the current (partial) week is not in it
    assert t["week_so_far"]["orders"] == 99 and t["week_so_far"]["days"] == 4


def test_tiles_say_when_last_year_is_missing():
    t = dash.tiles([{"week": "2026-12-14", "orders": 1, "profit_after_ads": 1, "spend": 0, "contribution": 1, "org": 0}],
                   date(2026, 12, 24))
    assert t["last_week"]["last_year_has_data"] is False


def test_weekly_positions_weight_by_impressions():
    rows = [{"date": "2026-12-21", "impressions": 100, "position": 5.0},
            {"date": "2026-12-22", "impressions": 300, "position": 9.0},
            {"date": "2026-12-23", "impressions": 0, "position": 50.0}]
    assert dash.weekly_positions(rows) == [{"week": "2026-12-21", "position": 8.0, "impressions": 400}]


def test_changes_for_matches_query_or_page():
    ch = [{"date": "2026-11-10", "pages": ["https://x.com/name-trains.html"], "queries": [], "change": "title"},
          {"date": "2026-11-11", "pages": ["/other.html"], "queries": ["Name Train"], "change": "links"},
          {"date": "2026-11-12", "pages": ["/other.html"], "queries": ["rugs"], "change": "no"}]
    got = dash.changes_for(ch, "name train", "/name-trains.html")
    assert [c["date"] for c in got] == ["2026-11-10", "2026-11-11"]


def test_api_business_without_data(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "DATA_PATH", tmp_path)
    d = app_mod.app.test_client().get("/api/business").get_json()
    assert d["has_weekly"] is False and d["tiles"] is None and "status" in d


def test_old_dashboard_still_served():
    r = app_mod.app.test_client().get("/api/dashboard")
    assert r.status_code < 500
