"""Vendor stock files -> what changes in the store. Used by Governor's Stock Update
page: upload the file as the vendor sent it, preview only what changes, apply with
one click, undo.

Recognizes:
  Guidecraft      CSV or Excel with "Qty Available" and "Item Status" columns (Excel since Dec 2026)
  Whitney Bros    CSV "Inventory Update - No Parts" report ("Available Inventory")
  Carpets for Kids  .xlsx stock status report (item, description, class, qty, note)
The per-vendor rules live in scripts/{guidecraft,whitney,carpets}_inventory.py and
are reused here unchanged, so the page and the import files always agree.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class VendorFileError(ValueError):
    pass


def xlsx_text(path: str, rows: int = 15) -> str:
    """Lower-cased text of the first rows of the first sheet (to tell vendors apart)."""
    import openpyxl
    ws = openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0]
    out = []
    for i, r in enumerate(ws.iter_rows(values_only=True)):
        if i >= rows:
            break
        out.append(" ".join(str(v) for v in r if v is not None))
    return "\n".join(out).lower()


def xlsx_dicts(path: str, must_have: str) -> list:
    """Excel sheet -> [dict] using the first row that contains `must_have` as the header."""
    import openpyxl
    ws = openpyxl.load_workbook(path, read_only=True, data_only=True).worksheets[0]
    header, out = None, []
    for r in ws.iter_rows(values_only=True):
        cells = ["" if v is None else str(v).strip() for v in r]
        if header is None:
            if any(c.lower() == must_have for c in cells):
                header = cells
            continue
        if any(cells):
            out.append(dict(zip(header, cells)))
    return out


def detect_vendor(filename: str, head: bytes, xlsx_head: str = "") -> str:
    """'guidecraft' | 'whitney' | 'carpets' from the file name, its first bytes and, for
    Excel files, the text of its first rows. Pure.
    Dec 17 2026: Guidecraft started sending Excel; it was read as Carpets for Kids."""
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")) or head[:2] == b"PK":
        t = xlsx_head.lower()
        if "qty available" in t and "item status" in t:
            return "guidecraft"
        if "inventory update" in t or "available inventory" in t:
            raise VendorFileError("This looks like a Whitney Brothers report saved as Excel. Upload the CSV "
                                  "Whitney sent, or tell Claude so Governor can read the Excel version.")
        if "guidecraft" in name or "whitney" in name:
            raise VendorFileError("The file name says Guidecraft/Whitney but its columns are not ones Governor "
                                  "knows. Nothing was read. Send the file to Claude to add this format.")
        return "carpets"
    text = head.decode("latin-1", errors="replace").lower()
    if "inventory update" in text or "available inventory" in text:
        return "whitney"
    if "qty available" in text and "item status" in text:
        return "guidecraft"
    raise VendorFileError("Not a vendor stock file I know (Guidecraft CSV, Whitney Brothers CSV, "
                          "or Carpets for Kids Excel).")


def parse(path: str, filename: str) -> tuple[str, list]:
    """(vendor, [{sku, qty, is_in_stock, note}]) for an uploaded file."""
    head = Path(path).read_bytes()[:4000]
    is_xlsx = (filename or "").lower().endswith((".xlsx", ".xlsm")) or head[:2] == b"PK"
    vendor = detect_vendor(filename, head, xlsx_text(path) if is_xlsx else "")
    if vendor == "guidecraft" and is_xlsx:
        from scripts.guidecraft_inventory import build
        rows = build(xlsx_dicts(path, "qty available"))
    elif vendor == "carpets":
        from scripts.carpets_inventory import build, read_xlsx
        rows = build(read_xlsx(path))
    elif vendor == "whitney":
        from scripts.whitney_inventory import build, read_report
        rows = build(read_report(path))
    else:
        from scripts.guidecraft_inventory import build, read_report
        rows = build(read_report(path))
    if isinstance(rows, tuple):          # guidecraft build() returns (rows, notes)
        rows = rows[0]
    if not rows:
        raise VendorFileError("The file was recognized but has no stock rows.")
    return vendor, rows


def diff(rows: list, current: dict) -> dict:
    """Compare the vendor rows with the store. current: {sku: {"qty", "in_stock",
    "name"}} for SKUs that exist in the store. Returns only real changes. Pure."""
    changes, not_in_store, same = [], [], 0
    for r in rows:
        cur = current.get(r["sku"])
        if cur is None:
            not_in_store.append(r["sku"])
            continue
        new_qty, new_in = float(r["qty"]), bool(r["is_in_stock"])
        if cur.get("qty") is None:          # stock unreadable: write it, but don't guess the old value
            changes.append({"sku": r["sku"], "name": cur.get("name", ""), "old_qty": None, "new_qty": new_qty,
                            "old_in_stock": None, "new_in_stock": new_in, "change": "quantity only",
                            "note": (r.get("note", "") + " (current stock unreadable)").strip()})
            continue
        old_qty, old_in = float(cur.get("qty") or 0), bool(cur.get("in_stock"))
        if new_qty == old_qty and new_in == old_in:
            same += 1
            continue
        kind = ("goes OUT of stock" if old_in and not new_in else
                "comes BACK in stock" if new_in and not old_in else "quantity only")
        changes.append({"sku": r["sku"], "name": cur.get("name", ""), "old_qty": old_qty,
                        "new_qty": new_qty, "old_in_stock": old_in, "new_in_stock": new_in,
                        "change": kind, "note": r.get("note", "")})
    order = {"goes OUT of stock": 0, "comes BACK in stock": 1, "quantity only": 2}
    changes.sort(key=lambda c: (order[c["change"]], c["sku"]))
    return {"changes": changes, "not_in_store": not_in_store, "unchanged": same,
            "out": sum(1 for c in changes if c["change"] == "goes OUT of stock"),
            "back": sum(1 for c in changes if c["change"] == "comes BACK in stock"),
            "qty_only": sum(1 for c in changes if c["change"] == "quantity only")}


# ---- the file is the whole truth (Frank, Dec 21 2026) -------------------------------
# Every store product of the vendor that is NOT in the vendor's file gets qty 0 / out of
# stock. (Order 2000010390: rug 4558 was not being sold by the maker but the store still
# showed "2000 total units currently In Stock".)
import re as _re
VENDOR_BRAND = {"carpets": _re.compile(r"carpets?\s*for\s*kids|kidsoft", _re.I),
                "guidecraft": _re.compile(r"guide\s*craft", _re.I),
                "whitney": _re.compile(r"whitney", _re.I)}


def vendor_skus(products: list, vendor: str) -> set:
    """products: [{"sku", "brand", "name"}] -> SKUs that belong to this vendor (brand first,
    product name as fallback when the brand field is empty). Pure."""
    rx = VENDOR_BRAND.get(vendor)
    if not rx:
        return set()
    out = set()
    for p in products:
        brand = (p.get("brand") or "").strip()
        if (brand and rx.search(brand)) or (not brand and rx.search(p.get("name") or "")):
            out.add(p["sku"])
    return out


def not_in_file_changes(file_skus: set, store_vendor_skus: set, current: dict) -> list:
    """Changes that set every vendor product missing from the file to 0 / out of stock,
    skipping ones already at 0 and out of stock. current: get_stock() result. Pure."""
    out = []
    for sku in sorted(store_vendor_skus - set(file_skus)):
        cur = current.get(sku)
        if not cur:
            continue
        if cur.get("qty") == 0 and cur.get("in_stock") is False:
            continue
        out.append({"sku": sku, "name": cur.get("name", ""), "old_qty": cur.get("qty"), "new_qty": 0.0,
                    "old_in_stock": cur.get("in_stock"), "new_in_stock": False,
                    "change": "goes OUT of stock" if cur.get("in_stock") else "quantity only",
                    "note": "NOT in the vendor's file: set to 0"})
    return out
