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
