"""Dec 23 2026 (Frank's review of Click Yield)."""
from src.metrics.click_yield import _title_rewrite, _is_junk_query


def test_retitle_never_drops_the_pages_own_words():
    assert _title_rewrite("best toys for building independence", "Montessori Toys for Independence | Alphabet Trains") is None
    assert _title_rewrite("what are eco toys made of", "Benefits of Sustainable Wooden Toys for Eco-Friendly Play") is None
    assert _title_rewrite("classroom rugs", "Rugs") == "Classroom Rugs"


def test_quoted_queries_are_junk():
    assert _is_junk_query('"dog dna star stool" puzzle', set())
