import json
from datetime import datetime, timezone
from scripts.product_demand import page_action, owner_page, norm_tokens


def test_page_action():
    s = [{"search": "wooden toy chest", "volume": 3600, "you": 3}, {"search": "wooden toy box", "volume": 4400, "you": 6}]
    a, step = page_action(s, "Personalized Toy Chest with Free Shipping (2026)",
                          "A Solid Wood Toy Chest Engraved with Your Child's Name")
    assert a == "retitle" and "wooden toy chest" in step
    a, _ = page_action(s, "Personalized Wooden Toy Chest for Kids", "")
    assert a == "links"
    assert norm_tokens("classroom carpets") == norm_tokens("Classroom Rugs")


def test_owner_page_prefers_specific_category():
    products = [{"url": "/a.html", "name": "A", "cats": [1, 2]}, {"url": "/b.html", "name": "B", "cats": [1, 2]}]
    cats = {1: {"name": "Classroom Rugs", "active": True, "url_key": "classroom-rugs"},
            2: {"name": "Alphabet Rugs", "active": True, "url_key": "alphabet-themed-carpets"}}
    url, name, kind = owner_page([0, 1], products, cats, {1: 700, 2: 105})
    assert url == "/alphabet-themed-carpets.html" and kind == "category"
    assert owner_page([0], products, cats, {})[2] == "product"


def test_plan_feeds_governor(tmp_path):
    from src.analysis.action_plan import _from_product_demand
    p = tmp_path / "plan.json"
    p.write_text(json.dumps({"generated": datetime.now(timezone.utc).isoformat(), "pages": [
        {"page": "/personalized-toy-chest.html", "page_name": "Personalized Toy Chest", "kind": "product",
         "action": "retitle", "step": "Title and H1 don't say ...", "title": "Personalized Toy Chest",
         "value": 141.0, "searches": [{"search": "wooden toy box", "volume": 4400, "you": 6}]}]}))
    out = []
    _from_product_demand(out, path=p)
    assert len(out) == 1 and out[0]["category"] == "demand" and "wooden toy box" in out[0]["title"]


def test_how_steps_are_concrete():
    from scripts.product_demand import how_steps, suggest_title, find_link_sources
    posts = [{"name": "Circle Time Activities", "url_key": "circle-time",
              "content": "<p>A good classroom rug defines the space for circle time with young children.</p>"
                         "<p>Seating rugs give every child a spot.</p>"},   # Dec 23: post must name the product 2+ times
             {"name": "Already Links", "url_key": "x",
              "content": '<p>See our <a href="/classroom-rugs.html">classroom rugs</a> for circle time.</p>'}]
    src = find_link_sources(posts, "/classroom-rugs.html", "classroom rug")
    assert len(src) == 1 and src[0]["post"] == "Circle Time Activities"
    assert '<a href="/classroom-rugs.html">classroom rugs</a>' in src[0]["paste"]
    g = {"action": "links", "page": "/classroom-rugs.html", "kind": "category", "page_name": "Classroom Rugs",
         "searches": [{"search": "classroom rug", "volume": 14800}]}
    steps = how_steps(g, posts)
    assert steps[0].startswith("Open:") and "Circle Time Activities" in steps[0]
    # Dec 23 2026: blog posts get one complete line pasted at the end (no find-and-insert)
    assert steps[1].startswith("Paste at the very end of the post (HTML view): <p>") and steps[1].endswith("</p>")
    assert steps[2] == "Save." and steps[-1].startswith("Done: System > Cache Management")
    assert all(len(x) < 220 for x in steps)   # one short line each
    t = suggest_title("wooden toy chest", "Personalized Toy Chest")
    assert t.startswith("Personalized Wooden Toy Chest") and "|" not in t and len(t) <= 60
    r = how_steps({"action": "retitle", "kind": "product", "page_name": "Personalized Toy Chest", "sku": "HW-Toy-Chest",
                   "searches": [{"search": "wooden toy chest", "volume": 3600}]}, [])
    assert r[0].startswith("Open:") and "HW-Toy-Chest" in r[0] and r[1] == "Go to: Search Engine Optimization"
    assert r[2].startswith("Meta Title:") and r[3] == "Save."


