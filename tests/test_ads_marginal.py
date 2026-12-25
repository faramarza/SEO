from src.analysis import ads_marginal as am


def test_ols_and_monthly_and_marginal():
    assert am.ols([1, 2, 3, 4], [2, 4, 6, 8])["slope"] == 2.0
    spend = {"2025-01": 800, "2025-02": 900, "2025-03": 1000, "2025-04": 1100, "2025-12": 1700,
             "2026-01": 500, "2026-02": 500, "2026-03": 600, "2026-04": 500, "2026-05": 400}
    orders = []
    for m, s in spend.items():
        for i in range(int(s / 20)):
            orders.append({"date": m + "-10", "contribution": 25.0, "customer_new": i % 10 != 0, "customer": f"{m}{i}"})
    t = am.monthly_table(spend, orders)
    assert t[0]["orders"] == 40 and t[0]["profit_after_ads"] == 200.0
    est = am.marginal_estimates(t, "2026-05")
    assert "2025-12" not in est["months_used"] and "2026-05" not in est["months_used"]
    assert abs(est["across_months"]["slope"] - 1.25) < 0.01      # $25 per $20 of spend
    assert est["yoy_pairs"] and est["yoy_median_ratio"] == 1.25


def test_products_segments_power():
    rows = am.product_rows([{"item_id": "A", "title": "x", "cost": 100, "conversions": 0, "value": 0},
                            {"item_id": "B", "title": "y", "cost": 100, "conversions": 5, "value": 600}],
                           lambda p: 0.2)
    assert rows[0]["item_id"] == "A" and rows[0]["flag"] == "spend, no sales" and rows[1]["attributed_profit_after_ads"] == 20
    seg = am.segments([{"customer": "c1", "customer_new": True, "contribution": 10},
                       {"customer": "c1", "customer_new": False, "contribution": 8},
                       {"customer": "c2", "customer_new": True, "contribution": 12, "org_buyer": True}])
    assert seg["new"]["orders"] == 2 and seg["org"]["orders"] == 1 and seg["repeat_value_per_new_customer"] == 4.0
    p = am.test_power(3, 14, 25, 0.5)
    assert p["baseline_orders"] == 42 and not p["powered"]
