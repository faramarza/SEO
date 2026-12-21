"""Dec 17 2026: Guidecraft sent its stock file as Excel and Governor read it as Carpets for Kids."""
import pytest

openpyxl = pytest.importorskip("openpyxl")

from src.analysis import vendor_stock as vs


def _xlsx(path, rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    wb.save(path)


def test_guidecraft_excel_is_guidecraft(tmp_path):
    p = tmp_path / "Guidecraft Inventory 121726.xlsx"
    _xlsx(p, [["Guidecraft inventory report"], [],
              ["Name", "Description", "Qty Available", "Item Status"],
              ["G6481", "Tabletop Book Display", 120, "Active"],
              ["G3084", "Clear Treasure Blocks", 0, "Do Not Order"]])
    vendor, rows = vs.parse(str(p), p.name)
    assert vendor == "guidecraft"
    by = {r["sku"]: r for r in rows}
    assert by["G6481"]["qty"] == 120 and by["G6481"]["is_in_stock"] == 1
    assert by["G3084"]["qty"] == 0 and "Do Not Order" in by["G3084"]["note"]


def test_unknown_excel_named_guidecraft_is_refused(tmp_path):
    p = tmp_path / "Guidecraft stock.xlsx"
    _xlsx(p, [["Item", "Desc", "On hand"], ["G1", "x", 3]])
    with pytest.raises(vs.VendorFileError):
        vs.parse(str(p), p.name)


def test_whitney_excel_is_refused_not_misread():
    with pytest.raises(vs.VendorFileError):
        vs.detect_vendor("report.xlsx", b"PK", "inventory update - no parts\navailable inventory")


def test_file_is_the_whole_truth():
    # Dec 21 2026: rug 4558 not sold by the maker but the store showed 2000 in stock
    from src.analysis.vendor_stock import not_in_file_changes, vendor_skus
    products = [{"sku": "4558", "brand": "Carpets for Kids", "name": "Alphabet rug 8x12"},
                {"sku": "3802", "brand": "Carpets for Kids", "name": "Blocks rug"},
                {"sku": "G6481", "brand": "Guidecraft", "name": "Book display"},
                {"sku": "999", "brand": "", "name": "Carpets for Kids KIDSoft mat"}]
    mine = vendor_skus(products, "carpets")
    assert mine == {"4558", "3802", "999"}
    current = {"4558": {"qty": 2000.0, "in_stock": True, "name": "Alphabet rug 8x12"},
               "999": {"qty": 0.0, "in_stock": False, "name": "mat"}}
    ch = not_in_file_changes({"3802"}, mine, current)
    assert [c["sku"] for c in ch] == ["4558"]
    assert ch[0]["new_qty"] == 0 and ch[0]["new_in_stock"] is False and ch[0]["change"] == "goes OUT of stock"