def test_natural_phrase_and_subcategory_url():
    from scripts.product_demand import natural_phrase, owner_page
    assert natural_phrase([{"search": "classroom rug large"}, {"search": "large classroom carpet"}]) == "large classroom carpet"
    cats = {1: {"name": "Large Classroom Rugs", "active": True, "url_key": "large-classroom-rugs",
                "url_path": "classroom-rugs/large-classroom-rugs"}}
    assert owner_page([], [], cats, {}, "large classroom rugs")[0] == "/classroom-rugs/large-classroom-rugs.html"


def test_aio_step():
    from scripts.product_demand import aio_step
    assert aio_step([]) == ""
    assert aio_step([{"search": "classroom rug", "present": False, "cited": False, "who": []}]) == ""  # nothing to do, say nothing
    s = aio_step([{"search": "montessori toys", "present": True, "cited": False, "who": ["montessorigeneration.com"]}])
    assert "montessorigeneration.com" in s and "FAQ" in s
    assert "already quotes" in aio_step([{"search": "x", "present": True, "cited": True, "who": []}])


def test_retitle_keeps_what_the_page_is():
    from scripts.product_demand import suggest_title
    # Sorting Toys retitled for a broad search must keep "Sorting Toys" (Frank, Dec 2)
    assert suggest_title("montessori educational toy", "Sorting Toys") == ""   # wrong page: no task
    assert suggest_title("name train", "Name Trains") == "Name Train for Kids"
    assert suggest_title("montessori toys for 2 year olds", "Montessori Toys for 2 Year Olds") == "Montessori Toys for 2 Year Olds"


def test_saved_retitle_cards_get_todays_title(tmp_path):
    import json
    from datetime import datetime, timezone
    from src.analysis.action_plan import _from_product_demand
    plan = {"generated": datetime.now(timezone.utc).isoformat(), "pages": [{
        "action": "retitle", "kind": "category", "page_name": "Sorting Toys", "page": "/sorting-toys.html", "value": 834,
        "searches": [{"search": "montessori educational toy", "volume": 1000, "you": 12}],
        "how": ["Open: x", "Meta Title: if \"Use Default Value\" is ticked, untick it. Replace the text with: "
                "Montessori Educational Toy for Kids", "Save."]}]}
    p = tmp_path / "plan.json"
    p.write_text(json.dumps(plan))
    out = []
    _from_product_demand(out, p)
    assert out == []          # mismatched search: the saved card is dropped
    plan["pages"][0].update(page_name="Montessori Toys", page="/montessori-toys.html")
    p.write_text(json.dumps(plan))
    out = []
    _from_product_demand(out, p)
    assert out[0]["steps"][1].endswith("Replace the text with: Montessori Educational Toy for Kids")


def test_link_sources_need_a_post_about_the_product():
    # Dec 23 2026: toy-chest links were proposed in Montessori-activity posts ("the box" = a sensory box)
    from scripts.product_demand import find_link_sources
    posts = [{"name": "Six Activities to Aid Your Child's Sensory Skills Development",
              "content": "<p>Let them feel the textures of things in the box.</p>"},
             {"name": "Montessori activities by Age", "content": "<p>Rotate items weekly to maintain curiosity, keep toys in a basket.</p>"},
             {"name": "How to Organize a Playroom",
              "content": "<p>A wooden toy chest keeps blocks off the floor.</p><p>Pick a toy chest with a safety hinge.</p>"}]
    src = find_link_sources(posts, "/personalized-toy-chest.html", "wooden toy chest")
    assert [s["post"] for s in src] == ["How to Organize a Playroom"]
