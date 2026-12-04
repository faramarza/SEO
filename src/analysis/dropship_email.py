"""Drop-ship order emails: for each new paid order, one clean email per maker with
only what the maker needs: SKU, product name (with the customer's choices, such as
the name to spell) and quantity. No prices, no logo, no customer-facing text.
Pure functions; scripts/dropship_emails.py fetches orders and sends.
"""
from __future__ import annotations

import html
import re

# (maker, test) - first match wins. Tested on the SKU and the product name.
GIFT_CERTIFICATE = "Gift certificate (no maker: send the certificate yourself)"

MAKERS = [
    (GIFT_CERTIFICATE, lambda sku, name: "gift certificate" in name or "gift card" in name),
    ("Whitney Brothers", lambda sku, name: bool(re.match(r"(WB|WS|CH\d)", sku, re.I)) or "whitney" in name),
    ("Guidecraft", lambda sku, name: "guidecraft" in name or "guide craft" in name or bool(re.match(r"G\d{3,}", sku))),
    ("Carpets for Kids", lambda sku, name: "carpets for kids" in name or "carpet" in name or bool(re.search(r"\brugs?\b", name))),
    ("Maple Landmark", lambda sku, name: bool(re.search(r"mapl", sku, re.I)) or any(w in name for w in (
        "maple landmark", "name train", "nametrain", "wall mount", "rail track", "train track",
        "track set", "heart spacer", "train town", "toy train", "engine", "caboose"))),
]

SEND_STATUSES = {"processing", "complete"}   # paid orders; pending waits until paid


def maker_of(sku: str, name: str) -> str:
    sku, low = str(sku or ""), str(name or "").lower()
    for maker, test in MAKERS:
        if test(sku, low):
            return maker
    return "Other (check the maker)"


def split_by_maker(order: dict) -> dict:
    """{maker: [items]} for one order, in the order's own item order. Pure."""
    out = {}
    for it in order.get("items") or []:
        out.setdefault(maker_of(it.get("sku"), it.get("name")), []).append(it)
    return out


def _qty(q) -> str:
    q = float(q or 0)
    return str(int(q)) if q == int(q) else f"{q:g}"


def subject(number: str, maker: str, items: list) -> str:
    """'New Order # 2000010253', like Frank's own forwards. No maker name: the email
    is forwarded to the maker as is. A gift certificate still says so, since it goes
    to no maker."""
    if maker.startswith("Gift certificate"):
        return f"Order # {number}: gift certificate (send it yourself)"
    return f"New Order # {number}"


COUNTRIES = {"US": "United States", "CA": "Canada", "GB": "United Kingdom", "AU": "Australia"}


def address_lines(a: dict) -> list:
    """Magento shipping address -> printable lines, like the customer email. Pure."""
    if not a:
        return []
    name = " ".join(x for x in (a.get("firstname"), a.get("middlename"), a.get("lastname")) if x)
    street = [x for x in (a.get("street") or []) if x]
    city = ", ".join(x for x in (a.get("city"), a.get("region")) if x)
    city = f"{city}, {a['postcode']}" if a.get("postcode") else city
    out = [x for x in [name, a.get("company")] if x] + street + [city]
    out.append(COUNTRIES.get(a.get("country_id"), a.get("country_id") or ""))
    if a.get("telephone"):
        out.append(f"T: {a['telephone']}")
    return [x for x in out if x]


def _split_opt(o: str) -> tuple[str, str]:
    t, sep, v = str(o).partition(": ")
    return (t, v) if sep else ("", t)


RUSH_NOTE = "RUSH: Christmas Express order. Please ship by 12/22 (Priority Mail Express label attached)."


def render(number: str, maker: str, items: list, address: dict = None, rush: bool = False) -> tuple[str, str]:
    """(plain text, html) for one maker's part of one order: order number, shipping
    address, then each item with SKU, every option and quantity. No prices. Pure."""
    addr = address_lines(address or {})
    lines = ([RUSH_NOTE, ""] if rush else []) + [f"Order #: {number}", ""]
    if addr:
        lines += ["SHIPPING ADDRESS"] + addr + [""]
    for it in items:
        lines.append(f"{_qty(it.get('qty'))} x {it.get('name', '')}")
        lines.append(f"    SKU: {it.get('sku', '')}")
        for o in it.get("options") or []:
            t, v = _split_opt(o)
            lines.append(f"    {t}: {v}" if t else f"    {v}")
        lines.append("")
    text = "\n".join(lines)
    e = html.escape
    rows = ""
    for it in items:
        img = (f"<img src='{e(it['image'])}' width='90' style='display:block;max-width:90px'>"
               if it.get("image") else "")
        opts = "".join(f"<div style='margin-top:6px'><b><i>{e(t)}</i></b><br>{e(v)}</div>" if t
                       else f"<div style='margin-top:6px'>{e(v)}</div>"
                       for t, v in (_split_opt(o) for o in it.get("options") or []))
        rows += (f"<tr><td style='{_CELL};width:100px'>{img}</td>"
                 f"<td style='{_CELL}'><b>{e(str(it.get('name', '')))}</b>"
                 f"<div style='margin-top:4px'>SKU: {e(str(it.get('sku', '')))}</div>{opts}</td>"
                 f"<td style='{_CELL};text-align:center;width:50px'>{e(_qty(it.get('qty')))}</td></tr>")
    addr_html = "<br>".join(e(x) for x in addr)
    rush_html = (f"<div style='background:#b91c1c;color:#fff;font-weight:700;font-size:17px;padding:10px 14px;"
                 f"margin:0 0 12px;max-width:640px'>{e(RUSH_NOTE)}</div>") if rush else ""
    body = (f"<div style='font-family:Arial,Helvetica,sans-serif;font-size:15px;color:#111'>{rush_html}"
            f"<table style='border-collapse:collapse;width:100%;max-width:640px;margin-bottom:6px'><tr>"
            f"<td style='vertical-align:top;padding:0 20px 8px 0'><b>SUMMARY</b><br>Order #: {e(str(number))}</td>"
            f"<td style='vertical-align:top;padding:0 0 8px 0'>"
            + (f"<b>SHIPPING ADDRESS</b><br>{addr_html}" if addr else "")
            + "</td></tr></table>"
            f"<table style='border-collapse:collapse;width:100%;max-width:640px;border:1px solid #111'>"
            f"<tr><th colspan='2' style='{_HEAD};text-align:left'>Items</th>"
            f"<th style='{_HEAD};text-align:center'>Qty</th></tr>{rows}</table></div>")
    return text, body


_CELL = "padding:10px;vertical-align:top"
_HEAD = "padding:10px;border-bottom:1px solid #111"
