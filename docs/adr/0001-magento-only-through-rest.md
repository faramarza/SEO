# 0001 Governor talks to Magento only through the REST API
Status: accepted (Nov 2026)
Context: Magento (staging.alphabet-trains.com) is the live store; code and templates there belong to the developer (Kishan).
Decision: Governor reads and writes the store only through the REST API, never files or the database. Blog posts are not
written at all (Blog MX REST refuses content-only updates; a full save could reset url or status).
Consequences: features that need theme or file changes go to Kishan as requests. Every Governor write keeps the original for Undo.
