"""Dec 23 2026: link steps follow Frank's rules (no find-and-insert in blog posts, admin cache flush)."""
from src.analysis.action_plan import _modern_steps
from scripts.product_demand import end_of_post_line


def test_old_blog_steps_become_end_of_post_paste():
    old = ['Link 1 of 3. Open: blog admin > Posts > "Montessori activities by Age", and switch the content to HTML view',
           "Find (Ctrl+F): Rotate items weekly to maintain curiosity.",
           'Paste right after it (type one space first): See our <a href="/personalized-toy-chest.html">wooden toy chests</a>.',
           "Save.", 'Done: run bin/magento cache:flush, then click "I did it".']
    new = _modern_steps(old)
    assert not any(x.startswith("Find (Ctrl+F)") for x in new)
    assert new[1] == ('Paste at the very end of the post (HTML view): <p>See our '
                      '<a href="/personalized-toy-chest.html">wooden toy chests</a>.</p>')
    assert new[-1].startswith("Done: System > Cache Management > Flush Magento Cache")


def test_category_find_steps_untouched():
    old = ["Open: Catalog > Categories > open X", "Find (Ctrl+F): abc", "Paste right after it (type one space first): x"]
    assert _modern_steps(old) == old


def test_end_of_post_line():
    assert end_of_post_line(" See our <a>x</a>. ") == "<p>See our <a>x</a>.</p>"
    assert end_of_post_line("<p>y</p>") == "<p>y</p>"
