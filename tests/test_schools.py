from src.analysis.schools import HOME, postcard, results, select_targets


def row(n, cap=60, lat=37.82, lon=-122.0, typ="DAY CARE CENTER", st=3, addr="1 Main St", z="94526"):
    return {"FAC_NBR": n, "CAPACITY": cap, "FAC_LATITUDE": str(lat), "FAC_LONGITUDE": str(lon), "FAC_TYPE_DESC": typ,
            "STATUS": st, "NAME": f"CENTER {n}", "RES_STREET_ADDR": addr, "RES_CITY": "DANVILLE", "RES_ZIP_CODE": z}


def test_targets_filtering_and_order():
    rows = [row(1, cap=40), row(2, cap=90, addr="2 Oak"), row(3, cap=20, addr="3 Elm"),      # too small
            row(4, typ="SCHOOL-AGE DC CENTER", addr="4 Pine"), row(5, st=6, addr="5 Ash"),    # wrong type / not licensed
            row(6, lat=34.05, lon=-118.24, addr="6 LA"), row(7, cap=40, addr="1 MAIN ST"),   # too far / same address as 1
            row(8, cap=70, addr="8 Bay")]
    t = select_targets(rows, mailed={"8"})
    assert [x["id"] for x in t] == ["2", "1"]


def test_postcard_has_code_and_links():
    f, b = postcard("SCHOOL25", "$25 off $200+")
    assert "SCHOOL25" in f and "SCHOOL25" in b and "purchase-orders" in b and "classroom-rugs" in f


def test_results_counts_only_the_code():
    r = results([{"coupon_code": "school25", "revenue": 400, "profit": 120}, {"coupon_code": "OTHER", "revenue": 50, "profit": 9}],
                "SCHOOL25", 500, 0.8)
    assert r["orders"] == 1 and r["cost"] == 400 and r["net"] == -280
