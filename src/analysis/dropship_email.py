"""Drop-ship order emails: for each new paid order, one clean email per maker with
only what the maker needs: SKU, product name (with the customer's choices, such as
the name to spell) and quantity. No prices, no logo, no customer-facing text.
Pure functions; scripts/dropship_emails.py fetches orders and sends.
"""
from __future__ import annotations

import html
import re

# (maker, test) - first match wins. Tested on the SKU and the product name.
MAKERS = [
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
    n = sum(float(i.get("qty") or 0) for i in items)
    return f"Order {number}: {maker} ({_qty(n)} item{'' if n == 1 else 's'})"


def render(number: str, maker: str, items: list) -> tuple[str, str]:
    """(plain text, html) for one maker's part of one order. Pure."""
    lines = [f"Order {number}", ""]
    for it in items:
        lines.append(f"{_qty(it.get('qty'))} x {it.get('name', '')}  (SKU {it.get('sku', '')})")
        lines += [f"    {o}" for o in it.get("options") or []]
    text = "\n".join(lines) + "\n"
    e = html.escape
    rows = "".join(
        f"<tr><td style='{_TD}'>{e(str(it.get('sku', '')))}</td>"
        f"<td style='{_TD}'><b>{e(str(it.get('name', '')))}</b>"
        + "".join(f"<br><span style='font-size:13px;color:#333'>{e(o)}</span>" for o in it.get("options") or [])
        + f"</td><td style='{_TD};text-align:center'>{e(_qty(it.get('qty')))}</td></tr>"
        for it in items)
    body = (f"<div style='font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#111'>"
            f"<p style='font-size:16px;margin:0 0 10px'><b>Order {e(str(number))}</b></p>"
            f"<table style='border-collapse:collapse;min-width:420px'>"
            f"<tr><th style='{_TH}'>SKU</th><th style='{_TH}'>Product</th><th style='{_TH}'>Qty</th></tr>"
            f"{rows}</table></div>")
    return text, body


_TD = "border:1px solid #999;padding:6px 10px;vertical-align:top"
_TH = "border:1px solid #999;padding:6px 10px;background:#eee;text-align:left"
