# 0006 Releases go through scripts/deploy.sh
Status: accepted (Dec 24 2026)
Decision: Claude pushes to main; GitHub runs the tests on every push; Frank deploys with scripts/deploy.sh, which refuses on
local server edits, runs the tests, restarts, checks the app answers and rolls back to the previous commit by itself on
any failure. Results are labelled PASS, FAIL, BLOCKED or NOT TESTED; live integrations are NOT TESTED unless checked live.
Consequences: a change is done only when its acceptance checks PASS on Governor, not when unit tests pass locally.
