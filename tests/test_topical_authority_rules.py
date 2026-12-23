"""Dec 23 2026: Topic Map families need the family's real product words (Frank's review)."""
from src.analysis import topical_authority as T

FAMS = ["name trains", "personalized name puzzles", "personalized step stools", "personalized baby books",
        "personalized baby gifts", "personalized toys", "montessori toys", "classroom rugs", "kids furniture"]


def fam(url, h1):
    return T._assign_family({"url": "https://alphabet-trains.com" + url, "page_metadata": {"h1": h1}},
                            T._family_matchers(FAMS))[0]


def test_misfiled_pages_from_dec_23():
    assert fam("/wooden-train-sets.html", "Wooden Train Sets for Kids") is None
    assert fam("/mi-propio-libro.html", "Mi Propio Libro de Cuentos con mi Nombre") is None
    assert fam("/reading-by-the-book-rug.html", "Reading by the Book Oval Rug") == "classroom rugs"
    assert fam("/guidecraft-library-book-drop.html", "Guidecraft Library Book Drop") is None
    assert fam("/personalized-photo-puzzle.html", "Personalized Photo Puzzle 500 Pieces") is None
    assert fam("/tag-dollhouse-furniture.html", "TAG Toys Family Dollhouse Furniture") is None
    assert fam("/playroom-carpets.html", "Playroom Rugs") is None


def test_real_members_still_join():
    assert fam("/5-letter-name-train.html", "5 Letter Maple Landmark Alphabet Name Train") == "name trains"
    assert fam("/super-kid-personalized-book.html", "Super Kid! Personalized Book") == "personalized baby books"
    assert fam("/family-tree-personalized-baby-blanket.html", "Family Tree Personalized Baby Blanket") == "personalized baby gifts"
    assert fam("/heirloom-name-puzzle-stool.html", "Heirloom Name Puzzle Stool") == "personalized step stools"
    assert fam("/wooden-name-puzzles.html", "Wooden Name Puzzles") == "personalized name puzzles"
    assert fam("/montessori-mirrors.html", "Montessori Mirrors for Tummy Time") == "montessori toys"
