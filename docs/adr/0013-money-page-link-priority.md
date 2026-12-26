# 0013 Money pages get internal links first; Agentic Commerce shows only real problems

Date: 2026-12-26. Status: accepted (Frank: "Do both").

## Money-page link priority
Frank's lever is moving money pages from positions 7-12 into the top 3 (CLAUDE.md). A "weak money page" is a
category page at Google position 6.5-15 with 500+ impressions in 28 days and fewer than 30 internal links
(src/analysis/money_links.py; e.g. /montessori-mirrors.html #10.3 with 6 links vs /name-trains.html with 146).
- The Autopilot's daily link step takes Topic Map jobs that link to a weak money page first (pick_link_job's
  filters, 8 links per page, one page a day, Undo and grading unchanged). A money page that got links in the last
  21 days gets no new links from anywhere until the window passes, so grades stay readable.
- Topic Map links from blog posts to weak money pages become paste jobs (Autopilot page card, Pasted/Skip);
  they expire when the page is no longer weak. Governor never writes blog posts.
- Outreach drafts go first to link prospects whose suggested target is a weak money page.
- A missing or over-35-day-old Search Console evaluation is logged as a failure and changes nothing.

## Agentic Commerce
Price compared as the customer pays it (active Magento special price; Google feed sale_price when active and
lower); no GTIN demanded for personalized items (name/initials evidence, not "any option"); missing attributes
shown as one line per field; only real store-vs-feed/page mismatches are rows.

## Review
Independent review: 11 findings on the first version (none an unsafe write); all fixed; re-review: deploy.
Live Magento, feed and Autopilot runs NOT TESTED until after deploy.
