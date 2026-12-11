"""Ads judged by real orders, and an alarm for broken tracking. Pure functions.

Why: GA4 and Google Ads conversion tracking broke several times in 2026 (Mar, Jul, Aug,
Oct 26 cookie banner) and every break went unnoticed for weeks, so ads were cut on
numbers that were simply missing. Magento orders never break, so they are the yardstick.
"""
from __future__ import annotations


def monthly_table(ads_by_month: dict, orders_by_month: dict) -> list:
    """{month: {cost, value}} + {month: {orders, revenue}} -> rows, newest first.
    'sales_per_ad_dollar' uses real store revenue, not Google's conversion value."""
    rows = []
    for m in sorted(set(ads_by_month) | set(orders_by_month), reverse=True):
        a, o = ads_by_month.get(m) or {}, orders_by_month.get(m) or {}
        cost, rev = float(a.get("cost") or 0), float(o.get("revenue") or 0)
        rows.append({"month": m, "ad_spend": round(cost, 2), "google_value": round(float(a.get("value") or 0), 2),
                     "orders": int(o.get("orders") or 0), "revenue": round(rev, 2),
                     "sales_per_ad_dollar": round(rev / cost, 1) if cost else None})
    return rows


def tracking_alarms(orders_7d: int, ads_spend_7d: float, ads_conversions_7d: float,
                    ga4_organic_sessions: int = None, gsc_clicks: int = None) -> list:
    """Plain-English warnings when tracking looks broken. Empty list = looks fine.
    Normal (Sep 2026, tracking working): Google Ads counted about half of all orders."""
    out = []
    if orders_7d >= 8 and ads_spend_7d >= 50 and ads_conversions_7d < 0.15 * orders_7d:
        out.append(f"Google Ads counted only {ads_conversions_7d:.0f} purchases this week while the store had "
                   f"{orders_7d} orders and ads spent ${ads_spend_7d:,.0f}. Conversion tracking is probably broken: "
                   "Google is bidding blind. Check the cookie banner and the tagging server.")
    if gsc_clicks and gsc_clicks >= 100 and ga4_organic_sessions is not None and ga4_organic_sessions < 0.4 * gsc_clicks:
        out.append(f"GA4 recorded {ga4_organic_sessions} Google visits but Search Console counted {gsc_clicks} clicks "
                   "for the same days. GA4 is missing most visitors, so its numbers can't be used for decisions.")
    return out
