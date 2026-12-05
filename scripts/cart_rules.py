#!/usr/bin/env python3
"""List every cart price rule with the settings that decide whether discounts stack:
priority, "Discard subsequent rules", dates, coupon code(s) and uses. Read-only.

    cd /var/www/seo && venv/bin/python scripts/cart_rules.py

Magento applies rules from the lowest Priority number up. A rule with "Discard
subsequent rules = Yes" stops every rule after it, so the rule a shopper should get
must have the lowest number and Discard = Yes, or two discounts can combine.
"""
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()

from src.data_sources.magento_client import MagentoClient  # noqa: E402

COUPON = {"NO_COUPON": "no code (automatic)", "SPECIFIC_COUPON": "code", "AUTO": "auto-generated codes"}


def rows(rules, coupons, today=None):
    """Rule dicts + coupon dicts -> printable rows, lowest priority number first. Pure."""
    today = (today or date.today()).isoformat()
    codes = {}
    for c in coupons:
        codes.setdefault(c.get("rule_id"), []).append(c)
    out = []
    for r in rules:
        cs = codes.get(r.get("rule_id"), [])
        running = (bool(r.get("is_active")) and (r.get("from_date") or "") <= today
                   and (not r.get("to_date") or r["to_date"] >= today))
        coupon = COUPON.get(r.get("coupon_type"), r.get("coupon_type") or "")
        if r.get("coupon_type") == "SPECIFIC_COUPON" and cs:
            coupon = ", ".join(c.get("code", "") for c in cs[:3])
        elif r.get("coupon_type") == "AUTO":
            coupon = f"{len(cs)} auto-generated codes"
        out.append({
            "priority": int(r.get("sort_order") or 0),
            "name": r.get("name", ""),
            "status": "RUNNING" if running else ("on, not in date range" if r.get("is_active") else "off"),
            "discard": "Yes" if r.get("stop_rules_processing") else "NO",
            "discount": f"{r.get('simple_action', '')} {float(r.get('discount_amount') or 0):g}",
            "dates": f"{r.get('from_date') or '-'} to {r.get('to_date') or '-'}",
            "coupon": coupon,
            "used": sum(int(c.get("times_used") or 0) for c in cs),
        })
    return sorted(out, key=lambda x: (x["status"] != "RUNNING", x["priority"], x["name"]))


def main():
    mc = MagentoClient()
    try:
        rules = (mc._req("GET", "/salesRules/search?searchCriteria[pageSize]=500") or {}).get("items") or []
    except Exception as e:
        if "401" in str(e) or "403" in str(e):
            sys.exit("Governor's Magento key isn't allowed to read cart rules. Check them in "
                     "Marketing > Cart Price Rules instead (open each running rule, Actions tab).")
        raise
    try:
        coupons = (mc._req("GET", "/coupons/search?searchCriteria[pageSize]=5000") or {}).get("items") or []
    except Exception:
        coupons = []
    rs = rows(rules, coupons)
    print(f"{len(rs)} cart price rules (Marketing > Cart Price Rules). Running ones first, lowest Priority first.\n")
    for x in rs:
        flag = "   <-- Discard is NO: another rule can add to this one" if x["status"] == "RUNNING" and x["discard"] == "NO" else ""
        print(f"[{x['status']}] Priority {x['priority']} | {x['name']}{flag}")
        print(f"    Discard subsequent rules: {x['discard']} | {x['discount']} | {x['dates']} | "
              f"coupon: {x['coupon']} | used {x['used']}x")


if __name__ == "__main__":
    main()
