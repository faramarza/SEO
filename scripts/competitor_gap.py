#!/usr/bin/env python3
"""Keyword gap: searches the page-1 competitors rank for that fit our products, with
monthly volume, their best position, and ours (Search Console, last 90 days). Read-only.

    cd /var/www/seo && venv/bin/python scripts/competitor_gap.py

Competitors are the sites that actually ranked on page 1 for our money searches
(serp_gap.py, Dec 2026). Uses DataForSEO Labs (cached ~monthly, daily cap applies).
Writes data/competitor_gap.csv; prints the top opportunities per product line.
"""
import csv
import re
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()

COMPETITORS = {
    "Name trains": ["theredwagon.com", "hopscotchstore.com", "shop.nytransitmuseum.org"],
    "Name puzzles and stools": ["enjoythewood.com", "busypuzzle.com", "woodemon.com", "puzzlestools.com"],
    "Classroom rugs": ["sensoryedge.com", "schoolsin.com", "shopschoolgirlstyle.com", "booooomjackson.com"],
    "Montessori toys": ["montessorigeneration.com", "playplanet.us", "bellalunatoys.com", "playroomcollective.com"],
}
LINE_WORDS = {
    "Name trains": r"name train|alphabet train|letter train|wooden train|train letters|name train",
    "Name puzzles and stools": r"name puzzle|puzzle stool|name stool|step stool|personalized puzzle|name sign|personalized stool",
    "Classroom rugs": r"\brugs?\b|carpet|circle time|seating",
    "Montessori toys": r"montessori|busy board|toddler toy|baby toy|sensory|stacking|wooden toy|learning toy|educational toy|toys for (1|2|3|one|two|three)",
}
SKIP = re.compile(r"\b(diy|free|printable|how to|what is|ikea|amazon|walmart|target|etsy|near me|jobs?|"
                  r"red wagon|hopscotch|busypuzzle|busy puzzle|woodemon|enjoy the wood|schoolgirl|sensory edge|"
                  r"montessori generation|bella luna|play planet|lovevery|melissa|hape|haba|kmart)\b", re.I)


def our_positions():
    """{query: (position, clicks, impressions, page)} for the last 90 days."""
    from web.app import load_config
    from src.data_sources.gsc_client import GSCClient
    g = load_config().get("data_sources", {}).get("gsc", {})
    cl = GSCClient(site_url=g.get("property_url", ""), credentials_path=g.get("credentials_path"))
    svc = cl._get_service()
    end = date.today() - timedelta(days=3)
    best = {}
    for r in cl._query_all_rows(svc, {"startDate": (end - timedelta(days=90)).isoformat(),
                                      "endDate": end.isoformat(), "dimensions": ["query", "page"]}):
        q, page = r["keys"][0].lower(), r["keys"][1].replace("https://alphabet-trains.com", "")
        imp = r.get("impressions", 0)
        if q not in best or imp > best[q][2]:
            best[q] = (round(r.get("position", 0), 1), r.get("clicks", 0), imp, page)
    return best


def main():
    from src.data_sources.dataforseo_client import fetch_ranked_keywords
    ours = our_positions()
    rows, problems = {}, []
    for line, domains in COMPETITORS.items():
        fit = re.compile(LINE_WORDS[line], re.I)
        for dom in domains:
            res = fetch_ranked_keywords(dom, limit=1000, max_position=10)
            if not res.get("available"):
                problems.append(f"{dom}: {res.get('reason')}")
                continue
            for k in res.get("keywords") or []:
                kw = (k.get("keyword") or "").lower()
                if not kw or not fit.search(kw) or SKIP.search(kw) or not k.get("volume"):
                    continue
                r = rows.setdefault((line, kw), {"line": line, "keyword": kw, "volume": k["volume"],
                                                 "best_competitor": dom, "their_pos": k.get("position"),
                                                 "competitors": set()})
                r["competitors"].add(dom)
                if (k.get("position") or 99) < (r["their_pos"] or 99):
                    r["their_pos"], r["best_competitor"] = k.get("position"), dom
    out = []
    for r in rows.values():
        o = ours.get(r["keyword"])
        r["our_pos"] = o[0] if o else None
        r["our_clicks_90d"] = o[1] if o else 0
        r["our_page"] = o[3] if o else ""
        r["competitors"] = len(r["competitors"])
        if r["our_pos"] is None or r["our_pos"] > 3:
            out.append(r)
    out.sort(key=lambda r: (r["line"], -r["volume"]))
    path = ROOT / "data" / "competitor_gap.csv"
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["line", "keyword", "volume", "competitors", "best_competitor",
                                          "their_pos", "our_pos", "our_clicks_90d", "our_page"])
        w.writeheader()
        w.writerows(out)
    by = defaultdict(list)
    for r in out:
        by[r["line"]].append(r)
    for line, rs in by.items():
        print(f"\n## {line}: top searches competitors rank for (volume/month, their pos, OUR pos, our page)")
        for r in rs[:15]:
            us = f"#{r['our_pos']}" if r["our_pos"] else "not ranking"
            print(f"  {r['keyword'][:45]:45} {r['volume']:>6,}  {r['best_competitor'][:22]:22} #{r['their_pos']}"
                  f"   us: {us:12} {r['our_page'][:45]}")
    for p in problems:
        print("note:", p)
    print(f"\nSaved: {path} ({len(out)} searches)")


if __name__ == "__main__":
    main()
