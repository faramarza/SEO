# 0004 No automated communication about orders or money
Status: accepted (Dec 23 2026)
Decision: Governor never sends anything about orders, order numbers, refunds or money to vendors or customers.
dropship_emails.py and past_buyers.py refuse to run without a terminal. Outreach to businesses (links, promotion) is drafted
by Governor and sent by Frank from his own email after review.
Consequences: no cron job may send email; a new sender needs a new record.
