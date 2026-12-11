"""Preschool / daycare postcard campaign: pick targets from the California licensing list,
build the postcard, and judge results. Pure functions (the Governor page does the I/O).
"""
from __future__ import annotations

import html
import math

CENTER_TYPES = ("DAY CARE CENTER", "INFANT CENTER", "SINGLE CHILD CARE CE")
FROM_ADDRESS = {"name": "Alphabet Trains & Toys", "address_line1": "P.O. Box 1702",
                "address_city": "Danville", "address_state": "CA", "address_zip": "94526"}
HOME = (37.8216, -121.9999)      # Danville, CA


def miles(a, b) -> float:
    (la1, lo1), (la2, lo2) = a, b
    p = math.pi / 180
    h = (math.sin((la2 - la1) * p / 2) ** 2
         + math.cos(la1 * p) * math.cos(la2 * p) * math.sin((lo2 - lo1) * p / 2) ** 2)
    return 3958.8 * 2 * math.asin(math.sqrt(h))


def select_targets(rows: list, home=HOME, radius=50.0, min_capacity=30, limit=500, mailed=frozenset()) -> list:
    """Licensed centers within `radius` miles with at least `min_capacity` children,
    one per street address, never one already mailed. Biggest first, then nearest."""
    seen, out = set(), []
    for r in rows:
        try:
            lat, lon = float(r.get("FAC_LATITUDE") or 0), float(r.get("FAC_LONGITUDE") or 0)
            cap = int(r.get("CAPACITY") or 0)
        except (TypeError, ValueError):
            continue
        if not lat or r.get("FAC_TYPE_DESC") not in CENTER_TYPES or int(r.get("STATUS") or 0) != 3:
            continue
        if cap < min_capacity or str(r.get("FAC_NBR")) in mailed:
            continue
        addr = f"{(r.get('RES_STREET_ADDR') or '').strip().upper()}|{str(r.get('RES_ZIP_CODE') or '')[:5]}"
        if not r.get("RES_STREET_ADDR") or addr in seen:
            continue
        d = miles(home, (lat, lon))
        if d > radius:
            continue
        seen.add(addr)
        out.append({"id": str(r.get("FAC_NBR")), "name": (r.get("NAME") or "").strip().title(),
                    "street": (r.get("RES_STREET_ADDR") or "").strip().title(),
                    "city": (r.get("RES_CITY") or "").strip().title(), "zip": str(r.get("RES_ZIP_CODE") or "")[:5],
                    "capacity": cap, "miles": round(d, 1), "type": r.get("FAC_TYPE_DESC")})
    out.sort(key=lambda t: (-t["capacity"], t["miles"]))
    return out[:limit]


def lob_address(t: dict) -> dict:
    return {"name": "Director", "company": t["name"][:40], "address_line1": t["street"][:64],
            "address_city": t["city"], "address_state": "CA", "address_zip": t["zip"]}


def postcard(code: str, discount: str) -> tuple[str, str]:
    """(front_html, back_html) for a 6x4 postcard. The back keeps its right half empty
    for the address and postage the mail service prints there."""
    e = html.escape
    style = ("<style>*{margin:0;padding:0;box-sizing:border-box}body{width:6.25in;height:4.25in;"
             "font-family:Arial,Helvetica,sans-serif;color:#1f2937}</style>")
    front = (f"<html><head>{style}</head><body style='background:#fff7ed'>"
             "<div style='position:absolute;top:0.35in;left:0.4in;right:0.4in'>"
             "<div style='font-size:13pt;color:#c2410c;font-weight:bold'>For preschools and daycare centers</div>"
             "<div style='font-size:26pt;font-weight:bold;line-height:1.1;margin-top:6px'>A new circle time rug for 2027?</div>"
             "<div style='font-size:13.5pt;margin-top:14px;line-height:1.55'>"
             "&#10004; 700+ classroom and seating rugs, made in the USA<br>"
             "&#10004; Free shipping, ships in 5 to 7 days<br>"
             "&#10004; Cubbies, tables and sensory tables by Whitney Brothers<br>"
             "&#10004; Purchase orders welcome</div>"
             f"<div style='margin-top:14px;display:inline-block;background:#c2410c;color:#fff;font-size:15pt;"
             f"font-weight:bold;padding:8px 14px;border-radius:8px'>{e(discount)} with code {e(code)}</div>"
             "<div style='font-size:14pt;font-weight:bold;margin-top:12px'>alphabet-trains.com/classroom-rugs.html</div><div style='font-size:11pt;margin-top:4px;color:#475569'>Questions? (877) 546-7467</div>"
             "</div></body></html>")
    back = (f"<html><head>{style}</head><body>"
            "<div style='position:absolute;top:0.3in;left:0.3in;width:2.3in;font-size:9.5pt;line-height:1.4'>"
            "<div style='font-size:11.5pt;font-weight:bold;margin-bottom:5px'>Hello from Alphabet Trains &amp; Toys</div>"
            "We are a small, family-run California store serving schools and daycares.<br><br>"
            "Not sure which rug size fits your room? See how many children fit on each size:"
            "<div style='font-weight:bold;margin:3px 0 8px'>alphabet-trains.com<br>/classroom-rug-size-guide</div>"
            f"Order online with code <b>{e(code)}</b>, or send us a purchase order:"
            "<div style='font-weight:bold;margin:3px 0 8px'>alphabet-trains.com<br>/purchase-orders</div>"
            "Questions? Call (877) 546-7467<br>or email sales@<br>alphabet-trains.com</div></body></html>")
    return front, back


def results(orders: list, code: str, cards_sent: int, cost_per_card: float) -> dict:
    """orders: [{number, date, coupon_code, revenue, profit}] -> how the mailing did."""
    hits = [o for o in orders if (o.get("coupon_code") or "").strip().upper() == code.strip().upper()]
    cost = round(cards_sent * cost_per_card, 2)
    profit = round(sum(float(o.get("profit") or 0) for o in hits), 2)
    return {"cards": cards_sent, "cost": cost, "orders": len(hits),
            "revenue": round(sum(float(o.get("revenue") or 0) for o in hits), 2),
            "profit": profit, "net": round(profit - cost, 2), "order_list": hits}
