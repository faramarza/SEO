# 0008 Cross-checks, graded money advice, spend tests, blind spots (Dec 24 2026, Frank approved steps 4-7)

4. Cross-checks (src/analysis/cross_checks.py): a "raise" on the ads card is held when fewer than 70% of the line's
   top 10 products (by 12-month profit) are enabled and in stock, or the line has a known long lead time
   (config cross_checks.long_lead). The SEO Loop skips product pages that are off or out of stock. One ranked list of
   open decisions (/api/decisions, top of Money This Week): dollar items first.
5. Advice grades (src/analysis/advice_grades.py): every weekly ads-card row is logged; 28 days later Governor reads
   what Frank did from the campaign budget (+-10%) and grades line profit minus campaign spend, 28 days after vs
   before. Windows touching Nov 20-Jan 4 are shown, not counted.
6. Spend tests (src/analysis/spend_test.py): 14 days baseline, 14 days at the new budget, with baseline and test both
   outside Nov 20-Jan 4 (earliest test start Jan 19). Frank changes the budget; Governor confirms it from the Ads API and judges (orders change
   with a simple Poisson z test, profit after ad spend). Governor never changes budgets (ADR 0005).
7. Merchant Center (scripts/merchant_status.py, Merchant API) and Bing Webmaster (scripts/bing_check.py): read-only,
   weekly, BLOCKED until Frank connects them; shown in data health, bell on refused products.
