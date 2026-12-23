#!/usr/bin/env python3
"""Past-buyer engine: send a "Name Train Anniversary" event to Klaviyo for each name
train bought one year ago (child's name, letters, options). A Klaviyo flow triggered by
that event sends the email. Every run catches up any unsent anniversary from the last 30
days, sends ONE event per buyer (all their due orders, every child), logs skipped orders
with the reason, and keeps going if Klaviyo refuses one. It sends nothing until a LIVE
Klaviyo flow uses the event (checked each run). Cron, once a day:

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
from src.analysis.past_buyers import (CATCHUP_DAYS, due, event_body, group_by_buyer, join_names,  # noqa: E402
                                      skip_reason, trains_in)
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


def _klaviyo_get(path):
    key = os.environ.get("KLAVIYO_PRIVATE_KEY", "").strip()
    if not key:
        raise RuntimeError("KLAVIYO_PRIVATE_KEY is not in .env")
    r = httpx.get(path if path.startswith("http") else "https://a.klaviyo.com" + path, timeout=30, headers={
        "Authorization": f"Klaviyo-API-Key {key}", "revision": REVISION, "accept": "application/vnd.api+json"})
    if r.status_code >= 300:
        raise RuntimeError(f"Klaviyo {r.status_code}: {r.text[:200]}")
    return r.json()


def flow_gate():
    """(ok, message). Sends only when a LIVE, not archived Klaviyo flow is triggered by the
    anniversary metric (Dec 21 2026: events sent while the flow is Draft send no email and can't
    be re-sent, since Klaviyo drops repeated unique_ids). If this can't be confirmed, nothing is
    sent and the 30-day catch-up sends it on a later run."""
    from src.analysis.past_buyers import METRIC
    try:
        url, metric_id = "/api/metrics", None
        while url and not metric_id:
            d = _klaviyo_get(url)
            metric_id = next((m["id"] for m in d.get("data") or []
                              if (m.get("attributes") or {}).get("name") == METRIC), None)
            url = (d.get("links") or {}).get("next")
        if not metric_id:
            return False, f'no "{METRIC}" metric in Klaviyo yet'
        flows = _klaviyo_get(f"/api/metrics/{metric_id}/flow-triggers").get("data") or []
        states = [f'{(f.get("attributes") or {}).get("name", "?")}: {(f.get("attributes") or {}).get("status", "?")}'
                  + (" (archived)" if (f.get("attributes") or {}).get("archived") else "") for f in flows]
        live = [f for f in flows if str((f.get("attributes") or {}).get("status", "")).lower() == "live"
                and not (f.get("attributes") or {}).get("archived")]
        if live:
            return True, "flow live: " + "; ".join(states)
        return False, "no LIVE flow for this event yet (" + ("; ".join(states) or "no flow uses it") + ")"
    except Exception as e:
        return False, f"could not check the Klaviyo flow ({str(e)[:160]}); the key needs metrics:read and flows:read"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", metavar="EMAIL", help="send one real example event to this address only")
    ap.add_argument("--preview", action="store_true", help="list who is due, send nothing")
    ap.add_argument("--window", type=int, default=CATCHUP_DAYS,
                    help=f"send unsent anniversaries from the last N days (default {CATCHUP_DAYS})")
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
    gate_ok, gate_msg = flow_gate()
    print(f"Klaviyo: {gate_msg}")
    if live and not gate_ok:
        print(f"{datetime.now():%Y-%m-%d %H:%M} waiting: nothing sent until the Klaviyo flow is Live "
              f"(the 30-day catch-up sends everyone once it is)")
        return
    due_orders, skipped = [], {}
    for o in orders:
        if not o["date"] or not due(datetime.strptime(o["date"], "%Y-%m-%d").date(), today, args.window):
            continue
        if o["number"] in sent:
            continue
        why = skip_reason(o)
        if why == "no name train":
            continue
        if why:
            skipped.setdefault(why, []).append(o["number"])
            continue
        due_orders.append(o)
    n = failed = 0
    for merged, trains in group_by_buyer(due_orders):
        names = join_names([t["child_name"] for t in trains])
        label = f"order {', '.join(merged['numbers'])} ({merged['date']}) {names}"
        if not live:
            print("would send: " + label)
            continue
        try:
            send_event(event_body(merged, trains))
        except Exception as e:          # one refusal must not stop everyone else; retried next run
            failed += 1
            print(f"FAILED (will retry next run): {label}: {str(e)[:200]}")
            continue
        sent.update(merged["numbers"])
        n += 1
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(sorted(sent)))
        print("sent: " + label)
    for why, nums in skipped.items():
        print(f"skipped ({why}): {len(nums)} order(s): {', '.join(nums)}")
    print(f"{datetime.now():%Y-%m-%d %H:%M} {'sent' if live else 'preview only'}: {n} event(s)"
          f"{f', {failed} failed' if failed else ''}, {sum(len(v) for v in skipped.values())} skipped, "
          f"{len(sent)} orders sent in total")


if __name__ == "__main__":
    import sys
    # Frank's rule (Dec 23 2026): nothing about orders, order numbers or money is ever sent automatically. This script
    # only sends when a person runs it by hand in a terminal; from cron or any background job it refuses.
    if not sys.stdin.isatty():
        sys.exit("Refused: order and money communications are sent by hand only (run this in a terminal).")
    main()
