# 0007 Data-health gate on money advice (Dec 24 2026, Frank approved)

Every money recommendation depends on named inputs (src/analysis/data_health.py): Google Ads purchase tracking
(scripts/ads_tracking_check.py, weekly), Awin export age, measured margins and their estimated-cost share, money report
age. GA4 is listed but never used for money decisions (ADR 0002).
An input that FAILS blocks the advice that depends on it ("can't advise" plus the reason; the suggestion it would have
made is shown for reference). An input that WARNS keeps the advice, marked low confidence with the reason.
Google Ads does not report order numbers through its API, so tracking is checked by: purchase actions (count, counting,
fixed values), daily Ads purchases vs Magento orders (more = double counting), which order total Ads' value matches
(estimate), and GA4 order-number coverage of the purchase tag (evidence about the tag, not proof about Ads).
Consequences: new money advice must declare its inputs in data_health and go through the gate.
