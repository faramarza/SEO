"""Paid Search on real data only (Dec 23 2026 rebuild). Pure functions.

Sources: Google Ads API directly (campaigns, search terms), Magento orders (what really sold),
Search Console (organic overlap, keyword ideas). NOT GA4: unusable Oct 26 - Dec 10 2026
(CLAUDE.md). The old page read a Google Sheet export that no longer exists.
READ-ONLY: Governor suggests, Frank changes the ads.
"""
from __future__ import annotations

import re

MIN_WASTE = 15.0          # a search term must cost at least this with 0 conversions to be listed
MIN_KW_CLICKS = 2         # organic searches with at least this many clicks are keyword ideas
_REAL_QUERY = re.compile(r"^[a-z][a-z' &-]*[a-z]$")


def campaign_table(rows: list) -> list:
    """rows: [{campaign, status, type, budget, cost, clicks, conversions, value}] -> sorted, with ROAS. Pure."""
    out = []
    for r in rows:
        cost = float(r.get("cost") or 0)
        val = float(r.get("value") or 0)
        out.append(dict(r, cost=round(cost, 2), value=round(val, 2),
                        roas=round(val / cost, 2) if cost else None))
    return sorted(out, key=lambda r: -r["cost"])


def totals(campaigns: list, orders: dict) -> dict:
    """Ads spend and Ads-reported conversions vs Magento's real orders, same 30 days. Pure."""
    spend = sum(c["cost"] for c in campaigns)
    conv = sum(float(c.get("conversions") or 0) for c in campaigns)
    n, rev = int(orders.get("count") or 0), float(orders.get("revenue") or 0)
    return {"spend": round(spend, 2), "ads_conversions": round(conv, 1), "orders": n, "revenue": round(rev, 2),
            "spend_per_order": round(spend / n, 2) if n else None,
            "spend_share_of_sales": round(spend / rev, 3) if rev else None,
            "tracking_gap": bool(n >= 8 and conv < 0.5 * n)}


def wasted_terms(terms: list, min_cost: float = MIN_WASTE) -> list:
    """Search terms that cost money and never converted: candidates for negative keywords. Pure."""
    agg = {}
    for t in terms:
        k = (t["term"].lower().strip(), t.get("campaign", ""))
        a = agg.setdefault(k, {"term": k[0], "campaign": k[1], "cost": 0.0, "clicks": 0, "conversions": 0.0})
        a["cost"] += float(t.get("cost") or 0)
        a["clicks"] += int(t.get("clicks") or 0)
        a["conversions"] += float(t.get("conversions") or 0)
    out = [dict(a, cost=round(a["cost"], 2)) for a in agg.values() if a["cost"] >= min_cost and a["conversions"] == 0]
    return sorted(out, key=lambda a: -a["cost"])


def organic_overlap(terms: list, gsc: dict, max_pos: float = 2.0) -> list:
    """Ad search terms we also rank #1-2 for organically (Search Console, all pages). Pure."""
    seen, out = set(), []
    for t in sorted(terms, key=lambda t: -float(t.get("cost") or 0)):
        q = t["term"].lower().strip()
        g = gsc.get(q)
        if q in seen or not g or float(t.get("cost") or 0) <= 0:
            continue
        if g.get("position") and float(g["position"]) <= max_pos and g.get("clicks", 0) > 0:
            seen.add(q)
            out.append({"term": q, "ad_cost": round(float(t["cost"]), 2), "ad_clicks": int(t.get("clicks") or 0),
                        "organic_position": round(float(g["position"]), 1), "organic_clicks": int(g["clicks"])})
    return out


def real_query(q: str) -> bool:
    """A search a shopper would type: letters, 2+ words, no questions, sites or numbers-only. Pure."""
    q = (q or "").lower().strip()
    return bool(_REAL_QUERY.match(q)) and len(q.split()) >= 2 and "site" not in q.split()[0]


def keyword_ideas(query_pages: list, ad_terms: set, min_clicks: int = MIN_KW_CLICKS, top: int = 30) -> list:
    """Organic searches already bringing clicks that we don't advertise on. Pure."""
    agg = {}
    for r in query_pages:
        q = (r.get("query") or "").lower().strip()
        if "/blog/" in (r.get("page") or ""):     # Dec 23 2026: blog readers (dance games...) are not buyers
            continue
        if not real_query(q) or q in ad_terms:
            continue
        a = agg.setdefault(q, {"query": q, "clicks": 0, "impressions": 0, "page": r.get("page", ""), "_best": 0})
        a["clicks"] += int(r.get("clicks") or 0)
        a["impressions"] += int(r.get("impressions") or 0)
        if int(r.get("clicks") or 0) > a["_best"]:
            a["_best"], a["page"] = int(r.get("clicks") or 0), r.get("page", "")
    out = [{k: v for k, v in a.items() if k != "_best"} for a in agg.values() if a["clicks"] >= min_clicks]
    return sorted(out, key=lambda a: (-a["clicks"], -a["impressions"]))[:top]
