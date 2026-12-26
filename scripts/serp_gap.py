#!/usr/bin/env python3
"""Who is on page 1, and what do they have that our page doesn't? For each search:
the real Google top 10 (Serper), and for every result and for our own page:
referring domains to that exact page, referring domains to the whole site
(DataForSEO backlinks), words of text on the page and page type. Read-only.

    cd /var/www/seo && venv/bin/python scripts/serp_gap.py
    ... "montessori toys" "classroom rugs"     (your own searches)

Uses a few Serper searches and DataForSEO backlink lookups (cached, daily caps apply).
"""
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()

import httpx  # noqa: E402

from src.data_sources.dataforseo_client import fetch_backlinks_summary  # noqa: E402
from src.data_sources.serp_client import fetch_serp  # noqa: E402

OWN = "alphabet-trains.com"
OUR_PAGE = {
    "montessori toys": "https://alphabet-trains.com/montessori-toys.html",
    "name train": "https://alphabet-trains.com/name-trains.html",
    "classroom rugs": "https://alphabet-trains.com/classroom-rugs.html",
    "wooden blocks": "https://alphabet-trains.com/wooden-blocks.html",
    "name puzzle": "https://alphabet-trains.com/wooden-name-puzzles.html",
}


def domain(url):
    return (urlparse(url).netloc or "").lower().removeprefix("www.")


def page_type(url):
    p = urlparse(url).path.lower()
    if "/products/" in p or re.search(r"/p/|/dp/|/listing/", p):
        return "product"
    if "/collections/" in p or "/c/" in p or "/category" in p or "/shop" in p:
        return "category"
    if "/blog" in p or "/blogs/" in p or "best-" in p or "guide" in p:
        return "article"
    return "page" if p.strip("/") else "home"


def words(url):
    """Visible words on the page (rough: scripts, styles and tags removed)."""
    try:
        r = httpx.get(url, timeout=20, follow_redirects=True,
                      headers={"User-Agent": "Mozilla/5.0 (compatible; GovernorSEO/1.0)"})
        t = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", r.text)
        t = re.sub(r"(?s)<[^>]+>", " ", t)
        n = len(re.findall(r"[A-Za-z]{2,}", t))
        # Dec 26 2026: under 50 words = the site served a bot check or a script-only page, not its real text
        return n if n >= 50 else None
    except Exception:
        return None


LINK_ERRORS = {}


def links(target):
    s = fetch_backlinks_summary(target)
    if not s.get("available"):
        LINK_ERRORS[s.get("reason") or "unknown"] = LINK_ERRORS.get(s.get("reason") or "unknown", 0) + 1
        return None
    return s.get("referring_domains")


def fmt(n):
    return "-" if n is None else f"{n:,}"


def row(pos, url, title):
    return {"pos": pos, "domain": domain(url), "type": page_type(url),
            "page_rd": links(url), "site_rd": links(domain(url)), "words": words(url),
            "title": (title or "")[:60], "url": url}


def show(q):
    serp = fetch_serp(q) or {}
    res = (serp.get("organic_results") or [])[:10]
    if not res:
        print(f"\n## {q}: no Google results (Serper key missing or quota used)")
        return
    rows = [row(r["position"], r["url"], r.get("title")) for r in res]
    ours = next((r for r in rows if r["domain"] == OWN), None)
    if not ours and OUR_PAGE.get(q):
        ours = row("not top 10", OUR_PAGE[q], "(our page)")
    print(f"\n## {q}")
    print(f"{'pos':>4}  {'site':28} {'type':9} {'links to page':>13} {'links to site':>13} {'words':>7}  title")
    for r in rows + ([ours] if ours and ours not in rows else []):
        mark = " <== US" if r["domain"] == OWN else ""
        print(f"{str(r['pos']):>4}  {r['domain'][:28]:28} {r['type']:9} {fmt(r['page_rd']):>13} "
              f"{fmt(r['site_rd']):>13} {fmt(r['words']):>7}  {r['title']}{mark}")
    top3 = [r for r in rows[:3]]
    def med(k):
        v = sorted(x[k] for x in top3 if x[k] is not None)
        return v[len(v) // 2] if v else None
    if ours:
        print(f"  Top 3 (middle value): {fmt(med('page_rd'))} sites link to the page, {fmt(med('site_rd'))} to the "
              f"whole site, {fmt(med('words'))} words. Us: {fmt(ours['page_rd'])}, {fmt(ours['site_rd'])}, "
              f"{fmt(ours['words'])}.")


def main():
    qs = sys.argv[1:] or list(OUR_PAGE)
    for q in qs:
        show(q)
    print("\n'links' = number of different websites linking (referring domains), from DataForSEO.")
    print("'words' '-' = the page could not be read (bot check or script-only page), NOT a short page.")
    if LINK_ERRORS:
        print("\n!! LINK DATA MISSING, the link comparison CANNOT be judged from this run. Reason(s):")
        for reason, n in LINK_ERRORS.items():
            print(f"   {n}x  {reason}")


if __name__ == "__main__":
    main()
