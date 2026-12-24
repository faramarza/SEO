"""Step 7 (Dec 24 2026, Frank approved): Merchant Center product problems and Bing search data. Pure parsing;
scripts/merchant_status.py and scripts/bing_check.py fetch. Both read-only."""
import re
from datetime import datetime, timezone


def merchant_issues(products: list) -> dict:
    """Merchant API products -> counts and the products Google refuses or demotes."""
    bad, demoted, ok = [], [], 0
    for p in products:
        issues = ((p.get("productStatus") or {}).get("itemLevelIssues") or [])
        sev = {i.get("severity") for i in issues}
        row = {"offer_id": p.get("offerId"), "title": ((p.get("productAttributes") or p.get("attributes") or {})
                                                        .get("title") or "")[:80],
               "issues": [f"{i.get('severity')}: {i.get('description') or i.get('code')}"
                          + (f" ({i.get('attribute')})" if i.get("attribute") else "") for i in issues][:4]}
        if "DISAPPROVED" in sev:
            bad.append(row)
        elif "DEMOTED" in sev:
            demoted.append(row)
        else:
            ok += 1
    return {"products": len(products), "ok": ok, "disapproved": bad, "demoted": demoted}


def _bing_date(s: str) -> str:
    m = re.search(r"/Date\((\d+)", s or "")
    return datetime.fromtimestamp(int(m.group(1)) / 1000, tz=timezone.utc).date().isoformat() if m else ""


def bing_summary(queries: list, crawl: list) -> dict:
    """Bing Webmaster GetQueryStats + GetCrawlStats rows -> totals and the latest index count."""
    clicks = sum(int(q.get("Clicks") or 0) for q in queries)
    impr = sum(int(q.get("Impressions") or 0) for q in queries)
    top = sorted(queries, key=lambda q: -int(q.get("Clicks") or 0))[:15]
    last = max(crawl, key=lambda c: _bing_date(c.get("Date")), default={}) if crawl else {}
    return {"clicks": clicks, "impressions": impr,
            "top_queries": [{"query": q.get("Query"), "clicks": q.get("Clicks"), "impressions": q.get("Impressions"),
                             "position": q.get("AvgImpressionPosition")} for q in top],
            "in_index": last.get("InIndex"), "crawl_errors": last.get("CrawlErrors"),
            "crawl_date": _bing_date(last.get("Date"))}
