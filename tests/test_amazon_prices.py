from scripts.amazon_prices import amazon_offer, floor_price, load_costs, verdict


def test_amazon_offer_needs_item_number_in_title():
    items = [{"source": "Walmart", "title": "Carpets for Kids 3802 rug", "price": "$400.00"},
             {"source": "Amazon.com", "title": "Carpets for Kids 38025 other rug", "price": "$300.00"},
             {"source": "Amazon.com - Seller", "title": "Carpets for Kids 3802 KIDSoft Alphabet Blocks", "price": "$459.95"}]
    assert amazon_offer(items, "3802")["price"] == 459.95
    assert amazon_offer(items[:2], "3802") is None


def test_floor_and_verdict():
    assert floor_price({"cost": 250, "shipping": 120}) == round(370 / 0.97, 2)
    assert floor_price(None) is None
    assert verdict(481.95, 459.95, 400).startswith("MATCH")
    assert verdict(481.95, 380, 400).startswith("CAN'T MATCH")
    assert verdict(450, 459.95, 400).startswith("OK")
    assert verdict(450, None, 400) == "no Amazon match"


def test_load_costs_reads_the_real_file_shape():
    data = {"lines": {"carpets": {"summary": {}, "skus": {"3802": {"cost": 250, "shipping": 182}}},
                      "montessori": {"skus": {"G1": {"cost": 10, "shipping": 0}}}}}
    c = load_costs(data)
    assert set(c) == {"3802", "G1"} and c["3802"]["cost"] == 250
