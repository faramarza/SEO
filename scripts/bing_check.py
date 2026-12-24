#!/usr/bin/env python3
"""Read-only: Bing search clicks, impressions and pages in Bing's index (Bing Webmaster API). ChatGPT search leans on
Bing, so this is the AI-search blind spot. Weekly in Autopilot.

Setup (once, Frank): add the site in Bing Webmaster Tools (can import from Search Console), then Settings > API access >
API key, and put it in .env as BING_WEBMASTER_KEY. Until then this prints BLOCKED."""
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402
from src.analysis import blind_spots as bs  # noqa: E402

_load_dotenv()
OUT = ROOT / "data" / "bing.json"
SITE = "https://alphabet-trains.com/"
API = "https://ssl.bing.com/webmaster/api.svc/json/"


def main():
    import requests
    res = {"built": datetime.now().isoformat(timespec="minutes")}
    key = os.environ.get("BING_WEBMASTER_KEY", "").strip()
    if not key:
        res.update(status="blocked", reason="BING_WEBMASTER_KEY not set in .env.")
        OUT.write_text(json.dumps(res, indent=1))
        print("BLOCKED: " + res["reason"])
        return
    got = {}
    for call in ("GetQueryStats", "GetCrawlStats"):
        r = requests.get(f"{API}{call}?siteUrl={quote(SITE, safe='')}&apikey={key}", timeout=60)
        if r.status_code != 200:
            res.update(status="error", reason=f"Bing {call} answered {r.status_code}: {r.text[:300]}")
            OUT.write_text(json.dumps(res, indent=1))
            print("FAIL: " + res["reason"])
            sys.exit(1)
        got[call] = r.json().get("d") or []
    res.update(status="ok", **bs.bing_summary(got["GetQueryStats"], got["GetCrawlStats"]))
    OUT.write_text(json.dumps(res, indent=1))
    print(f"Bing: {res['clicks']} clicks, {res['impressions']} impressions (period Bing returns); "
          f"pages in Bing's index: {res['in_index']} (crawl errors {res['crawl_errors']}, {res['crawl_date']})")
    for q in res["top_queries"][:10]:
        print(f"  {q['query']}: {q['clicks']} clicks, {q['impressions']} impressions, position {q['position']}")


if __name__ == "__main__":
    main()
