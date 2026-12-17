from src.analysis.vendor_trends import hot_list, item_trends, snapshots_by_vendor


def test_drops_count_restocks_ignored_placeholders_skipped():
    s = snapshots_by_vendor([
        ("2026-11-23", "whitney", {"A": 20, "B": 2000, "C": 5}),
        ("2026-11-30", "whitney", {"A": 15, "B": 1, "C": 5}),
        ("2026-12-07", "whitney", {"A": 30, "B": 1, "C": 4}),     # A restocked
        ("2026-12-14", "whitney", {"A": 22, "B": 1, "C": 1}),
    ])["whitney"]
    t = item_trends(s)
    assert t["A"]["sold"] == 13          # 5 + 8, the restock rise ignored
    assert "B" not in t                  # 2000 -> 1 placeholder drop ignored
    assert t["C"]["selling_out"]


def test_same_day_uploads_keep_last():
    s = snapshots_by_vendor([("2026-11-23T11:14", "w", {"A": 9}), ("2026-11-23T11:17", "w", {"A": 8})])
    assert s["w"] == [("2026-11-23", {"A": 8})]


def test_big_drop_not_capped():
    s = [("2026-11-23", {"A": 100}), ("2026-11-30", {"A": 20})]
    assert item_trends(s)["A"]["sold"] == 80


def test_verdicts():
    trends = {"w": {"A": {"sku": "A", "sold": 12, "selling_out": False},
                    "B": {"sku": "B", "sold": 9, "selling_out": False},
                    "C": {"sku": "C", "sold": 30, "selling_out": True}}}
    store = {"A": {"status": 1, "name": "a"}, "B": {"status": 2, "name": "b"}, "C": {"status": 1, "name": "c"}}
    rows = {r["sku"]: r["verdict"] for r in hot_list(trends, {"A": 1}, store, {"w": [1, 2, 3]})}
    assert rows == {"A": "PUSH", "B": "TURN ON", "C": "SELLING OUT"}


def test_no_cap_and_one_off_flag():
    from src.analysis.vendor_trends import hot_list, item_trends
    series = [("2026-12-01", {"G1": 500, "R1": 40}), ("2026-12-08", {"G1": 300, "R1": 10}),
              ("2026-12-15", {"G1": 100, "R1": 10}), ("2026-12-22", {"G1": 50, "R1": 10})]
    t = item_trends(series)
    assert t["G1"]["sold"] == 450 and t["G1"]["weeks_selling"] == 3      # no cap: real totals
    assert t["R1"]["sold"] == 30 and t["R1"]["weeks_selling"] == 1      # one school order
    store = {"G1": {"status": 1, "name": "g"}, "R1": {"status": 1, "name": "r"}}
    rows = {r["sku"]: r["verdict"] for r in hot_list({"x": t}, {}, store, {"x": series})}
    assert rows["G1"] == "PUSH" and rows["R1"] == "ONE-OFF"


def test_spike_flagged_not_hidden():
    from src.analysis.vendor_trends import item_trends
    series = [("2026-12-01", {"A": 100}), ("2026-12-08", {"A": 97}), ("2026-12-15", {"A": 95}),
              ("2026-12-22", {"A": 55}), ("2026-12-29", {"A": 52})]
    t = item_trends(series)["A"]
    assert t["sold"] == 48 and t["biggest_week"] == 40 and t["spike"] is True and t["weeks_selling"] == 4
