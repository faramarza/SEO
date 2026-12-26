# Project memory

## Writing conventions (strict)
- NO EM DASHES, EVER. Do not use the em dash character (Unicode U+2014) in anything: chat replies,
  drafted emails, commit messages, code comments, docs, or any other output.
  Use a period, comma, colon, parentheses, or reword the sentence instead.
  This applies to all writing produced for Faramarza (Frank).

## Operating standards (adopted by Frank, 2026-12-25; docs/standards/README.md, docs/adr/0009)
- Loaded every session from the repository:
  @docs/standards/global-constitution-v1.0.md
  @docs/standards/alphabet-trains-overlay-v1.1.md
  @docs/standards/commercial-product-strategy.md
  @docs/standards/engineering-architecture.md
  @docs/standards/autonomous-execution.md
  @docs/standards/creative-asset-production.md
- Precedence: Frank's explicit instructions, then this file's facts and rules (the stricter rule wins), then the
  standards. Surface any conflict to Frank instead of overriding silently. Everything below stays in force.
- Objective (Frank, Dec 25 2026): grow ABSOLUTE contribution profit, not ROAS and not lower ad spend on their own.
  Before any ads budget recommendation: marginal profit by campaign, product and customer segment; verified
  contribution margin; attribution limits; conversion lag; seasonality; real incremental cost and risk of the test.
- Every unattended job is listed in docs/workflows.md (trigger, reads, write scope, limits, rollback, alert, missed-run
  detection). A new job is not enabled until it is listed and tested. A missed or stale run must alarm on the bell,
  never look like a healthy result.
- Every test agrees scope, baseline, metric, target, cost cap, time limit and stop rule BEFORE it starts; failures are
  recorded in the log below and revisited only on new evidence. Monthly (first Monday): review PARKED/failed items.
- Financially consequential changes (money advice, ads card, profit math, anything writing to the store) get an
  independent review before release: a separate reviewer given the original requirements, code and evidence. AI
  review is not proof and not a substitute for Frank's approval.
- Material result report: objective, baseline, evidence/assumptions, alternatives, change, tests (PASS/FAIL/BLOCKED/
  NOT TESTED), costs (incl. AI), risks, rollback, decision needed, next step.
- Keep documentation commits separate from operational and production changes.

## Servers (facts from Frank, do not second-guess)
- staging.alphabet-trains.com IS the live production Magento server. "staging" is only the hostname
  (like naming a machine "Minerva"). It is NOT a test copy. Commands run there affect the live store.
- SSH since 2026-11-13: `ssh -p 2022 atclient@staging.alphabet-trains.com`, key only. Login lands as the
  site user automatically (`who am i` = atclient, `whoami` = sttrains). Then `cd html/docroot`.
- The developer asks to be messaged before files on the live site are changed. Code changes (modules,
  templates) go through the developer; admin settings, imports and Klaviyo are Frank's.
- Governor (173.255.241.200, /var/www/seo) is a separate server and talks to Magento only via the REST API.

## Name trains (facts from Frank, do not second-guess)
- The listed price (e.g. 3 letters $29.99) is for the LETTERS ONLY. Engine and caboose are options the
  customer picks and pays extra for. Never add them to the base cost.
