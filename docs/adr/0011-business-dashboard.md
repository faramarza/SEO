# 0011 Business dashboard (/business)

Date: 2026-12-26. Status: accepted (Frank asked for a one-page dashboard).

## Decision
- One page, /business ("Dashboard" at the top of the menu), answers "how is the business doing?" from Magento orders
  (profit = order contribution after product, shipping, card fees and Awin) minus Alphabet Trains Google Ads spend,
  plus Search Console positions. GA4 is never read (CLAUDE.md: GA4 is not usable for decisions).
- Tiles compare the last complete week and the last 4 complete weeks with the same weeks 52 weeks (364 days)
  earlier, so weekdays line up. The current partial week is shown separately, never mixed into comparisons.
- Charts: weekly profit after ads this year vs last year; monthly ad spend vs profit after ads; profit before ads by
  product line (ads are not split by line); Google position by week for config dashboard.money_queries with
  Governor changes marked; the spend test tracker.
- Trust lights (data health, late/stuck jobs, unread alerts) sit at the top so stale or broken data is never read
  as a healthy result.
- Every chart color has a legend entry (web/static/govcharts.js, shared with Money This Week).
- The older SEO posture page stays at /dashboard (menu: Advanced, "SEO posture (old dashboard)").

## Data and refresh
scripts/ads_marginal.py now also saves weekly and per-line tables and runs DAILY in the Autopilot.
scripts/dashboard_positions.py (Search Console, 16 months) runs weekly. Both read-only; the watchdog covers them.

## Limits
Week buckets use Magento's order date (UTC); Ads weeks are the account's time zone (Pacific). Evening orders on a
Sunday can land in the next week: fine for trends, not for day-level checks.

## Revision 2026-12-26 (Frank: charts too hard to read)
Charts state their question in the title and use side-by-side bars: earned before ads vs paid to Google Ads per month,
and left after ads vs the same month last year. Google positions are a table (4-week impression-weighted average now,
3 months ago, a year ago; searches shown under 100 times in 4 weeks are listed but not judged), not a line chart.
