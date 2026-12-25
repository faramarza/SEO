#!/usr/bin/env bash
# Governor release gate (engineering standard, adopted Dec 24 2026). Run on Governor as root:
#     /var/www/seo/scripts/deploy.sh
# 1 refuses if the server copy has local edits, 2 pulls main, 3 installs requirements, 4 runs the tests,
# 5 restarts, 6 checks the app answers, 7 on any failure goes back to the previous version by itself.
# Every step prints PASS / FAIL; the last line says DEPLOYED, ROLLED BACK or STOPPED.
set -u
APP=/var/www/seo
cd "$APP" || { echo "FAIL: $APP not found"; exit 1; }
U=$(systemctl show seo -p User --value); U=${U:-www-data}

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "FAIL: the server copy has local changes (git status). Nothing done."; echo "STOPPED"; exit 1
fi
PREV=$(git rev-parse HEAD)
git pull -q --ff-only origin main || { echo "FAIL: git pull"; echo "STOPPED"; exit 1; }
NEW=$(git rev-parse HEAD)
if [ "$PREV" = "$NEW" ]; then echo "PASS: already up to date ($NEW)"; fi
echo "PASS: code $PREV -> $NEW"

rollback() {
  echo "FAIL: $1"
  git reset -q --hard "$PREV"
  venv/bin/pip install -q -r requirements.txt >/dev/null 2>&1
  systemctl restart seo
  chown -R "$U": "$APP/data"
  echo "ROLLED BACK to $PREV"
  exit 1
}

venv/bin/pip install -q -r requirements.txt pytest >/dev/null 2>&1 || rollback "pip install"
echo "PASS: requirements"
# Tests run in an isolated copy of the committed code: no .env keys, no live data folder, so a test can never touch
# Magento, Google, Klaviyo or Governor's own data (Dec 24 2026: the first run used the live folder).
TESTDIR=$(mktemp -d /tmp/governor_test.XXXX)
git archive HEAD | tar -x -C "$TESTDIR"
chown -R "$U": "$TESTDIR"
( cd "$TESTDIR" && runuser -u "$U" -- env -i PATH=/usr/bin:/bin HOME="$TESTDIR" \
    "$APP/venv/bin/python" -m pytest -q -p no:cacheprovider ) >/tmp/governor_tests.log 2>&1 \
  || { tail -15 /tmp/governor_tests.log; rm -rf "$TESTDIR"; rollback "tests (full log: /tmp/governor_tests.log)"; }
rm -rf "$TESTDIR"
if grep -q " skipped" /tmp/governor_tests.log; then echo "NOT TESTED: $(grep -o '[0-9]* skipped' /tmp/governor_tests.log) (see log)"; fi
echo "PASS: tests ($(tail -1 /tmp/governor_tests.log))"

chown -R "$U": "$APP/data"
systemctl restart seo
sleep 6
for path in /login /feeds/merchant_qa.tsv /health; do
  code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:8080$path")
  [ "$code" = "200" ] || rollback "smoke check $path answered $code"
  echo "PASS: $path answers 200"
done
if journalctl -u seo --since "-20s" --no-pager | grep -q "Traceback"; then
  journalctl -u seo --since "-20s" --no-pager | grep -A8 "Traceback" | head -20
  rollback "error in the app log after restart"
fi
echo "PASS: no errors in the app log"
echo "DEPLOYED $NEW (to undo: git -C $APP reset --hard $PREV && systemctl restart seo)"
