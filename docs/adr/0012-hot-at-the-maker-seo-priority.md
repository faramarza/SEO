# 0012 Hot at the maker sets SEO priority

Date: 2026-12-26. Status: accepted (Frank: "do it, that's the best one").

## Context
Hot at the maker (Stock Update) finds products selling well at the vendor; Push moves them up their categories,
adds them to Trending Now and tags them for Google Ads. The SEO side did not use it: the SEO Loop picked pages only
from Search Console CTR gaps and drift, and the Merchant Q&A feed worked through products by OUR sales, so a hot
product we rarely sell got its Q&A last.

## Decision
src/analysis/hot_seo.priority() picks products that are pushed (last 60 days, not undone) or marked PUSH, and that:
sold in 3+ weeks at the maker (not ONE-OFF, SELLING OUT or an early list), are switched on, are not 12-month money
losers (unknown margins allowed and flagged), and whose page Google already shows 50+ times in 28 days with its
best search at #30 or better. Qualifying products go FIRST in:
- the SEO Loop (arm 'hot'): same safety blocks and weekly write budget as every other arm;
- the Merchant Q&A feed (AI budget per run unchanged).
Everything else is listed on Stock Update with the reason (flag, never hide).

## Consequences
Keep/revert grades on pages at #11-30 are noisier than page-1 grades. Independent review Dec 26: no unsafe write
path; 4 minor findings fixed (tests/test_hot_seo.py::test_review_findings_dec26).

## Part 2 (Dec 26): internal links for hot products
- Weekly Autopilot step (links worker switch): a marked "Popular right now: <a>Product</a>, ..." line at the end of
  the description of up to 2 categories per qualifying product (most impressions first), max 3 products per page,
  3 pages per run, names only. Planned from the LIVE page text; removed when products stop qualifying; Undo per page
  keeps it off 6 weeks; logged as 'links' changes (graded on the product); earlier entries for the same page are
  marked superseded and not graded. The interlink revert keeps the live line.
- Blog posts about the product (find_link_sources rules; product type word required) become paste jobs on Stock
  Update (Pasted / Skip; expire when the product stops qualifying). Governor never writes blog posts.
- Independent review: first verdict "do not deploy" (Undo from the Autopilot page blocked, revert could resurrect
  or wipe the line, stale records, lost undo, double escaping); all fixed with tests; re-review: deploy.
  Live store writes NOT TESTED until the first live run.
