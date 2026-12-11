from src.analysis.ads_vs_orders import monthly_table, tracking_alarms


def test_monthly_table_uses_store_revenue():
    rows = monthly_table({"2026-11": {"cost": 583, "value": 1800}}, {"2026-11": {"orders": 92, "revenue": 7459}, "2026-10": {"orders": 41, "revenue": 2672}})
    assert rows[0]["month"] == "2026-11" and rows[0]["sales_per_ad_dollar"] == 12.8
    assert rows[1]["ad_spend"] == 0 and rows[1]["sales_per_ad_dollar"] is None


def test_alarms():
    assert tracking_alarms(40, 300, 2)            # ads see almost nothing
    assert not tracking_alarms(49, 300, 28)       # Sep 2026 normal ratio
    assert tracking_alarms(40, 0, 0, ga4_organic_sessions=60, gsc_clicks=250)
    assert not tracking_alarms(40, 0, 0, ga4_organic_sessions=300, gsc_clicks=250)
