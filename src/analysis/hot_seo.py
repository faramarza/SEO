"""Hot at the maker -> SEO priority (docs/adr/0012). Pure.

Products that sell well at the maker (Stock Update, Hot at the maker) and that Frank pushed or that the list says
PUSH get worked on FIRST by the SEO side: title/meta (SEO Loop arm 'hot') and Merchant Q&A. A product only
qualifies when SEO can plausibly pay off:
  - real demand at the maker: sold in 3+ different weeks (never ONE-OFF, never SELLING OUT, never an early list)
  - switched on in our store
  - not a known money-loser (12-month product profit below zero); unknown margins are allowed and flagged
  - Google already shows the page: 50+ impressions in the last 28 days (a page nobody searches for will not move)
Everything that does not qualify is listed with the reason (flag, never hide).
"""
from __future__ import annotations

from datetime import date, timedelta

MIN_WEEKS_SELLING = 3
MIN_IMPRESSIONS = 50
PUSH_MEMORY_DAYS = 60
MAX_POSITION = 30


def _path(url: str) -> str:
    u = (url or "").split("?")[0].split("#")[0]
    return u.split("://", 1)[-1].split("/", 1)[-1].strip("/").lower() if "/" in u else u.lower()


def priority(hot_rows: list, pushes: list, eval_rows: list, product_profit: dict, today: date) -> dict:
    """hot_rows: data/hot_list.json rows (sku, name, verdict, weeks_selling, early, url_key, sold).
    pushes: data/hot_pushes.json records. eval_rows: latest_evaluation results (url, asset_type, gsc_impressions,
    top_queries). product_profit: {sku_lower: 12-month contribution} from the profit view.
    -> {"priority": [...], "not_yet": [...]}; priority rows carry url, query, position, impressions, reason."""
    cutoff = (today - timedelta(days=PUSH_MEMORY_DAYS)).isoformat()
    pushed = {}
    for p in pushes or []:
        if p.get("undone") or (p.get("at") or "")[:10] < cutoff:
            continue
        for it in p.get("items") or []:
            pushed[str(it.get("sku"))] = (p.get("at") or "")[:10]
    by_path = {}
    for r in eval_rows or []:
        if (r.get("asset_type") or "") == "product":
            by_path[_path(r.get("url"))] = r
    out, not_yet, seen = [], [], set()
    for h in hot_rows or []:
        sku = str(h.get("sku"))
        if sku in seen or not (h.get("verdict") == "PUSH" or sku in pushed):
            continue
        seen.add(sku)
        base = {"sku": sku, "name": h.get("name", ""), "verdict": h.get("verdict"), "pushed": pushed.get(sku)}

        def skip(why):
            not_yet.append(dict(base, why=why))
        if h.get("early"):
            skip("too few weekly vendor files yet to call it a trend"); continue
        if h.get("verdict") in ("SELLING OUT", "ONE-OFF"):
            skip(f"maker list says {h.get('verdict')}"); continue
        if h.get("verdict") == "TURN ON":
            skip("switched off in our store"); continue
        if (h.get("weeks_selling") or 0) < MIN_WEEKS_SELLING:
            skip(f"sold in only {h.get('weeks_selling') or 0} week(s) at the maker (need {MIN_WEEKS_SELLING})"); continue
        profit = product_profit.get(sku.lower())
        if profit is not None and profit < 0:
            skip(f"lost money over 12 months (${profit:,.0f})"); continue
        if not h.get("url_key"):
            skip("the hot list was built before page matching existed: click Refresh list"); continue
        ev = by_path.get(f"{h['url_key'].lower()}.html")
        if not ev:
            skip("page not found in the latest Search Console evaluation"); continue
        impr = int(ev.get("gsc_impressions") or 0)
        if impr < MIN_IMPRESSIONS:
            skip(f"Google showed the page only {impr} times in 28 days (need {MIN_IMPRESSIONS})"); continue
        qs = sorted(ev.get("top_queries") or [], key=lambda q: -(q.get("impressions") or 0))
        q = qs[0] if qs else {}
        pos = float(q.get("position") or 0) or None
        if pos and pos > MAX_POSITION:
            skip(f"best search ranks #{pos:.0f}: a title change will not reach page 1-2"); continue
        out.append(dict(base, url=ev.get("url"), query=q.get("query", ""), position=pos, impressions=impr,
                        margin_known=profit is not None,
                        reason=(f"Hot at the maker ({h.get('sold')} sold over {h.get('weeks_selling')} weeks"
                                f"{', pushed ' + pushed[sku] if sku in pushed else ''}); Google shows the page "
                                f"{impr} times/28 days" + (f", best search \"{q.get('query')}\" at #{pos:.0f}"
                                                            if pos else "")
                                + ("" if profit is not None else "; margin not known yet"))))
    for sku, when in pushed.items():          # pushed earlier but no longer on the (top 25) hot list
        if sku not in seen:
            not_yet.append({"sku": sku, "name": "", "verdict": None, "pushed": when,
                            "why": "pushed, but no longer on the Hot at the maker list"})
    out.sort(key=lambda r: -r["impressions"])
    return {"priority": out, "not_yet": not_yet}
