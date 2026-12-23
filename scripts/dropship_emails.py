#!/usr/bin/env python3
"""Email a clean drop-ship note for every new paid order: one email per maker, with
the order number, shipping address, and each item with SKU, every option and quantity.
No prices. Cron, every 10 minutes:

    */10 * * * * cd /var/www/seo && venv/bin/python scripts/dropship_emails.py

Settings in /var/www/seo/.env:
    DROPSHIP_EMAIL_TO=you@example.com
    DROPSHIP_SMTP_USER=sender@gmail.com
    DROPSHIP_SMTP_PASSWORD=the 16-letter Gmail app password

The first run sends nothing: it only remembers "from now on", so old orders are never
emailed. `--test` emails the most recent paid order (marked TEST) without recording it;
`--order 2000010285` emails that one order again.
Read-only toward Magento.
"""
import argparse
import json
import os
import smtplib
import sys
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()

from scripts.order_profit import _base_sku, chosen_options  # noqa: E402
from src.analysis.dropship_email import SEND_STATUSES, render, split_by_maker, subject  # noqa: E402
from src.data_sources.magento_client import MagentoClient  # noqa: E402

STATE = ROOT / "data" / "dropship_sent.json"


def load_state():
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return None


def save_state(state):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    os.replace(tmp, STATE)


_IMG = {}


def image_url(mc, sku, item=None):
    """The product's main picture (cached); empty if Magento has none. Falls back to the
    real product SKU when an add-on's SKU was appended to the item SKU."""
    if sku not in _IMG:
        try:
            try:
                p = mc._req("GET", "/products/" + str(sku).replace("/", "%2F").replace(" ", "%20")) or {}
            except Exception:
                base = _base_sku(mc, item or {})
                if not base:
                    raise
                p = mc._req("GET", "/products/" + str(base).replace("/", "%2F").replace(" ", "%20")) or {}
            imgs = p.get("media_gallery_entries") or []
            main = next((m for m in imgs if "image" in (m.get("types") or [])), imgs[0] if imgs else None)
            _IMG[sku] = mc.media_base_url() + main["file"] if main and main.get("file") else ""
        except Exception:
            _IMG[sku] = ""
    return _IMG[sku]


def _order(mc, o):
    ships = ((o.get("extension_attributes") or {}).get("shipping_assignments") or [{}])
    return {"number": o.get("increment_id"), "status": o.get("status") or "",
            "created": o.get("created_at") or "",
            "shipping": o.get("shipping_description") or "",
            "address": ((ships[0].get("shipping") or {}).get("address") or {}),
            "items": [{"sku": it.get("sku", ""), "name": it.get("name", ""),
                       "qty": float(it.get("qty_ordered") or 0),
                       "options": chosen_options(mc, it.get("sku", ""), it, include_text=True),
                       "image": image_url(mc, it.get("sku", ""), it)}
                      for it in o.get("items") or [] if not it.get("parent_item_id")]}


def one_order(mc, number):
    q = ("/orders?searchCriteria[filterGroups][0][filters][0][field]=increment_id"
         f"&searchCriteria[filterGroups][0][filters][0][value]={number}"
         "&searchCriteria[filterGroups][0][filters][0][conditionType]=eq&searchCriteria[pageSize]=1")
    items = (mc._req("GET", q) or {}).get("items") or []
    return _order(mc, items[0]) if items else None


def recent_orders(mc, since_utc):
    """Orders created at or after since_utc ('YYYY-MM-DD HH:MM:SS', UTC), oldest first."""
    start = (datetime.strptime(since_utc[:10], "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    end = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%d")
    out, page = [], 1
    while True:
        data = mc._req("GET", mc._orders_date_query(start, end, exclude_canceled=True,
                                                     page_size=100, current_page=page)) or {}
        for o in data.get("items") or []:
            if (o.get("created_at") or "") < since_utc:
                continue
            out.append(_order(mc, o))
        if not data.get("items") or page * 100 >= int(data.get("total_count") or 0):
            break
        page += 1
    return sorted(out, key=lambda o: o["created"])


def send(subj, text, body):
    to = os.environ.get("DROPSHIP_EMAIL_TO", "").strip()
    user = os.environ.get("DROPSHIP_SMTP_USER", "").strip()
    pwd = os.environ.get("DROPSHIP_SMTP_PASSWORD", "").replace(" ", "").strip()
    if not (to and user and pwd):
        raise RuntimeError("Set DROPSHIP_EMAIL_TO, DROPSHIP_SMTP_USER and DROPSHIP_SMTP_PASSWORD in .env")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subj, f"Alphabet Trains Orders <{user}>", to
    msg.set_content(text)
    msg.add_alternative(body, subtype="html")
    with smtplib.SMTP(os.environ.get("DROPSHIP_SMTP_HOST", "smtp.gmail.com"), 587, timeout=30) as s:
        s.starttls()
        s.login(user, pwd)
        s.send_message(msg)


def email_order(o, test=False):
    rush = "express" in (o.get("shipping") or "").lower()
    for maker, items in split_by_maker(o).items():
        text, body = render(o["number"], maker, items, o.get("address"), rush=rush)
        subj = ("RUSH, ship by 12/22: " if rush else "") + subject(o["number"], maker, items)
        send(("TEST: " if test else "") + subj, text, body)
        print("sent:", subj)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true", help="email the latest paid order once, marked TEST")
    ap.add_argument("--order", metavar="NUMBER", help="email this one order again (e.g. after a fix)")
    args = ap.parse_args()
    mc = MagentoClient()
    if args.order:
        o = one_order(mc, args.order.strip())
        if not o:
            sys.exit(f"Order {args.order} not found.")
        email_order(o)
        return
    if args.test:
        since = (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S")
        paid = [o for o in recent_orders(mc, since) if o["status"] in SEND_STATUSES]
        if not paid:
            sys.exit("No paid orders in the last 10 days to test with.")
        email_order(paid[-1], test=True)
        return
    state = load_state()
    if state is None:   # first run: start from now, never email old orders
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        save_state({"since": now, "sent": []})
        print("Started. Orders placed from now on will be emailed.")
        return
    sent = set(state.get("sent") or [])
    for o in recent_orders(mc, state["since"]):
        if o["number"] in sent or o["status"] not in SEND_STATUSES:
            continue
        email_order(o)          # an error stops here; the order is retried next run
        sent.add(o["number"])
        state["sent"] = sorted(sent)[-500:]
        save_state(state)


if __name__ == "__main__":
    import sys
    # Frank's rule (Dec 23 2026): nothing about orders, order numbers or money is ever sent automatically. This script
    # only sends when a person runs it by hand in a terminal; from cron or any background job it refuses.
    if not sys.stdin.isatty():
        sys.exit("Refused: order and money communications are sent by hand only (run this in a terminal).")
    try:
        main()
    except Exception as e:
        try:
            from scripts.scheduled_checks import notify
            notify("dropship_email", datetime.now().strftime("%Y-%m-%d"),
                   f"Drop-ship order emails failed: {e}", severity="warning")
        except Exception:
            pass
        raise
