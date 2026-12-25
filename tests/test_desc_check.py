from src.analysis import desc_check as dc


def test_probe_and_duplicates_and_candidates():
    d = "<p>Short.</p><p>This durable classroom rug features a colorful alphabet design with reinforced edges for daily use.</p>"
    assert dc.probe_sentence(d).startswith("This durable classroom rug")
    assert dc.probe_sentence("<p>Browse our full collection of classroom rugs at Alphabet Trains today please.</p>") is None
    long = "x " * 60
    dups = dc.same_text_in_store([{"sku": "A", "description": long}, {"sku": "B", "description": long},
                                  {"sku": "C", "description": "other text " * 20}])
    assert dups == {"A": 1, "B": 1}
    pages = [{"impressions": 500, "position": 12}, {"impressions": 50, "position": 12}, {"impressions": 900, "position": 3}]
    assert dc.candidates(pages) == [pages[0]]
    s = dc.summary(pages, [pages[0]], [{"other_sites": 3, "impressions": 500}])
    assert s["candidates_with_copied_text"] == 1 and s["copied_text_impressions"] == 500
