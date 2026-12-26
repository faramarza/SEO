#!/usr/bin/env python3
"""Dashboard: Google position by week for the money searches in config dashboard.money_queries, from Search Console
(16 months, our best position for the search whichever page ranks). Read-only. Writes data/dashboard_positions.json.
Run weekly by the Autopilot."""
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "data" / "dashboard_positions.json"


def main():
    from web.app import load_config
    from src.data_sources.gsc_client import GSCClient
    from src.analysis import dashboard as dash
    cfg = load_config()
    g = cfg.get("data_sources", {}).get("gsc", {})
    cl = GSCClient(site_url=g.get("property_url", ""), credentials_path=g.get("credentials_path"))
    svc = cl._get_service()
    if svc is None:
        print("FAIL: Search Console not configured")
        return 1
    end = date.today() - timedelta(days=3)
    start = end - timedelta(days=480)
    out = {"built": datetime.now().isoformat(timespec="minutes"), "window": [start.isoformat(), end.isoformat()],
           "queries": [], "errors": []}
    for item in (cfg.get("dashboard") or {}).get("money_queries") or []:
        q = item["query"]
        try:
            rows = cl._query_all_rows(svc, {"startDate": start.isoformat(), "endDate": end.isoformat(),
                                            "dimensions": ["date"], "dimensionFilterGroups": [{"filters": [
                                                {"dimension": "query", "operator": "equals", "expression": q}]}]})
            daily = [{"date": r["keys"][0], "impressions": int(r.get("impressions", 0)),
                      "position": float(r.get("position", 0))} for r in rows or [] if r.get("keys")]
            weeks = dash.weekly_positions(daily)
            out["queries"].append({"query": q, "page": item.get("page"), "weeks": weeks})
            print(f"{q}: {len(weeks)} weeks, latest {weeks[-1] if weeks else 'none'}")
        except Exception as e:
            out["errors"].append(f"{q}: {str(e)[:200]}")
            print(f"FAIL {q}: {e}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, indent=1))
    return 1 if out["errors"] and not out["queries"] else 0


if __name__ == "__main__":
    sys.exit(main())
