"""Drop-ship order emails: maker split, no prices, options shown, HTML escaped."""
from src.analysis.dropship_email import maker_of, render, split_by_maker, subject

TRAIN = {"sku": "6-letter-name-train", "name": "Maple Landmark's 6 Letter Alphabet Name Train", "qty": 1.0,
         "price": 44.99, "options": ["Color: Primary", "Name to Spell?: WALKER", "Engine: None"]}


def test_makers():
    assert maker_of("6-letter-name-train", "Maple Landmark's 6 Letter Alphabet Name Train") == "Maple Landmark"
    assert maker_of("42452Mapl", "Kids Puzzle - Fire Truck") == "Maple Landmark"
    assert maker_of("WB0688", "EZ Clean Birch Changing Cabinet") == "Whitney Brothers"
    assert maker_of("CH4049", "Whitney Plus Two Tub Sand & Water Table") == "Whitney Brothers"
    assert maker_of("G6704", "Guidecraft Peekaboo Lock Boxes") == "Guidecraft"
    assert maker_of("61316", "Carpets for kids Flower Power Seating Rug 6ft x 9ft") == "Carpets for Kids"
    assert maker_of("XYZ", "Mystery item").startswith("Other")
    # a name train gift certificate must never go to Maple Landmark as a train to make
    assert maker_of("name-train-gift-certificate", "Name Train Gift Certificate").startswith("Gift certificate")


def test_one_email_per_maker():
    order = {"number": "2000010253", "items": [TRAIN, {"sku": "G6704", "name": "Guidecraft Lock Boxes", "qty": 2}]}
    parts = split_by_maker(order)
    assert list(parts) == ["Maple Landmark", "Guidecraft"]
    assert subject("2000010253", "Guidecraft", parts["Guidecraft"]) == "New Order # 2000010253"   # no maker name
    assert "Maple" not in subject("1", "Maple Landmark", []) and "gift certificate" in subject("1", "Gift certificate (x)", [])


def test_render_has_name_and_no_prices():
    text, body = render("2000010253", "Maple Landmark", [TRAIN])
    for out in (text, body):
        assert "6-letter-name-train" in out and "WALKER" in out and "Primary" in out
        assert "44.99" not in out and "$" not in out
    assert "<table" in body and ">Items<" in body and ">Qty<" in body and ">1<" in body


def test_address_and_option_layout():
    addr = {"firstname": "Susan", "middlename": "S", "lastname": "Marinelli", "street": ["7021 Rue de Marquis"],
            "city": "Naples", "region": "Florida", "postcode": "34108", "country_id": "US", "telephone": "8605550100"}
    text, body = render("2000010248", "Maple Landmark", [dict(TRAIN, image="https://x/a.jpg")], addr)
    assert "Susan S Marinelli" in body and "Naples, Florida, 34108" in body and "United States" in body
    assert "T: 8605550100" in body and "Order #: 2000010248" in body and "SHIPPING ADDRESS" in body
    assert "<b><i>Name to Spell?</i></b><br>WALKER" in body and "SKU: 6-letter-name-train" in body
    assert "<img src='https://x/a.jpg'" in body
    assert "Naples, Florida, 34108" in text and "Name to Spell?: WALKER" in text


def test_render_escapes_customer_text():
    item = dict(TRAIN, options=["Name to Spell?: <b>X</b>"])
    _, body = render("1", "Maple Landmark", [item])
    assert "<b>X</b>" not in body and "&lt;b&gt;X&lt;/b&gt;" in body


def test_rush_banner_only_for_express_orders():
    text, body = render("2000010300", "Maple Landmark", [TRAIN], rush=True)
    assert text.startswith("RUSH: Christmas Express order. Please ship by 12/22") and "RUSH: Christmas Express" in body
    text, body = render("2000010300", "Maple Landmark", [TRAIN])
    assert "RUSH" not in text and "RUSH" not in body
