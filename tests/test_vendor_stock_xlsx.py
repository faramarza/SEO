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
