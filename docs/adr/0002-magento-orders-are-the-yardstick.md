# 0002 Sales and profit come from Magento orders and the Google Ads API, never GA4
Status: accepted (Dec 10 2026)
Context: GA4 and Ads conversion tracking broke four times in 2026; GA4 was unusable Oct 26 to Dec 10 and still undercounts.
Decision: decisions about money (ads budgets, profit, product performance) use Magento orders and costs plus the Ads API.
GA4 may describe on-site behaviour only, always with its window and a Magento cross-check shown.
Consequences: profit_view, money_report and the ads budget card never read GA4; pages built on GA4 are labelled unreliable.
