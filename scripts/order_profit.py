#!/usr/bin/env python3
"""Real profit per order (before advertising), by product line and by where the
customer came from. Run on the Governor server:

    /var/www/seo/venv/bin/python scripts/order_profit.py                 (last 14 days)
    ... --days 30
    ... --awin transactions.csv     (Awin export: subtracts each order's commission)
    ... --list                      (every order: lines, cost basis, profit)

Profit = what the customer paid before tax (after discounts and refunds)
         - product cost and vendor shipping - Guidecraft $5 drop-ship fee
         - card fee - affiliate commission.
Each order says whether its cost is EXACT (vendor price data) or ESTIMATED (the
product line's margin). Ad spend is not per order: compare the "Google Ads" row's
profit with that campaign's spend for the same days. Read-only.
"""
import argparse
import hashlib
import csv
import json
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv, line_of  # noqa: E402

_load_dotenv()

from src.analysis.order_profit import order_profit, summarize  # noqa: E402


def load_awin(path):
    """{order number: commission} for open and approved transactions (declined = 0)."""
    out = {}
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
        for r in csv.DictReader(f):
            if (r.get("commission_status") or "").strip() == "2":
                continue
            n = (r.get("extra") or "").strip()
            try:
                out[n] = out.get(n, 0.0) + float(r.get("commission") or 0)
            except ValueError:
                pass
    return out


_OPT_CACHE = {}


def _base_sku(mc, item):
    """The product's real SKU. Magento appends the SKU of a chosen add-on option to the
    order item's SKU ("6-letter-name-train-11120" = train + Oval Track Set 11120), so
    the item SKU itself may not exist as a product. Looked up by product id."""
    pid = item.get("product_id")
    if not pid:
        return None
    key = f"#id{pid}"
    if key not in _OPT_CACHE:
        try:
            q = ("/products?searchCriteria[filterGroups][0][filters][0][field]=entity_id"
                 f"&searchCriteria[filterGroups][0][filters][0][value]={int(pid)}"
                 "&searchCriteria[filterGroups][0][filters][0][conditionType]=eq&searchCriteria[pageSize]=1")
            items = (mc._req("GET", q) or {}).get("items") or []
            _OPT_CACHE[key] = items[0].get("sku") if items else None
        except Exception:
            _OPT_CACHE[key] = None
    return _OPT_CACHE[key]


def _product_options(mc, sku, item):
    """Option definitions for the ordered product (cached), trying the item SKU first
    and the real product SKU (by product id) when that finds nothing."""
    def fetch(s_):
        if s_ not in _OPT_CACHE:
            try:
                _OPT_CACHE[s_] = mc._req("GET", "/products/" + str(s_).replace("/", "%2F").replace(" ", "%20")
                                         + "/options") or []
            except Exception:
                _OPT_CACHE[s_] = []
        return _OPT_CACHE[s_]
    found = fetch(sku)
    if not found:
        base = _base_sku(mc, item)
        if base and base != sku:
            found = fetch(base)
    return found


def chosen_options(mc, sku, item, include_text=False):
    """The customer's chosen custom options as "Title: Value" text. Magento's order
    API gives only ids, so titles come from GET /products/{sku}/options (cached).
    Typed text (the name to spell) is hidden unless include_text: reports don't need
    it, drop-ship emails do."""
    sel = (((item.get("product_option") or {}).get("extension_attributes") or {}).get("custom_options") or [])
    if not sel:
        return []
    defs = {str(o.get("option_id")): o for o in _product_options(mc, sku, item)}
    out = []
    for s_ in sel:
        d = defs.get(str(s_.get("option_id")))
        if not d:
            out.append(f"Option #{s_.get('option_id')}: (not found on the product; check the order in Magento)")
            continue
        vals = {str(v.get("option_type_id")): v.get("title", "") for v in d.get("values") or []}
        raw = str(s_.get("option_value") or "")
        if d.get("type") in ("field", "area"):
            out.append(f"{d.get('title', '')}: {raw if include_text else '(typed text)'}")
            continue
        for v in [x for x in raw.split(",") if x]:
            out.append(f"{d.get('title', '')}: {vals.get(v, v)}")
    return out


