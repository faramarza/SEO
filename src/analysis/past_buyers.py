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
_NOT_A_TRAIN = re.compile(r"wall mount|mount|track|shelf|holder|gift", re.I)   # accessories named "NameTrain ..."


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


CATCHUP_DAYS = 30   # Dec 21 2026: every run sends any unsent anniversary from the last 30 days, so a missed
                    # day (or the late start: nothing ran before Dec 21) catches up by itself


def skip_reason(order: dict) -> str:
    """Why a name train order gets no anniversary email ('' = it does). Pure."""
    has_train = any(_TRAIN.search(i.get("name") or "") and not _NOT_A_TRAIN.search(i.get("name") or "")
                    for i in order.get("items") or [])
    if not has_train:
        return "no name train"
    if order.get("status") not in PAID:
        return f"order status {order.get('status') or 'unknown'}"
    if not order.get("email"):
        return "no email on order"
    if not trains_in(order):
        return "child name not found in the order options"
    return ""


def group_by_buyer(orders: list) -> list:
    """[(merged_order, trains)] with ONE entry per buyer email: all of a buyer's due orders
    become one event naming every child (Dec 21 2026: a buyer with 2 orders got 2 emails on
    consecutive days). merged_order['numbers'] lists every order number covered. Pure."""
    by = {}
    for o in orders:
        t = trains_in(o)
        if not t:
            continue
        k = o["email"].strip().lower()
        if k not in by:
            by[k] = (dict(o, numbers=[o["number"]]), list(t))
        else:
            m, tt = by[k]
            m["numbers"].append(o["number"])
            tt.extend(t)
    return list(by.values())


def due(order_date: date, today: date, window_days: int = 14) -> bool:
    """True when the one-year anniversary fell within the last window_days (incl. today),
    so a late or first run catches recent ones without mailing a whole year at once. Pure."""
    a = anniversary(order_date)
    return a <= today < a + timedelta(days=window_days)


def join_names(names: list) -> str:
    """['Ruby'] -> 'Ruby'; ['Ruby', 'Ryan'] -> 'Ruby and Ryan'; 3+ -> 'A, B and C'. Pure."""
    names = list(dict.fromkeys(n for n in names if n))
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1] if names else ""


def event_body(order: dict, trains: list, email_override: str = None) -> dict:
    """ONE Klaviyo event per order (a buyer of 4 trains gets one email naming all 4
    children). unique_id makes repeats harmless. Pure."""
    trains = trains if isinstance(trains, list) else [trains]
    names = [t["child_name"] for t in trains]
    props = {"child_names": join_names(names), "first_child": names[0], "children_count": len(set(names)),
             "trains": trains, "letters": trains[0]["letters"], "engine": trains[0]["engine"],
             "caboose": trains[0]["caboose"], "order_number": order["number"], "order_date": order["date"],
             "buyer_first_name": order.get("first_name") or ""}
    profile = {"email": email_override or order["email"],
               "properties": {"name_train_buyer": True, "name_train_children": join_names(names)}}
    if order.get("first_name") and not email_override:
        profile["first_name"] = order["first_name"]
    numbers = order.get("numbers") or [order["number"]]
    props["order_numbers"] = numbers
    uid = "anniv-" + "-".join(sorted(numbers)) + ("-test" if email_override else "")
    return {"data": {"type": "event", "attributes": {
        "properties": props,
        "metric": {"data": {"type": "metric", "attributes": {"name": METRIC}}},
        "profile": {"data": {"type": "profile", "attributes": profile}},
        "unique_id": uid}}}
