#!/usr/bin/env python3
"""Grade the Nov 9-14 2026 page changes (docs/seo_change_log.md #0-#12) by Google position,
not sales (Christmas inflates sales). Read-only, Search Console.

    cd /var/www/seo && venv/bin/python scripts/seo_grade.py

For every target search: our best position and clicks in the 4 weeks BEFORE the changes
(Oct 12 - Nov 8 2026) vs the LAST 4 weeks, which of our pages Google showed, and whether
it is the page we changed. Position: lower is better. "-" = no impressions in that window.
"""
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()

SITE = "https://alphabet-trains.com"
BEFORE = (date(2026, 10, 12), date(2026, 11, 8))
# (change #, page we changed, target searches) from docs/seo_change_log.md
TARGETS = [
    ("0", "/montessori-toys.html", ["montessori toys"]),
    ("1", "/wooden-name-puzzles.html", ["name puzzle", "wooden name puzzles", "personalized puzzle"]),
    ("2", "/personalized-books-for-kids.html", ["personalized books for kids", "personalized book"]),
    ("3", "/personalized-step-stools.html", ["name puzzle stool", "personalized step stools"]),
    ("4", "/wooden-blocks.html", ["wooden blocks", "childrens wooden blocks", "wooden unit blocks"]),
    ("5", "/classroom-furniture.html", ["classroom furniture", "preschool furniture", "daycare furniture"]),
    ("5", "/kids-tables.html", ["classroom tables", "preschool tables", "daycare tables"]),
    ("7", "/classroom-rugs.html", ["classroom rugs", "classroom rug", "classroom carpet"]),
    ("8", "/name-trains.html", ["name train", "name trains", "wooden name train"]),
    ("9", "/alphabet-themed-carpets.html", ["alphabet rug", "alphabet rugs", "abc rug", "alphabet rug for classroom"]),
    ("10", "/montessori-toys-2-year-olds.html", ["montessori toys for 2 year old", "montessori toys for 2 year olds"]),
    ("10", "/made-in-usa-montessori-toys.html", ["montessori toys made in usa"]),
    ("11", "/preschool-daycare-rugs.html", ["preschool rugs", "daycare rugs", "preschool classroom rugs"]),
    ("11", "/circle-time-rugs.html", ["circle time rug"]),
    ("12", "/montessori-toys-for-toddlers.html", ["montessori toys for toddlers"]),
    ("12", "/sensory-toys.html", ["sensory toys", "toys for sensory development"]),
]


def window(cl, svc, q, start, end):
    """{page: [impr, clicks, pos*impr]} for one exact search."""
    rows = cl._query_all_rows(svc, {
        "startDate": start.isoformat(), "endDate": end.isoformat(), "dimensions": ["page"],
        "dimensionFilterGroups": [{"filters": [{"dimension": "query", "operator": "equals", "expression": q}]}]})
    out = defaultdict(lambda: [0, 0, 0.0])
    for r in rows:
        p = r["keys"][0].replace(SITE, "") or "/"
        b = out[p]
        b[0] += r.get("impressions", 0)
        b[1] += r.get("clicks", 0)
        b[2] += r.get("position", 0) * r.get("impressions", 0)
    return out


def best(d, page):
    """(position, clicks, impressions, winning page) for the target page if it shows, else the top page."""
    if not d:
        return None
    p = page if page in d else max(d, key=lambda k: d[k][0])
    i, c, pi = d[p]
    return (pi / i if i else 0, c, i, p)


def fmt(x):
    return "      -        " if not x else f"#{x[0]:>5.1f} {x[1]:>3}c {x[2]:>5}i"


def main():
    from web.app import load_config
    from src.data_sources.gsc_client import GSCClient
    g = load_config().get("data_sources", {}).get("gsc", {})
    cl = GSCClient(site_url=g.get("property_url", ""), credentials_path=g.get("credentials_path"))
    svc = cl._get_service()
    if svc is None:
        sys.exit("Search Console not configured")
    a_end = date.today() - timedelta(days=3)
    after = (a_end - timedelta(days=27), a_end)
    print(f"BEFORE {BEFORE[0]}..{BEFORE[1]}   AFTER {after[0]}..{after[1]}   (#position, clicks, impressions)")
    up = down = flat = 0
    for num, page, queries in TARGETS:
        print(f"\n[{num}] {page}")
        for q in queries:
            b = best(window(cl, svc, q, *BEFORE), page)
            a = best(window(cl, svc, q, *after), page)
            move = ""
            if b and a:
                d = b[0] - a[0]
                move = f"{'UP' if d >= 1 else 'DOWN' if d <= -1 else 'same'} {abs(d):.1f}"
                up += d >= 1
                down += d <= -1
                flat += -1 < d < 1
            elif a and not b:
                move, up = "NEW (now showing)", up + 1
            elif b and not a:
                move, down = "LOST (not showing)", down + 1
            note = ""
            if a and a[3] != page:
                note = f"  (Google shows {a[3]})"
            print(f"  {q[:38]:<38} {fmt(b)}  ->  {fmt(a)}   {move}{note}")
    print(f"\nSummary: {up} searches moved up, {down} down, {flat} about the same.")
    print("Judge by position. Clicks in December are inflated by Christmas.")


if __name__ == "__main__":
    main()
