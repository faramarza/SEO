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
`--check` shows Gmail's answers step by step (never the password) when sending fails.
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

from scripts.order_profit import chosen_options  # noqa: E402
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


def image_url(mc, sku):
    """The product's main picture (cached); empty if Magento has none."""
    if sku not in _IMG:
        try:
            p = mc._req("GET", "/products/" + str(sku).replace("/", "%2F").replace(" ", "%20")) or {}
            imgs = p.get("media_gallery_entries") or []
            main = next((m for m in imgs if "image" in (m.get("types") or [])), imgs[0] if imgs else None)
            _IMG[sku] = mc.media_base_url() + main["file"] if main and main.get("file") else ""
        except Exception:
            _IMG[sku] = ""
    return _IMG[sku]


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
            ships = ((o.get("extension_attributes") or {}).get("shipping_assignments") or [{}])
            out.append({"number": o.get("increment_id"), "status": o.get("status") or "",
                        "created": o.get("created_at") or "",
                        "address": ((ships[0].get("shipping") or {}).get("address") or {}),
                        "items": [{"sku": it.get("sku", ""), "name": it.get("name", ""),
                                   "qty": float(it.get("qty_ordered") or 0),
                                   "options": chosen_options(mc, it.get("sku", ""), it, include_text=True),
                                   "image": image_url(mc, it.get("sku", ""))}
                                  for it in o.get("items") or [] if not it.get("parent_item_id")]})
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
    host = os.environ.get("DROPSHIP_SMTP_HOST", "smtp.gmail.com")
    errors = []
    for port in (587, 465):      # Gmail takes either; some servers can use only one
        try:
            s = _connect(host, port)
            try:
                s.login(user, pwd)
                s.send_message(msg)
            finally:
                try:
                    s.quit()        # a failed goodbye after sending must not send it twice
                except Exception:
                    pass
            return
        except smtplib.SMTPAuthenticationError:
            raise                 # wrong address or app password: another port won't help
        except (OSError, smtplib.SMTPException) as e:
            errors.append(f"port {port}: {e!r}")
    raise RuntimeError("Could not send through Gmail. " + "; ".join(errors))


def _connect(host, port):
    if port == 465:
        return smtplib.SMTP_SSL(host, 465, timeout=30)
    s = smtplib.SMTP(host, 587, timeout=30)
    s.ehlo()
    s.starttls()
    s.ehlo()
    return s


def check():
    """Show Gmail's answers step by step (never the password) to find why sending fails."""
    user = os.environ.get("DROPSHIP_SMTP_USER", "").strip()
    pwd = os.environ.get("DROPSHIP_SMTP_PASSWORD", "").replace(" ", "").strip()
    print("sending account:", user, "| app password length:", len(pwd))
    host = os.environ.get("DROPSHIP_SMTP_HOST", "smtp.gmail.com")
    for port in (587, 465):
        print(f"--- port {port}")
        try:
            s = _connect(host, port)
            print("connected; Gmail offers:", s.esmtp_features.get("auth", "(no login offered)"))
            try:
                code, resp = s.login(user, pwd)
                print("LOGIN OK:", code, resp.decode(errors="replace"))
            except smtplib.SMTPAuthenticationError as e:
                print("LOGIN REFUSED:", e.smtp_code, e.smtp_error.decode(errors="replace"))
            except Exception as e:
                print("LOGIN FAILED:", repr(e))
            try:
                s.quit()
            except Exception:
                pass
        except Exception as e:
            print("CONNECT FAILED:", repr(e))


def email_order(o, test=False):
    for maker, items in split_by_maker(o).items():
        text, body = render(o["number"], maker, items, o.get("address"))
        subj = subject(o["number"], maker, items)
        send(("TEST: " if test else "") + subj, text, body)
        print("sent:", subj)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true", help="email the latest paid order once, marked TEST")
    ap.add_argument("--check", action="store_true", help="show Gmail's answers to find a sending problem")
    args = ap.parse_args()
    if args.check:
        check()
        return
    mc = MagentoClient()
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
