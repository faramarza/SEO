#!/usr/bin/env python3
"""Past-buyer engine: send a "Name Train Anniversary" event to Klaviyo for each name
train bought one year ago (child's name, letters, options). A Klaviyo flow triggered by
that event sends the email. Cron, once a day:

    17 9 * * * cd /var/www/seo && venv/bin/python scripts/past_buyers.py >> data/past_buyers.log 2>&1

Safe by default: unless PAST_BUYERS_LIVE=1 is in .env, it only lists who WOULD get
an event. Commands:
    --test you@example.com   send ONE event (a real recent train) to that address only
    --preview                list everyone due in the window, send nothing
Needs KLAVIYO_PRIVATE_KEY in .env. Reads Magento only; never changes the store.
"""
import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()

import httpx  # noqa: E402

from scripts.order_profit import chosen_options  # noqa: E402
from src.analysis.past_buyers import due, event_body, join_names, trains_in  # noqa: E402
from src.data_sources.magento_client import MagentoClient  # noqa: E402

STATE = ROOT / "data" / "past_buyers_sent.json"
KLAVIYO = "https://a.klaviyo.com/api/events"
REVISION = "2024-10-15"


def fetch_orders(mc, start, end_excl):
    out, page = [], 1
    while True:
        data = mc._req("GET", mc._orders_date_query(start, end_excl, exclude_canceled=True,
                                                     page_size=100, current_page=page)) or {}
        for o in data.get("items") or []:
            bill = o.get("billing_address") or {}
            out.append({"number": o.get("increment_id"), "date": (o.get("created_at") or "")[:10],
                        "status": o.get("status") or "", "email": o.get("customer_email") or "",
                        "first_name": o.get("customer_firstname") or bill.get("firstname") or "",
                        "items": [{"sku": it.get("sku", ""), "name": it.get("name", ""),
                                   "options": chosen_options(mc, it.get("sku", ""), it, include_text=True)}
                                  for it in o.get("items") or [] if not it.get("parent_item_id")]})
        if not data.get("items") or page * 100 >= int(data.get("total_count") or 0):
            return out
        page += 1


def send_event(body):
    key = os.environ.get("KLAVIYO_PRIVATE_KEY", "").strip()
    if not key:
        raise RuntimeError("KLAVIYO_PRIVATE_KEY is not in .env")
    r = httpx.post(KLAVIYO, json=body, timeout=30, headers={
        "Authorization": f"Klaviyo-API-Key {key}", "revision": REVISION,
        "accept": "application/vnd.api+json", "content-type": "application/vnd.api+json"})
    if r.status_code >= 300:
        raise RuntimeError(f"Klaviyo refused the event ({r.status_code}): {r.text[:300]}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", metavar="EMAIL", help="send one real example event to this address only")
    ap.add_argument("--preview", action="store_true", help="list who is due, send nothing")
    ap.add_argument("--window", type=int, default=14, help="days after the anniversary still sent (default 14)")
    args = ap.parse_args()
    today = date.today()
    mc = MagentoClient()
    if args.test:
        recent = fetch_orders(mc, (today - timedelta(days=30)).isoformat(), (today + timedelta(days=1)).isoformat())
        for o in reversed(recent):
            t = trains_in(o)
            if t:
                send_event(event_body(o, t, email_override=args.test))
                print(f"Test event sent to {args.test} using order {o['number']} ({join_names([x['child_name'] for x in t])}).")
                return
        sys.exit("No paid name train order in the last 30 days to test with.")
    start = (today - timedelta(days=366 + args.window)).isoformat()
    end = (today - timedelta(days=364)).isoformat()
    orders = fetch_orders(mc, start, end)
    try:
        sent = set(json.loads(STATE.read_text()))
    except Exception:
        sent = set()
    live = os.environ.get("PAST_BUYERS_LIVE", "").strip() == "1" and not args.preview
    n = 0
    emailed_today = set()
    for o in orders:
        if not o["date"] or not due(datetime.strptime(o["date"], "%Y-%m-%d").date(), today, args.window):
            continue
        trains = trains_in(o)
        if not trains or o["number"] in sent or o["email"].lower() in emailed_today:
            continue   # one email per order, and at most one per buyer per run
        names = join_names([t["child_name"] for t in trains])
        if not live:
            print(f"would send: order {o['number']} ({o['date']}) {names}")
            continue
        send_event(event_body(o, trains))
        sent.add(o["number"])
        emailed_today.add(o["email"].lower())
        n += 1
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(sorted(sent)))
    print(f"{datetime.now():%Y-%m-%d %H:%M} {'sent' if live else 'preview only'}: {n} event(s)")


if __name__ == "__main__":
    main()
