"""Past-buyer engine: which orders are due, what goes to Klaviyo."""
from datetime import date

from src.analysis.past_buyers import METRIC, anniversary, due, event_body, join_names, trains_in

ORDER = {"number": "2000009001", "date": "2025-12-03", "status": "complete", "email": "buyer@example.com",
         "first_name": "Ann", "items": [
             {"sku": "6-letter-name-train", "name": "Maple Landmark's 6 Letter Alphabet Name Train",
              "options": ["Color: Primary", "Name to Spell?: walker", "Engine: Black", "Caboose: Red"]},
             {"sku": "10948", "name": "NameTrain Wall Mount for 8 Cars", "options": []},
             {"sku": "gift-certificate", "name": "Alphabet Trains & Toys Gift Certificate", "options": ["Amount: $50"]}]}


def test_trains_in_reads_child_name_and_skips_other_items():
    t = trains_in(ORDER)
    assert len(t) == 1 and t[0]["child_name"] == "Walker" and t[0]["letters"] == 6
    assert t[0]["engine"] == "Black" and t[0]["caboose"] == "Red"
    assert trains_in(dict(ORDER, status="canceled")) == []
    assert trains_in(dict(ORDER, email="")) == []


def test_due_window():
    d = date(2025, 12, 3)
    assert due(d, date(2026, 12, 3)) and due(d, date(2026, 12, 16))
    assert not due(d, date(2026, 12, 2)) and not due(d, date(2026, 12, 17))
    assert anniversary(date(2024, 2, 29)) == date(2025, 2, 28)


def test_event_body_and_test_override():
    body = event_body(ORDER, trains_in(ORDER))
    a = body["data"]["attributes"]
    assert a["metric"]["data"]["attributes"]["name"] == METRIC
    assert a["profile"]["data"]["attributes"]["email"] == "buyer@example.com"
    assert a["properties"]["child_names"] == "Walker" and a["properties"]["order_number"] == "2000009001"
    assert a["unique_id"] == "anniv-2000009001"
    t = event_body(ORDER, trains_in(ORDER), email_override="frank@example.com")["data"]["attributes"]
    assert t["profile"]["data"]["attributes"]["email"] == "frank@example.com"
    assert "first_name" not in t["profile"]["data"]["attributes"] and t["unique_id"].endswith("-test")


def test_one_event_names_every_child():
    four = dict(ORDER, items=[dict(ORDER["items"][0], options=[f"Name to Spell?: {n}"]) for n in ("solomon", "ruby", "ryan", "riggs")])
    p = event_body(four, trains_in(four))["data"]["attributes"]["properties"]
    assert p["child_names"] == "Solomon, Ruby, Ryan and Riggs" and p["children_count"] == 4 and p["first_child"] == "Solomon"
    assert join_names(["Ruby", "Ryan"]) == "Ruby and Ryan" and join_names(["Ruby", "Ruby"]) == "Ruby"


def test_catchup_window_covers_late_start():
    from src.analysis.past_buyers import CATCHUP_DAYS
    # Dec 21 2026: nothing had ever run; orders from Nov 25 2025 must still go out
    assert due(date(2025, 11, 25), date(2026, 12, 21), CATCHUP_DAYS)
    assert not due(date(2025, 11, 20), date(2026, 12, 21), CATCHUP_DAYS)


def test_one_event_per_buyer_across_orders():
    from src.analysis.past_buyers import group_by_buyer
    a = dict(ORDER, number="2000009336", email="Same@Example.com",
             items=[dict(ORDER["items"][0], options=["Name to Spell?: alden"])])
    b = dict(ORDER, number="2000009345", email="same@example.com",
             items=[dict(ORDER["items"][0], options=["Name to Spell?: june"])])
    c = dict(ORDER, number="2000009400", email="other@example.com")
    groups = group_by_buyer([a, b, c])
    assert len(groups) == 2
    merged, trains = groups[0]
    assert merged["numbers"] == ["2000009336", "2000009345"]
    attrs = event_body(merged, trains)["data"]["attributes"]
    assert attrs["properties"]["child_names"] == "Alden and June"
    assert attrs["properties"]["order_numbers"] == ["2000009336", "2000009345"]
    assert attrs["unique_id"] == "anniv-2000009336-2000009345"


def test_skip_reasons_are_reported():
    from src.analysis.past_buyers import skip_reason
    assert skip_reason(ORDER) == ""
    assert skip_reason(dict(ORDER, status="pending")).startswith("order status")
    assert skip_reason(dict(ORDER, email="")) == "no email on order"
    no_name = dict(ORDER, items=[dict(ORDER["items"][0], options=["Color: Primary"])])
    assert skip_reason(no_name) == "child name not found in the order options"
    assert skip_reason(dict(ORDER, items=[ORDER["items"][1]])) == "no name train"


def test_flow_gate_needs_a_live_flow(monkeypatch):
    import scripts.past_buyers as pb
    pages = {"/api/metrics": {"data": [{"id": "M1", "attributes": {"name": "Name Train Anniversary"}}], "links": {}},
             "/api/metrics/M1/flow-triggers": {"data": [{"attributes": {"name": "Anniv", "status": "draft"}}]}}
    monkeypatch.setattr(pb, "_klaviyo_get", lambda p: pages[p])
    ok, msg = pb.flow_gate()
    assert not ok and "draft" in msg
    pages["/api/metrics/M1/flow-triggers"]["data"][0]["attributes"]["status"] = "live"
    assert pb.flow_gate()[0] is True
    monkeypatch.setattr(pb, "_klaviyo_get", lambda p: (_ for _ in ()).throw(RuntimeError("403")))
    ok, msg = pb.flow_gate()
    assert not ok and "flows:read" in msg