def fetch_orders(mc, start, end_excl):
    page, out = 1, []
    while True:
        data = mc._req("GET", mc._orders_date_query(start, end_excl, exclude_canceled=False,
                                                     page_size=100, current_page=page)) or {}
        for o in data.get("items") or []:
            items = [{"sku": it.get("sku", ""), "name": it.get("name", ""),
                      "base_sku": _base_sku(mc, it) or it.get("sku", ""),   # real product (add-on SKUs stripped)
                      "options": chosen_options(mc, it.get("sku", ""), it),
                      "qty": float(it.get("qty_ordered") or 0),
                      "revenue": float(it.get("base_row_total") or 0) - float(it.get("base_discount_amount") or 0)}
                     for it in o.get("items") or [] if not it.get("parent_item_id")]
            email = (o.get("customer_email") or "").strip().lower()
            out.append({"number": o.get("increment_id"), "date": (o.get("created_at") or "")[:10],
                        "created_at": o.get("created_at") or "",      # Magento stores UTC
                        "payment_method": (o.get("payment") or {}).get("method") or "",
                        # school/business buyer flag only (no name or address kept): billing company or an
                        # .edu/.org/.gov/k12 email domain
                        "org_buyer": bool(((o.get("billing_address") or {}).get("company") or "").strip())
                                     or email.endswith((".edu", ".org", ".gov")) or ".k12." in email,
                        "store_id": o.get("store_id"), "is_virtual": bool(o.get("is_virtual")),
                        "product_types": sorted({it.get("product_type") or "" for it in o.get("items") or []}),
                        # a one-way hash, never the address: enough to count repeat customers
                        "customer": hashlib.sha256(email.encode()).hexdigest()[:16] if email else "",
                        "status": o.get("status") or "", "items": items,
                        "shipping_charged": float(o.get("base_shipping_amount") or 0),
                        "tax": float(o.get("base_tax_amount") or 0),
                        "refunded": float(o.get("base_total_refunded") or 0),
                        "tax_refunded": float(o.get("base_tax_refunded") or 0),
                        "charged": float(o.get("base_grand_total") or 0)})
        if not data.get("items") or page * 100 >= int(data.get("total_count") or 0):
            return out
        page += 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--awin", default=None)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--no-ga4", action="store_true")
    args = ap.parse_args()
    cfg = json.loads((ROOT / "config" / "defaults.json").read_text())
    try:
        carpets = json.loads((ROOT / "data" / "product_margins.json").read_text())["lines"]["carpets"]["skus"]
    except Exception:
        carpets = {}
        print("(no Carpets for Kids price data: rugs use the line margin)")
    commissions = load_awin(args.awin) if args.awin else {}
    from src.data_sources.magento_client import MagentoClient
    mc = MagentoClient()
    if not mc.configured:
        sys.exit("Magento not configured")
    today = date.today()
    start = today - timedelta(days=args.days)
    orders = fetch_orders(mc, start.isoformat(), (today + timedelta(days=1)).isoformat())
    results = [dict(order_profit(o, cfg, carpets, commissions), date=o["date"], items=o["items"]) for o in orders]

    sources = {}
    if not args.no_ga4:
        try:
            from scripts.sales_source import ga4_sources, label
            sources = {k: label(v) for k, v in ga4_sources(start, today).items()}
        except Exception as e:
            print(f"(GA4 sources unavailable: {e})")

    live = [r for r in results if r["basis"] != "canceled"]
    tot_rev = sum(r["revenue"] for r in live)
    tot_c = sum(r["contribution"] for r in live)
    print(f"\nORDERS {start} to {today}: {len(live)} (plus {len(results) - len(live)} canceled)")
    print(f"  Paid before tax ${tot_rev:,.2f}   PROFIT before ads ${tot_c:,.2f}"
          + (f" ({tot_c / tot_rev:.0%})" if tot_rev else ""))
    print(f"  Cost basis: {sum(1 for r in live if r['basis'] == 'exact')} exact, "
          f"{sum(1 for r in live if r['basis'] == 'estimated')} estimated from line margins, "
          f"{sum(1 for r in live if r['basis'] == 'assumed')} assumed (no margin on file), "
          f"{sum(1 for r in live if r['basis'] == 'refunded')} refunded")
    if not args.awin:
        print("  Affiliate commission NOT subtracted (add --awin with your Awin export).")

    def row(t):
        k, n, rv, c, m = t
        print(f"   {n:>4} orders  ${rv:>10,.2f} paid   ${c:>9,.2f} profit  "
              + (f"{m:>4.0f}%" if m is not None else "   - ") + f"   {k}")

    print("\nBY PRODUCT LINE (by the order's largest item)")
    for t in summarize(live, lambda r: "Refunded (card fee kept by the bank)" if r["basis"] == "refunded" else
                       (line_of(max(r["items"], key=lambda i: i["revenue"])["name"]) if r["items"] else "Other")):
        row(t)
    if sources:
        print("\nBY WHERE THE CUSTOMER CAME FROM (GA4; compare 'Google Ads' with your ad spend)")
        for t in summarize(live, lambda r: sources.get(str(r["number"]), "not seen by GA4")):
            row(t)
    if args.list:
        print("\nEVERY ORDER")
        for r in sorted(live, key=lambda x: x["date"]):
            print(f"  #{r['number']} {r['date']} {r['status']:<10} paid ${r['revenue']:>8,.2f}  "
                  f"profit ${r['contribution']:>8,.2f}  [{r['basis']}] {r.get('note', '')}")
            for l, it in zip(r["lines"], r["items"]):
                print(f"        {l['name'][:45]:<46} ${l['revenue']:>8,.2f}  cost ${l['cost']:>8,.2f}  {l['basis']}")
                if it.get("options"):
                    print(f"            options: {'; '.join(it['options'])[:150]}")
    print("\nNot included: advertising (compare per source above), returns not yet refunded in Magento.")


if __name__ == "__main__":
    main()
