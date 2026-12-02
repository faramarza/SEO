"""Past-buyer engine: which orders are due, what goes to Klaviyo."""
from datetime import date

from src.analysis.past_buyers import METRIC, anniversary, due, event_body, trains_in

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
    body = event_body(ORDER, trains_in(ORDER)[0])
    a = body["data"]["attributes"]
    assert a["metric"]["data"]["attributes"]["name"] == METRIC
    assert a["profile"]["data"]["attributes"]["email"] == "buyer@example.com"
    assert a["properties"]["child_name"] == "Walker" and a["properties"]["order_number"] == "2000009001"
    t = event_body(ORDER, trains_in(ORDER)[0], email_override="frank@example.com")["data"]["attributes"]
    assert t["profile"]["data"]["attributes"]["email"] == "frank@example.com"
    assert "first_name" not in t["profile"]["data"]["attributes"] and t["unique_id"].endswith("-test")
