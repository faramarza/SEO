#!/usr/bin/env python3
"""Which of our pages does Google show for a search, and does it keep switching?
(Two of our pages taking turns for one search = they compete, and both rank lower.)
Read-only, Search Console.

    cd /var/www/seo && venv/bin/python scripts/query_pages.py
    ... "name puzzle" "personalized step stool"      (other searches)

For each search: every page of ours that got impressions in the last 16 weeks, week by
week (impressions / average position), plus totals. Default searches: the name train family.
"""
import collections
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()

DEFAULT = ["name train", "name trains", "wooden name train", "alphabet train", "personalized name train",
           "name train letters"]


def main():
    from web.app import load_config
    from src.data_sources.gsc_client import GSCClient
    g = load_config().get("data_sources", {}).get("gsc", {})
    cl = GSCClient(site_url=g.get("property_url", ""), credentials_path=g.get("credentials_path"))
    svc = cl._get_service()
    if svc is None:
        sys.exit("Search Console not configured")
    end = date.today() - timedelta(days=3)
    start = end - timedelta(weeks=16)
    for q in sys.argv[1:] or DEFAULT:
        rows = cl._query_all_rows(svc, {
            "startDate": start.isoformat(), "endDate": end.isoformat(), "dimensions": ["date", "page"],
            "dimensionFilterGroups": [{"filters": [{"dimension": "query", "operator": "equals", "expression": q}]}]})
        weeks = collections.defaultdict(lambda: collections.defaultdict(lambda: [0, 0.0, 0]))
        tot = collections.defaultdict(lambda: [0, 0.0, 0])
        for r in rows:
            d, page = r["keys"]
            wk = (date.fromisoformat(d) - timedelta(days=date.fromisoformat(d).weekday())).isoformat()
            page = page.replace("https://alphabet-trains.com", "") or "/"
            for bucket in (weeks[wk][page], tot[page]):
                bucket[0] += r.get("impressions", 0)
                bucket[1] += r.get("position", 0) * r.get("impressions", 0)
                bucket[2] += r.get("clicks", 0)
        print(f"\n## {q}   ({start} to {end})")
        if not tot:
            print("  no impressions")
            continue
        pages = sorted(tot, key=lambda p: -tot[p][0])[:6]
        for i, p in enumerate(pages):
            t = tot[p]
            print(f"  [{i + 1}] {p[:70]}  impr {t[0]}, clicks {t[2]}, avg pos {t[1] / t[0]:.1f}")
        print("  week        " + "  ".join(f"[{i + 1}] impr/pos" for i in range(len(pages))))
        for wk in sorted(weeks):
            cells = []
            for p in pages:
                b = weeks[wk].get(p)
                cells.append(f"{b[0]:>5}/{b[1] / b[0]:>4.1f}" if b and b[0] else "      -   ")
            print(f"  {wk}  " + "  ".join(cells))


if __name__ == "__main__":
    main()
