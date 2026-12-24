"""Merchant Center Q&A feed (Dec 24 2026)."""
from src.analysis import merchant_qa as mq

F = {"name": "Carpets for Kids Seating Circles Rug 7ft 6in x 12ft", "short": "",
     "description": "Seats 30 children on colored circles. Made in the USA from nylon. " * 3,
     "attributes": {"rug dimensions": "7ft 6in x 12ft"}}


def test_gate_blocks_invented_numbers_prices_shipping_and_claims():
    pairs = [{"q": "How many children does it seat?", "a": "It seats 30 children on colored circles."},
             {"q": "How big is it?", "a": "It is 8ft x 12ft."},                       # 8 not in the facts
             {"q": "How fast does it ship?", "a": "It ships in 3 business days."},
             {"q": "Is it safe?", "a": "Yes, it is non-toxic."},
             {"q": "What does it cost?", "a": "It costs $481."}]
    kept, dropped = mq.validate(pairs, F)
    assert [p["q"] for p in kept] == ["How many children does it seat?"] and len(dropped) == 4


def test_maker_page_numbers_count_as_facts():
    f = dict(F, maker_page="Item 3802 weighs 45 lbs.")
    kept, _ = mq.validate([{"q": "How heavy is it?", "a": "It weighs 45 lbs."}], f)
    assert kept


def test_tsv_format_and_popularity():
    cell = mq.tsv_cell([{"q": 'Is it "soft"?', "a": "Yes: plush, nylon."}])
    assert cell == '"Is it ""soft""?":"Yes: plush, nylon."'
    r = mq.popularity_ranks({"a": 10, "b": 1, "c": 0})
    assert r == {"b": 50.0, "a": 100.0}
    tsv = mq.feed_tsv([{"id": "a", "pairs": [{"q": "Q?", "a": "A."}], "popularity_rank": 100.0},
                       {"id": "c", "pairs": [], "popularity_rank": None}])
    assert tsv.splitlines() == ["id\tquestion_and_answer\tpopularity_rank", 'a\t"Q?":"A."\t100.0']


def test_too_little_information():
    assert not mq.enough_facts({"name": "Mystery Box", "description": "A box.", "short": "", "attributes": {}})


def test_product_type_and_shopper_questions_in_prompt():
    assert mq.product_type("Maple Landmark's 5 Letter Alphabet Name Train") == "alphabet name train"
    assert mq.product_type("Carpets for Kids Seating Circles Rug 7ft 6in x 12ft") == "seating circles rug"
    _s, u = mq.prompt(F, ["What size rug for 30 kids?"])
    assert "What size rug for 30 kids?" in u and "answer ONLY from the product facts" in u


def test_manual_questions_match_by_type_words():
    store = {"name train": ["Can I choose the letter colors?"], "classroom rug": ["How many kids fit?"]}
    assert mq.manual_questions("alphabet name train", store) == ["Can I choose the letter colors?"]
    assert mq.manual_questions("step stool", store) == []


def test_safety_answers_never_pass_even_if_the_maker_says_so():
    f = dict(F, maker_page="Child-safe, non-toxic finishes. Made in Vermont.")
    kept, dropped = mq.validate([{"q": "Is this toy safe for children?", "a": "Yes, it has child-safe finishes."},
                                 {"q": "What finish does it have?", "a": "It has non-toxic finishes."},
                                 {"q": "Where is it made?", "a": "It is made in Vermont."}], f)
    assert [p["q"] for p in kept] == ["Where is it made?"] and len(dropped) == 2


def test_compatibility_needs_the_facts_to_say_so():
    kept, dropped = mq.validate([{"q": "Does it work with train tracks?", "a": "Yes, it is compatible with most wooden train tracks."}], F)
    assert kept == [] and "compatibility" in dropped[0]
