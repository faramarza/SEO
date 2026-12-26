# Workflow register (every unattended job Governor runs)

Required by the autonomous-execution standard (02, 11) and CLAUDE.md. Owner of every job: Frank (accountable);
Governor executes. All run inside the web app (systemd unit "seo", user www-data) on 173.255.241.200; no cron jobs
(root crontab holds only comments since Dec 23 2026). A new job is not enabled until it is listed here and tested.
Global stop: GOVERNOR_AUTOPILOT=off in .env stops the Autopilot; stopping the "seo" service stops everything.

| Job | Trigger | Reads | Writes (scope) | Limits | On failure / rollback | Alert | Missed-run detection |
|---|---|---|---|---|---|---|---|
| Autopilot daily run (`_run_autopilot`) | daily, first hourly tick after 6:00 (day marker); Run now button | GSC, Magento, Ads, Serper, Anthropic | Magento: titles/meta, category intro+FAQ, internal links (ADR 0005); data/ | 1 title/day, 5/week; 1 link page/day; 1 content/week; no page twice in 21 days; one run at a time (lock) | each change logged with Undo; graded at 6 weeks, DID NOT WORK auto-undone; kind paused at factor <0.75 | Autopilot log; bell for outreach/follow-ups | watchdog: late if no finished run since 06:00 by 14:00; stuck if running > 3 h |
| Refresh: scheduled_checks, money_report | daily inside Autopilot | Magento, Ads, Awin file | data/ only | timeout 1800 s each | logged FAILED in Autopilot log | bell (checks) | watchdog: late after 2 days |
| Refresh: profit_view, ads_tracking_check, ads_marginal (DAILY since Dec 26: feeds the Dashboard /business and the Money This Week chart), dashboard_positions (weekly, Search Console positions of the money searches), merchant_qa_feed, merchant_status, bing_check, click_yield, ai_visibility, outreach, product_demand | weekly inside Autopilot | Magento, Ads, GA4 (order numbers only), Serper, Anthropic, Merchant API, Bing | data/ (feed file data/feeds/merchant_qa.tsv is public) | Q&A: 150 AI calls/run; outreach: 5 drafts/week; timeouts 1800-3600 s | logged; read-only except files | bell (disapproved products, outreach ready, spend test done) | watchdog: late after cadence + 1 day; data-health panel shows input ages |
| Hourly checkout alarm (`_hourly_order_gap_check`) | every hourly tick | Magento orders 30 days | data/.order_gap_hour | once per hour | prints error | bell, critical | scheduler heartbeat (data/.heartbeat) read by the outside watchdog |
| SEO Loop (`_process_seo_loop`) | daily after Autopilot | GSC, Magento | Magento titles/meta (auto mode) | caps above; skips unbuyable products | auto-revert after 28-day verify | bell | none yet |
| Action Plan auto-review, outreach follow-ups | daily tick | ledger, data/ | data/ | once/day | logged | bell | none yet |
| Task measurement (`_run_scheduled_measurement`) | hourly | GSC/GA4 via evaluation | data/ | hourly | logged | bell | none |
| Auto evaluation (Run-with-Crawl) | every 48 h (AUTO_EVAL) | site crawl, GSC, GA4 | data/ | bucket marker | logged | none | none |
| Weekly digest | Monday after 7:00 | data/ | notification | weekly | logged | bell | none |
| Content-gap refresh | monthly, only after competitors set | DataForSEO | data/ | monthly | logged | none | none |
| SERP collector | only if SERP_AUTO_COLLECT=true (off by default) | Serper | data/ | daily quota | logged | none | none |

Not automated by design (Frank does them): prices, stock applies, products on/off, ads budgets, deploys
(scripts/deploy.sh), sending any email (outreach drafts are sent from Frank's own email), vendor emails.
| Watchdog (`_watchdog_alert`, src/analysis/watchdog.py) | every hourly tick | data/ state files | data/watchdog_sent.json, bell | once per problem | prints error | bell (once per job + state) | itself covered by the outside watchdog |
| Outside watchdog (.github/workflows/watchdog.yml) | hourly at :17 on GitHub | http://173.255.241.200/health (job names and states only) | nothing | 3 min timeout | none | failed run = GitHub email to the repo owner | GitHub shows every run |
| Self-feeding + weekly report (`src/analysis/ap_report.py`, inside the Autopilot run) | daily (avoid list, fail streaks); weekly summary | data/ state, grades, log | Autopilot state (avoided pages), data/ap_report_week.json, bell | avoid after 2 DID NOT WORK; alarm after 3 failed runs; never widens scope (ADR 0010) | logged | bell | watchdog: weekly "report" job late after 8 days |

Note (Dec 26, ADR 0012): the SEO Loop and the Merchant Q&A feed take qualifying Hot at the maker products first (src/analysis/hot_seo.py); no new job, same limits.
Note (Dec 26, ADR 0012 part 2): Autopilot step 'popular_now' (weekly, under the links switch) writes a marked 'Popular right now' line on up to 3 category pages per run; Undo per page on the Autopilot page; failures logged and listed in the Report; watchdog covers it via REFRESH_EVERY.
Note (Dec 26, ADR 0013): Autopilot step 'money_links' (weekly, under the links switch) refreshes blog paste jobs to weak money pages; the daily link step orders its jobs money pages first. Missing/stale evaluation = failure logged, nothing changed.