- Maple Landmark cost: every car $3.60 (special cars like Noah's Ark/Circus/Classic $3.70), $5 drop-ship
  handling fee per order, shipping about $8 per order ($7-9, not on their invoices). Not made to order.
- Plain train profit after the 3% card fee is about $5 to $9 (3 to 6 letters). Prices are fine.
- Before any pricing alarm or recommendation: check what the price includes, then check real orders
  (scripts/order_profit.py) and invoices. No fire drills from assumptions.

## Sales, ads and tracking (facts from data, Dec 10 2026; check these before any ads or SEO advice)
- Orders follow Google Ads spend month by month. 2025: $750-1,770/mo spend -> 52-133 orders/mo.
  Apr-Oct 2026: spend cut to $410-930/mo -> orders fell to 41-58/mo. The 2026 sales drop is the ad cut, not SEO.
- Google organic clicks (Search Console) were flat for 16 months (~900-1,100/mo). Not the cause of the drop.
- Name trains are what make Performance Max profitable. Montessori Toys PMAX ran ROAS 4-9 while it contained
  name trains (to Feb 2026); after name trains moved to "Name Trains PMAX-Real" (Feb 2026) it runs ROAS ~2-3.
- Conversion tracking broke repeatedly: Mar 2026 (51% Unassigned, old tag left in), Jul 2026 (Cloudflare bot
  setting blocked the self-hosted tagging server until Jul 30), Aug 2026 (ROAS 0.2 = tracking, not sales),
  Oct 26 2026 (opt-in cookie banner: tracking, Klaviyo, Awin, Clarity off until Accept; most visitors never click).
  Self-hosted server-side GTM since Jul 30 2026 ("stape.alphabet-trains.com" is only a name, it is our server).
- GA4 numbers since Oct 26 2026 (and any period with broken tracking) are NOT usable for decisions: not for
  ads net, visitors, funnel leaks. Use Magento orders (scripts/order_profit.py, scripts/data_dump.py) and
  Google Ads' own history (scripts/ads_history.py) instead. Never cut ads from a GA4-based "ads net".
- Pull data yourself with Governor scripts (data_dump.py, ads_history.py, serp_gap.py) before advising.
  Never ask Frank for screenshots of data Governor can read. Never state who ranks or why without checking.
- Organic search facts (GSC Oct 1-Dec 8 2026 vs 2025): blog posts get most organic clicks (dance games post 450,
  circle time 118) but organic visitors rarely buy (GA4 Sep-Oct: ~5-7 organic purchases/month). Money pages sit at
  positions 7-12 with big impressions: name-trains.html 223 clicks/16,418 impr pos 7.3 (flat YoY); wooden-name-puzzles
  102/24,916 pos 10.2; personalized-step-stools fell 145->45 clicks, 32k->10k impr (stool lead time). "name train"
  query slipped pos 7.5 -> 10.5. Lever = move money pages from 7-12 to top 3, not more blog traffic.
- Frank is a small US store: no EU consent banner needed; removed Dec 11 (opt-out link only).
- Do not headline anything worth under $100-150/month.

## How to work (Frank's rule, Dec 10 2026)
- NO AUTOMATED ORDER OR MONEY COMMUNICATION (Frank, Dec 23 2026). Governor never sends anything about orders, order
  numbers, refunds or money to anyone (vendors, customers): those are manual. dropship_emails.py and past_buyers.py
  refuse to run without a terminal (cron/background). ALLOWED automatically: emailing businesses for links and for
  promotion (outreach, school postcards), with nothing about orders in them.
- NO ASSUMPTIONS PRESENTED AS FACT (Frank, Dec 17 2026). Before saying who ranks, why, what sells, what a vendor
  does, or how a feature behaves: pull the data (Governor scripts, Search Console, DataForSEO, the live site, the
  code). If the data is not in hand, say "I don't know yet" and get it, or label it clearly as a guess. Never build
  advice or a feature on an unchecked belief (e.g. Dec 17: "branded product pages can't win vs Guidecraft/Amazon/
  Walmart" was stated without looking).
- VENDOR DATA REACHES CUSTOMERS (Frank, Dec 21 2026, after order 2000010390). Anything Governor writes to the store
  (stock, prices, names, sizes) is shown to buyers and sold against. Before building or changing a rule on a vendor
  file: open real files and check every odd value (placeholders like CfK's 2000, DISC/discontinued, items missing
  from the file, zero/blank rows, sizes that disagree with other sources), then check how the store DISPLAYS it
  (rug pages print "N total units currently In Stock"). Never invent a rule like "sell remaining discontinued stock";
  flag it to Frank instead. One unchecked rule cost a school customer, a refund risk and an angry email.
- This file is the learning log. Before advising on ads, SEO, tracking or sales, re-read it. After every
  decision, finding or mistake, add a dated line to "Decisions and lessons" below. If in doubt, look here first.

## Engineering standard (adopted by Frank, Dec 24 2026; source: "Engineering & architecture principles")
- Before building: state the objective, acceptance checks and non-goals; read the code, tests, docs/adr and this file;
  reuse what works, no rewrites. Simplest design that meets the need; plain code for anything deterministic, AI only
  where it adds value, and code (not the AI) decides what reaches the store.
- Decisions that shape code live in docs/adr/ (read before touching what they cover; change by a new record).
  The dated learning log stays in THIS file (Frank's choice).
- Who may act: docs/adr/0005. Governor alone: titles/meta, category intro+FAQ, internal links, Merchant Q&A feed (all
  with Undo and grading). Frank: prices, stock, products on/off, ads, new pages, deploys, anything sent to people.
  Outreach to businesses: Governor drafts, Frank sends from his email.
- Definition of done: acceptance checks PASS on Governor, not just unit tests. Report every check as PASS, FAIL,
  BLOCKED or NOT TESTED; a passing mock is not a live integration; never weaken a test or hide an error to pass.
  New code logs or surfaces errors (no new bare `except: pass`); fix old ones only where code is touched.
- Every material change (store writes, money, deploy, data rules) ends with a short record to Frank: objective, what
  was inspected, change, evidence (PASS/FAIL/BLOCKED/NOT TESTED), risks, deploy + rollback, approval needed.
- Release: push to main (Frank's choice); GitHub runs the tests on every push (.github/workflows/tests.yml);
  Frank deploys with `scripts/deploy.sh` (tests, restart, smoke check, automatic rollback). Use an independent review
  (code-review skill) for risky changes: anything that writes to the store or touches money.
- Not adopted (low value): mass lint fixes (2,073 warnings), splitting web/app.py, performance benchmarking.
  OPEN: HTTPS for Governor (login travels over plain http) needs a DNS name from Frank.

## Decisions and lessons (newest first)
- 2026-12-26 LINKS QUESTION (Frank: 'data, not guesses'; Claude had said 'not links' before and hinted 'links' now,
  both without link data). serp_gap run: DataForSEO link columns EMPTY (reason now printed), so links vs rivals is
  NOT MEASURED. carlos_verdict --split 2025-05-01: every GSC baseline = 0 because GSC keeps ~16 months, so its
  'PAID OFF' verdicts were invalid (fixed: NO BASELINE); its GA4 conversion side ran on broken tracking, so any
  earlier 'bottleneck is conversion, not links' conclusion had no valid basis. MEASURED (Serper, Dec 26 snapshot):
  name train #5 behind NY Transit Museum shop, Maple Landmark's own NameTrains site, Hopscotch, The Red Wagon;
  name puzzle, classroom rugs, montessori toys, sensory toys: we are not in the top 10; classroom rugs and
  montessori toys page 1 is mostly marketplaces, Pinterest and 'best of' articles (store category pages hold 1-2
  slots). Lesson: no cause of rankings is stated until the comparison table has real numbers in every cell.
- 2026-12-26 FIXED Plumbing Audit (Frank: 'how can I fix the crawl budget'): its '32% junk, crawl budget wasted'
  was false. CHECKED live: filter URLs (?shape=) already noindex,nofollow; ?product_list_limit=all canonical to the
  clean category; ?p=2 self-canonical (normal pagination, keep crawlable). Crawl budget is not a concern at ~2,200
  URLs. Audit now judges each URL by its own tags; sitemap check gives reasons: /blog/post/ URLs redirect to /blog/
  (in sitemap); products missing are OUT OF STOCK (Magento leaves them out), e.g. TAG Toys P22, SM10, ES12, SR3W:
  still live and indexable (Frank: TAG Toys were removed). Footer pages are not orphans. Optional robots lines for
  product_list_limit/order/mode given to Frank (admin: Content > Design > Configuration > Search Engine Robots).
  Lesson: an audit must read the page's own noindex/canonical before calling a URL junk.
  DECIDED (Frank): leave the out-of-stock TAG Toys pages as they are for now (no turn-off/redirect).
- 2026-12-26 Agentic Commerce: products with no custom options = 'not personalizable' (not missing); shipping_info
  counts as lead time. Frank's 08:56 run predated the stock/name/image fix.
- 2026-12-26 BUILT (Frank: 'Do both'; ADR 0013): (1) money pages get internal links first: weak = category at
  #6.5-15, 500+ impr/28d, <30 internal links; daily link step takes Topic Map jobs to them first (same safety
  rules), one new linking change per page per 21 days, blog paste jobs on the Autopilot page, outreach drafts aimed
  at them first; stale/missing evaluation alarms instead of acting. (2) Agentic Commerce shows only real problems:
  customer price incl. specials/sale price, no GTIN for personalized items, missing fields summarised per field.
  Independent review 11 findings, all fixed, re-review: deploy. Live runs NOT TESTED until deploy.
- 2026-12-26 Frank reviewed Duplication and Tracking pages. DUPLICATION was dangerous: one 'cluster' of 315 pages
  told him to 301-redirect /name-trains.html etc. into name puzzles. Causes (checked): single-linkage chaining (A~B,
  B~C => A~C) and redirected old URLs (spellmaster -> name-trains = '100%'); real money pages share only 5-6% text.
  Fixed: star clusters, same page type only, redirect/canonical-elsewhere pages skipped, never 'redirect a category'.
  Nothing ever acted on those clusters (SEO Loop only uses the /blog/post/ rule). TRACKING said CRITICAL: GSC 28
  days vs GA4 ~13 clean days (ratio 0.45 = 13/28); now same days and 10+ expected visits per page. Lesson: any
  comparison must use the same window; any clustering must not chain.
- 2026-12-26 FIXED (Frank: Plumbing Audit 'Run audit' flips back, second click says already running, never knows
  if it died): 8 background jobs kept their running flag in ONE gunicorn worker's memory; status checks hit other
  workers. Now src/analysis/shared_job.SharedJob (data/jobs/<name>.json, atomic): every worker sees the same state,
  a run whose process died is shown as 'Stopped before finishing', running phase shows minutes so far. Also seven
  pages showed the header 'Dashboard' (no header block). Agentic Commerce page: Frank called it useless (regular vs
  special price flagged as conflict; GTIN demanded on personalized items; 11,596 rows of missing-attribute noise);
  fix proposed, awaiting his answer. Lesson: any job state shared with a page must live in a file, not memory.
- 2026-12-26 BUILT internal links for hot products (Frank: yes to both; ADR 0012 part 2): weekly 'Popular right
  now' line on their top categories (marked block, max 3 products/page, 3 pages/run, Undo, graded as links) and blog
  paste jobs on Stock Update. Independent review said DO NOT DEPLOY first (Undo from the Autopilot page would fail;
  interlink revert could resurrect or wipe the line; records drift); fixed, re-reviewed: deploy. Lesson: any new
  undo endpoint must be added to /api/autopilot/undo's allow list, and marked blocks must survive other writers'
  restores. Superseded changes are no longer graded. Live writes NOT TESTED until the first run after deploy.
- 2026-12-26 BUILT hot-at-the-maker SEO priority (Frank: 'the best one; everything else was window dressing'; ADR
  0012). CHECKED first: SEO Loop and Q&A feed never used the hot list (Q&A ordered by OUR sales, so hot items we
  rarely sell came last). Now qualifying pushed/PUSH products go first in the SEO Loop (arm 'hot', same safety
  blocks and budget) and the Q&A feed; Stock Update shows 'SEO priority' and 'Not yet' with reasons. Gates: 3+ weeks
  selling at the maker, on, not a known loser, 50+ impressions/28d, best search #30 or better. Independent review:
  no unsafe write; 4 minor fixes. NOT TESTED live: needs deploy, then Refresh list on Stock Update (adds url_key).
  Lesson: Frank values features that connect existing signals to action over new views/charts.
- 2026-12-26 Frank: charts 'need a course to read'. REDONE in plain form: each chart answers one question in its
  title ('Did ads pay for themselves each month?': green earned before ads vs orange paid to Ads, side by side;
  'Better or worse than last year?': left after ads by month vs same month last year); Google positions became a
  table (4-week average, 3 months ago, a year ago, trend, times shown; under 100 times = not judged). Lesson: Frank
  reads side-by-side bars and tables, not net bars against a line or many-line charts; title = the question.
- 2026-12-26 Frank: weekly and monthly charts 'contradict'. They did not (weekly showed only Jun 22-Dec 14 2026,
  all profitable months; the Feb-Apr 2026 losses were outside it) but the different spans misled. Weekly now covers 52
  weeks and says which months; charts with many series use 10 distinct hues. Lesson: charts placed together must
  cover the same period or say plainly that they do not. Real position data: 'sensory toys', 'montessori toys',
  'classroom rugs' exact searches get 1-10 impressions/week (noise); stronger searches per page not yet chosen.
- 2026-12-26 BUILT Dashboard page /business (Frank: build it, fix the other charts; ADR 0011): trust lights, tiles
  (profit after ads last week / last 4 weeks, orders, ad spend, school+business orders, each vs the same weeks last
  year), weekly YoY, monthly spend vs profit, profit by line, money-search positions with Governor changes marked,
  spend test. MISTAKE caught: an older /dashboard page existed (my first write overwrote its template; restored, new
  page moved to /business, old one relabeled 'SEO posture'). Lesson: check a route/template name exists before
  creating it. Chart legends FIXED (Frank: colors without a legend): Money 6a/6c and Growth AI visibility now name
  every color. ads_marginal now runs daily. Browser check with sample data PASS; real data NOT TESTED until deploy.
- 2026-12-26 BUILT charts on Money This Week (Frank: yes to #1 and #2): 6a monthly ad spend vs profit after ads (24
  months, Nov-Dec grey; from data/ads_marginal.json, now refreshed weekly by the Autopilot) and 6c spend test tracker
  (weekly profit after ads, baseline vs test, baseline pace and stop line). Checked in a headless browser with sample
  data (both draw, no JS errors). Later candidates: money-page positions over time; Autopilot results by week (Feb).
- 2026-12-26 VERIFIED: Frank set GitHub default branch to main (PASS: origin HEAD -> main). A fresh clone of the default
  branch loads the operating standards (PASS, separate Claude process with tools off). Outside watchdog registered and
  first manual run PASS: Governor /health answered 200 with ok=true; it now runs hourly on GitHub.
- 2026-12-25 PRODUCT DESCRIPTION CHECK (scripts/product_desc_check.py, GSC 90 days): product pages 58,655 impressions,
  237 clicks (categories/other 175,610). 44 product pages at pos 8-20 with 100+ impr (30,921 impr); 36 of them already
  have UNIQUE descriptions of 150-530 words, so copy is not the known barrier. Only ~8 use maker stock text found on
  other dealers (CfK rugs: Rainbow Seating 8x13, Circle Time oval, US Map, World Map, Nature's Colors, Rainbow Seating
  7ft6x12; Guidecraft LED Tabletop Lightbox; Who Loves Me book), ~2,000 impr/month. Rainbow Seating 8x13 must NOT be
  boosted: the plan is to move 'classroom rugs' to the category. Biggest product page: Personalized Toy Chest 6,330
  impr, pos 9.3, CTR 0.27% (title/snippet = SEO Loop's job). DROPPED by Frank: no description rewriting; do not propose again.
- 2026-12-25 CREATIVE TOOLS REVIEW (20 repos from an X post, Frank asked; creative standard applied): Governor has
  no image/video tooling and Frank rejected a creative engine as noise, so no gap to fill now. EVALUATE WHEN NEEDED
  only: Upscayl (if Merchant Center flags low-resolution vendor photos; AGPL desktop app, offline) and FFmpeg (if a
  real video deliverable appears, e.g. converting a vendor clip). SKIP for Alphabet Trains: HyperFrames, Remotion,
  Blender MCP, Three.js, React Three Fiber, OpenMontage, MoneyPrinterTurbo, video-use, Manim, GSAP, Anime.js,
  Motion, ComfyUI, LosslessCut, Whisper, Taste Skill, Impeccable (no deliverable; storefront code is the
  developer's; AI product imagery risks misrepresenting merchandise). Godot = game studio venture, not assessed here.
- 2026-12-25 MISTAKE: the new Report card broke the Autopilot page (500): JavaScript '${{...}}' inside a Jinja
  template is read as a Jinja tag. Unit tests never opened the page. Fixed; tests/test_pages_render.py now opens every
  page (36) so deploy.sh's test step catches this; deploy smoke check also hits /health. Lesson: never write '{{' in
  page JavaScript; test that pages render, not only the APIs.
- 2026-12-25 BUILT Autopilot REPORT + bounded SELF-FEEDING (Frank: know what's happening, improve over time):
  Report card on the Autopilot page (today/7d/30d/all; outcomes; 12-week trend; jobs needing attention; 'What to
  improve next'), weekly bell summary. Self-feeding per ADR 0010: pages with 2 DID NOT WORK grades avoided by all
  workers, a step failing 3 runs in a row alarms, repeated skip/fail reasons listed. For future sessions: start by
  reading the report's 'What to improve next' (Frank can paste it) and fix the top item.
- 2026-12-25 REJECTED (Frank: 'noise'): programmatic product visualization / creative engine (name-train animations,
  live personalization preview, ad video templates). Reason given to him: ~43 name trains/mo x $5-9 = a 20% lift is
  ~$50-80/mo, ads are not the lever, no creative budget to save, untestable at this volume, checkout-adjacent code.
  Attach-rate check also declined. Do not propose again unless Frank raises it.
- 2026-12-25 DECIDED (Frank): option A. On Jan 19 2027 Frank sets Name Trains PMAX-Real $40 -> $25/day and pauses
  Name Trains Search-2026, Carpets _PMAX and PMAX - Carpets for Kids. Baseline Jan 5-18 at $40. Tracked as a spend test
  (plan it on Money This Week: Name Trains PMAX-Real, change -37.5) judged on Magento name-train profit after ads.
  Stop rule (built, src/analysis/spend_test.stop_check): two weekly checks in a row with profit after ads > $50/week
  below baseline pace or orders down > 40% -> critical bell, go back to $40. Reminder scheduled for Jan 19 morning PT.
- 2026-12-25 ADS MARGINAL RE-RUN (other businesses' campaigns excluded): NO other-business spend since Dec 2024, so
  the first-run numbers stand. Segments 12 months: new 693 orders $19.14 contribution/order, returning 118 $13.15,
  SCHOOL/BUSINESS 41 orders $53.62/order ($2,198 = 15% of contribution from 5% of orders); repeat value per new
  customer only $1.05. Non-name-train marginal: no information (slope 0.36 +-0.41). Name trains: $0.75-0.77 per extra
  ad $1 (best evidence). RECOMMENDED to Frank (his decision, not applied): no raise; do not rebuild ads at
  $1,000-1,500/mo in January (the Dec 10 plan; evidence says that loses money vs ~$600-750/mo); step Name Trains
  PMAX-Real $40 -> $25/day from Jan 19 with stop rules, judged on Magento profit after ads; pause zero-return
  Name Trains Search-2026 and the two Carpets campaigns. Expected gain small (~$60-180/mo): not a growth lever.
- 2026-12-25 ADS MARGINAL INVESTIGATION, FIRST RUN (scripts/ads_marginal.py; PRELIMINARY): name-train-only orders keep
  median $4.88 (3 letters) to $7.94 (7): matches Frank's $5-9, so the margin math holds (and the engine/caboose
  'None' question is probably fine). Apr-Oct 2026 vs 2025: ad spend -38% ($6,662 -> $4,128), orders -20% (436 -> 350),
  contribution -$804, PROFIT AFTER ADS +$1,729 (673 -> 2,402). Marginal (Magento contribution vs Ads spend, Nov-Dec
  excluded): all products $0.36-0.52 per extra ad $1; name trains (product-level spend) $0.75-0.77 (+-0.06-0.15):
  each extra ad dollar loses ~$0.23-0.64 on this evidence (observational). 90-day Ads-attributed: Name Trains
  PMAX-Real ROAS 4.49 vs break-even 4.81 (-$92); Name Trains Search-2026 $74 and both Carpets campaigns $89 with ROAS
  0-0.5. Conversion lag: 82.5 of 122 conversions same day (lag not a problem). A 14-28 day +-25% test is NOT powered
  (20 name-train orders per 14 days; needs ~13 change to see). CAVEAT: the Ads account holds OTHER businesses'
  campaigns (Varagh, patio, dentist); monthly 'all' spend may include them: script fixed to exclude, re-run needed.
  GitHub default branch change BLOCKED from this environment (proxy refuses settings writes): Frank to do it.
- 2026-12-25 INDEPENDENT REVIEW of the money code (separate reviewer, original requirements + code): 11 confirmed
  findings, all FIXED with one regression test each (tests/test_review_findings_dec25.py): spend test on mixed-line
  campaigns (Montessori) gave a false verdict -> refused/no data; Pareto margins ignored shipping charged and partial
  refunds; a money-losing line fell back to the optimistic config margin -> 'check line margin'; unknown stock counted
  as buyable; qty 0 with in-stock flag counted as out of stock; Pareto keyed by add-on SKUs; mixed-line raises now
  marked unchecked; advice log now records the GATED advice; other counted Ads actions warn; late-confirmed tests
  shift their window, mid-test budget changes mark the result unreliable, profit change within noise is not called
  a result; pending_payment/payment_review are not profit; refunds net of refunded tax; no daily Ads data -> FAIL.
  OPEN (Frank): when a buyer picks NO engine/caboose, does the order show the option as 'None' or not at all? If
  not at all, item_cost counts 2 cars too many (3-letter train shows -$1.91 instead of +$5.29).
- 2026-12-25 MISSED-RUN DETECTION BUILT (Frank's priority; operational commit, separate from the standards docs):
  src/analysis/watchdog.py, heartbeat data/.heartbeat each hourly tick, bell once per late/stuck job (Autopilot late
  if no finished run since 06:00 by 14:00, stuck if 'running' > 3 h, refresh jobs late after cadence + grace),
  'Scheduled jobs' card on the Autopilot page, public /health (job states only) read hourly by GitHub Actions
  (.github/workflows/watchdog.yml; failed run = email to repo owner) so a DOWN Governor is caught too. NOT TESTED live.
  FINDING: GitHub's default branch is claude/capital-allocation-system-agmzG (old), not main: new cloud sessions
  check out the default branch and would load NONE of Dec 23-25 rules. Fresh clone of main loads all standards (PASS).
- 2026-12-25 OPERATING STANDARDS ADOPTED (Frank approved 3a-3d with conditions): docs/standards/ (constitution v1.0,
  overlay v1.1, 4 detailed standards; other ventures' sections omitted, em dashes replaced), imported above;
  docs/workflows.md register; ADR 0009. Frank: priorities are missed-run detection and independent review of
  financial changes; NOT approved yet: any ads budget experiment; first investigate marginal profit by campaign,
  product and customer segment. Objective is absolute contribution profit.
- 2026-12-24 BUILT steps 4-7 (Frank: do all four; asked why wait for January): docs/adr/0008. Cross-checks hold
  'raise' when <70% of a line's top products are buyable or lead time is long; SEO Loop skips unbuyable products;
  'This week's decisions' ranked list on Money This Week. Advice log + 28-day grades (data/advice_log.json,
  advice_grades.json). Spend tests (data/spend_tests.json, Plan a test on Money This Week): earliest start Tue Jan 19
  2027 (baseline Jan 5-18 and test Jan 19-Feb 1 both outside Nov 20-Jan 4; first result ~Feb 2). Merchant Center + Bing: BLOCKED until
  Frank connects them (config merchant_center, .env BING_WEBMASTER_KEY). All NOT TESTED against live APIs.
- 2026-12-24 THE 7 ORDERS GA4 NEVER SAW: 321-323 were placed Dec 10 evening Pacific (UTC Dec 11), i.e. while the
  opt-in cookie banner was still up: not tag misses (and outside the window once days are Pacific). 408 (Dec 23 3pm PT)
  is likely GA4's 24-48h processing lag. Real unexplained: 351 (PayPal), 394 (Stripe), maybe 404 (PayPal) = ~96%
  coverage, normal for ad blockers. PayPal 2 of 5 missed vs Stripe 4 of 63: too few PayPal orders to conclude; the
  weekly check now warns if any payment method with 10+ orders misses over 20%. No action now.
- 2026-12-24 ADS TRACKING RE-RUN (Ads time zone America/Los_Angeles): VERDICT OK. No double counting (only Dec 15
  single day 11.0 vs 10, two-day windows fine); Ads purchases 60.3 vs 77 Magento orders = 78% of ALL orders Dec 11-23.
  So the Dec 23 line 'Ads ~half of orders, tracking undercounts' does NOT hold for Dec 11+: Ads ROAS is close to real
  now. 7 orders never reached GA4: Frank says none were entered by hand; cause unknown, the check now profiles them
  (payment method, store, type). Window edges fixed (orders bucketed by Ads-time-zone day, fetched with a day margin).
- 2026-12-24 ADS TRACKING CHECK FIRST LIVE RUN (Dec 11-23): ONE purchase action counted, and it is the GA4 IMPORT
  ('Alphabet Trains & Toys- GA4 (web) purchase'): Ads' purchases come from the GA4 tag. Ads 60.3 vs Magento 77 orders
  (78% of ALL orders, Christmas peak). Value per purchase $64.90 vs Magento avg $66.17 products-only / $67.67 grand
  total: all within 2%, so shipping/tax do not inflate Ads ROAS materially. GA4 tag got 70 of 77 order numbers (91%);
  missing 2000010321-323, 351, 394, 404, 408 (not checked: admin/phone orders?). Verdict FAIL 'double counting' on
  3 days was MY CHECK'S ERROR, probably: Magento created_at is UTC, Ads days are account time zone, so evening orders
  moved a day. Fixed (orders bucketed in the Ads time zone; double counting needs two-day evidence). Re-run to confirm.
- 2026-12-24 Frank approved steps 1 and 3 of 'never wrong silently' (step 2 costs: Frank has given all vendor data;
  decide later). BUILT: scripts/ads_tracking_check.py (read-only, weekly in Autopilot, data/ads_tracking.json): purchase
  actions, daily Ads purchases vs Magento orders, which total Ads' value matches (estimate), GA4 order-number coverage.
  Google Ads does not report order numbers via API, so no exact Ads order match. Data-health gate (docs/adr/0007,
  src/analysis/data_health.py) on Money This Week: failed input -> ads card says can't advise; warning -> low confidence.
  Until the check runs once, the ads card shows can't advise. NOT TESTED against the live Ads API yet.
- 2026-12-24 Frank: notifications pop-up hard to read. BUILT page /notifications (bell now links there): full text,
  date/time, severity color, Unread/All, Done per item, 'Open <page>' link per kind (NOTIFICATION_PAGES in web/app.py).
  _save_notification now stamps timestamp/read when a caller leaves them out.
- 2026-12-24 Frank: schools do NOT buy personalized products (step stools 'no way', name trains at most for spelling).
  School outreach v3: only classroom rugs/carpets, classroom furniture/storage, Montessori-style and sensory toys; never
  'Montessori materials'; ask = 'may we send links to a few classroom pieces' (no catalog: Frank confirmed none exists;
  no call). Code rejects any draft naming name trains, puzzles, stools, story books, personalized, catalog.
- 2026-12-24 Outreach v2 drafts checked: greetings and company voice OK. OPEN for Frank before sending: all 5 offer
  'May we send a catalog' (is there a catalog?) and list 'Montessori materials' + step stools (to a Montessori school
  'materials' means the classic didactic set; stools ship 12+ weeks). Q&A: 'compatible with most wooden train tracks'
  on name trains was not checked against any source; compatibility claims now need the word in the facts (cached too).
- 2026-12-24 FIRST OUTREACH DRAFTS (5 Montessori schools) had junk greetings from page words ('Hi Bio', 'Hi Search',
  'Hi Lead') and were in Frank's voice ('I', signed Frank). Fixed: greeting only when the contact is a real 2-4 word
  name, else 'Hello,'; company voice ('we', 'The Alphabet Trains & Toys Team', Dec 21 rule); unsent old drafts are
  redrafted on the next Run now. Q&A size flags now persist across runs (9312 had vanished from the list); new flag
  64808 Calming Colors Oval 7ft6x12 vs maker page 6x9/8x12 (likely the 2027 8x12->7ft6x12 change, as with 3802): Frank to check.
- 2026-12-24 Q&A FEED FIRST LIVE RUN: 298 of 1,175 products got Q&A (875 wait, 150 AI calls per weekly run), maker
  pages used for 56. Problem: answers said 'Is this toy safe? Yes...' and 'non-toxic finishes' (the maker page uses
  those words). Fixed: no safety wording at all in AI-written Q&A (also filtered from cached pairs). FINDING: CfK's
  page for Alphabet Jungle (9312, ours 8ft 4in x 11ft 8in) lists only 4ft5x5ft10, 5ft10x8ft4, 7ft6x12: our size may be
  discontinued (CfK cut rugs over 96in to 90in in 2026; same pattern as 4558). Frank to check. AI visibility baseline
  Dec 23: named in 2 of 60 answers (15 questions x 4 engines). No Autopilot run on Dec 24 (test run likely claimed
  the day marker): Frank to click Run now.
- 2026-12-24 MISTAKE (deploy.sh first run): tests ran INSIDE the live Governor folder with the real .env and data, and
  starting the app in a test starts its background schedulers (autopilot daily claim, hourly Magento check), so a
  test run could act on live systems; also data/.order_gap_hour (runtime marker) got committed, and 8 endpoint tests
  silently skipped behind the login gate (NOT TESTED counted as pass). Fixed: deploy.sh runs tests in a git-archive
  copy with an empty environment; tests/conftest.py turns off the login gate and schedulers in tests; data/.* ignored;
  skips are printed as NOT TESTED. Lesson: tests must never run with production credentials or data.
- 2026-12-24 MISTAKE + FIX: Claude told Frank 'you send the outreach drafts' but nothing ever created drafts or told him:
  drafts only appeared on button clicks (B2B, Link Targets) and had never been run; the only alert was a follow-up for
  outreach already logged. WIRED (Frank: yes): Autopilot weekly worker _ap_outreach drafts up to 5 (existing builders
  _inst_generate_draft, _generate_outreach_draft), bell 'N outreach emails ready', list on the Autopilot page with
  Open in email (mailto prefilled) / Sent / Skip, follow-up bell 10 days after Sent. BLOCKERS it reports in its log:
  no institutional prospects until a B2B crawl is run once (states); school drafts need the CAN-SPAM mailing address
  in B2B settings. Lesson: say how a feature reaches Frank before saying he does something with it.
- 2026-12-24 ENGINEERING STANDARD ADOPTED (Frank approved the plan): rules section above, docs/adr/0001-0006, scripts/
  deploy.sh (release gate with automatic rollback), GitHub Actions tests on push, pytest.ini (tests/ only; the live
  connection check is NOT TESTED in CI), hourly checkout alarm (no order for longer than 1.5x the 95th-percentile gap
  of the last 30 days, at least 12h; bell, critical). Frank's choices: Autopilot authorization as decided Dec 23;
  outreach stays drafts that Frank sends; CLAUDE.md stays the learning log; push to main. Merchant feed error alarm
  BLOCKED (no Merchant Center API access yet).
- 2026-12-24 Frank pasted Amazon reviews of the 6-letter name train (4.7 stars, 99 ratings). Buyer themes: ages 1-4,
  birthdays/christenings/Christmas, toy AND shelf decoration, magnets connect cars, letter colors, made in Vermont;
  complaints: wheels came off after months (1), uneven paint (1, Dec 11 2026) -> worth telling Maple Landmark.
  Questions saved in config/shopper_questions_seed.json; paste box on the Autopilot page adds more per product type
  (POST /api/shopper-input keeps questions only, no review text or names; data/shopper_questions_manual.json).
- 2026-12-24 BUILT Merchant Center supplemental feed (Frank: all products, not just the top 32): scripts/
  merchant_qa_feed.py + src/analysis/merchant_qa.py, weekly in Autopilot, served at http://173.255.241.200/feeds/
  merchant_qa.tsv (login-exempt), status + setup on the Autopilot page. question_and_answer from our product data +
  the MAKER's page found by exact item number (Guidecraft, Maple Landmark, CfK; Whitney site returns 403); never
  Amazon/resellers (seller-written, wrong sizes; 4558 lesson). Code gate: numbers must be in the facts; no prices,
  dates, shipping, stock, unprovable claims; maker page with a different size is flagged, not used. popularity_rank
  from 12-month orders. OPEN: Merchant Center item ID = sku or entity_id? (config merchant_feed.id_field, default
  sku, unverified). Frank's point (Dec 24): use what shoppers ASK (e.g. Amazon reviews/questions) to choose the
  questions, never as our reviews. Amazon blocks automated reading, so Governor uses Google 'People also ask' per
  product type (Serper, cached 30 days, data/shopper_questions.json) to pick questions; answers still only from facts.
- 2026-12-24 RESEARCH (SEO + AI search, Dec 2026) vs Governor. Verified: Google ended FAQ rich results May 7 2026
  (Search Central updates) -> rich_results no longer flags FAQPage/HowTo as gaps (visible Q&A still helps AI answers).
  Merchant Center 'conversational attributes' (May 2026; question_and_answer etc., support.google.com/merchants
  answer 17085211) feed Google AI Mode: Governor has none (feed is Amasty, Frank's). ChatGPT: OAI-SearchBot must be
  allowed (it is; robots.txt allows it, AI bots get 200 on /name-trains.html); merchant product feeds are
  approved-partner/waitlist (chatgpt.com/merchants). Third-party mentions (reviews, editorial, marketplaces) drive
  AI citations most; Google rank transfers poorly. llms.txt: not needed per Google. Bing (ChatGPT leans on it): no
  Bing data in Governor, not checked whether Bing indexes us.
- 2026-12-24 MISTAKE: Claude said 'Ads sees only half the orders, fix tracking with Kishan' as fact. Ads conversions (77.5)
  vs ALL Magento orders (148) is not a tracking gap by itself: organic, email, direct and repeat orders never belong in
  Ads. How much is truly missing is NOT checked yet (Google Ads > Goals > Conversions > purchase > Diagnostics), and
  'Kishan' was a guess (tag runs through our server-side GTM). Card now says 'check tracking first' and explains.
  Also Dec 24: GA4 email '+440% users' = tracking back since Dec 11 + ~1,000 fake hits (trafficheap.com 500/500,
  'Kids Furniture & Personalized Gifts - Play Smart' 499/499, no such live page title). Ignore GA4 for decisions.
- 2026-12-23 PROFIT VIEW FIRST RUN (813 orders, 12 months): 32 of 115 products make 80% of profit; no product lost money
  over the year; 126 orders use estimated costs. NAME TRAINS KEEP 18.4% after all costs, card fee and Awin (top 7
  trains), NOT the config's 27% (break-even ROAS 5.43, not 4.17); per order the 5-letter train keeps ~$8 (matches
  Frank's $5-9). Guidecraft items keep ~45% (LED Lightbox: 7 orders, $1,139 profit). Repeat buying: 7.6% of 737
  customers (56), median 36 days to 2nd order, 51 of 56 second orders are another NAME TRAIN. Budget card FIXED: it
  said 'raise 20%' on Name Trains (ROAS 5.25 vs the config break-even 4.17) using Christmas-peak data; now uses the
  measured margin and never suggests a raise on Nov 20-Dec 24 data. Not yet checked: whether Ads conversion value
  includes shipping/tax.
- 2026-12-23 PLAN APPROVED by Frank (doc 'Governor audit and growth plan', claude.ai/artifact/7XGjCB4KymJScqtZRJLndN):
  1 fix tracking + monthly ads budget rule, 2 product Pareto, 3 rug dealer prices (after Jan 15), 4 schools test,
  5 measure repeat buying. Against: ad creative, Meta/Pinterest, broad competitor monitoring, more blog, more agents,
  more pages. BUILT same day (Money This Week sections 6-8, scripts/profit_view.py, src/analysis/profit_view.py,
  weekly in Autopilot): ads budget card (Ads ROAS as a floor vs line break-even, capture = Ads conversions / Magento
  orders; raise / hold / fix tracking first / cut; suggestions only), product profit 12 months with losers, repeat
  rate (customers hashed, never stored as emails). Tracking fix itself = Kishan/tagging server.
- 2026-12-23 MISTAKE: Claude told Frank to have Kishan add product schema (copied from the seocrawl.ai report's generic
  advice, unchecked). Live check: product pages already carry full Product schema (Offer, AggregateRating, 26 Reviews,
  Brand, shipping details, return policy, BreadcrumbList, FAQPage). Also CANCELLED 'Kishan to remove the units-in-stock
  line': Frank keeps it; since the vendor-file-is-the-whole-truth fix (Dec 21) the quantities come from real files
  (no CfK 2000 placeholders), so the line is accurate. Do not raise either again.
- 2026-12-23 AUTOPILOT FIRST RUN (00:05): refresh ok (money report: 37 orders, $2,638.69, $779.46 profit before ads),
  Montessori Mirrors skipped (CMS block), 8 links added on /montessori-toys.html (verified live). Fixes after it: links
  from shopping pages go only to articles about things we sell (it had linked 'Is Montessori Schooling Bad', quotes,
  potty training); Undo on the page marks the change undone and frees the page; content tries up to 4 pages and
  remembers ones that can't take content; Run now also runs the SEO Loop; one run at a time (lock). DISABLED the
  scheduled_checks 'pause Name Trains PMAX-Real' ads alert: its ROAS splits Magento orders by GA4 source (rule: never
  cut ads on GA4); it fired ads=alert on this run. Added weekly AI-visibility check (15 buyer questions from the
  seocrawl.ai report Frank pasted; that report's 22/100 score is its own estimate, not measured).
- 2026-12-23 Frank: he sends drop-ship VENDOR emails himself. dropship_emails.py cron removed (root crontab now only
  past_buyers as www-data). Last orders the job emailed: 2000010390-2000010404 (data/dropship_sent.json); later orders
  are Frank's. Do not re-enable vendor emails. Root crontab cleaned: SEO jobs moved into Autopilot (money_report line
  had an extra '1' and never ran). .env now www-data:www-data 600.
- 2026-12-23 AUTOPILOT BUILT (Frank: Governor should do SEO/AI-search work itself, no approval, learn from mistakes;
  never prices/stock). src/analysis/autopilot.py + web _run_autopilot (daily, inside the auto-review tick, after 6am)
  + page /autopilot (log, per-worker switches, Run now, Undo). Workers: titles = SEO Loop switched to auto (1/day,
  5/week, 28-day verify, auto-revert); content = 1 category intro+FAQ/week, published only if validate() changed
  nothing and no new page; links = 1 category page/day, links to articles/sub-categories only. Shared rule: no page
  changed twice in 21 days. Learning: every change logged in governor_changes.json, graded at 6 weeks, DID NOT WORK
  auto-undone; a kind with factor <0.75 after 5+ grades is paused. Refresh: scheduled_checks + money_report daily,
  product_demand + Click Yield weekly, run by the web app user (ends the root-owned-files problem). Kill switch:
  GOVERNOR_AUTOPILOT=off in .env. Cannot: blog posts (REST refuses), llms.txt/schema in the theme (Kishan).
- 2026-12-23 Click Yield FIXED: data was from Sep 18 (page now warns when >14 days old: Refresh from GSC first);
  /blog/post/ duplicate addresses listed as separate pages and as link sources (even for themselves): merged;
  retitles that drop the page's own words ('Montessori Toys for Independence' -> 'Best Toys for Building
  Independence') no longer suggested, and its Apply-to-Magento button goes with it; quoted queries ('"dog dna star
  stool" puzzle') ignored. Real 1-year-old category URL: /montessori-toys-for-1-year-olds.html (pos 17.5).
- 2026-12-23 Opportunities queue (Setup > Opportunities) FIXED: Est. Value used one 3% purchase rate for every page, so
  blog posts (dance games $152, busy board $71...) ranked like money pages. Blog clicks now valued at 0.3%
  (profit_model.blog_purchase_rate; ESTIMATE from ~5-7 organic purchases/mo vs ~1,000 organic clicks/mo, re-measure in
  Jan from clean GA4 landing data). Takes effect on the next Run Evaluation. 'Rev' column relabeled 'GA4 Rev*'
  (undercounts; name-trains showed $164/28d). AI Est. column dates from July: stale.
- 2026-12-23 Coverage & cadence FIXED (Topic Map tab 3): it scheduled "Write Montessori toys for 1 year old" and "...for
  newborn" as new articles although categories for those searches exist (a post would compete with our own page), and
  listed "one year olds"/"1 year old" and "preschool"/"preschoolers" as separate articles. Now a search an existing page
  already names is shown as "Already covered by your page X" and never scheduled; same-intent searches merge (numbers,
  plurals, newborn=infant). Link-health score for category hubs ignores products (same rule as the interlink plan).
  Reminder: blog visitors rarely buy; money pages first. Content Studio (same list): "newborns" slipped through (plural before synonym, fixed),
  "3 4 year olds" now matches the 3- or 4-year-old category. Old Oct 13 draft "Montessori toys for 1 year old" competes
  with the category: Frank to delete it.
- 2026-12-23 Interlink plan FIXED (Topic Map tab 2): it asked for 634 hand-pasted links, ~300 of them rug products in the
  classroom-rugs description, plus links to discontinued pages, /blog/post/ duplicates and old product URLs that now
  301 to a category (montessori-spellmaster-toy -> name-trains). Now: no category->product or product->category jobs
  (orphan products listed as 'add to its category'), max 8 links per page, redirected/non-200 pages dropped (live
  check, cached 7 days in data/url_status.json, also for Start Here), anchors cut at a comma, teacher rolling stool
  out of step stools.
- 2026-12-23 Topic Map FIXED: families were matched by one shared word (wooden train sets + train rugs + a Spanish
  name book under name trains; book rugs/displays under baby books; 500-piece photo puzzles + coat rack under baby
  gifts; playroom rugs + tables under classroom rugs; dollhouse furniture under kids furniture). Now explicit required
  words per family (topical_authority.FAMILY_RULES / NOT_IN_FAMILY); misfits go to Unclustered instead of feeding
  wrong interlink advice. Name puzzle stools join step stools.
- 2026-12-23 Money This Week SEO grading FIXED: link changes are graded on the page they point to (#1b and #6 were
  graded on the linking page / had none); "newly showing" counts as WORKED only inside the top 20 (#5 at #25.9 was
  WORKED); grades re-run under GRADE_VERSION 2. Learning: prior 3 each side and no ranking effect below 5 grades per
  kind (3 holiday-season grades had halved "products added" and "links"). Awin export is 29 days old: upload a fresh
  one before approving. Profit and ads-vs-orders sections checked: Magento/Ads based, fine.
- 2026-12-23 Governor FILE OWNERSHIP: Discard failed with PermissionError on data/page_drafts/*.json: the web app (systemd
  seo, non-root User) can't write files that root-run jobs created (cron/weekly_drafts, scripts run by hand as root).
  Fix now: sudo chown -R $(systemctl show seo -p User --value): /var/www/seo/data (repeat after root runs). January:
  run cron jobs and manual scripts as the seo user (sudo -u <user>). API errors now return JSON with the real reason
  (was "Unexpected token '<'").
- 2026-12-23 Page Content FIXED: the 'New page Personalized Baby Gifts' draft (Dec 7) would have created /baby-gifts.html
  next to the existing /personalized-baby-gifts.html and listed name trains + coloring books under "Gifts for Ages 3+"
  on a BABY page. Now: a new-page target is redirected to an existing active category whose name/url holds the search
  words; approve refuses to create a page that exists; baby/toddler pages get no 3+ products; AI may describe products
  only by name and price (no invented features like "features the family's name"); Discard button added.
  Kids Chairs FAQ (published Nov 22) checked: heights 10-14in and colors come from product names, OK.
- 2026-12-23 Reddit Helper v4 (Frank reviewing page by page): 7 of 13 open cards were wrong. Fixed: AI must also return
  wants_to_buy (asks WHAT to buy/gift; not how-to, cleaning, age, behavior, teaching, discussions) and code requires it;
  Christmas gift questions Dec 16-25 are rejected (after our shipping cutoff nothing arrives in time); cards expire 4
  days after being found (was 14; older replies get buried). v3 cards hidden.
- 2026-12-23 ROOT CAUSE FIXED (Frank: why did the tool even suggest the toy-chest links?): find_link_sources treated
  "box" as "chest" (a sensory box matched) and one matching sentence was enough. Now the product must be named for
  real (own word or real phrase like toy box/toy chest) and a blog post must be ABOUT it (named in the title or 2+
  times). Category pages exempt. Takes effect when scripts/product_demand.py next rebuilds the plan.
- 2026-12-23 Start Here FIXED: blog link jobs now say "Paste at the very end of the post (HTML view): <p>...</p>"
  (no Find/paste-after, Frank's rule; old saved plans are rewritten on read), cache flush via admin not bin/magento,
  and demand-task dollars read "up to $X/mo if it reaches Google #3" (a ceiling: volume x 10% CTR x conv x price x
  margin), not "worth". Flagged, not changed: toy-chest links from Montessori-activity posts are a weak topical fit.
- 2026-12-23 Grow Sales FIXED (Frank reviews Governor page by page: "my eyes on the site"): every GA4 query now starts
  no earlier than Dec 11 2026 (ga4_client.clean_start, env GA4_CLEAN_FROM; self-expiring after 28 days); funnel pulled
  fresh and shown with its window and a Magento check (GA4 buyers vs Magento orders, same days); stale cookie text and
  peak-season banner after Dec 20 fixed; generic daily tips (weekday pillar, momentum) removed, only the data-backed
  item stays; 'don't force the personalization form' step removed (name trains need the name); out-of-stock/disabled
  products dropped from the Classroom/B2B list. Before: 103 GA4 buyers vs 151 Magento orders.
- 2026-12-23 FIRST REAL Paid Search read (Nov 22-Dec 21): spend $1,041, Magento 151 orders / $10,946 (9.5% of sales,
  $7/order); Ads claims 77 conversions (~half of orders: tracking still undercounts, so Ads ROAS is understated).
  Name Trains PMAX-Real $829, ROAS 5.37 (Ads); Montessori PMAX $200, ROAS 4.0; Carpets _PMAX spent only $11 in 30 days
  on a $10/day budget (barely serving: cause unknown, check in January before the rebuild). All campaigns PMax, so no
  search-term data.
- 2026-12-23 Paid Search page REBUILT on real data (Frank: fix): Google Ads API directly (campaigns 30d, search terms),
  Magento orders (spend per order, tracking-gap warning), Search Console (organic #1-2 overlap, keyword ideas with junk
  filtered). GA4 and the dead Ads-Sheet export removed. src/analysis/paid_live.py, /api/paid-search v2. Read-only.
- 2026-12-22 CfK newsletter: closed Dec 24, 25, Jan 1, inventory Dec 28-29; CfK converted rugs over 96in to 90in
  (7ft 6in) in 2026 (why 4558 8x12 was discontinued). 7ft6x12 = Large freight ~$58 vs 8x12 XL ~$195. New designs NOT on our
  site (Braidful 12 SKUs best seller, Classroom Shapes 9, Tranquil Hills 4, Colorful Rows Nature 14757): Frank said yes,
  on the Jan 5 list (import for approval).
- 2026-12-21 Rug price check PARKED by Frank until after Jan 15 2027 ("least of my worries"). Facts found: Google Shopping
  shows NO Amazon results for CfK rugs (amazon_prices.py matched 0 of 60); other CfK dealers are there and cheaper,
  e.g. 3802: RTR Kids Rugs $365.46 (= 2027 MAP), Gramco $449.99, us $481.95; our floor ~$324.50. Next step when
  resumed: compare all CfK dealers on Google Shopping (item number or brand+design+size), Amazon needs Keepa or similar.
  Rug costs are in config/carpets_costs_2027.json (private repo; Frank may want them removed).
- 2026-12-21 MISTAKE (order 2000010390, rug 4558): three unchecked stock rules stacked up: CfK DISC kept on sale,
  items missing from a file never touched, CfK placeholder qty 2000 imported as real stock and shown on the page as
  "2000 total units currently In Stock". Customer (teacher) asked how; reply offers 3802 8x12 at price paid, 4556 6x9
  + refund of difference, or full refund. DECIDED (Frank): the vendor file is the whole truth: every store product of that vendor not in the file -> qty 0 /
  out of stock (Preview lists them first, warns if >50% missing; catalog cached 12h in data/vendor_catalog.json); Kishan to remove the
  units-in-stock line; SKU 3802: CHECKED, our name 7ft 6in x 12ft is CfK's own 2027 price-sheet size ("8x12" is only the size class; Claude
  wrongly called the name wrong). 4558 was a true 8x12, so 3802 is 6in shorter: tell the customer. Amazon sells 3802 at $459.95 vs our
  $481.95 while the site promises Best Price Guarantee (beat by 10%): check rug prices vs Amazon:
  scripts/amazon_prices.py (Serper Google Shopping, Amazon offer must name the item number; cost floor from
  data/product_margins.json; report only, changes nothing).
- 2026-12-21 Frank's rule: customer emails come from the COMPANY: write "we", sign "Alphabet Trains & Toys" (or "The
  Alphabet Trains & Toys Team"), never "I" or "Frank". Rug pages show "N total units currently In Stock"; CfK's
  placeholder 2000 showed as real stock (customer 2000010390 complained, refunded). Removal of that line goes to Kishan.
- 2026-12-21 Name Train Anniversary AUDIT: cron never installed, PAST_BUYERS_LIVE never set, no log/state files; only
  event in Klaviyo = Dec 2 --test. 120 eligible orders (Nov 25-Dec 21 2025): 58 already past the old 14-day window,
  62 inside it; 16 name 2+ children. FIXED (Frank: send regardless of what ran): every run now catches up unsent
  anniversaries from the last 30 days, ONE event per buyer (all due orders, unique_id anniv-<sorted order numbers>,
  property order_numbers), skipped orders logged with reason, a Klaviyo refusal no longer stops the run (retried next
  day). Activation: Frank can turn on PAST_BUYERS_LIVE=1 + cron now; each run asks Klaviyo (metrics:read, flows:read) whether
  a LIVE flow uses the event and sends nothing until it does (Frank: be independent of Sahil). Check 2000008014 "Felix Ash".
- 2026-12-21 MISTAKE: rug 4558 (8x12) sold Dec 19 but Carpets for Kids had discontinued it. Two Governor rules Claude
  made on its own: CfK class DISC with qty left was KEPT IN STOCK ("sells out naturally"), and SKUs missing from a vendor
  file were never touched. Fixed: DISC -> out of stock (vendor qty shown in note); Preview now lists items that were in
  the vendor's previous file but not this one as "goes OUT of stock" (applied only on Apply). Last CfK file applied
  before the order: Dec 3 (Stock Update history). Customer offered 4556 6x9 (refund difference), 3802 8x12, or refund.
- 2026-12-17 Frank's rule: FLAG questionable data, never mask, cap or remove it. Hot at the maker now: real totals, "Weeks
  selling", warning line when one week holds >=50% of an item's sales (spike) or all of it (ONE-OFF), row colors
  (green push, blue turn on, amber look first, grey leave alone). Flags never change the numbers.
  Frank decided: keep PUSH/TURN ON rows pre-ticked (Dec 17).
- 2026-12-17 MISTAKE: the Hot at the maker weekly cap (25/week) was Claude's own unrequested assumption ("a school
  might buy 30 rugs"), never checked against the vendor files and never told to Frank. When Frank asked WHY, Claude
  changed the feature again instead of answering. Lessons: no hidden rules/limits in a feature unless data shows the
  need, and say so when added; when Frank asks "why", answer the why first, change nothing until he decides.
- 2026-12-17 MISTAKE (Stock Update): Guidecraft started sending its stock file as Excel (.xlsx); Governor treated
  every Excel file as Carpets for Kids, read 93 Guidecraft rows as rugs, matched 0, said "store already matches"
  and counted it as a CfK snapshot for Hot at the maker. Also the hot list capped every drop at 25/week, so many
  Guidecraft items tied at exactly 50 sold / 29.17 per week (meaningless). Fixed: Excel files are told apart by
  their columns (Guidecraft xlsx read as Guidecraft); a file where 0 SKUs match the store is refused and not kept;
  hot-list cache re-reads files (PARSE_VERSION 2) and skips zero-match uploads. Frank asked why a cap at all: it was
  Claude's guess, not data. REMOVED entirely; replaced by "Weeks selling" (e.g. 3 of 5) and verdict ONE-OFF when all
  sales came in one week out of 3+ (a bulk order), so real totals always show.
  Frank must re-upload the Dec 17 Guidecraft file after the deploy. Do not Push the Dec 17 Guidecraft list.
- 2026-12-16 Christmas Express (Maple Landmark, Jill Powlus, Dec 4): "Any order received between the 12/15 cutoff and
  6:00 am EST on 12/21 can ship when ready by 12/22. No specific turn around promises. They should be marked as such so
  they are sent by 12/22." Our setup: optional Christmas Express checkbox (+$35) via Option Extended template on the 9
  name trains (Flat Rate shipping method was tried and turned OFF: it showed for every product); banner links name
  trains + gift certificate; ship UPS 2nd Day Air label (Shippo ~$24; USPS Express $74 too slow), Next Day Air Saver if
  late; email subject "CHRISTMAS EXPRESS: ship by 12/22". Remove the option and banner Sun Dec 20 noon PT.
- 2026-12-13 Reddit Helper v2 still picked a name train for "frail elderly parents" and a story book for a post that
  was SHARING a gift, not asking. Lesson: the AI judge is too eager; gate in CODE. Rules v3: AI must also return
  asking / recipient (child|adult|classroom) / child age; code rejects unless asking, recipient matches the line
  (AUDIENCE: kids lines by age range, rugs/furniture only for classroom), and the title regex no longer counts "gift"
  alone as a question.
- 2026-12-13 MISTAKE: rebuilt Reddit Helper suggested a name train for "a gift a 3 and 6 year old would love but their
  PARENTS would hate" (Google cut the title, post unread, AI guessed) and the reply listed only our products (an ad;
  r/Gifts bans spam); thread was 6 days old with 1.3K comments. Fixed (rules v2): read the post (Reddit JSON, then RSS);
  skip if the question can't be read in full, >3 days old or >150 comments; AI must state what they ACTUALLY want and
  fit only on a direct answer; reply = 3 ideas, ONE ours + two we don't sell (replies naming 2+ of our lines are
  dropped); Governor adds the disclosure line itself. Threads judged under v1 are hidden.
- 2026-12-13 MISTAKE: Merchant reviews feed (Dec 9) read attribute "gtin" (empty) and sent no MPN, so all 446 reviews
  got "Missing or invalid product_id" (Needs review, unlikely to show). Cost Frank ~4 days and a redo. Fixed: feed now
  sends gtin_google, mpn_google and manufacturer, exactly what the Amasty product feed sends, and prints match counts.
  Lesson: anything that must match another feed copies that feed's field mapping first; build in a check Frank sees
  before he uploads, and never call it done until Google shows it accepted AND matched.
- 2026-12-13 Reddit Helper REBUILT (Frank: results were junk, fix it properly): searches all of Reddit with buying-question
  queries per product line (gift ideas 3 year old, keepsake grandchild, classroom rug, step stool...), drops titles that
  are not requests (vents, ratios, news), AI judges each against OFFERS (only true facts) and ONLY fits are shown; non-fits
  remembered in data/reddit_threads.json "rejected" and never shown; threads expire after 14 days; card shows why it
  fits + a UTM link (utm_source=reddit) to add only where the sub allows links. Old junk threads hide automatically.
- 2026-12-13 MISTAKE: Frank said Reddit Helper's threads looked like bullshit; Claude removed the whole feature without
  being asked. Reverted. Lesson: a complaint about results means fix or ask, never remove a feature on my own.
- 2026-12-11 Store root category is "alphabetstore" (ID 175), not Default Category (ID 2). Existing categories incl.
  Name Trains 176, Wooden Train Sets 183 (23 products), Sensory Toys 198, Montessori Toys 191, Wooden Blocks 179.
  Check Wooden Train Sets 183 before the January wooden-trains work.
- 2026-12-11 Migration_Default: 390 products (all simple). Fields only in that set are old-store leftovers (Yoast,
  Creare SEO, social discount, recurring profile, EM theme flags, old Google Shopping flags); none used now.
  Moved all 390 to Default via docs/imports/migration_default_to_default_2026-12-11.csv (Dec 11, error report empty).
  BUT 290 still show in Migration_Default (all disabled, Frank: leave them). A Push on one of those can't set
  governor_trending (not in that set): Push just notes it.
  Amasty feed: added g:custom_label_0 from governor_trending ("trending" or empty). Attribute governor_trending
  created (scope Global) and added to Default.
- 2026-12-11 Hot setup: steps 1-3 done (category 305, attribute, feed line). Step 4 (Google Ads listing group on
  custom label "trending") waits until the first Push, since Google Ads only offers label values products carry.
- 2026-12-11 Hot setup step 1 DONE: category "Trending Now" created, ID 305, url key trending-now, not in menu.
- 2026-12-11 BUILT both (Frank said build both): (1) Hot at the maker card on Stock Update (scripts/hot_products.py,
  src/analysis/vendor_trends.py; Push/Undo; data/hot_pushes.json; needs category trending-now and Yes/No attribute
  governor_trending, feed custom_label_0). (2) Schools page /schools (scripts/schools_mail.py, src/analysis/schools.py):
  CA licensing list via ArcGIS (licensed day care/infant/combined centers, capacity, lat/long), Lob postcards
  (LOB_API_KEY, test_ key safe), SCHOOLS_COUPON (default SCHOOL25, Frank creates it), results by coupon orders.
  Setup: Lob TEST key in .env, Schools preview works (Dec 11). SCHOOL25 coupon created and tested (Dec 11). Test send worked (Lob proof Dec 11); back text overlapped the address area, fixed (text column 2.3in wide, URLs split). Front redone with rug photo, less text; proof approved Dec 11. Next: Lob billing + live key, first live batch early January (Jan 5 reminder covers it). Lob pricing (lob.com/pricing, Dec 11): Developer plan $0/mo, postcards from $0.909/piece incl. print+postage (500 cards ~ $455); Startup $260/mo at $0.649 (not worth it for 500). Governor uses $0.91/card.
- 2026-12-11 Idea 2 (Frank): reach schools. Proposed: target licensed CA child care centers/preschools (owners buy
  fast; free state list, CA Community Care Licensing "Child Care Centers" open data) rather than public districts;
  automated postcards via a print-and-mail API (Governor sends a batch with one button, unique coupon code per
  batch, Governor reports orders with that code). Test 500 cards (Bay Area, larger centers) early January, judge
  after 60 days. Email blast: Frank doubts it; dataset has no emails anyway. Awaiting Frank's go-ahead.
- 2026-12-11 Frank's rule: new features must be FULLY AUTOMATED (one button in Governor does the Magento work, with
  Undo), not instructions to click around. Idea 1 agreed: "Hot at the maker" from weekly vendor stock files
  (data/stock_updates keeps every upload: Whitney since Nov 23, CfK Nov 26, Guidecraft Nov 27) -> Push button:
  enable if off and profitable, move to top of its categories, add to a Trending category, set an ads label
  read by the feed; Undo restores. Needs ~6 weekly uploads per maker for trends (mid/late Jan).
- 2026-12-11 Cubby Hole (Angie) commits to an 8-week window, most ship sooner; holidays are slowest; no 3-day late
  notice, but email them when an order nears its ship date. New leg/plate vendors this year. Site changes: the
  shared "Please Acknowledge" custom option (id 1000024, one template for all CH stools) -> 8 weeks text, and
  shipping_info on 11 CH stools via docs/imports/stool_lead_time_8wk_2026-12-11.csv. Wording (Frank worried about
  9-10 week complaints): "usually ships within 8 weeks; please allow up to 10 weeks".
  PARKED by Frank Dec 11: he does not trust Cubby Hole's 8 weeks ("always longer"); site still says 12+ weeks.
  Neither the option text nor stool_lead_time_8wk file applied. Bring it back up later (e.g. January review).
- 2026-12-11 Blog MX REST does NOT accept content-only post updates ("Post name is required" / "content does not
  contain valid value"); a full save from outside could reset url/status, so Governor must not write blog posts.
  category_boost --apply wrote nothing. The 14 blog->category links were given to Frank to paste at the end of 12
  posts in the admin (Step 2). VERIFIED live Dec 11: all 14 links present. Step 2 done; do not ask again.
- 2026-12-11 DONE by Frank: rug_theme_fix_2026-12-11.csv and rug_category_link_2026-12-11.csv imported, reindexed,
  flushed (Step 1). Do not ask again. category_boost preview reviewed: 17 links, 3 dropped (sensory carpets post ->
  sensory toys; 2 storybook posts -> alphabet rugs); 14 to apply. Frank's rule: go step by step, don't jump ahead.
- 2026-12-11 PLAN to get categories (now #10-15) to page 1: (1) rug link files (classroom rugs: product page was
  winning); (2) scripts/category_boost.py: link the 4 most-seen related blog posts to each category (blog posts get
  most organic clicks); preview/--apply/--undo, backup data/category_boost_backup.json; (3) Dec 22 grading of the
  Nov 10 title changes decides whether titles get redone; (4) Jan: outside links (school/teacher pages) to the
  size guide and classroom rugs. Measure each category with category_signal.py / query_pages.py after 4-6 weeks.
- 2026-12-11 CHECKED (category_signal.py, 16 weeks GSC): only CLASSROOM RUGS has a product page beating the category.
  Sensory toys (#13.7), Montessori toys (#14.6, 8,595 impr), alphabet rugs (#14.6), playroom carpets (#10.3) and
  Montessori mirrors (#10.3) are ranked by their CATEGORY. MISTAKE: Claude read catalog_keywords' "page" column as
  the ranking page; it is only the product the search was matched to. Lesson: the ranking page comes from Search
  Console (query_pages / category_signal), never from product_demand output. Wooden blocks: ~22 impressions in
  16 weeks for "wooden blocks" (not really ranking); 57-product link file built (data/category_links_2026-12-10.csv),
  weak evidence, harmless. Kids chairs: no impressions at all.
- 2026-12-11 Built scripts/category_signal.py: per category, Search Console shows whether the category or a product
  page wins its broad searches; builds data/category_links_<date>.csv only where a product wins (keeps each
  product's own attribute set; rugs start from rug_category_link file). Categories that exist: sensory-toys,
  montessori-toys, alphabet-themed-carpets, playroom-carpets, kids-chairs, wooden-blocks, montessori-mirrors,
  classroom-rugs. No category yet for sensory tables or nursery rugs.
- 2026-12-11 CHECKED (query_pages.py): for "classroom rugs"/"classroom rug"/"classroom carpet" Google ranks ONE
  product page, /rainbow-seating-rug-8x13.html (pos ~14-22, 2,000+ impr), and /classroom-rugs.html sits at #37-41.
  The Nov 10 retitle of that product did not move the signal to the category. Category already has lots of
  content (not the gap). Fix: docs/imports/rug_category_link_2026-12-11.csv adds "Browse our full collection of
  classroom rugs" (link to /classroom-rugs.html) to all 723 rug descriptions (incl. the 15 theme fixes; 74005
  untouched). Measure with query_pages.py in 4-6 weeks: category should replace the product for these searches.
- 2026-12-11 Whole-catalog keyword run (product_demand.py + catalog_keywords.py). Biggest real opportunity:
  CLASSROOM RUGS cluster ("classroom rugs", "rug for classroom", "carpet for classroom"... one Google group,
  14,800/mo): we rank #2-#33 with RANDOM rug product pages, not /classroom-rugs.html; page-1 rivals are weak
  (sensoryedge.com ~722 linking sites). Next: playroom/kids rugs (playroom carpets 6,600 #5; kids rug, nursery
  rug 14,800 not ranking), sensory toys 40,500 #12 (rivals: autism/sensory specialty shops), sensory tables 9,900
  and kids chairs 27,100 not ranking. Low value: personalized books, dollhouses, storage, stool searches.
  Tool noise: medical "infant stool" searches and a " car" grouping bug (carpet -> trains); fixed in script.
- 2026-12-11 Cookie banner removed (verified live): consent defaults granted, banner hidden, Klaviyo loads for all,
  opt-out via "Your Privacy Choices". GA4/Ads/Klaviyo data usable again from Dec 11; Oct 26-Dec 10 stays unreliable.
- 2026-12-11 MISTAKE: 15 rugs tagged "Solid Colors" were patterned (12 Tranquil Trees, Comforting Circles, 3
  Wipe & Dry/Stand & Wait mats): theme came from product names, which lacked the pattern. Fixed in
  docs/imports/rug_theme_fix_2026-12-11.csv (theme + description). Lesson: check rug themes against the CfK
  price-sheet title, not our product name. Merchant feed: Size was missing, color line duplicated.
  Fixed Dec 11: Amasty Google feed now sends g:size = rug_dimensions; removed the rug_color color line (same as color).
- 2026-12-11 Search Console Security issues and Manual actions: both "No issues detected" (after the Sep 8 hack).
- 2026-12-11 Frank's rule: when changing a page or block, give the COMPLETE content to paste (whole description),
  never "find X and replace it". Category descriptions: edit at store view alphabettrains (it has its own copy).
  Stool category now has the Hollow Woodworks "Need it sooner" banner (3-4 weeks, Rush under 7 business days).
  Rush Delivery costs about $75 extra (Frank); say so wherever rush is promoted.
- 2026-12-11 Stools: Cubby Hole (CH-*, best seller Heirloom CH-001-1NSS $76.99, themed ~$88) is unreliable on
  lead times (Frank), hence "12+ weeks". Hollow Woodworks (HW-*) has no lead-time problem but is expensive:
  ours $144-214 vs their own retail $135-250 (puzzlestools.com), so little room to cut. Buyers want the ~$80
  Cubby Hole stool. Use HW as the "ships fast" premium choice, not a replacement.
- 2026-12-11 CHECKED, hypothesis false: name train product pages do NOT compete with /name-trains.html (it gets
  ~95% of impressions for name train searches; query_pages.py). The category is climbing since the Nov 10 title
  change: "name train" pos 10.2 (Aug) -> 5.8 (Nov 30); "name trains" 9.4 -> 6.0; "wooden name train" 10.8 -> 7.1.
  Lesson: a single Serper snapshot (serp_gap "not top 10") is not a ranking; use Search Console averages.
  Do not touch name-trains.html during the peak; graded Dec 22. Name puzzle page already has more content
  than page-1 rivals and is rising (13.8 -> 8.7): no new content, let it run.
- 2026-12-11 Money This Week now shows monthly Google Ads spend vs Magento orders/sales (13 months) and a
  tracking alarm (bell) when Ads counts <15% of orders or GA4 Google visits <40% of Search Console clicks.
  GA4 weekly ads net moved into a collapsed "unreliable" section. money_report.py should run daily.
- 2026-12-10 Ads for Dec 11-20: Name Trains PMAX-Real $40/day, Montessori Toys PMAX $10, Carpets _PMAX $10.
  Check Dec 16: Magento orders Dec 11-15 vs Dec 4-8. January: fix tracking, then one PMax with name trains +
  best products at ~$1,000-1,500/mo, judged monthly by Magento orders vs spend.
- 2026-12-10 MISTAKE: Claude advised pausing Montessori PMAX (Dec 7) and cutting ads on GA4 "ads net" while
  tracking was broken. Lesson: never cut ads on GA4 data; check ads_history.py + Magento orders first.
- 2026-12-10 MISTAKE: Claude claimed page-1 sites for "montessori toys" were giants (Amazon, Lovevery, Target)
  and later "Montessori specialists" without checking. Both false (serp_gap.py: mostly general toy stores).
  Links and word count do not explain our rankings. Lesson: check before explaining.
- 2026-12-10 Grow Sales no longer headlines page leaks under $150/month (sales_engine MIN_LEAK_DOLLARS).
- 2026-12-09 Google product reviews feed uploaded: 446 reviews accepted (scripts/magento/reviews_feed.php);
  re-run and re-upload every couple of months.
- 2026-12-06 Coupons: all 70 coupon rules set to Discard subsequent rules = Yes; Toys4UNLV and Toys10-FLDOE
  exclude Name Trains (category 176). University codes kept for .edu links.

## Magento imports (learned)
- Text-field attributes: a plain column (e.g. `sku,rug_dimensions`) imports "successfully" but saves
  nothing on this store. Use `sku,additional_attributes` with `code=value` instead (works, Dec 4 2026).
  Dropdown/multiselect attributes as plain columns do work.
- Never ask Frank to open import CSVs in Excel/Numbers before uploading (decimal SKUs like 5146.8010
  display as 5146.801).
