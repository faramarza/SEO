# 0010 Autopilot report and self-feeding (2026-12-25, Frank asked)

Report (Autopilot page, /api/autopilot/report): actions, failures, store changes and their graded outcomes for
today / 7 days / 30 days / all, a 12-week trend, jobs needing attention, and an improvement list. Search Console
outcomes only; no dollar figure per change (too few orders to attribute one change).
Self-feeding stays inside ADR 0005: Governor may (1) avoid a page after two of its changes were graded DID NOT WORK,
(2) ring the bell once when a step fails three runs in a row, (3) post a weekly summary, (4) list what it cannot fix
(repeated skip/fail reasons, paused kinds, blocked inputs) for Frank and the next Claude session. It never widens
what it may change, never edits its own rules or code, and every self-adjustment is logged and visible.
