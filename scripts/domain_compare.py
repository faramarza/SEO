#!/usr/bin/env python3
"""Compare any site's Google SEO and estimated traffic with ours, side by side. Read-only.

    cd /var/www/seo && venv/bin/python scripts/domain_compare.py mytoywagon.com
    (more than one: scripts/domain_compare.py mytoywagon.com theredwagon.com)

Per site, from DataForSEO (US Google):
  - organic: keywords ranked #1, #2-3, #4-10, #11-20, and estimated monthly visits from Google;
  - paid: keywords they buy ads on, estimated ad visits and what that traffic would cost;
  - links: referring domains and DataForSEO rank;
  - their 15 biggest searches in the top 10 (volume, position, page).
These are ESTIMATES from search volume x position (no one but the site owner sees real traffic).
Our own real Google clicks are in Search Console; the estimate is shown for a fair comparison.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.sales_by_line import _load_dotenv  # noqa: E402

_load_dotenv()

OURS = "alphabet-trains.com"
OVERVIEW = "https://api.dataforseo.com/v3/dataforseo_labs/google/domain_rank_overview/live"


def overview(domain):
    import httpx
    from src.data_sources import dataforseo_client as d
    if not d.is_configured():
        return {"error": "DataForSEO not configured"}
    try:
        r = httpx.post(OVERVIEW, timeout=60.0,
                       headers={"Authorization": f"Basic {d._auth_token()}", "Content-Type": "application/json"},
                       json=[{"target": domain, "location_code": d.LOCATION_CODE, "language_code": d.LANGUAGE_CODE}])
        task = (r.json().get("tasks") or [{}])[0]
        if (task.get("status_code") or 0) >= 40000:
            return {"error": task.get("status_message")}
        items = ((task.get("result") or [{}])[0] or {}).get("items") or []
        m = (items[0] if items else {}).get("metrics") or {}
        return {"organic": m.get("organic") or {}, "paid": m.get("paid") or {}}
    except Exception as e:
        return {"error": str(e)}


def n(x):
    return f"{int(round(x or 0)):,}"


def report(domain):
    from src.data_sources import dataforseo_client as d
    ov = overview(domain)
    bl = d.fetch_backlinks_summary(domain)
    kw = d.fetch_ranked_keywords(domain, limit=200, max_position=10)
    o, p = ov.get("organic") or {}, ov.get("paid") or {}
    row = {
        "site": domain,
        "Google keywords #1": n(o.get("pos_1")),
        "Google keywords #2-3": n(o.get("pos_2_3")),
        "Google keywords #4-10": n(o.get("pos_4_10")),
        "Google keywords #11-20": n(o.get("pos_11_20")),
        "Google keywords total": n(o.get("count")),
        "Est. Google visits/month": n(o.get("etv")),
        "Est. value of that traffic $/mo": n(o.get("estimated_paid_traffic_cost")),
        "Ad keywords": n(p.get("count")),
        "Est. ad visits/month": n(p.get("etv")),
        "Est. ad spend $/mo": n(p.get("estimated_paid_traffic_cost")),
        "Referring domains": n(bl.get("referring_domains")) if bl.get("available") else "n/a",
        "Link rank (0-1000)": n(bl.get("rank")) if bl.get("available") else "n/a",
    }
    errs = [x for x in (ov.get("error"), None if bl.get("available") else bl.get("reason"),
                        None if kw.get("available") else kw.get("reason")) if x]
    return row, (kw.get("keywords") or [])[:15], errs


def main():
    targets = [a.strip().lower().replace("https://", "").replace("http://", "").replace("www.", "").strip("/")
               for a in sys.argv[1:] if a.strip()]
    if not targets:
        print(__doc__)
        return
    results = [report(t) for t in targets + [OURS]]
    keys = list(results[0][0].keys())
    w = max(len(k) for k in keys) + 2
    print("".join(["".ljust(w)] + [r[0]["site"][:22].rjust(24) for r in results]))
    for k in keys[1:]:
        print(k.ljust(w) + "".join(r[0][k].rjust(24) for r in results))
    print("\n(estimates from search volume x Google position; not real traffic)")
    for row, kws, errs in results:
        print(f"\n== {row['site']}: biggest searches where it ranks in Google's top 10 ==")
        for e in errs:
            print("  note: " + str(e))
        for k in kws:
            print(f"  #{k.get('position'):<3} {k.get('volume', 0):>7,}/mo  {k['keyword'][:45]:<45}  {k.get('url', '')[:60]}")
        if not kws and not errs:
            print("  (none)")


if __name__ == "__main__":
    main()
