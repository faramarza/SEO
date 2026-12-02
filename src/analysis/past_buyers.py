"""Past-buyer engine: one year after someone bought a name train, Governor sends a
"Name Train Anniversary" event to Klaviyo with the child's name, and a Klaviyo flow
(built by Frank's marketer) emails them: extra letters, a wall mount, a sibling train.

Pure functions here; scripts/past_buyers.py reads orders and talks to Klaviyo.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

METRIC = "Name Train Anniversary"
PAID = {"processing", "complete"}
_TRAIN = re.compile(r"name ?train|letter train|alphabet train", re.I)


def _opt(options: list, *words) -> str:
    """Value of the first option whose title contains any of the words."""
    for o in options or []:
        t, _, v = str(o).partition(": ")
        if any(w in t.lower() for w in words):
            return v.strip()
    return ""


def trains_in(order: dict) -> list:
    """[{child_name, letters, color, engine, caboose, product, sku}] for the name trains
    in a paid order that has a buyer email. Gift certificates and other items skipped. Pure."""
    if order.get("status") not in PAID or not order.get("email"):
        return []
    out = []
    for it in order.get("items") or []:
        name = it.get("name") or ""
        if not _TRAIN.search(name) or "gift" in name.lower():
            continue
        child = _opt(it.get("options"), "name to spell", "name")
        if not child or child.startswith("("):
            continue
        out.append({"child_name": child.strip().title(), "letters": len(re.sub(r"[^A-Za-z]", "", child)),
                    "color": _opt(it.get("options"), "color"), "engine": _opt(it.get("options"), "engine"),
                    "caboose": _opt(it.get("options"), "caboose"), "product": name, "sku": it.get("sku", "")})
    return out


def anniversary(d: date, years: int = 1) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:            # Feb 29 -> Feb 28
        return d.replace(year=d.year + years, day=28)


def due(order_date: date, today: date, window_days: int = 14) -> bool:
    """True when the one-year anniversary fell within the last window_days (incl. today),
    so a late or first run catches recent ones without mailing a whole year at once. Pure."""
    a = anniversary(order_date)
    return a <= today < a + timedelta(days=window_days)


def event_body(order: dict, train: dict, email_override: str = None) -> dict:
    """Klaviyo Create Event body (JSON:API). unique_id makes repeats harmless. Pure."""
    props = dict(train, order_number=order["number"], order_date=order["date"],
                 buyer_first_name=order.get("first_name") or "")
    profile = {"email": email_override or order["email"],
               "properties": {"name_train_buyer": True, "last_name_train_child": train["child_name"]}}
    if order.get("first_name") and not email_override:
        profile["first_name"] = order["first_name"]
    uid = f"anniv-{order['number']}-{train['sku']}-{train['child_name']}" + ("-test" if email_override else "")
    return {"data": {"type": "event", "attributes": {
        "properties": props,
        "metric": {"data": {"type": "metric", "attributes": {"name": METRIC}}},
        "profile": {"data": {"type": "profile", "attributes": profile}},
        "unique_id": uid}}}
