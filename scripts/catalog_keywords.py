#!/usr/bin/env python3
"""Whole-catalog keyword picture, and the competitors Google actually shows. Read-only.

    cd /var/www/seo && venv/bin/python scripts/product_demand.py --top 150
    cd /var/www/seo && venv/bin/python scripts/catalog_keywords.py

Step 1 (product_demand.py) starts from EVERY sellable product, works out how people
search for it, gets monthly US volume (DataForSEO) and our Google position (Search
Console). This step groups those searches by product line and, for each line, looks up
the real Google top 10 for its biggest buying searches (Serper) and counts which sites
show up most. Those are the competitors per line: found from Google, not chosen by hand.
Writes data/catalog_keywords.csv.
"""
import csv
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv, line_of  # noqa: E402

_load_dotenv()

OWN = "alphabet-trains.com"
MARKETPLACES = {"amazon.com", "etsy.com", "walmart.com", "target.com", "ebay.com", "google.com",
                "reddit.com", "pinterest.com", "youtube.com", "facebook.com", "wayfair.com"}
SERPS_PER_LINE = 8
# Finer groups for everything sales_by_line calls "Other" (most of the catalog).
EXTRA = [("Mirrors", ("mirror",)),
         ("Kids furniture", ("chair", "table", "shelf", "bookcase", "easel", "bench", "cabinet", "cubby",
                             "storage", "locker", "cot", "crib", "changing", "desk", "furniture", "sofa")),
         ("Dollhouses and pretend play", ("dollhouse", "doll house", "kitchen", "pretend", "puppet", "dress up")),
         ("Trains, tracks and vehicles", ("train ", "trains", "track", "truck", "vehicle", "roadway", " car ", " cars")),
         ("Montessori, baby and toddler toys", ("montessori", "toddler", "baby", "infant", "sensory", "busy",
                                                "stacking", "sorter", "lock box", "puzzle", "rattle", "teether")),
         ("Sand, water and outdoor", ("sand", "water", "outdoor", "garden"))]


JUNK = re.compile(r"\b(stool is|poop|protein|proteins|diarrh|constipat|blood|stool color|stool softener)\b", re.I)


def group_of(example, search):
    g = line_of(example)
    if g != "Other":
        return g
    text = f" {example} {search} ".lower()
    for name, words in EXTRA:
        if any(w in text for w in words):
            return name
    return "Other"


def num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def bucket(pos):
    if pos is None:
        return "not ranking"
    return "1-3" if pos <= 3 else "4-10" if pos <= 10 else "11-20" if pos <= 20 else "21+"


def main():
    src = ROOT / "data" / "product_demand.csv"
    if not src.exists():
        sys.exit("Run scripts/product_demand.py first (it builds data/product_demand.csv).")
    rows = [r for r in csv.DictReader(open(src)) if (not r.get("flag") or r.get("flag") == "PRICEY")
            and not JUNK.search(r.get("search", ""))]
    lines = defaultdict(list)
    for r in rows:
        r["volume"] = int(num(r.get("volume")))
        r["you"] = num(r.get("you"), None) if r.get("you") not in (None, "") else None
        r["profit"] = num(r.get("profit"))
        r["line"] = group_of(r.get("example", ""), r.get("search", ""))
        lines[r["line"]].append(r)

    from src.data_sources.serp_client import fetch_serp
    out = []
    order = sorted(lines, key=lambda l: -sum(x["volume"] for x in lines[l]))
    print(f"{len(rows)} buying searches across {len(lines)} product lines (from {src.name}).")
    for line in order:
        rs = sorted(lines[line], key=lambda x: -x["volume"])
        vol = sum(x["volume"] for x in rs)
        b = Counter(bucket(x["you"]) for x in rs)
        doms, checked = Counter(), 0
        for r in rs[:SERPS_PER_LINE]:
            s = fetch_serp(r["search"]) or {}
            res = (s.get("organic_results") or [])[:10]
            if res:
                checked += 1
            for it in res:
                d = (urlparse(it.get("url", "")).netloc or "").lower().removeprefix("www.")
                if d and d != OWN:
                    doms[d] += 1
        comp = [f"{d} ({n})" + (" [marketplace]" if d in MARKETPLACES else "") for d, n in doms.most_common(8)]
        print(f"\n## {line}: {len(rs)} searches, {vol:,} searches/month. "
              f"Our positions: top 3: {b['1-3']}, 4-10: {b['4-10']}, 11-20: {b['11-20']}, "
              f"21+: {b['21+']}, not ranking: {b['not ranking']}")
        print(f"   Competitors on page 1 (times seen in {checked} searches): {', '.join(comp) or '-'}")
        for r in sorted(rs, key=lambda x: -x["profit"])[:10]:
            you = f"#{r['you']:.0f}" if r["you"] else "-"
            print(f"   {r['search'][:42]:42} {r['volume']:>7,}/mo  us {you:>4}  +${r['profit']:,.0f}/mo  "
                  f"{r.get('url', '').replace('https://alphabet-trains.com', '')[:40]}")
        for r in rs:
            out.append({"line": line, "search": r["search"], "volume": r["volume"], "our_pos": r["you"],
                        "profit_if_top3": round(r["profit"]), "page": r.get("url", ""), "example": r.get("example", ""),
                        "line_competitors": "; ".join(comp)})
    path = ROOT / "data" / "catalog_keywords.csv"
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0].keys()) if out else ["line"])
        w.writeheader()
        w.writerows(out)
    print(f"\nSaved: {path}")


if __name__ == "__main__":
    main()
