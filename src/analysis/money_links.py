"""Money-page link priority (docs/adr/0013). Pure.

Frank's lever (CLAUDE.md): move money pages from Google positions 7-12 into the top 3. A money page that Google
already shows a lot but that few of our own pages link to (Dec 26 2026: /montessori-mirrors.html at #10.3 with 6
internal links, vs /name-trains.html with 146) gets its links FIRST:
  - the Autopilot's daily link step takes Topic Map jobs that link to a weak money page before any other job
    (same strict family rules, max 8 links per page, Undo, grading);
  - Topic Map links FROM blog posts to those pages become paste jobs for Frank (Governor can't write blog posts);
  - outreach drafts go first to prospects whose suggested link points at those pages.
"""
from __future__ import annotations

from src.analysis.topical_authority import _build_link_graph, _norm_url

POS_LO, POS_HI = 6.5, 15.0      # 'nearly there': page 1 bottom to page 2 top
MIN_IMPRESSIONS = 500           # per 28 days: enough demand that moving up matters
WEAK_INLINKS = 30               # fewer internal links than this = under-linked


def _path(u: str) -> str:
    u = (u or "").split("?")[0].split("#")[0]
    if "://" in u:
        rest = u.split("://", 1)[1]
        u = "/" + rest.split("/", 1)[1] if "/" in rest else "/"
    return u.rstrip("/").lower() or "/"


def weak_money_pages(results: list) -> list:
    """Category pages at #6.5-15 with 500+ impressions and under 30 internal links, most impressions first."""
    _out, inl = _build_link_graph(results)
    rows = []
    for r in results or []:
        if (r.get("asset_type") or "") != "category":
            continue
        pos, impr = r.get("gsc_position") or 0, r.get("gsc_impressions") or 0
        n = len(inl.get(_norm_url(r.get("url", "")), []))
        if POS_LO <= pos <= POS_HI and impr >= MIN_IMPRESSIONS and n < WEAK_INLINKS:
            rows.append({"url": r["url"], "path": _path(r["url"]), "position": round(pos, 1),
                         "impressions": impr, "inlinks": n,
                         "title": (r.get("page_metadata") or {}).get("title", "")})
    return sorted(rows, key=lambda x: -x["impressions"])


def prioritize(groups: list, weak: list, recent=None) -> list:
    """Topic Map link groups with jobs that link to a weak money page moved to the front (those links first inside
    the group); everything else keeps its order behind them. A money page that got links in the last 21 days
    (it is in `recent`) waits, so each page gets at most one new linking change per 3 weeks and its grade stays
    readable (review Dec 26 2026)."""
    recent_l = {(p or "").rstrip("/").lower() for p in (recent or ())}
    targets = {w["path"]: i for i, w in enumerate(weak) if w["path"] not in recent_l}
    resting = {w["path"] for w in weak} & recent_l       # got links lately: no new links to it from anywhere yet
    first, rest = [], []
    for g in groups or []:
        if resting:
            kept = [lk for lk in g.get("links") or [] if _path(lk.get("target_url")) not in resting]
            if not kept:
                continue
            g = dict(g, links=kept)
        hits = [lk for lk in g.get("links") or [] if _path(lk.get("target_url")) in targets]
        if hits:
            others = [lk for lk in g.get("links") or [] if lk not in hits]
            rank = min(targets[_path(lk.get("target_url"))] for lk in hits)
            first.append((rank, dict(g, links=hits + others, money_page=True)))
        else:
            rest.append(g)
    return [g for _, g in sorted(first, key=lambda x: x[0])] + rest


def blog_paste_jobs(groups: list, weak: list) -> list:
    """Topic Map links from BLOG posts to weak money pages, as paste lines for Frank."""
    import html as _h
    targets = {w["path"] for w in weak}
    out = []
    for g in groups or []:
        if g.get("source_type") != "blog":
            continue
        for lk in g.get("links") or []:
            if _path(lk.get("target_url")) in targets:
                href, anchor = _path(lk["target_url"]), (lk.get("anchor") or lk.get("target_title") or "").strip()
                if not anchor:
                    continue          # a link with no words is useless
                out.append({"post": g.get("source_title") or g.get("source_url"), "post_url": g.get("source_url"),
                            "target": href,
                            "paste": f'<p>See our <a href="{_h.escape(href, quote=True)}">{_h.escape(anchor)}</a>.</p>'})
    return out


def outreach_order(prospects: list, weak: list) -> list:
    """Link prospects whose suggested target is a weak money page first (stable otherwise)."""
    targets = {w["path"] for w in weak}
    return sorted(prospects or [], key=lambda p: _path(p.get("target_url")) not in targets)
