"""
Agentic Organic Growth Governor — Web Dashboard

Flask application providing operator interface per doctrine:
- Dashboard with organic KPIs and governor posture
- Ranked Opportunity Queue
- Task Board (Proposed → Approved → Implemented → Measured → Closed)
- Learning & Memory view
- Tracking Integrity view
- Admin settings
"""

import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from flask import (Flask, render_template, jsonify, request, Response,
                   stream_with_context, session, redirect, url_for)

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.ledger.action_ledger import ActionLedger, ActionStatus, ActionOutcome, evaluation_window_for
from src.data_sources.gsc_client import GSCClient
from src.data_sources.ga4_client import GA4Client
from src.data_sources.google_ads_client import GoogleAdsClient
from src.data_sources.moz_client import MozClient
from src.data_sources import serp_client
from src.data_sources.crux_client import CrUXClient
from src.data_sources import ai_visibility
from src.data_sources import content_manager


app = Flask(__name__,
            template_folder='templates',
            static_folder='static')

# Load config
CONFIG_PATH = Path(__file__).parent.parent / "config" / "defaults.json"
DATA_PATH = Path(__file__).parent.parent / "data"


def _load_dotenv():
    """Minimal .env loader (no dependency): read KEY=VALUE lines from the project
    root .env into the environment WITHOUT overwriting vars already set (so a
    systemd EnvironmentFile still wins). Lets secrets like GOVERNOR_PASSWORD live
    in .env as requested."""
    env_path = Path(__file__).parent.parent / ".env"
    if not env_path.exists():
        print(f"[ENV] No .env found at {env_path} — relying on the process environment.",
              flush=True)
        return
    loaded = 0
    shadowed = []
    try:
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if not key:
                continue
            if key in os.environ:
                # A pre-existing env var wins (so a systemd EnvironmentFile can
                # override). But silently skipping a DIFFERENT value is a footgun:
                # a stale MAGENTO_TOKEN exported in the shell/service masks .env and
                # looks like an auth bug. Make it LOUD so it's never a silent mystery.
                if os.environ[key] != val:
                    shadowed.append(key)
                continue
            os.environ[key] = val
            loaded += 1
    except OSError as e:
        print(f"[ENV] Could not read {env_path}: {e}", flush=True)
        return
    print(f"[ENV] Loaded {loaded} var(s) from {env_path}", flush=True)
    if shadowed:
        print("[ENV] WARNING: these .env keys were IGNORED because a DIFFERENT value "
              "is already set in the process environment (that value wins, not .env): "
              + ", ".join(sorted(shadowed)) + ". If one looks stale, unset it in the "
              "service unit / shell (e.g. `unset MAGENTO_TOKEN`) so .env takes effect.",
              flush=True)


_load_dotenv()

# ── Authentication ──────────────────────────────────────────────────────
# Single-admin gate. Username is fixed to the configured value; the password is
# read from the environment (.env), never hardcoded. Session-cookie based.
import secrets as _secrets  # noqa: E402

AUTH_USERNAME = os.environ.get("GOVERNOR_USERNAME", "AlphabetAdmin")
AUTH_PASSWORD = os.environ.get("GOVERNOR_PASSWORD", "")


def _resolve_secret_key():
    """A session secret STABLE across all gunicorn workers and restarts — else
    sessions signed by one worker fail on another and users get logged out at
    random. Prefer the env var; otherwise persist one shared file (race-safe)."""
    env = os.environ.get("GOVERNOR_SECRET_KEY")
    if env:
        return env
    key_file = DATA_PATH / ".secret_key"
    try:
        DATA_PATH.mkdir(parents=True, exist_ok=True)
        k = _secrets.token_hex(32)
        fd = os.open(str(key_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.write(fd, k.encode())
        os.close(fd)
        return k
    except FileExistsError:
        try:
            return key_file.read_text().strip() or _secrets.token_hex(32)
        except OSError:
            return _secrets.token_hex(32)
    except OSError:
        return _secrets.token_hex(32)


app.secret_key = _resolve_secret_key()
# Per-process token so the in-process background scheduler can call endpoints
# through the auth gate. Not exposed to clients.
_INTERNAL_TOKEN = _secrets.token_hex(24)
if not AUTH_PASSWORD:
    print("[AUTH] WARNING: GOVERNOR_PASSWORD is not set — the login gate is "
          "DISABLED and the tool is OPEN. Set GOVERNOR_PASSWORD in .env to secure it.",
          flush=True)
else:
    print(f"[AUTH] Login gate ENABLED (user={AUTH_USERNAME}, "
          f"password {len(AUTH_PASSWORD)} chars).", flush=True)

# Paths reachable without a login (the login form itself, its POST, static assets,
# and the lightweight job-status poll used before some pages authenticate).
_AUTH_EXEMPT_PREFIXES = ("/login", "/logout", "/static/", "/favicon", "/feeds/",   # feeds: public product Q&A
                         "/health")   # job ages only, read by the outside watchdog (no business data)


@app.before_request
def _require_login():
    if not AUTH_PASSWORD:
        return  # auth disabled (no password configured) — warned at startup
    p = request.path or "/"
    if any(p.startswith(pre) for pre in _AUTH_EXEMPT_PREFIXES):
        return
    # Allow the in-process scheduler's own calls (same process only).
    if request.headers.get("X-Internal-Token") == _INTERNAL_TOKEN:
        return
    if session.get("authed"):
        return
    # Unauthenticated: JSON 401 for API/XHR, login redirect for pages.
    wants_json = (p.startswith("/api/")
                  or "application/json" in (request.headers.get("Accept") or "")
                  or request.headers.get("X-Requested-With") == "XMLHttpRequest")
    if wants_json:
        return jsonify({"error": "authentication required", "login": "/login"}), 401
    return redirect(url_for("login", next=p))


@app.errorhandler(Exception)
def _api_error_as_json(e):
    """Dec 23 2026: a server error on an /api/ call came back as an HTML page, which the browser showed as
    "Unexpected token '<' ... is not valid JSON". API calls now get the real reason as JSON."""
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException):
        if (request.path or "").startswith("/api/"):
            return jsonify({"error": f"{e.code} {e.name}: {e.description}"}), e.code
        return e
    app.logger.exception("Unhandled error on %s", request.path)
    if (request.path or "").startswith("/api/"):
        hint = ""
        if isinstance(e, PermissionError):
            hint = (" The web app is not allowed to change a file written by root. On Governor run: "
                    "sudo chown -R $(systemctl show seo -p User --value): /var/www/seo/data")
        return jsonify({"error": f"{type(e).__name__}: {e}.{hint}"}), 500
    raise e


@app.after_request
def _no_cache_html(resp):
    """Pages carry their JS inline, so a cached page runs STALE code against new
    APIs after every deploy (empty draft modals, missing tracked states, absent
    tabs — each cost a debugging round). no-cache forces revalidation on every
    load: after a restart the next page load is always current, no hard-refresh
    ritual. Static assets are untouched."""
    if resp.content_type and resp.content_type.startswith("text/html"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.context_processor
def _static_version():
    """Cache-bust static assets by file mtime — without this, browsers
    heuristically cache style.css and CSS fixes don't show until the cache
    expires on its own."""
    def static_url(filename):
        path = os.path.join(app.static_folder or "", filename)
        try:
            v = int(os.path.getmtime(path))
        except OSError:
            v = 0
        return url_for("static", filename=filename) + f"?v={v}"
    return {"static_url": static_url}


@app.route("/login", methods=["GET", "POST"])
def login():
    if not AUTH_PASSWORD:
        return redirect("/")
    error = None
    if request.method == "POST":
        user = (request.form.get("username") or "").strip()
        pw = request.form.get("password") or ""
        # Constant-time comparison to avoid timing leaks.
        ok = (_secrets.compare_digest(user, AUTH_USERNAME)
              and _secrets.compare_digest(pw, AUTH_PASSWORD))
        if ok:
            session["authed"] = True
            session.permanent = True
            nxt = request.args.get("next") or "/"
            # Only allow same-site relative paths. A bare "/path" is fine, but
            # "//evil.com" and "/\evil.com" start with "/" yet browsers resolve
            # them to an external host (protocol-relative) — reject those so the
            # post-login redirect can't be turned into an open redirect.
            if not nxt.startswith("/") or nxt.startswith("//") or nxt.startswith("/\\"):
                nxt = "/"
            return redirect(nxt)
        error = "Incorrect username or password."
    return render_template("login.html", error=error), (401 if error else 200)


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

# Global state for background jobs — synced to a JSON file so all gunicorn
# workers can read the current state via /api/job-status.
JOB_STATE_PATH = DATA_PATH / "job_state.json"
from src.analysis.shared_job import SharedJob  # noqa: E402  (job status every worker can see, Dec 26 2026)

# In-process cache for the (expensive) /api/opportunities payload. Keyed on the
# mtimes of every file the endpoint reads, so it's invalidated automatically
# when an evaluation, ledger change, or sitemap import touches any of them.
_OPP_CACHE = {"key": None, "payload": None}


def _opportunities_cache_key():
    """Composite mtime signature of all files /api/opportunities depends on."""
    paths = [
        DATA_PATH / "latest_evaluation.json",
        DATA_PATH / "ai_recommendations.json",
        DATA_PATH / "sitemap_types.json",
        DATA_PATH / "serp_cache.json",
        DATA_PATH / "action_ledger.json",
    ]
    sig = []
    for p in paths:
        try:
            sig.append((p.name, p.stat().st_mtime_ns))
        except OSError:
            sig.append((p.name, None))
    return tuple(sig)


class _SyncDict(dict):
    """Dict that auto-syncs to a JSON file on every write.

    Unlike the old proxy class, reads use standard dict (in-memory) so the
    worker running the job always sees its own updates. Only the status
    endpoint reads from the file for cross-worker visibility.
    """

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self._sync()

    def update(self, __m=(), **kwargs):
        super().update(__m, **kwargs)
        self._sync()

    def _sync(self):
        try:
            tmp = JOB_STATE_PATH.with_suffix(".tmp")
            with open(tmp, "w") as f:
                json.dump(dict(self), f)
            tmp.replace(JOB_STATE_PATH)
        except OSError:
            pass


job_state = _SyncDict(
    running=False,
    type=None,
    progress=0,
    total=0,
    message="",
    error=None,
)


NOTIFICATIONS_PATH = DATA_PATH / "notifications.json"
SCHEDULER_CHECK_INTERVAL = 3600  # 1 hour
SERP_COLLECT_INTERVAL = int(os.environ.get("SERP_COLLECT_INTERVAL", "3600"))  # seconds between collection passes
# Only build SERP coverage for the top-N pages by value. A small store doesn't need
# live SERPs on its entire long tail; bounding the query universe (top N pages ×
# queries-per-page) keeps Serper spend low and leaves headroom for on-demand features.
SERP_COLLECT_MAX_PAGES = int(os.environ.get("SERP_COLLECT_MAX_PAGES", "100"))
SERP_COLLECT_QUERIES_PER_PAGE = int(os.environ.get("SERP_COLLECT_QUERIES_PER_PAGE", "3"))


def _load_notifications():
    if NOTIFICATIONS_PATH.exists():
        with open(NOTIFICATIONS_PATH) as f:
            return json.load(f)
    return []


def _save_notification(notification):
    """Append a notification and keep the last 100."""
    notes = _load_notifications()
    notification.setdefault("timestamp", datetime.now().astimezone().isoformat(timespec="seconds"))
    notification.setdefault("read", False)
    notes.insert(0, notification)
    notes = notes[:100]
    NOTIFICATIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(NOTIFICATIONS_PATH, "w") as f:
        json.dump(notes, f, indent=2)
        f.write("\n")


def _run_scheduled_measurement():
    """Background thread: periodically auto-measure tasks past their evaluation window."""
    while True:
        time.sleep(SCHEDULER_CHECK_INTERVAL)
        try:
            with app.app_context():
                config = load_config()
                ledger = ActionLedger()
                pending = ledger.get_pending_evaluations()
                if not pending:
                    continue

                for action in pending:
                    result = _auto_measure_action(action, config)
                    if result is None:
                        continue

                    outcome_str = result["outcome"]
                    outcome = ActionOutcome(outcome_str)
                    variants = _get_variants(action)
                    has_next_variant = variants and action.active_variant_index < len(variants) - 1

                    short_url = action.url.replace("https://", "").replace("http://", "")

                    if outcome_str in ("negative", "neutral") and has_next_variant:
                        action.variant_outcomes.append({
                            "variant_index": action.active_variant_index,
                            "outcome": outcome_str,
                            "metrics": result.get("metrics"),
                            "notes": result.get("notes", ""),
                        })
                        action.active_variant_index += 1
                        action.baseline_metrics = None
                        action.implemented_at = None
                        ledger.update_action(action)
                        next_v = variants[action.active_variant_index]
                        _save_notification({
                            "type": "variant_advance",
                            "severity": "warning",
                            "action_id": action.action_id,
                            "url": action.url,
                            "message": f"Variant {action.active_variant_index} of '{action.action_type}' on {short_url} didn't improve. Deploy Variant {action.active_variant_index + 1}: {next_v.get('title', '')}",
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "read": False,
                        })
                    else:
                        notes = result.get("notes", "")
                        if outcome_str == "positive" and variants:
                            notes = f"Variant {action.active_variant_index + 1} succeeded. " + notes
                        elif variants and not has_next_variant and outcome_str != "positive":
                            notes = f"All {len(variants)} variants tested, none improved. " + notes
                        if variants:
                            action.variant_outcomes.append({
                                "variant_index": action.active_variant_index,
                                "outcome": outcome_str,
                                "metrics": result.get("metrics"),
                                "notes": result.get("notes", ""),
                            })
                            ledger.update_action(action)
                        ledger.record_outcome(
                            action_id=action.action_id,
                            outcome=outcome,
                            outcome_metrics=result.get("metrics"),
                            notes=notes,
                        )
                        severity = "success" if outcome_str == "positive" else "info" if outcome_str == "neutral" else "error"
                        _save_notification({
                            "type": "measurement_complete",
                            "severity": severity,
                            "action_id": action.action_id,
                            "url": action.url,
                            "outcome": outcome_str,
                            "message": f"'{action.action_type}' on {short_url} measured as {outcome_str.upper()}. {notes}",
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "read": False,
                        })
        except Exception as e:
            print(f"[Scheduler] Error in auto-measure: {e}")


def _claim_serp_collection():
    """Claim the current SERP-collection window across gunicorn workers. Every
    worker runs its own scheduler thread, so without this each worker would race
    to fetch the same queries — N workers × the same query = N× Serper spend
    (the per-query cache only dedups AFTER the first fetch lands, so the startup
    race still multiplied cost). Buckets time into SERP_COLLECT_INTERVAL windows;
    the first worker to create the bucket marker collects, the rest skip. Race-
    free via O_EXCL, matching the auto-eval/auto-review claim pattern."""
    from datetime import datetime
    try:
        DATA_PATH.mkdir(parents=True, exist_ok=True)
        window = max(1, SERP_COLLECT_INTERVAL)
        bucket = int(datetime.now().timestamp() // window)
        marker = DATA_PATH / f".serpcollect_{bucket}"
        fd = os.open(str(marker), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        os.close(fd)
        for old in DATA_PATH.glob(".serpcollect_*"):
            if old.name != marker.name:
                try:
                    old.unlink()
                except OSError:
                    pass
        return True
    except FileExistsError:
        return False
    except OSError:
        return False


def _run_serp_collector():
    """Background thread: collect SERP data for top opportunities, respecting daily quota.
    Only runs when SERP_AUTO_COLLECT=true is set in environment. Deduped across
    gunicorn workers via a per-window marker so only one worker collects per pass.
    """
    if os.environ.get("SERP_AUTO_COLLECT", "").lower() not in ("true", "1", "yes"):
        print("[SERP Collector] Auto-collection disabled. Set SERP_AUTO_COLLECT=true in .env to enable.")
        return
    time.sleep(30)  # Wait for app to be fully ready
    while True:
        try:
            # Only one worker collects per window — the rest skip this pass.
            if not _claim_serp_collection():
                time.sleep(SERP_COLLECT_INTERVAL)
                continue

            remaining = serp_client.get_remaining_quota()
            if remaining <= 0:
                time.sleep(SERP_COLLECT_INTERVAL)
                continue

            eval_path = DATA_PATH / "latest_evaluation.json"
            if not eval_path.exists():
                time.sleep(SERP_COLLECT_INTERVAL)
                continue

            with open(eval_path) as f:
                eval_data = json.load(f)

            results = eval_data.get("results", [])
            # Sort by expected_value descending — prioritize highest-value pages
            results.sort(key=lambda r: r.get("expected_value", 0), reverse=True)

            queries_fetched = 0
            for opp in results[:SERP_COLLECT_MAX_PAGES]:
                if remaining <= 0:
                    break
                top_queries = opp.get("top_queries", [])
                for q in top_queries[:SERP_COLLECT_QUERIES_PER_PAGE]:  # top queries per opportunity (env-tunable)
                    query_text = q.get("query", "")
                    if not query_text:
                        continue
                    # Skip if already cached (< 7 days)
                    cached = serp_client.get_cached_serp(query_text)
                    if cached:
                        continue
                    result = serp_client.fetch_serp(query_text)
                    if result:
                        queries_fetched += 1
                        remaining -= 1
                        time.sleep(0.3)
                    if remaining <= 0:
                        break

            if queries_fetched > 0:
                print(f"[SERP Collector] Fetched {queries_fetched} queries, {remaining} quota remaining today")

        except Exception as e:
            print(f"[SERP Collector] Error: {e}")

        time.sleep(SERP_COLLECT_INTERVAL)


AUTO_REVIEW_HOUR = int(os.environ.get("AUTO_REVIEW_HOUR", "6"))  # local hour to run


def _claim_daily_autoreview():
    """Atomically claim today's auto-review across all gunicorn workers: the first
    worker to create today's marker file wins and runs it; the rest skip. Uses
    O_EXCL so the claim is race-free with no locks or extra services."""
    from datetime import date
    try:
        DATA_PATH.mkdir(parents=True, exist_ok=True)
        marker = DATA_PATH / f".autoreview_{date.today().isoformat()}"
        fd = os.open(str(marker), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        os.close(fd)
        # Opportunistically clean up old markers.
        for old in DATA_PATH.glob(".autoreview_*"):
            if old.name != marker.name:
                try:
                    old.unlink()
                except OSError:
                    pass
        return True
    except FileExistsError:
        return False
    except OSError:
        return False


OUTREACH_FOLLOWUP_DAYS = int(os.environ.get("OUTREACH_FOLLOWUP_DAYS", "7"))


def _process_outreach_followups():
    """One notification per outreach card that's been open OUTREACH_FOLLOWUP_DAYS
    with no outcome logged — the follow-up discipline that converts, without a bot
    ever sending anything. Nudges once per card (recorded in a sidecar file)."""
    from datetime import datetime as _dt, timezone as _tz
    try:
        path = DATA_PATH / "outreach_followups.json"
        try:
            nudged = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            nudged = {}
        ledger = ActionLedger()
        sent = 0
        for a in ledger.get_all_actions():
            rec = a.recommendation_json or {}
            if rec.get("primary_constraint") != "External Links / Outreach":
                continue
            if a.status.value in ("closed", "measured") or a.action_id in nudged:
                continue
            try:
                age_days = (_dt.now() - _dt.fromisoformat(a.created_at)).days
            except (ValueError, TypeError):
                continue
            if age_days < OUTREACH_FOLLOWUP_DAYS:
                continue
            summary = rec.get("implementation_summary") or a.url
            _save_notification({
                "type": "outreach_followup", "severity": "info",
                "action_id": a.action_id, "url": a.url,
                "message": (f"Outreach follow-up due: '{summary}' has no outcome logged "
                            f"after {age_days} days. Send a short follow-up referencing "
                            "your first email, or log the outcome (won/no reply) on the "
                            "Task Board card."),
                "timestamp": _dt.now(_tz.utc).isoformat(),
                "read": False,
            })
            nudged[a.action_id] = _dt.now(_tz.utc).isoformat()
            sent += 1
        if sent:
            path.write_text(json.dumps(nudged, indent=2))
            print(f"[OutreachFollowup] Nudged {sent} overdue outreach card(s)")
    except Exception as e:
        print(f"[OutreachFollowup] Error: {e}")


def _hourly_order_gap_check():
    """Checkout alarm, once an hour across all workers (marker file): no order for an unusually long time."""
    from datetime import datetime as _dt, timedelta as _td
    from src.analysis.scheduled_checks import order_gap_alert
    marker = DATA_PATH / ".order_gap_hour"
    hour = _dt.now().strftime("%Y-%m-%d %H")
    try:
        if marker.read_text() == hour:
            return
    except OSError:
        pass
    marker.write_text(hour)
    from src.data_sources.magento_client import MagentoClient
    mc = MagentoClient()
    if not mc.configured:
        return
    start = (_dt.now() - _td(days=30)).date().isoformat()
    end = (_dt.now() + _td(days=1)).date().isoformat()
    times, page = [], 1
    while page <= 10:
        data = mc._req("GET", mc._orders_date_query(start, end, exclude_canceled=True, page_size=100,
                                                     current_page=page)) or {}
        for o in data.get("items") or []:
            try:
                times.append(_dt.fromisoformat((o.get("created_at") or "").replace(" ", "T")))
            except ValueError:
                pass
        if not data.get("items") or page * 100 >= int(data.get("total_count") or 0):
            break
        page += 1
    # Magento stores created_at in UTC; compare in UTC
    msg, key = order_gap_alert(times, _dt.utcnow())
    if msg:
        from scripts.scheduled_checks import notify
        notify("order_gap", key, msg, severity="critical")


def _watchdog_results():
    from src.analysis import autopilot as ap
    from src.analysis import watchdog as wd

    def _r(name, default):
        try:
            return (DATA_PATH / name).read_text()
        except OSError:
            return default
    try:
        status = json.loads(_r("autopilot_status.json", "{}"))
    except ValueError:
        status = {}
    enabled = os.environ.get("GOVERNOR_AUTOPILOT", "on").lower() not in ("off", "0", "false", "no")
    return wd.check(datetime.now(), _r(".heartbeat", "").strip() or None, ap.load_state(), status,
                    ap.REFRESH_EVERY, enabled)


def _watchdog_alert():
    """Bell once per problem (job + status + last run), so a late job alarms once, not every hour."""
    from src.analysis import watchdog as wd
    path = DATA_PATH / "watchdog_sent.json"
    try:
        sent = json.loads(path.read_text())
    except (OSError, ValueError):
        sent = {}
    for p in wd.problems(_watchdog_results()):
        if p["job"] == "scheduler heartbeat":
            continue      # this code runs on the tick, so the heartbeat was just written; the outside check covers it
        key = f"{p['job']}|{p['status']}|{p['last']}"
        if key in sent:
            continue
        _save_notification({"type": "watchdog", "severity": "critical" if p["status"] == "stuck" else "warning",
                            "message": f"Missed or stuck job: {p['job']} ({p['status']}). {p['detail']}"})
        sent[key] = datetime.now().isoformat(timespec="seconds")
    path.write_text(json.dumps(sent, indent=1))


@app.route("/health")
def health_public():
    """For the outside watchdog: job names and states only, no business data."""
    from src.analysis import watchdog as wd
    res = _watchdog_results()
    bad = wd.problems(res)
    return jsonify({"ok": not bad, "problems": [{"job": p["job"], "status": p["status"]} for p in bad],
                    "checked": datetime.now().isoformat(timespec="seconds")})


@app.route("/api/watchdog")
def api_watchdog():
    return jsonify({"jobs": _watchdog_results()})


def _run_autoreview_scheduler():
    """Daily hands-off Action Plan check-back: once a day (after AUTO_REVIEW_HOUR),
    re-measure every adopted task whose review date has arrived and record the
    verdict + tweak. Deduped across workers via a per-day marker file, so no cron
    or systemd timer is needed — it ships with the app."""
    from datetime import datetime
    while True:
        try:
            (DATA_PATH / ".heartbeat").write_text(datetime.now().isoformat(timespec="seconds"))
        except Exception as _he:
            print(f"[Watchdog] heartbeat write failed: {_he}")
        try:
            _watchdog_alert()
        except Exception as _we:
            print(f"[Watchdog] check failed: {_we}")
        try:
            _hourly_order_gap_check()
        except Exception as _oe:
            print(f"[OrderGap] check failed: {_oe}")
        try:
            now = datetime.now()
            if now.hour >= AUTO_REVIEW_HOUR and _claim_daily_autoreview():
                eval_path = DATA_PATH / "latest_evaluation.json"
                if eval_path.exists():
                    with open(eval_path) as f:
                        ev = json.load(f)
                    store = _load_action_plan_store()
                    reviewed = _process_due_reviews(store, ev.get("results", []),
                                                    ev.get("timestamp", ""))
                    if reviewed:
                        print(f"[AutoReview] Checked {len(reviewed)} due Action Plan task(s)")
                # Same daily cadence: nudge stale outreach cards for follow-up.
                _process_outreach_followups()
                # SEO loop daily tick: verify due experiments; auto mode also
                # proposes/applies within its caps. No-op unless enabled.
                # Autopilot first (it switches the SEO Loop on/off), then the Loop's own daily tick.
                try:
                    _run_autopilot()
                except Exception as _ae:
                    print(f"[Autopilot] Error: {_ae}")
                try:
                    _process_seo_loop()
                except Exception as _le:
                    print(f"[SEOLoop] Error: {_le}")
                # Link Targets now runs on operator-pasted Ahrefs exports, not
                # a DataForSEO polling job — nothing to schedule here.
        except Exception as e:
            print(f"[AutoReview] Error: {e}")
        time.sleep(3600)  # re-check hourly; the day-marker ensures once/day


AUTO_EVAL_ENABLED = os.environ.get("AUTO_EVAL", "1") != "0"
AUTO_EVAL_INTERVAL_HOURS = int(os.environ.get("AUTO_EVAL_INTERVAL_HOURS", "48"))


def _claim_due_autoeval():
    """Claim the current auto-eval window across workers. Buckets time into
    AUTO_EVAL_INTERVAL_HOURS windows; the first worker to create the bucket
    marker runs the evaluation, the rest skip. Race-free via O_EXCL."""
    from datetime import datetime
    try:
        DATA_PATH.mkdir(parents=True, exist_ok=True)
        epoch_hours = datetime.now().timestamp() / 3600.0
        bucket = int(epoch_hours // max(1, AUTO_EVAL_INTERVAL_HOURS))
        marker = DATA_PATH / f".autoeval_{bucket}"
        fd = os.open(str(marker), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        os.close(fd)
        for old in DATA_PATH.glob(".autoeval_*"):
            if old.name != marker.name:
                try:
                    old.unlink()
                except OSError:
                    pass
        return True
    except FileExistsError:
        return False
    except OSError:
        return False


def _run_autoeval_scheduler():
    """Scheduled Run-with-Crawl every AUTO_EVAL_INTERVAL_HOURS (default 48h). Keeps
    the data fresh so recommendations stay current AND the Action Plan auto-review
    always has a newer evaluation to measure against. Skips if a job is already
    running; deduped across gunicorn workers by the bucket marker."""
    # Small startup delay so the app is fully up before the first check.
    time.sleep(120)
    while True:
        try:
            if AUTO_EVAL_ENABLED and not job_state.get("running") and _claim_due_autoeval():
                with app.test_client() as c:
                    c.post("/api/run-evaluation", json={"crawl": True},
                           headers={"X-Internal-Token": _INTERNAL_TOKEN})
                print(f"[AutoEval] Triggered scheduled Run-with-Crawl "
                      f"(every {AUTO_EVAL_INTERVAL_HOURS}h)")
        except Exception as e:
            print(f"[AutoEval] Error: {e}")
        time.sleep(1800)  # check every 30 min; the bucket marker enforces cadence


WEEKLY_DIGEST_DOW = int(os.environ.get("WEEKLY_DIGEST_DOW", "0"))  # 0=Monday
WEEKLY_DIGEST_HOUR = int(os.environ.get("WEEKLY_DIGEST_HOUR", "7"))


def _claim_weekly_digest():
    """One digest per ISO week across workers (O_EXCL on the week bucket)."""
    from datetime import date
    try:
        iso = date.today().isocalendar()
        marker = DATA_PATH / f".digest_{iso[0]}_{iso[1]}"
        fd = os.open(str(marker), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        os.close(fd)
        for old in DATA_PATH.glob(".digest_*"):
            if old.name != marker.name:
                try:
                    old.unlink()
                except OSError:
                    pass
        return True
    except (FileExistsError, OSError):
        return False


def _run_weekly_digest_scheduler():
    """Post a weekly digest notification on WEEKLY_DIGEST_DOW after the hour."""
    from datetime import datetime, timezone
    time.sleep(180)
    while True:
        try:
            now = datetime.now()
            if (now.weekday() == WEEKLY_DIGEST_DOW and now.hour >= WEEKLY_DIGEST_HOUR
                    and _claim_weekly_digest()):
                msg, ok = _compose_weekly_digest()
                if ok and msg:
                    _save_notification({
                        "type": "weekly_digest", "severity": "info",
                        "message": msg,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "read": False,
                    })
                    print("[WeeklyDigest] Posted weekly Do-This-Next digest")
        except Exception as e:
            print(f"[WeeklyDigest] Error: {e}")
        time.sleep(3600)


def _start_scheduler():
    """Start the background schedulers: task measurement, SERP collector, daily
    Action Plan auto-review, periodic Run-with-Crawl, and the weekly digest."""
    for target in (_run_scheduled_measurement, _run_serp_collector,
                   _run_autoreview_scheduler, _run_autoeval_scheduler,
                   _run_weekly_digest_scheduler, _run_content_gap_scheduler):
        threading.Thread(target=target, daemon=True).start()
    print("[Scheduler] Task monitor + SERP + auto-review + auto-eval + digest + content-gap started")


_scheduler_started = False


CONFIG_OVERRIDES_PATH = DATA_PATH / "config_overrides.json"


def _deep_merge(base: dict, over: dict) -> dict:
    """Recursively merge `over` into `base` (over wins), returning base."""
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
    return base


def load_config():
    cfg = {}
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH) as f:
            cfg = json.load(f)
    # UI-saved settings live in data/ (writable by the service user; config/ is not).
    # They override defaults.json so the app never needs write access to config/.
    if CONFIG_OVERRIDES_PATH.exists():
        try:
            with open(CONFIG_OVERRIDES_PATH) as f:
                _deep_merge(cfg, json.load(f) or {})
        except (json.JSONDecodeError, OSError):
            pass
    return cfg


def _site_base_url(config=None):
    """Derive the store's base URL ('https://domain/') from config so URL
    normalization isn't pinned to one hardcoded domain. Prefers the GSC property
    (the authoritative site), then business_context.domain / site_url; strips the
    'sc-domain:' prefix and adds a scheme. Falls back to alphabet-trains only if
    config carries nothing."""
    cfg = config or {}
    raw = ((cfg.get("data_sources", {}).get("gsc", {}) or {}).get("property_url")
           or cfg.get("business_context", {}).get("domain")
           or cfg.get("site_url") or "alphabet-trains.com")
    raw = re.sub(r"^sc-domain:", "", raw).strip()
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    return raw.rstrip("/") + "/"


def _llm_complete(system_message: str, prompt: str, max_tokens: int = 4500,
                  temperature: float = 0.4, timeout_sec: int = 180):
    """Reusable single-shot LLM call. Routes to Anthropic (streamed) or OpenAI by
    the configured model prefix, mirroring the opportunity-AI path. Returns
    (text, error): on success error is None; on failure text is "" and error is a
    human-readable string (never raises). Content generation defaults to
    claude-opus-4-8 when no model is configured."""
    import httpx
    config = load_config()
    ai_config = config.get("ai", {})
    model = ai_config.get("model") or "claude-opus-4-8"
    is_anthropic = model.startswith("claude-")
    key_env = "ANTHROPIC_API_KEY" if is_anthropic else ai_config.get("api_key_env", "OPENAI_API_KEY")
    api_key = os.environ.get(key_env)
    if not api_key:
        return "", f"{key_env} not set — add it to the environment to generate drafts."
    api_timeout = httpx.Timeout(connect=10.0, read=float(timeout_sec), write=10.0, pool=10.0)
    try:
        if is_anthropic:
            body = {"model": model, "max_tokens": max_tokens, "system": system_message,
                    "messages": [{"role": "user", "content": prompt}], "stream": True}
            if model == "claude-fable-5":
                body["thinking"] = {"type": "adaptive"}
            else:
                body["temperature"] = temperature
            headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01",
                       "Content-Type": "application/json"}
            text = ""
            with httpx.stream("POST", "https://api.anthropic.com/v1/messages",
                              headers=headers, json=body, timeout=api_timeout) as r:
                if r.status_code != 200:
                    return "", f"Anthropic API error {r.status_code}: {r.read().decode('utf-8','replace')[:500]}"
                for line in r.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if not payload or payload == "[DONE]":
                        continue
                    try:
                        event = json.loads(payload)
                    except (json.JSONDecodeError, ValueError):
                        continue
                    if event.get("type") == "content_block_delta":
                        d = event.get("delta", {})
                        if d.get("type") == "text_delta":
                            text += d.get("text", "")
                    elif event.get("type") == "error":
                        return "", f"Anthropic stream error: {event.get('error', {})}"
            return text, None
        else:
            payload = {"model": model,
                       "messages": [{"role": "system", "content": system_message},
                                    {"role": "user", "content": prompt}],
                       "max_tokens": max_tokens, "temperature": temperature}
            resp = httpx.post("https://api.openai.com/v1/chat/completions",
                              headers={"Authorization": f"Bearer {api_key}",
                                       "Content-Type": "application/json"},
                              json=payload, timeout=api_timeout)
            if resp.status_code != 200:
                return "", f"OpenAI API error {resp.status_code}: {resp.text[:500]}"
            return resp.json().get("choices", [{}])[0].get("message", {}).get("content", ""), None
    except Exception as e:
        return "", f"LLM request failed: {e}"


def _biz_params(config, asset_type=None):
    """Return (aov, cvr, margin, source) preferring the site's OWN measured
    values (GA4) over config/industry defaults. Per-type CVR when available."""
    profit = config.get("profit_model", {})
    biz = config.get("business_context", {})
    aov = profit.get("aov", biz.get("aov", 53.19))
    cvr = profit.get("site_avg_purchase_rate", 0.02)
    margin = profit.get("gross_margin_low", 0.27)
    source = "config"
    try:
        from src.analysis.site_benchmarks import compute_site_benchmarks
        bm = compute_site_benchmarks()
        if bm.get("available"):
            if bm.get("site_aov"):
                aov = bm["site_aov"]
                source = "measured"
            t = (asset_type or "").lower()
            if t and bm.get("cvr_by_type", {}).get(t):
                cvr = bm["cvr_by_type"][t]
                source = "measured"
            elif bm.get("site_cvr"):
                cvr = bm["site_cvr"]
                source = "measured"
    except Exception:
        pass
    return aov, cvr, margin, source


def _recompute_ai_value(recommendations, opportunity, config):
    """Recompute the AI opportunity value server-side from real page metrics.

    The LLM is trusted only for JUDGMENT — the routing_pct (what fraction of
    this page's demand can realistically be routed toward a purchase). The
    dollar arithmetic is done here, deterministically, so the number is
    reproducible and not dependent on a cheap model's mental math.

    Formula (matches the funnel model described in the prompt):
        value = demand × routing_pct × CVR × AOV × margin

    Returns (value, meta) where meta records the inputs and any divergence
    from the model's own asserted total (for transparency).
    """
    if not isinstance(recommendations, dict):
        return None, None
    fa = recommendations.get("funnel_analysis")
    if not isinstance(fa, dict):
        return None, None
    oe = fa.get("opportunity_estimate")
    if not isinstance(oe, dict):
        return None, None

    aov, cvr, margin, _bm_src = _biz_params(config, opportunity.get("asset_type"))

    # Demand basis: impressions is the top-of-funnel signal the prompt uses.
    demand = opportunity.get("gsc_impressions") or 0
    if not demand:
        # Fall back to the pipeline's own estimate if we have no impressions.
        return None, {"reason": "no_impression_data",
                      "pipeline_value": opportunity.get("expected_value", 0)}

    def _routing_fraction(tier):
        if not isinstance(tier, dict):
            return None
        rp = tier.get("routing_pct")
        try:
            rp = float(rp)
        except (TypeError, ValueError):
            return None
        # Model may express as percent (5) or fraction (0.05)
        return rp / 100.0 if rp > 1 else rp

    base_frac = _routing_fraction(oe.get("base"))
    if base_frac is None:
        return None, {"reason": "no_routing_pct"}

    def _value(frac):
        return round(demand * frac * cvr * aov * margin, 2) if frac is not None else None

    value = _value(base_frac)
    low = _value(_routing_fraction(oe.get("low")))
    high = _value(_routing_fraction(oe.get("high")))

    # What did the model claim? (for divergence transparency only)
    model_total = None
    base = oe.get("base", {})
    if isinstance(base, dict) and base.get("total") is not None:
        try:
            model_total = float(base["total"])
        except (ValueError, TypeError):
            model_total = None

    meta = {
        "source": "server_recomputed",
        "demand_impressions": demand,
        "routing_pct": round(base_frac * 100, 2),
        "cvr": cvr,
        "aov": aov,
        "margin": margin,
        "low": low,
        "high": high,
        "model_asserted_total": model_total,
    }
    if model_total is not None and value:
        ratio = model_total / value if value else 0
        if ratio > 3 or ratio < 0.33:
            meta["divergence_warning"] = (
                f"Model claimed ${model_total:,.0f} but recomputed value is "
                f"${value:,.0f} — model arithmetic was off by {ratio:.1f}x."
            )
    return value, meta


def _persist_opportunity_update(url: str, updates: dict):
    """Update a specific opportunity in latest_evaluation.json by URL.

    Used to persist fetched page metadata and AI recommendations so they
    survive page refresh.
    """
    eval_path = DATA_PATH / "latest_evaluation.json"
    if not eval_path.exists():
        return

    try:
        with open(eval_path) as f:
            eval_data = json.load(f)

        for result in eval_data.get("results", []):
            if result.get("url") == url:
                result.update(updates)
                break

        with open(eval_path, "w") as f:
            json.dump(eval_data, f, indent=2)
    except Exception:
        pass  # Don't fail requests over persistence

    # Also persist AI recommendations to a separate durable file
    # so they survive re-evaluation runs that overwrite latest_evaluation.json
    if "ai_recommendations" in updates:
        _persist_ai_recommendation(url, updates)


def _persist_ai_recommendation(url: str, ai_data: dict):
    """Save AI recommendation to data/ai_recommendations.json (keyed by URL).

    This file is never overwritten by evaluation runs, so recommendations
    persist across re-evaluations.
    """
    recs_path = DATA_PATH / "ai_recommendations.json"
    try:
        if recs_path.exists():
            with open(recs_path) as f:
                all_recs = json.load(f)
        else:
            all_recs = {}

        all_recs[url] = {
            "ai_recommendations": ai_data.get("ai_recommendations"),
            "ai_reproducibility": ai_data.get("ai_reproducibility"),
            "ai_revised_value": ai_data.get("ai_revised_value"),
            "ai_timestamp": ai_data.get("ai_timestamp", datetime.now(timezone.utc).isoformat()),
        }

        DATA_PATH.mkdir(parents=True, exist_ok=True)
        with open(recs_path, "w") as f:
            json.dump(all_recs, f, indent=2)
    except Exception:
        pass  # Don't fail requests over persistence


def load_cached_data(filename):
    """Load cached JSON data."""
    path = DATA_PATH / filename
    if path.exists():
        with open(path) as f:
            return json.load(f)
    return {}


# ============================================================
# ROUTES - PAGES
# ============================================================

@app.route("/dashboard")
def dashboard():
    """At-a-glance KPIs / posture view (was the home page; now under Monitor)."""
    return render_template("dashboard.html")


@app.route("/")
def home():
    """Home = Do This Next: the one ranked, prioritized list the operator works
    top-down. Everything else is a tool or a monitor behind it."""
    return render_template("do_next.html")


@app.route("/opportunities")
def opportunities():
    """Opportunity queue view."""
    return render_template("opportunities.html")


@app.route("/tasks")
def tasks():
    """Task board view."""
    return render_template("tasks.html")


@app.route("/learning")
def learning():
    """Learning & memory view."""
    return render_template("learning.html")


@app.route("/tracking")
def tracking():
    """Tracking integrity view."""
    return render_template("tracking.html")


@app.route("/admin")
def admin():
    """Admin settings view."""
    return render_template("admin.html")


@app.route("/link-map")
def link_map():
    """Internal link map view."""
    return render_template("link_map.html")


@app.route("/growth")
def growth():
    """Growth & AI Visibility view."""
    return render_template("growth.html")


@app.route("/content")
def content_page():
    """Content Strategy view."""
    return render_template("content.html")


@app.route("/playbook")
def playbook():
    """Growth Playbook view — Dean/Patel method reports."""
    return render_template("playbook.html")


@app.route("/do-next")
def do_next():
    """Unified 'Do This Next' action plan — the idiot-proof, ranked, step-by-step
    list that aggregates every recommendation and auto-checks whether it worked."""
    return render_template("do_next.html")


@app.route("/click-yield")
def click_yield():
    """Click-Yield — the full-site view the top-100 evaluation can't show: how many
    of ALL your pages convert impressions to clicks, and the winnable non-brand
    category pages ranking 4–20 with ~0 clicks (with their title + internal-link fix)."""
    return render_template("click_yield.html")


@app.route("/grow-sales")
def grow_sales():
    """Grow Sales — the sales-first view: where you're losing money (ranked by $),
    your proven winners, and a dead-simple 'do these 3 things today' plan. Built
    only from GA4 funnel data the evaluation already has — never guessed."""
    return render_template("grow_sales.html")


@app.route("/reddit")
def reddit_page():
    """Reddit Helper: this week's threads where our products fit, with a draft reply
    to edit and post by hand. Governor never posts."""
    return render_template("reddit.html")


_RD_FILE = DATA_PATH / "reddit_threads.json"


def _rd_load():
    try:
        return json.loads(_RD_FILE.read_text())
    except Exception:
        return {"mention": False, "threads": []}


def _rd_save(d):
    _RD_FILE.parent.mkdir(parents=True, exist_ok=True)
    _RD_FILE.write_text(json.dumps(d, indent=1))


def _serper_search(q):
    import os
    import requests as _rq
    key = os.environ.get("SERPER_API_KEY")
    if not key:
        raise RuntimeError("SERPER_API_KEY not set")
    r = _rq.post("https://google.serper.dev/search", timeout=30,
                 headers={"X-API-KEY": key, "Content-Type": "application/json"},
                 json={"q": q, "gl": "us", "num": 10, "tbs": "qdr:w"})
    if r.status_code != 200:
        raise RuntimeError(f"search error {r.status_code}")
    return r.json()


def _reddit_read(url):
    """Best effort: {body, title, comments, age_days} from Reddit's JSON, then its RSS.
    Reddit often blocks servers; then {} and the thread is judged only if its title is complete."""
    import time as _t
    import requests as _rq
    hdr = {"User-Agent": "Mozilla/5.0 (governor reddit helper)"}
    base = url.rstrip("/")
    try:
        r = _rq.get(base + "/.json", timeout=10, headers=hdr)
        if r.status_code == 200:
            post = r.json()[0]["data"]["children"][0]["data"]
            return {"body": (post.get("selftext") or "")[:3000], "title": post.get("title") or "",
                    "comments": int(post.get("num_comments") or 0),
                    "age_days": int((_t.time() - float(post.get("created_utc") or _t.time())) // 86400)}
    except Exception:
        pass
    try:
        r = _rq.get(base + "/.rss", timeout=10, headers=hdr)
        if r.status_code == 200:
            import html as _h
            import re as _re
            m = _re.search(r"<entry>.*?<title>(.*?)</title>.*?<content[^>]*>(.*?)</content>", r.text, _re.S)
            if m:
                body = _re.sub(r"<[^>]+>", " ", _h.unescape(_h.unescape(m.group(2))))
                body = _re.sub(r"\s*submitted by .*$", "", _re.sub(r"\s+", " ", body)).strip()
                return {"body": body[:3000], "title": _h.unescape(m.group(1))}
    except Exception:
        pass
    return {}


def reddit_find_and_draft(limit=None):
    """Weekly: find fresh buying-question threads, keep only those where a product of ours
    fits (AI judge), draft replies. Non-fits are remembered and never shown.
    Returns (new fitting threads, errors)."""
    from datetime import date as _date
    from src.analysis import reddit_helper as rh
    limit = limit or rh.MAX_SHOWN
    d = _rd_load()
    d.setdefault("rejected", [])
    seen = {t["id"] for t in d["threads"]} | set(d["rejected"])
    found, errors = [], []
    for q, offers in rh.queries():
        try:
            found += rh.parse_results(_serper_search(q), offers)
        except Exception as e:
            errors.append(f"search '{q}': {e}")
    cfg = load_config()
    fresh, judged = [], 0
    for t in rh.candidates(found, seen):
        if len(fresh) >= limit:
            break
        info = _reddit_read(t["url"])
        for k in ("body", "comments", "age_days"):
            if info.get(k) is not None:
                t[k] = info[k]
        if info.get("title"):
            t["title"] = info["title"]
        ok, reason = rh.worth_judging(t)
        if ok and rh.too_late_for_holiday(f"{t.get('title', '')} {t.get('body', '')}", _date.today()):
            ok, reason = False, "Christmas gift question after our Christmas shipping cutoff"
        if not ok:
            d["rejected"].append(t["id"])
            continue
        out, err = _llm_json(rh.system_prompt(), rh.user_prompt(t), cfg, max_tokens=900)
        judged += 1
        if err:
            errors.append(f"judge {t['url']}: {err}")
            continue
        out = out or {}
        offer = out.get("offer") if out.get("offer") in rh.OFFERS else ""
        draft = rh.clean_reply(out.get("reply", ""), d["mention"])
        if not (out.get("fits") and offer and draft) or len(rh.ours_named(draft)) > 1 \
                or not rh.audience_ok(offer, out)[0]:
            d["rejected"].append(t["id"])   # no fit, or the reply is an ad for several of our lines
            continue
        t.update({"fits": True, "offer": offer, "offer_name": rh.OFFERS[offer]["name"],
                  "link": rh.link_for(offer), "why": str(out.get("why") or "")[:300], "draft": draft,
                  "wants": str(out.get("wants") or "")[:300], "v": rh.RULES_VERSION,
                  "status": "new", "found": datetime.now().isoformat(timespec="minutes")})
        t.pop("body", None)
        fresh.append(t)
    d["rejected"] = d["rejected"][-2000:]
    d["threads"] = fresh + d["threads"][:300]
    d["last_run"] = {"at": datetime.now().isoformat(timespec="minutes"), "found": len(found),
                     "judged": judged, "fit": len(fresh)}
    _rd_save(d)
    return fresh, errors


@app.route("/api/reddit")
def api_reddit():
    from src.analysis import reddit_helper as rh
    d = _rd_load()
    return jsonify({"mention": d.get("mention", False), "last_run": d.get("last_run"),
                    "threads": rh.visible(d.get("threads", []))})


@app.route("/api/reddit/find", methods=["POST"])
def api_reddit_find():
    fresh, errors = reddit_find_and_draft()
    return jsonify({"new": len(fresh), "errors": errors, "last_run": _rd_load().get("last_run")})


@app.route("/api/reddit/mark", methods=["POST"])
def api_reddit_mark():
    b = request.get_json(silent=True) or {}
    d = _rd_load()
    for t in d["threads"]:
        if t["id"] == b.get("id") and b.get("status") in ("posted", "skipped", "new"):
            t["status"] = b["status"]
            if b.get("draft") is not None:
                t["draft"] = str(b["draft"])[:3000]
    _rd_save(d)
    return jsonify({"success": True})


@app.route("/api/reddit/settings", methods=["POST"])
def api_reddit_settings():
    d = _rd_load()
    d["mention"] = bool((request.get_json(silent=True) or {}).get("mention"))
    _rd_save(d)
    return jsonify({"success": True, "mention": d["mention"]})


@app.route("/page-content")
def page_content_page():
    """Intros, FAQs and gift guides for the pages buyers search for: drafted from the
    catalog, approved by the owner, inserted by Governor with Undo."""
    return render_template("page_content.html")


_PC_DIR = DATA_PATH / "page_drafts"
_GOV_CHANGES = DATA_PATH / "governor_changes.json"


def _pc_path(did):
    import re as _re
    if not _re.fullmatch(r"[0-9a-f]{12}", did or ""):
        raise ValueError("bad id")
    return _PC_DIR / f"{did}.json"


def _pc_all():
    out = []
    for p in sorted(_PC_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True) if _PC_DIR.exists() else []:
        try:
            out.append(json.loads(p.read_text()))
        except Exception:
            pass
    return out


def _log_governor_change(page, change, queries, control=None, kind=None):
    """Record an approved change (and its held-back control page) so the 6-week wait,
    the SEO grading and the learning include it."""
    from datetime import timedelta as _td
    log = json.loads(_GOV_CHANGES.read_text()) if _GOV_CHANGES.exists() else []
    today = datetime.now().date()
    log.append({"id": f"G{len(log) + 1}", "date": today.isoformat(), "check": (today + _td(days=42)).isoformat(),
                "pages": [page], "queries": queries, "change": change, "type": kind, "control": control})
    _GOV_CHANGES.write_text(json.dumps(log, indent=1))


def _pc_products_for(mc, target, cat_id=None):
    from src.analysis.page_content import min_age
    rules = (load_config().get("content_rules") or {}).get("min_age") or {}
    skus = []
    if cat_id:
        skus = mc.category_product_skus(cat_id)
    elif target.get("import_file"):
        import csv as _csv
        f = Path(__file__).parent.parent / target["import_file"]
        if f.exists():
            skus = [r["sku"] for r in _csv.DictReader(open(f))]
    prods = mc.products_info(skus)
    for p in prods:
        p["min_age"] = min_age(p, rules)
    from src.analysis.page_content import YOUNG
    who = " ".join([target.get("page_name") or ""] + [s_["search"] for s_ in target.get("searches", [])[:3]])
    if YOUNG.search(who):   # Dec 23 2026: a baby page listed name trains (ages 3+) under "Gifts for Ages 3+"
        prods = [p for p in prods if (p.get("min_age") or 0) < 3]
    return prods[:25]


def _pc_existing_category(mc, target):
    """'/url.html' of an existing ACTIVE category whose name or url holds every word of the search
    (e.g. 'baby gifts' -> /personalized-baby-gifts.html), or None."""
    import re as _re
    words = [w for w in _re.findall(r"[a-z]+", (target["searches"][0]["search"] or "").lower()) if len(w) > 2]
    if not words:
        return None
    try:
        cats = (mc._req("GET", "/categories/list?searchCriteria[pageSize]=3000") or {}).get("items") or []
    except Exception:
        return None
    for c in cats:
        if not c.get("is_active", True):
            continue
        key = mc._attr(c, "url_key") or ""
        hay = f"{(c.get('name') or '').lower()} {key.replace('-', ' ')}"
        if all(_re.search(rf"\b{w}s?\b", hay) for w in words):
            path = mc._attr(c, "url_path") or key
            if path:
                return f"/{path}.html"
    return None


def _pc_draft_one(target):
    """AI-draft one target from the catalog. Returns the saved draft dict."""
    import uuid
    from scripts.product_demand import description_renders
    from src.analysis import page_content as pc
    mc, ent, cat_id = None, None, None
    from src.data_sources.magento_client import MagentoClient
    mc = MagentoClient()
    if target.get("create"):
        # Dec 23 2026: "New page Personalized Baby Gifts" was proposed while /personalized-baby-gifts.html
        # already existed. A new page competing with an existing one splits Google's signal, so write
        # into the existing page instead.
        same = _pc_existing_category(mc, target)
        if same:
            target = dict(target, create=False, page=same)
    if not target.get("create"):
        mc, ent, reason = _il_resolve_category(target["page"])
        if reason or not ent.get("category_id"):
            return {"error": reason or "not a category page"}
        cat_id = ent["category_id"]
        raw = mc.category_raw(cat_id)
        attrs = {a["attribute_code"]: a.get("value") for a in raw.get("custom_attributes") or []}
        if not description_renders({"landing_page": attrs.get("landing_page"), "display_mode": attrs.get("display_mode")}):
            return {"error": f"{target['page']} shows a CMS block instead of its description; add content by hand."}
    prods = _pc_products_for(mc, target, cat_id)
    if len(prods) < 2:
        return {"error": f"Fewer than 2 sellable products for {target.get('page') or target['key']}; skipped."}
    cfg = load_config()
    draft, err = _llm_json(pc.system_prompt(), pc.user_prompt(target, prods, target["template"]), cfg, max_tokens=1500)
    if err or not isinstance(draft, dict):
        return {"error": f"AI draft failed: {err}"}
    clean, fixes = pc.validate(draft, prods, target["template"])
    intro_html, body_html = pc.render(clean, prods)
    d = {"id": uuid.uuid4().hex[:12], "key": target["key"], "template": target["template"],
         "create": bool(target.get("create")), "page": target.get("page"),
         "page_name": target.get("page_name") or target["searches"][0]["search"].title(),
         "search": target["searches"][0]["search"], "queries": [s["search"] for s in target["searches"][:5]],
         "products": [p["sku"] for p in prods], "draft": clean, "intro_html": intro_html, "body_html": body_html,
         "fixes": fixes, "status": "draft", "created": datetime.now().isoformat(timespec="minutes")}
    _PC_DIR.mkdir(parents=True, exist_ok=True)
    _pc_path(d["id"]).write_text(json.dumps(d, indent=1))
    return d


def page_content_generate_next(limit=2):
    """This week's drafts (cron and the Draft button)."""
    from src.analysis.page_content import pick_targets
    plan_file = DATA_PATH / "product_demand_plan.json"
    if not plan_file.exists():
        return [{"error": "No demand plan yet (scripts/product_demand.py)."}]
    from src.analysis.learning import choose_control
    pages = json.loads(plan_file.read_text()).get("pages") or []
    drafts = _pc_all()
    done = {d["key"] for d in drafts if d.get("status") in ("draft", "applied")}
    done |= {(d.get("control") or {}).get("key") for d in drafts if d.get("status") in ("draft", "applied")}
    try:   # pages that can't take Governor content (e.g. a CMS block instead of a description)
        from src.analysis.autopilot import load_state as _ap_load
        done |= set(_ap_load().get("content_skip") or [])
    except Exception:
        pass
    candidates = pick_targets(pages, done, limit=50)
    treated, held, out = candidates[:limit], set(), []
    for t in treated:
        ctl = choose_control([c for c in candidates[limit:] if c["key"] not in held], t)
        if ctl:
            held.add(ctl["key"])
        d = _pc_draft_one(t)
        if d.get("error"):
            d.setdefault("key", t["key"])
            d.setdefault("page", t.get("page"))
        if ctl and not d.get("error"):
            d["control"] = {"key": ctl["key"], "pages": [ctl["page"]], "queries": [s["search"] for s in ctl["searches"][:5]],
                            "page_name": ctl.get("page_name")}
            _pc_path(d["id"]).write_text(json.dumps(d, indent=1))
        out.append(d)
    return out


@app.route("/api/page-content/drafts")
def api_pc_drafts():
    return jsonify([d for d in _pc_all() if d.get("status") != "discarded"][:20])


@app.route("/api/page-content/generate", methods=["POST"])
def api_pc_generate():
    return jsonify(page_content_generate_next(int((request.get_json(silent=True) or {}).get("limit", 2))))


@app.route("/api/page-content/discard", methods=["POST"])
def api_pc_discard():
    """Throw a draft away (nothing on the site changes)."""
    try:
        p = _pc_path((request.get_json(silent=True) or {}).get("id"))
        d = json.loads(p.read_text())
    except Exception:
        return jsonify({"error": "Draft not found."}), 404
    if d["status"] != "draft":
        return jsonify({"error": f"Already {d['status']}; use Undo instead."}), 400
    d["status"] = "discarded"
    p.write_text(json.dumps(d, indent=1))
    return jsonify({"success": True})


@app.route("/api/page-content/edit", methods=["POST"])
def api_pc_edit():
    b = request.get_json(silent=True) or {}
    p = _pc_path(b.get("id"))
    d = json.loads(p.read_text())
    if d["status"] != "draft":
        return jsonify({"error": "Only drafts can be edited."}), 400
    d["intro_html"], d["body_html"] = b.get("intro_html", d["intro_html"]), b.get("body_html", d["body_html"])
    p.write_text(json.dumps(d, indent=1))
    return jsonify({"success": True})


@app.route("/api/page-content/approve", methods=["POST"])
def api_pc_approve():
    import re as _re
    from src.analysis import page_content as pc
    from src.data_sources.magento_client import MagentoClient, MagentoError
    try:
        p = _pc_path((request.get_json(silent=True) or {}).get("id"))
        d = json.loads(p.read_text())
    except Exception:
        return jsonify({"error": "Draft not found."}), 404
    if d["status"] != "draft":
        return jsonify({"error": f"Already {d['status']}."}), 400
    try:
        if d["create"]:
            mc = MagentoClient()
            root = mc.root_category_id()
            slug = _re.sub(r"[^a-z0-9]+", "-", d["search"].lower()).strip("-")
            same = _pc_existing_category(mc, {"searches": [{"search": d["search"]}]})
            try:
                taken = mc.category_by_url_key(slug)
            except Exception:
                taken = None
            if same or taken:
                return jsonify({"error": f"A page for this already exists ({same or '/' + slug + '.html'}). Nothing was "
                                         "created. Discard this draft; the next draft writes into the existing page."}), 400
            desc = pc.merge("", d["intro_html"], d["body_html"])
            cid = mc.create_category(d["page_name"], slug, desc, d["draft"].get("meta_title") or d["page_name"],
                                     d["draft"].get("meta_description") or "", root)
            mc.assign_products(cid, d["products"])
            d.update(category_id=cid, page=f"/{slug}.html")
        else:
            mc, ent, reason = _il_resolve_category(d["page"])
            if reason:
                return jsonify({"error": reason}), 400
            current = ent.get("description") or ""
            d["original_description"] = current
            ent["_write_desc"](pc.merge(current, d["intro_html"], d["body_html"]))
            _m, again, _r = _il_resolve_category(d["page"])
            d["confirmed"] = bool(again and pc.INTRO[0] in (again.get("description") or ""))
    except MagentoError as e:
        return jsonify({"error": f"Magento refused it, nothing was changed: {e}"}), 502
    d.update(status="applied", applied=datetime.now().isoformat(timespec="minutes"))
    p.write_text(json.dumps(d, indent=1))
    _log_governor_change(d["page"], ("new page: " if d["create"] else "intro + FAQ: ") + d["page_name"], d["queries"],
                         control=d.get("control"), kind="new_page" if d["create"] else "intro_faq")
    return jsonify({"success": True, "page": d["page"], "confirmed": d.get("confirmed", True)})


@app.route("/api/page-content/undo", methods=["POST"])
def api_pc_undo():
    from src.analysis import page_content as pc
    from src.data_sources.magento_client import MagentoClient, MagentoError
    try:
        p = _pc_path((request.get_json(silent=True) or {}).get("id"))
        d = json.loads(p.read_text())
    except Exception:
        return jsonify({"error": "Not found."}), 404
    if d["status"] != "applied":
        return jsonify({"error": "Only applied content can be undone."}), 400
    try:
        if d["create"]:
            MagentoClient().delete_category(d["category_id"])
        else:
            mc, ent, reason = _il_resolve_category(d["page"])
            if reason:
                return jsonify({"error": reason}), 400
            ent["_write_desc"](pc.remove(ent.get("description") or ""))
    except MagentoError as e:
        return jsonify({"error": f"Magento refused the undo: {e}"}), 502
    d.update(status="undone", undone=datetime.now().isoformat(timespec="minutes"))
    p.write_text(json.dumps(d, indent=1))
    return jsonify({"success": True})


@app.route("/money")
def money_page():
    """Money This Week: profit, ads against spend, Awin approvals due, stale data."""
    return render_template("money.html")


@app.route("/api/money")
def api_money():
    p = DATA_PATH / "money_report.json"
    out = json.loads(p.read_text()) if p.exists() else {"missing": True}
    g = DATA_PATH / "seo_grades.json"
    if g.exists():
        try:
            grades = json.loads(g.read_text())
            out["seo_grades"] = sorted(grades.values(), key=lambda x: x.get("graded", ""), reverse=True)
            from src.analysis.learning import rates
            out["learned"] = {k: v for k, v in rates(grades).items() if v["graded"]}
        except Exception as e:   # Dec 23 2026: an unreadable grades file used to look like "nothing graded yet"
            out.setdefault("notes", []).append(f"SEO grades file unreadable ({type(e).__name__}: {str(e)[:120]}); "
                                                "it is rebuilt by the next daily check.")
    return jsonify(out)


@app.route("/api/money/rebuild", methods=["POST"])
def api_money_rebuild():
    try:
        from scripts.money_report import build
        return jsonify(build())
    except Exception as e:
        return jsonify({"error": f"Could not build the report: {e}"}), 500


@app.route("/api/money/awin", methods=["POST"])
def api_money_awin():
    """Save the Awin transactions export (CSV) for the report. Read by Governor only."""
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith(".csv"):
        return jsonify({"error": "Choose the Awin transactions export (.csv)."}), 400
    raw = f.read()
    head = raw[:2000].decode("utf-8-sig", errors="replace")
    if "commission_status" not in head or "extra" not in head:
        return jsonify({"error": "That doesn't look like an Awin transactions export."}), 400
    d = DATA_PATH / "money"
    d.mkdir(parents=True, exist_ok=True)
    (d / "awin_latest.csv").write_bytes(raw)
    return jsonify({"success": True})


@app.route("/schools")
def schools_page():
    """Postcards to preschools and daycare centers (Lob print-and-mail)."""
    return render_template("schools.html")


_SCHOOL_JOB = DATA_PATH / "schools_job.json"


@app.route("/api/schools/preview", methods=["POST"])
def api_schools_preview():
    from scripts import schools_mail as sm
    b = request.get_json(silent=True) or {}
    try:
        p = sm.preview(b.get("radius", 50), b.get("min_capacity", 30), b.get("limit", 500))
    except Exception as e:
        return jsonify({"error": f"Could not load the list: {e}"}), 502
    p["targets"] = p["targets"][:60] if not b.get("all") else p["targets"]
    return jsonify(p)


@app.route("/api/schools/send", methods=["POST"])
def api_schools_send():
    import threading
    from scripts import schools_mail as sm
    b = request.get_json(silent=True) or {}
    if (b.get("confirm") or "").strip().upper() != "SEND":
        return jsonify({"error": "Type SEND to confirm."}), 400
    job = json.loads(_SCHOOL_JOB.read_text()) if _SCHOOL_JOB.exists() else {}
    if job.get("status") == "running":
        return jsonify({"error": "A batch is already being sent."}), 409

    def run():
        try:
            res = sm.send(b.get("radius", 50), b.get("min_capacity", 30), b.get("limit", 500))
            _enable_save(_SCHOOL_JOB, {"status": "done", "result": res, "at": datetime.now().isoformat(timespec="seconds")})
        except Exception as e:
            _enable_save(_SCHOOL_JOB, {"status": "failed", "error": str(e)[:300], "at": datetime.now().isoformat(timespec="seconds")})
    _enable_save(_SCHOOL_JOB, {"status": "running", "at": datetime.now().isoformat(timespec="seconds")})
    threading.Thread(target=run, daemon=True).start()
    return jsonify({"status": "running"})


@app.route("/api/schools/status")
def api_schools_status():
    from scripts import schools_mail as sm
    job = json.loads(_SCHOOL_JOB.read_text()) if _SCHOOL_JOB.exists() else None
    batches = [{k: b.get(k) for k in ("id", "date", "mode", "code")} | {"sent": len(b["sent"]), "failed": len(b["failed"])}
               for b in sm.mailed()["batches"]]
    return jsonify({"job": job, "batches": batches[-10:]})


@app.route("/api/schools/report")
def api_schools_report():
    from scripts import schools_mail as sm
    try:
        return jsonify(sm.report())
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 502


@app.route("/gift-certificate")
def gift_certificate_page():
    """Fill in a gift certificate (recipient, amount, code, message) and print or save
    it as a PDF to email the buyer. Nothing is stored; the code comes from Magento."""
    return render_template("gift_certificate.html")


@app.route("/stock-update")
def stock_update_page():
    """Upload a vendor stock file, preview what changes, apply with one click, undo."""
    return render_template("stock_update.html")


_STOCK_DIR = DATA_PATH / "stock_updates"


def _stock_plan_path(pid):
    import re as _re
    if not _re.fullmatch(r"[0-9a-f]{12}", pid or ""):
        raise ValueError("bad plan id")
    return _STOCK_DIR / f"{pid}.json"


def _vendor_catalog(mc, max_age_h=12):
    """[{sku, brand, name}] for every product in the store, cached (the full catalog takes a
    while to read; brands rarely change)."""
    import time as _t
    path = DATA_PATH / "vendor_catalog.json"
    try:
        c = json.loads(path.read_text())
        if _t.time() - c.get("at", 0) < max_age_h * 3600 and c.get("items"):
            return c["items"]
    except Exception:
        pass
    man = (mc.product_attributes_meta().get("manufacturer") or {}).get("options", {})
    items = [{"sku": p.get("sku"), "name": p.get("name", ""),
              "brand": man.get(str(mc._attr(p, "manufacturer")), "") or (mc._attr(p, "brand_google") or "")}
             for p in mc.iter_all_products(page_size=200, only_visible=False) if p.get("sku")]
    path.write_text(json.dumps({"at": _t.time(), "items": items}))
    return items


@app.route("/api/stock/preview", methods=["POST"])
def api_stock_preview():
    """Parse the uploaded vendor file and compare it with the store. Writes nothing
    to Magento; saves the plan so Apply uses exactly what was previewed."""
    import uuid
    from src.analysis.vendor_stock import VendorFileError, diff, parse
    from src.data_sources.magento_client import MagentoClient, MagentoError
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "Choose the vendor file first."}), 400
    raw = f.read()
    if len(raw) > 10 * 1024 * 1024:
        return jsonify({"error": "File is over 10 MB."}), 400
    pid = uuid.uuid4().hex[:12]
    _STOCK_DIR.mkdir(parents=True, exist_ok=True)
    suffix = ".xlsx" if f.filename.lower().endswith((".xlsx", ".xlsm")) else ".csv"
    tmp = _STOCK_DIR / f"{pid}{suffix}"
    tmp.write_bytes(raw)
    try:
        vendor, rows = parse(str(tmp), f.filename)
    except VendorFileError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": f"Could not read the file: {e}"}), 400
    mc = MagentoClient()
    if not mc.configured:
        return jsonify({"error": "Magento is not connected."}), 400
    try:
        current = mc.get_stock([r["sku"] for r in rows])
    except MagentoError as e:
        return jsonify({"error": f"Could not read current stock from Magento: {e}"}), 502
    d = diff(rows, current)
    if rows and len(d["not_in_store"]) == len(rows):
        # Dec 17 2026: a Guidecraft Excel file was read as Carpets for Kids and "matched" nothing.
        # A file where not one SKU is in the store is the wrong vendor or format: stop, keep no plan.
        tmp.unlink(missing_ok=True)
        return jsonify({"error": f"None of the {len(rows)} items in this file are in your store, so it was "
                                 f"probably read as the wrong vendor (read as: {vendor}). Nothing was changed "
                                 f"and the file was not kept. Send the file to Claude."}), 400
    # The vendor's file is the whole truth (Frank, Dec 21 2026): every store product of this
    # vendor that is not in the file goes to 0 / out of stock. Shown in the preview; Apply does it.
    try:
        from src.analysis.vendor_stock import not_in_file_changes, vendor_skus
        catalog = _vendor_catalog(mc)
        mine = vendor_skus(catalog, vendor)
        missing = mine - {r["sku"] for r in rows}
        cur_missing = mc.get_stock(sorted(missing)) if missing else {}
        extra = not_in_file_changes({r["sku"] for r in rows}, mine, cur_missing)
        for c in extra:
            current[c["sku"]] = cur_missing[c["sku"]]
        d["changes"] = extra + d["changes"]
        d["out"] += sum(1 for c in extra if c["change"] == "goes OUT of stock")
        d["qty_only"] += sum(1 for c in extra if c["change"] == "quantity only")
        d["not_in_file"] = len(extra)
        d["vendor_products_in_store"] = len(mine)
        if mine and len(extra) > 0.5 * len(mine):
            d["warning"] = (f"{len(extra)} of your {len(mine)} {vendor} products are not in this file. "
                            "If this is not the vendor's FULL stock file, do not click Apply.")
    except Exception as e:      # never block a preview; say so instead
        d["not_in_file_error"] = f"Could not check products missing from the file: {str(e)[:200]}"
    for c in d["changes"]:
        c["item_id"] = current[c["sku"]].get("item_id")
    plan = {"id": pid, "vendor": vendor, "filename": f.filename,
            "created": datetime.now().isoformat(timespec="seconds"), "status": "previewed",
            "rows_in_file": len(rows), **d}
    _stock_plan_path(pid).write_text(json.dumps(plan, indent=1))
    return jsonify(plan)


def _stock_job(path, use_new):
    """Run Apply (use_new) or Undo in the background, saving progress into the plan
    file so the page can show it and nothing depends on one long web request."""
    import threading
    import time as _t
    from src.data_sources.magento_client import MagentoError

    def save(**kw):
        p = json.loads(path.read_text())
        p.update(kw, progress_at=_t.time())
        _enable_save(path, p)
        return p

    def run():
        plan = json.loads(path.read_text())
        only = None if use_new else set(plan.get("written") or [c["sku"] for c in plan["changes"]])
        cb = lambda n, total, written, failed: save(done=n, total=total)
        try:
            res, wrong = _stock_write(plan, use_new=use_new, only=only, progress=cb)
        except MagentoError as e:
            save(status="applied" if not use_new else "failed", job_error=f"Magento refused it, nothing was written: {e}")
            return
        except Exception as e:
            save(status="applied" if not use_new else "failed", job_error=f"Stopped: {e}")
            return
        now = datetime.now().isoformat(timespec="seconds")
        if use_new:
            save(status="applied" if res["written"] else "failed", applied=now, method=res["method"],
                 written=res["written"], failed=res["failed"], not_confirmed=wrong, unread=res.get("unread", []),
                 done=len(res["written"]) + len(res["failed"]),
                 job_error=None if res["written"] else "Magento refused every item.")
        else:
            save(status="undone", undone=now, undo_not_confirmed=wrong + list(res["failed"]), restored=len(res["written"]))

    threading.Thread(target=run, daemon=True).start()


def _stock_write(plan, use_new, only=None, progress=None):
    """Write the plan's new (or, for Undo, old) values; `only` limits it to SKUs that
    were actually written. Returns (result, [skus not confirmed on read-back])."""
    from src.data_sources.magento_client import MagentoClient
    mc = MagentoClient()
    sel = [c for c in plan["changes"] if only is None or c["sku"] in only]
    unknown_old = [] if use_new else [c["sku"] for c in sel if c.get("old_qty") is None]
    items = [{"sku": c["sku"], "item_id": c.get("item_id"),
              "qty": c["new_qty"] if use_new else c["old_qty"],
              "in_stock": c["new_in_stock"] if use_new else c["old_in_stock"]} for c in sel
             if use_new or c.get("old_qty") is not None]
    res = mc.set_stock(items, progress=progress) if items else {"method": "nothing to write", "written": [], "failed": {}}
    for s_ in unknown_old:
        res["failed"][s_] = "previous stock was unreadable, so Undo can't restore it; set it by hand"
    # Read back from Magento: proof each written SKU now holds what we wrote.
    done = [i for i in items if i["sku"] in set(res["written"])]
    after = mc.get_stock([i["sku"] for i in done]) if done else {}
    wrong = [i["sku"] for i in done
             if i["sku"] in after and after[i["sku"]]["qty"] is not None
             and (after[i["sku"]]["in_stock"] != bool(i["in_stock"]) or abs(after[i["sku"]]["qty"] - float(i["qty"])) > 0.001)]
    unread = [i["sku"] for i in done if i["sku"] not in after or after[i["sku"]]["qty"] is None]
    res["unread"] = unread
    return res, wrong


@app.route("/api/stock/apply", methods=["POST"])
def api_stock_apply():
    pid = (request.get_json(silent=True) or {}).get("id")
    try:
        path = _stock_plan_path(pid)
        plan = json.loads(path.read_text())
    except Exception:
        return jsonify({"error": "That preview was not found. Upload the file again."}), 404
    if plan.get("status") in ("applied", "applying", "undoing"):
        return jsonify({"error": f"Already {plan['status']}."}), 400
    import time as _t
    plan.update(status="applying", done=0, total=len(plan["changes"]), progress_at=_t.time(), job_error=None)
    path.write_text(json.dumps(plan, indent=1))
    _stock_job(path, use_new=True)
    return jsonify({"started": True, "total": plan["total"]})


@app.route("/api/stock/undo", methods=["POST"])
def api_stock_undo():
    pid = (request.get_json(silent=True) or {}).get("id")
    try:
        path = _stock_plan_path(pid)
        plan = json.loads(path.read_text())
    except Exception:
        return jsonify({"error": "Not found."}), 404
    if plan.get("status") != "applied":
        return jsonify({"error": "Only an applied update can be undone."}), 400
    import time as _t
    plan.update(status="undoing", done=0, total=len(plan.get("written") or plan["changes"]), progress_at=_t.time())
    path.write_text(json.dumps(plan, indent=1))
    _stock_job(path, use_new=False)
    return jsonify({"started": True, "total": plan["total"]})


@app.route("/api/stock/status")
def api_stock_status():
    import time as _t
    try:
        plan = json.loads(_stock_plan_path(request.args.get("id")).read_text())
    except Exception:
        return jsonify({"error": "Not found."}), 404
    stalled = plan.get("status") in ("applying", "undoing") and _t.time() - (plan.get("progress_at") or 0) > 120
    return jsonify({k: plan.get(k) for k in ("id", "status", "done", "total", "written", "failed", "not_confirmed",
                                              "unread", "job_error", "restored", "undo_not_confirmed")} | {"stalled": stalled})


@app.route("/api/stock/history")
def api_stock_history():
    out = []
    for p in sorted(_STOCK_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:10] \
            if _STOCK_DIR.exists() else []:
        try:
            d = json.loads(p.read_text())
            out.append({k: d.get(k) for k in ("id", "vendor", "filename", "created", "status", "out", "back",
                                               "qty_only", "applied", "undone")})
        except Exception:
            pass
    return jsonify(out)


_HOT_JOB = DATA_PATH / "hot_job.json"


def _hot_run(kind, arg=None):
    """Run build / push / undo for Hot at the maker in the background; the page polls."""
    import threading

    def run():
        from scripts import hot_products as hp
        try:
            res = hp.build() if kind == "build" else hp.push(arg) if kind == "push" else hp.undo(arg)
            _enable_save(_HOT_JOB, {"kind": kind, "status": "done", "result": res,
                                    "at": datetime.now().isoformat(timespec="seconds")})
        except Exception as e:
            _enable_save(_HOT_JOB, {"kind": kind, "status": "failed", "error": str(e)[:300],
                                    "at": datetime.now().isoformat(timespec="seconds")})
    _enable_save(_HOT_JOB, {"kind": kind, "status": "running", "at": datetime.now().isoformat(timespec="seconds")})
    threading.Thread(target=run, daemon=True).start()


@app.route("/api/hot/list")
def api_hot_list():
    p = DATA_PATH / "hot_list.json"
    out = json.loads(p.read_text()) if p.exists() else {"rows": [], "missing": True}
    pushes = DATA_PATH / "hot_pushes.json"
    out["pushes"] = [x for x in (json.loads(pushes.read_text()) if pushes.exists() else []) if not x.get("undone")][-5:]
    out["job"] = json.loads(_HOT_JOB.read_text()) if _HOT_JOB.exists() else None
    # A new vendor file since the last build: rebuild by itself (no button needed).
    newest = max((x.stat().st_mtime for x in _STOCK_DIR.glob("*.json")), default=0) if _STOCK_DIR.exists() else 0
    if newest > (p.stat().st_mtime if p.exists() else 0) and (out["job"] or {}).get("status") != "running":
        _hot_run("build")
        out["job"] = {"kind": "build", "status": "running"}
    return jsonify(out)


def _hot_seo_priority(eval_rows=None):
    """ADR 0012: which hot-at-the-maker products the SEO side works on first (and why the others are not yet)."""
    from src.analysis import hot_seo

    def _j(name, default):
        try:
            return json.loads((DATA_PATH / name).read_text())
        except (OSError, ValueError):
            return default
    if eval_rows is None:
        eval_rows = _j("latest_evaluation.json", {}).get("results", [])
    profit = {str(p.get("sku")).lower(): p.get("contribution")
              for p in ((_j("profit_view.json", {}).get("pareto") or {}).get("products") or [])}
    return hot_seo.priority(_j("hot_list.json", {}).get("rows", []), _j("hot_pushes.json", []), eval_rows,
                            profit, datetime.now().date())


@app.route("/api/hot/seo")
def api_hot_seo():
    out = _hot_seo_priority()
    try:
        st = json.loads((DATA_PATH / "popular_now.json").read_text())
    except (OSError, ValueError):
        st = {}
    out["blog_jobs"] = [dict(v, key=k) for k, v in (st.get("blog_jobs") or {}).items()
                        if v.get("status") == "open" and v.get("kind") != "money"]
    out["popular_on"] = {k: v for k, v in (st.get("applied") or {}).items() if v}
    return jsonify(out)


@app.route("/api/hot/build", methods=["POST"])
def api_hot_build():
    _hot_run("build")
    return jsonify({"status": "running"})


@app.route("/api/hot/push", methods=["POST"])
def api_hot_push():
    skus = [str(s) for s in ((request.get_json(silent=True) or {}).get("skus") or []) if s][:30]
    if not skus:
        return jsonify({"error": "Tick at least one item."}), 400
    _hot_run("push", skus)
    return jsonify({"status": "running"})


@app.route("/api/hot/undo", methods=["POST"])
def api_hot_undo():
    pid = str((request.get_json(silent=True) or {}).get("id") or "")
    if not re.fullmatch(r"[0-9a-f]{10}", pid):
        return jsonify({"error": "bad id"}), 400
    _hot_run("undo", pid)
    return jsonify({"status": "running"})


_ENABLE_DIR = DATA_PATH / "enable_checks"


def _enable_path(pid):
    if not re.fullmatch(r"[0-9a-f]{12}", pid or ""):
        raise ValueError("bad id")
    return _ENABLE_DIR / f"{pid}.json"


def _enable_save(path, job):
    """Atomic write, so the page polling the file never reads it half-written."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(job, indent=1))
    os.replace(tmp, path)


def _enable_job(path, kind):
    """Background job for the 'Disabled products that pay' card: kind = check | apply | undo.
    Progress is saved in the job file so the page can poll it."""
    def save(**kw):
        p = json.loads(path.read_text())
        p.update(kw, progress_at=time.time())
        _enable_save(path, p)
        return p

    def run():
        from src.analysis.enable_check import evaluate, load_costs
        from src.data_sources.magento_client import MagentoClient
        mc = MagentoClient()
        job = json.loads(path.read_text())
        try:
            if kind == "check":
                cfg = load_config()
                rules, costs = load_costs(cfg)
                prods = mc.products_status(list(costs))
                off = [s for s, p in prods.items() if p["status"] != 1]
                stock = mc.get_stock(off) if off else {}
                fee = float((cfg.get("paid_search") or {}).get("card_fee", 0.03))
                res = evaluate(prods, stock, costs, rules, card_fee=fee)
                for r in res["turn_on"]:
                    r["attribute_set_id"], r["type_id"] = prods[r["sku"]]["attribute_set_id"], prods[r["sku"]]["type_id"]
                save(status="checked", in_store=len(prods), disabled=len(off), **res)
                return
            on = kind == "apply"
            todo = [r for r in job["turn_on"] if r["sku"] in set(job.get("chosen") if on else job.get("written") or [])]
            written, failed = [], {}
            for n, r in enumerate(todo, 1):
                try:
                    mc.set_status(r["sku"], on, r["attribute_set_id"], r["type_id"])
                    written.append(r["sku"])
                except Exception as e:
                    failed[r["sku"]] = str(e)[:200]
                if n % 3 == 0 or n == len(todo):
                    save(done=n, total=len(todo), **({"written": list(written)} if on else {}))
            after = mc.products_status(written) if written else {}
            want = 1 if on else 2
            wrong = [s for s in written if (after.get(s) or {}).get("status") != want]
            if on:
                save(status="applied" if written else "failed", written=written, failed=failed, not_confirmed=wrong,
                     applied=datetime.now().isoformat(timespec="seconds"),
                     job_error=None if written else "Magento refused every product.")
            else:
                save(status="undone", restored=len(written), undo_failed=failed, undo_not_confirmed=wrong,
                     undone=datetime.now().isoformat(timespec="seconds"))
        except Exception as e:
            partial = bool(json.loads(path.read_text()).get("written"))
            save(status={"check": "failed", "apply": "applied" if partial else "failed", "undo": "applied"}[kind],
                 job_error=f"Stopped: {e}")

    threading.Thread(target=run, daemon=True).start()


@app.route("/api/enable/check", methods=["POST"])
def api_enable_check():
    """Read-only: find disabled Whitney Brothers products that are in stock and make
    the minimum margin after freight. Runs in the background; poll /api/enable/status."""
    import uuid
    from src.data_sources.magento_client import MagentoClient
    if not MagentoClient().configured:
        return jsonify({"error": "Magento is not connected."}), 400
    pid = uuid.uuid4().hex[:12]
    _ENABLE_DIR.mkdir(parents=True, exist_ok=True)
    path = _enable_path(pid)
    _enable_save(path, {"id": pid, "vendor": "Whitney Brothers", "status": "checking",
                        "created": datetime.now().isoformat(timespec="seconds"), "progress_at": time.time()})
    _enable_job(path, "check")
    return jsonify({"id": pid})


@app.route("/api/enable/apply", methods=["POST"])
def api_enable_apply():
    body = request.get_json(silent=True) or {}
    try:
        path = _enable_path(body.get("id"))
        job = json.loads(path.read_text())
    except Exception:
        return jsonify({"error": "That check was not found. Click Check again."}), 404
    if job.get("status") != "checked":
        return jsonify({"error": f"Can't turn on now: this check is {job.get('status')}."}), 400
    allowed = {r["sku"] for r in job.get("turn_on") or []}
    chosen = [s for s in (body.get("skus") or []) if s in allowed]
    if not chosen:
        return jsonify({"error": "Tick at least one product."}), 400
    job.update(status="applying", chosen=chosen, done=0, total=len(chosen), progress_at=time.time(), job_error=None)
    _enable_save(path, job)
    _enable_job(path, "apply")
    return jsonify({"started": True, "total": len(chosen)})


@app.route("/api/enable/undo", methods=["POST"])
def api_enable_undo():
    try:
        path = _enable_path((request.get_json(silent=True) or {}).get("id"))
        job = json.loads(path.read_text())
    except Exception:
        return jsonify({"error": "Not found."}), 404
    if job.get("status") != "applied":
        return jsonify({"error": "Only products that were turned on can be undone."}), 400
    job.update(status="undoing", done=0, total=len(job.get("written") or []), progress_at=time.time())
    _enable_save(path, job)
    _enable_job(path, "undo")
    return jsonify({"started": True, "total": job["total"]})


@app.route("/api/enable/status")
def api_enable_status():
    try:
        job = json.loads(_enable_path(request.args.get("id")).read_text())
    except Exception:
        return jsonify({"error": "Not found."}), 404
    job["stalled"] = job.get("status") in ("checking", "applying", "undoing") \
        and time.time() - (job.get("progress_at") or 0) > 180
    return jsonify(job)


@app.route("/api/enable/history")
def api_enable_history():
    out = []
    if _ENABLE_DIR.exists():
        for p in sorted(_ENABLE_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:10]:
            try:
                d = json.loads(p.read_text())
            except Exception:
                continue
            if d.get("status") in ("applied", "undone", "undoing"):
                out.append({k: d.get(k) for k in ("id", "status", "applied", "undone")} | {"count": len(d.get("written") or [])})
    return jsonify(out)


@app.route("/paid-search")
def paid_search_page():
    """Paid Search — the weekly, READ-ONLY Google Ads report: new keyword candidates,
    ad spend overlapping free organic traffic, negative-keyword suggestions, per-
    campaign profit vs break-even, data-only headline ideas, and the device split.
    Suggests only; the owner applies every change by hand."""
    return render_template("paid_search.html")


# ============================================================
# API ROUTES
# ============================================================

def _conversion_snapshot(eval_data):
    """The funnel at a glance (all channels, 28d): session→purchase conversion,
    the cart→purchase step (the abandonment leak), and the revenue you'd recover
    by lifting cart→purchase to a healthier rate. From GA4 account totals."""
    acct = (eval_data or {}).get("ga4_account") or {}
    sessions = acct.get("sessions") or 0
    carts = acct.get("add_to_carts") or 0
    orders = acct.get("purchases") or 0
    aov = acct.get("aov") or 0
    if not sessions or not orders:
        return {"available": False}
    cvr = orders / sessions
    cart_to_purchase = (orders / carts) if carts else None
    # A conservative healthy cart→purchase target; recover revenue if reached.
    TARGET = 0.30
    recover = None
    if cart_to_purchase is not None and cart_to_purchase < TARGET and aov:
        extra_orders = (TARGET - cart_to_purchase) * carts
        recover = round(extra_orders * aov, 0)
    return {
        "available": True,
        "sessions": int(sessions), "add_to_carts": int(carts), "orders": int(orders),
        "conversion_rate": round(cvr * 100, 2),
        "cart_to_purchase": round(cart_to_purchase * 100, 1) if cart_to_purchase is not None else None,
        "cart_target": int(TARGET * 100),
        "recoverable_revenue": recover,
        "aov": round(aov, 2),
    }


@app.route("/api/dashboard")
def api_dashboard():
    """Get dashboard KPIs and posture."""
    config = load_config()
    ledger = ActionLedger()

    # Load latest evaluation results if available
    eval_path = DATA_PATH / "latest_evaluation.json"
    eval_data = {}
    if eval_path.exists():
        with open(eval_path) as f:
            eval_data = json.load(f)

    # Calculate KPIs
    ledger_summary = ledger.summary()
    results = eval_data.get("results", [])

    # ── Content pages (deduped, real pages only) ──────────────
    # The raw result count double-counts URL variants and media. Count
    # distinct normalized URLs that are actual content pages.
    _FALLBACK_SOURCES = {"demand_coverage_gap", "zero_visibility_review", "sitemap_import"}
    seen_norm = set()
    content_pages = 0
    for r in results:
        norm = _normalize_url(r.get("url", ""))
        if norm in seen_norm:
            continue
        seen_norm.add(norm)
        if r.get("asset_type") in ("product", "category", "blog"):
            content_pages += 1

    # ── Real opportunities (exclude the catch-all fallback) ────
    # "Action rate" was ~93% because a fallback assigns an action to nearly
    # every page. Count only substantive opportunities: an actionable page
    # that a real evaluator (not the fallback) surfaced.
    preservation_gate = config.get("governance", {}).get("preservation_confidence_threshold", 0.75)
    real_opportunities = 0
    high_conf_opportunities = 0
    substantive_expected_value = 0.0
    for r in results:
        action = r.get("recommended_action")
        if action in ("NO_ACTION", "OBSERVE_ONLY", None):
            continue
        if r.get("source") in _FALLBACK_SOURCES:
            continue
        real_opportunities += 1
        substantive_expected_value += r.get("expected_value", 0) or 0
        if (r.get("action_confidence") or 0) >= preservation_gate:
            high_conf_opportunities += 1

    # ── Regret budget: actually count high-risk actions taken this year ──
    regret_budget_total = config.get("governance", {}).get("regret_budget_year", 2)
    _dt_now = datetime.now()
    regret_used = 0
    _IRREVERSIBLE = {"NEW_ASSET_CREATION", "CONSOLIDATION_REVIEW", "PAGE_REINVESTMENT"}
    for action in ledger.get_all_actions():
        # Only actions actually taken (not just proposed) count as regret risk
        if action.status in (ActionStatus.PROPOSED,):
            continue
        try:
            created = datetime.fromisoformat(action.created_at)
            if (_dt_now - created).days > 365:
                continue
        except (ValueError, TypeError):
            continue
        rec = action.recommendation_json or {}
        is_high_risk = (rec.get("risk_level") == "high"
                        or (action.action_type or "").upper() in _IRREVERSIBLE)
        if is_high_risk:
            regret_used += 1
    regret_remaining = max(0, regret_budget_total - regret_used)

    # ── Tracking blockers (Tier A) — needed for real posture ──
    tier_a_blockers = 0
    diag_path = DATA_PATH / "diagnostic_results.json"
    if diag_path.exists():
        try:
            with open(diag_path) as f:
                diag = json.load(f)
            tier_a_blockers = sum(1 for d in diag.get("results", []) if d.get("tier") == "A")
        except (json.JSONDecodeError, OSError):
            pass

    # ── Governor posture — tied to real state, not a raw counter ──
    pending_actions = len(ledger.get_actions_by_status(ActionStatus.PROPOSED))
    implemented = len(ledger.get_actions_by_status(ActionStatus.IMPLEMENTED))

    if tier_a_blockers > 0:
        posture = "BLOCKED"
        posture_color = "red"
        posture_detail = f"{tier_a_blockers} Tier A tracking blocker(s) — resolve before acting"
    elif real_opportunities > 0 and pending_actions < real_opportunities:
        posture = "ACTIVE"
        posture_color = "blue"
        posture_detail = f"{real_opportunities} substantive opportunit(ies) awaiting decision"
    elif pending_actions > 0:
        # Proposed tasks are queued — not "stable". Surface them explicitly so
        # the dashboard never reads green while decisions are waiting.
        posture = "ACTIVE"
        posture_color = "blue"
        posture_detail = f"{pending_actions} proposed action(s) awaiting your decision on the Task Board"
    elif implemented > 0:
        posture = "MONITORING"
        posture_color = "yellow"
        posture_detail = f"Measuring {implemented} in-flight action(s)"
    else:
        posture = "PRESERVATION"
        posture_color = "green"
        posture_detail = "Stable — no open opportunities or in-flight actions"

    # Compute AI-revised total from individual results
    ai_values = [
        r.get("ai_revised_value")
        for r in eval_data.get("results", [])
        if r.get("ai_revised_value") is not None
    ]
    ai_total = round(sum(ai_values), 2) if ai_values else None
    ai_analyzed_count = len(ai_values)
    ai_total_pages = len(eval_data.get("results", []))

    # Task alerts: tasks ready for measurement or approaching window end
    now = datetime.now()
    task_alerts = []
    for action in ledger.get_all_actions():
        if action.status not in (ActionStatus.IMPLEMENTED, ActionStatus.APPROVED):
            continue
        if not action.implemented_at:
            continue
        try:
            impl_dt = datetime.fromisoformat(action.implemented_at)
            window_end = impl_dt.timestamp() + (action.evaluation_window_days * 86400)
            days_remaining = max(0, int((window_end - now.timestamp()) / 86400))
            task_alerts.append({
                "action_id": action.action_id,
                "url": action.url,
                "action_type": action.action_type,
                "days_remaining": days_remaining,
                "evaluation_window_days": action.evaluation_window_days,
                "ready": days_remaining == 0,
            })
        except (ValueError, TypeError):
            continue

    return jsonify({
        "kpis": {
            # Raw URL count retained for reference, but the headline is the
            # deduped content-page count.
            "total_urls": eval_data.get("total_pages", 0),
            "content_pages": content_pages,
            # Replaced the meaningless ~93% "action rate" with counts of
            # substantive opportunities (fallback-assigned actions excluded).
            "real_opportunities": real_opportunities,
            "high_conf_opportunities": high_conf_opportunities,
            # EV over the SAME substantive set as real_opportunities (excludes
            # OBSERVE_ONLY/NO_ACTION/fallback), so the headline dollar figure and
            # the opportunity count are computed on the same population.
            "total_expected_value": round(substantive_expected_value, 2),
            "total_expected_value_all": eval_data.get("total_expected_value", 0),
            "ai_revised_total": ai_total,
            "ai_analyzed_count": ai_analyzed_count,
            "ai_total_pages": ai_total_pages,
        },
        "posture": {
            "mode": posture,
            "color": posture_color,
            "detail": posture_detail,
        },
        "regret_budget": {
            "used": regret_used,
            "total": regret_budget_total,
            "remaining": regret_remaining,
        },
        "tier_a_blockers": tier_a_blockers,
        "conversion": _conversion_snapshot(eval_data),
        "ledger_summary": ledger_summary,
        "task_alerts": task_alerts,
        "config": {
            "aov": config.get("profit_model", {}).get("aov", 53.19),
            "margin": config.get("profit_model", {}).get("gross_margin_low", 0.27),
            "regret_budget": regret_budget_total,
            "exploration_confidence_threshold": config.get("governance", {}).get("exploration_confidence_threshold", 0.55),
            "preservation_confidence_threshold": config.get("governance", {}).get("preservation_confidence_threshold", 0.75),
        },
        "last_run": eval_data.get("timestamp", "Never"),
    })


@app.route("/api/opportunities")
def api_opportunities():
    """Get ranked opportunity queue."""
    eval_path = DATA_PATH / "latest_evaluation.json"

    if not eval_path.exists():
        return jsonify({"opportunities": [], "message": "No evaluation data. Run workflow first."})

    # Serve from in-process cache when nothing the endpoint reads has changed.
    cache_key = _opportunities_cache_key()
    if _OPP_CACHE["key"] == cache_key and _OPP_CACHE["payload"] is not None:
        return jsonify(_OPP_CACHE["payload"])

    with open(eval_path) as f:
        eval_data = json.load(f)

    # Get URLs with active tasks (not closed) — these are already on the task board
    ledger = ActionLedger()
    active_task_urls = set()
    for status in (ActionStatus.PROPOSED, ActionStatus.APPROVED,
                   ActionStatus.IMPLEMENTED, ActionStatus.MEASURED):
        for action in ledger.get_actions_by_status(status):
            active_task_urls.add(action.url)

    # Deduplicate: normalize URLs to strip pagination/filter params,
    # keeping the entry with the highest priority_score for each canonical URL.
    raw_results = eval_data.get("results", [])
    seen = {}
    for r in raw_results:
        canonical = _normalize_url(r.get("url", ""))
        r["url"] = canonical  # Fix the URL in-place
        existing = seen.get(canonical)
        if existing is None:
            seen[canonical] = r
        else:
            # Keep the higher-priority row, but ACTUALLY merge the demand data from
            # both URL variants (previously the losing variant's impressions/clicks
            # were dropped, undercounting demand for paginated/filtered canonicals).
            merged_impr = (existing.get("gsc_impressions", 0) or 0) + (r.get("gsc_impressions", 0) or 0)
            merged_clicks = (existing.get("gsc_clicks", 0) or 0) + (r.get("gsc_clicks", 0) or 0)
            keep = r if r.get("priority_score", 0) > existing.get("priority_score", 0) else existing
            keep["gsc_impressions"] = merged_impr
            keep["gsc_clicks"] = merged_clicks
            seen[canonical] = keep

    all_results = list(seen.values())

    # Re-classify asset types from sitemap_types.json (source of truth).
    # This corrects stale classifications left over from old heuristic runs.
    # Also fix non-page resources (images, media) that were misclassified.
    _MEDIA_EXTS = {
        ".jpeg", ".jpg", ".png", ".gif", ".svg", ".webp", ".ico", ".bmp",
        ".pdf", ".css", ".js", ".woff", ".woff2", ".ttf", ".eot",
        ".mp4", ".webm", ".mp3", ".ogg", ".zip", ".gz",
    }
    sitemap_types_path = DATA_PATH / "sitemap_types.json"
    reclassified = 0

    # Fix media files misclassified as pages
    from urllib.parse import urlparse as _urlparse
    for r in all_results:
        url = r.get("url", "")
        ext = Path(_urlparse(url).path).suffix.lower()
        if ext in _MEDIA_EXTS and r.get("asset_type") != "other":
            r["asset_type"] = "other"
            reclassified += 1

    if sitemap_types_path.exists():
        try:
            with open(sitemap_types_path) as f:
                sitemap_types = json.load(f)
            for r in all_results:
                stype = sitemap_types.get(r.get("url", ""))
                if stype:
                    # Safety net: don't let sitemap override /blog/ URLs
                    # to "other" — some sitemaps put blog posts in generic
                    # sub-sitemaps (e.g. sitemap_pages.xml).
                    if stype == "other":
                        from urllib.parse import urlparse as _up
                        _path = _up(r.get("url", "").lower()).path
                        if "/blog" in _path or "/article" in _path:
                            stype = "blog"
                    if r.get("asset_type") != stype:
                        r["asset_type"] = stype
                        reclassified += 1
        except (json.JSONDecodeError, IOError):
            pass

    # Re-parse any ai_recommendations that were stored as raw_response
    # due to a bug where the dedup exception handler destroyed valid JSON
    config = load_config()
    ai_reparsed = 0
    for r in all_results:
        ai_rec = r.get("ai_recommendations")
        if isinstance(ai_rec, dict) and "raw_response" in ai_rec and len(ai_rec) == 1:
            try:
                raw = ai_rec["raw_response"].strip()
                # Strip markdown fences
                raw_lower = raw.lower()
                if raw_lower.startswith("```json"):
                    raw = raw[7:]
                elif raw.startswith("```"):
                    raw = raw[3:]
                if raw.rstrip().endswith("```"):
                    raw = raw.rstrip()[:-3]
                raw = raw.strip()
                # Find first { if there's a preamble
                if raw and raw[0] != '{':
                    brace_idx = raw.find('{')
                    if brace_idx >= 0:
                        raw = raw[brace_idx:]
                parsed = json.loads(raw)
                if isinstance(parsed, dict) and ("validity_audit" in parsed or "recommendations" in parsed):
                    r["ai_recommendations"] = parsed
                    # Recompute the value server-side (never trust the model's
                    # raw base.total) if it wasn't already set.
                    if r.get("ai_revised_value") is None:
                        _val, _meta = _recompute_ai_value(parsed, r, config)
                        if _val is not None:
                            r["ai_revised_value"] = _val
                            r["ai_value_meta"] = _meta
                    ai_reparsed += 1
            except (json.JSONDecodeError, Exception):
                pass  # Genuine parse failure — leave as raw_response

    # Persist cleanup if anything changed
    if len(all_results) < len(raw_results) or reclassified > 0 or ai_reparsed > 0:
        eval_data["results"] = all_results
        with open(eval_path, "w") as f:
            json.dump(eval_data, f, indent=2)
            f.write("\n")

    # Restore AI recommendations from durable storage if they were lost
    # during a re-evaluation run (which overwrites latest_evaluation.json)
    recs_path = DATA_PATH / "ai_recommendations.json"
    if recs_path.exists():
        try:
            with open(recs_path) as f:
                saved_recs = json.load(f)
            ai_restored = 0
            for r in all_results:
                url = r.get("url", "")
                saved = saved_recs.get(url)
                if saved and not r.get("ai_recommendations"):
                    r["ai_recommendations"] = saved.get("ai_recommendations")
                    r["ai_reproducibility"] = saved.get("ai_reproducibility")
                    r["ai_timestamp"] = saved.get("ai_timestamp")
                    if saved.get("ai_revised_value") is not None and r.get("ai_revised_value") is None:
                        r["ai_revised_value"] = saved["ai_revised_value"]
                    ai_restored += 1
            if ai_restored > 0:
                print(f"[AI-PERSIST] Restored {ai_restored} AI recommendations from durable storage")
        except (json.JSONDecodeError, IOError):
            pass

    # Return all evaluated pages, mark active tasks and SERP data availability.
    # Load the SERP cache once (not once-per-query) to avoid an N+1 file read.
    serp_keys = serp_client.get_cached_query_set()
    for r in all_results:
        r["has_active_task"] = r.get("url", "") in active_task_urls
        # Check SERP data coverage for this opportunity
        top_q = r.get("top_queries", [])[:5]
        serp_count = sum(1 for q in top_q if q.get("query", "").lower().strip() in serp_keys)
        r["serp_coverage"] = serp_count
        r["serp_total"] = len(top_q)

    # Sort: actionable items first (by priority), then observe, then no-action
    action_order = {"NO_ACTION": 2, "OBSERVE_ONLY": 1}
    all_results.sort(
        key=lambda x: (
            action_order.get(x.get("recommended_action", ""), 0),
            -(x.get("priority_score", 0)),
        )
    )

    # Demand-signal thresholds from the site's OWN impression distribution
    # (percentiles) rather than fixed 1000/500/300 guesses — self-calibrating.
    demand_thresholds = None
    try:
        from src.analysis.site_benchmarks import impression_percentiles
        pctl = impression_percentiles(all_results)
        if pctl:
            demand_thresholds = {"trapped": pctl["p90"], "near": pctl["p75"],
                                 "untapped": pctl["p50"], "source": "site_percentiles"}
    except Exception:
        pass

    payload = {
        "opportunities": all_results,
        "total": len(all_results),
        "actionable": sum(1 for r in all_results if r.get("recommended_action") not in ("NO_ACTION", "OBSERVE_ONLY", None)),
        "active_tasks": len(active_task_urls),
        "demand_thresholds": demand_thresholds,
    }
    # Cache under the post-writeback signature so the next identical request
    # (same underlying files) is served from memory.
    _OPP_CACHE["key"] = _opportunities_cache_key()
    _OPP_CACHE["payload"] = payload
    return jsonify(payload)


@app.route("/api/tasks")
def api_tasks():
    """Get task board data.

    Three-column model:
      proposed   — Governor recommendations awaiting human decision
      implemented — Approved & in-flight, waiting for evaluation window
      closed     — Measured (auto or manual) with outcome recorded

    Legacy APPROVED tasks map to implemented, MEASURED to closed.
    """
    ledger = ActionLedger()
    now = datetime.now()

    tasks_by_status = {
        "proposed": [],
        "implemented": [],
        "closed": [],
    }

    # Map old granular statuses into the 3-column model
    column_map = {
        "proposed": "proposed",
        "approved": "implemented",
        "implemented": "implemented",
        "measured": "closed",
        "closed": "closed",
    }

    for action in ledger.get_all_actions():
        column = column_map.get(action.status.value, "proposed")
        rec = action.recommendation_json or {}

        # A closed card "sent back to pool" is archived off the board: the
        # ledger record persists (Learning keeps the measured outcome) but the
        # card no longer occupies the Closed column — "sent back" should look
        # like leaving.
        if column == "closed" and rec.get("released_at"):
            continue

        # Calculate days remaining in evaluation window
        days_remaining = None
        if action.implemented_at and action.status in (ActionStatus.IMPLEMENTED, ActionStatus.APPROVED):
            try:
                impl_dt = datetime.fromisoformat(action.implemented_at)
                window_end = impl_dt.timestamp() + (action.evaluation_window_days * 86400)
                days_remaining = max(0, int((window_end - now.timestamp()) / 86400))
            except (ValueError, TypeError):
                pass

        tasks_by_status[column].append({
            "action_id": action.action_id,
            "url": action.url,
            "action_type": action.action_type,
            "score_type": action.score_type,
            "score_value": round(action.score_value, 2),
            "confidence": round(action.confidence, 2),
            "created_at": action.created_at,
            "implemented_at": action.implemented_at,
            "evaluation_window_days": action.evaluation_window_days,
            "days_remaining": days_remaining,
            "outcome": action.outcome.value if action.outcome else None,
            "outcome_metrics": action.outcome_metrics,
            "baseline_metrics": action.baseline_metrics,
            "notes": action.notes,
            "risk_level": rec.get("risk_level", "low"),
            "mode": rec.get("mode"),
            "primary_constraint": rec.get("primary_constraint"),
            "asset_type": rec.get("asset_type"),
            "implementation_steps": rec.get("implementation_steps", []),
            "implementation_summary": rec.get("implementation_summary", ""),
            "demand_score": rec.get("demand_score"),
            # Full opportunity context for modal parity
            "constraints": rec.get("constraints", []),
            "top_queries": rec.get("top_queries", []),
            "page_metadata": rec.get("page_metadata", {}),
            "ai_recommendations": rec.get("ai_recommendations"),
            "ai_reproducibility": rec.get("ai_reproducibility"),
            "issues": rec.get("issues", []),
            "rollback_plan": rec.get("rollback_plan", ""),
            "learning_reference": rec.get("learning_reference", ""),
            "capture_class": rec.get("capture_class", ""),
            "intent_score": rec.get("intent_score"),
            "visibility_score": rec.get("visibility_score"),
            # Metrics + scorecard + candidates for opportunity/task parity
            "recommended_action": action.action_type,
            "expected_value": round(action.score_value, 2),
            "gsc_impressions": rec.get("gsc_impressions"),
            "gsc_clicks": rec.get("gsc_clicks"),
            "gsc_ctr": rec.get("gsc_ctr"),
            "gsc_position": rec.get("gsc_position"),
            "ga4_revenue": rec.get("ga4_revenue"),
            "ga4_sessions": rec.get("ga4_sessions"),
            "ga4_engagement_rate": rec.get("ga4_engagement_rate"),
            "ga4_purchases": rec.get("ga4_purchases"),
            "ga4_bounce_rate": rec.get("ga4_bounce_rate"),
            "page_quality": rec.get("page_quality"),
            "all_candidates": rec.get("all_candidates", []),
            "cwv": rec.get("cwv"),
            "trend": rec.get("trend"),
            # Variant tracking
            "active_variant_index": action.active_variant_index,
            "variant_outcomes": action.variant_outcomes,
            "variants": _get_variants(action),
            "baseline_captured": action.baseline_metrics is not None,
        })

    # Newest first within each column so a just-added task (e.g. from the
    # Playbook "+ Task" button) appears at the TOP of Proposed, not buried.
    for col in tasks_by_status.values():
        col.sort(key=lambda t: t.get("created_at") or "", reverse=True)

    return jsonify(tasks_by_status)


def _persist_action(data, status=None):
    """Create an ActionRecord from an opportunity/task payload and add it to the
    ledger (Task Board). Returns the new action_id.

    status defaults to PROPOSED (an opportunity awaiting a human decision). Pass
    ActionStatus.APPROVED for tasks the operator DELIBERATELY adopted (Do This Next
    "Start", Click Yield "Track & monitor") so they land in the In-Progress column
    instead of sitting in Proposed demanding a redundant second approval.

    Shared by /api/opportunities/approve and /api/playbook/add-task so both
    produce identically-shaped task records with the same fingerprint logic.
    """
    ledger = ActionLedger()

    from src.ledger.action_ledger import ActionFingerprint, ActionRecord
    import uuid

    # Derive fingerprint dimensions from the opportunity data. The frontend
    # historically sent page_type/intent_cluster/action_surface that don't
    # exist on the opportunity object, so they always defaulted to
    # unknown/unknown/other and collapsed all learning into one bucket.
    # Derive them server-side from asset_type / revenue / action instead.
    asset_type = (data.get("asset_type") or "other").lower()
    action_type_str = data.get("action", "OBSERVE_ONLY")
    revenue = data.get("ga4_revenue") or 0

    page_type = data.get("page_type")
    if not page_type or page_type == "unknown":
        page_type = asset_type if asset_type != "other" else "unknown"

    intent_cluster = data.get("intent_cluster")
    if not intent_cluster or intent_cluster == "unknown":
        if revenue and revenue > 0:
            intent_cluster = "transactional"
        elif asset_type in ("product", "category"):
            intent_cluster = "commercial"
        elif asset_type == "blog":
            intent_cluster = "informational"
        else:
            intent_cluster = "unknown"

    action_surface = data.get("action_surface")
    if not action_surface or action_surface == "other":
        _SURFACE_MAP = {
            "TITLE_META_TEST": "title",
            "CANONICAL_FIX": "canonical",
            "INTERNAL_LINK_REALLOCATION": "links",
            "INTERNAL_LINKING": "links",
            "VISIBILITY_FIX": "visibility",
            "HTML_STRUCTURAL_FIX": "html",
            "PAGE_SPEED_FIX": "performance",
            "CONTENT_CLARIFY": "content",
            "CONTENT_PRUNE": "content",
            "PAGE_REINVESTMENT": "content",
            "CONSOLIDATION_REVIEW": "content",
            "SCHEMA_MARKUP": "html",
        }
        action_surface = _SURFACE_MAP.get(action_type_str, "other")

    # Create fingerprint from opportunity data
    fingerprint = ActionFingerprint(
        page_type=page_type,
        intent_cluster=intent_cluster,
        action_surface=action_surface,
        action_type=action_type_str,
    )

    # Generate action ID
    action_id = f"ACT-{uuid.uuid4().hex[:8].upper()}"

    # Create action record — store full context for task board display
    action = ActionRecord(
        action_id=action_id,
        url=data.get("url", ""),
        action_type=data.get("action", "OBSERVE_ONLY"),
        score_type=data.get("score_type", "EV"),
        score_value=data.get("expected_value", 0),
        confidence=data.get("confidence", 0.5),
        fingerprint=fingerprint,
        recommendation_json={
            "mode": data.get("mode"),
            "risk_level": data.get("risk_level"),
            "implementation_steps": data.get("implementation_steps", []),
            "source": data.get("source", "manual"),
            "dedup_key": data.get("dedup_key"),
            "primary_constraint": data.get("primary_constraint"),
            "asset_type": data.get("asset_type"),
            "demand_score": data.get("demand_score"),
            "implementation_summary": data.get("implementation_summary"),
            # Full opportunity context for the task board modal
            "constraints": data.get("constraints", []),
            "top_queries": data.get("top_queries", []),
            "page_metadata": data.get("page_metadata", {}),
            "ai_recommendations": data.get("ai_recommendations"),
            "ai_reproducibility": data.get("ai_reproducibility"),
            "issues": data.get("issues", []),
            "rollback_plan": data.get("rollback_plan", ""),
            "learning_reference": data.get("learning_reference", ""),
            "capture_class": data.get("capture_class", ""),
            "intent_score": data.get("intent_score"),
            "visibility_score": data.get("visibility_score"),
            # Raw metrics + scorecard + candidates so the task view matches
            # the opportunity view (plain-English summary, metrics, badges).
            "gsc_impressions": data.get("gsc_impressions"),
            "gsc_clicks": data.get("gsc_clicks"),
            "gsc_ctr": data.get("gsc_ctr"),
            "gsc_position": data.get("gsc_position"),
            "ga4_revenue": data.get("ga4_revenue"),
            "ga4_sessions": data.get("ga4_sessions"),
            "ga4_engagement_rate": data.get("ga4_engagement_rate"),
            "ga4_purchases": data.get("ga4_purchases"),
            "ga4_bounce_rate": data.get("ga4_bounce_rate"),
            "page_quality": data.get("page_quality"),
            "all_candidates": data.get("all_candidates", []),
            "cwv": data.get("cwv"),
            "trend": data.get("trend"),
        },
        status=status or ActionStatus.PROPOSED,
    )

    # Add to ledger
    ledger.add_action(action)
    return action_id


@app.route("/api/opportunities/approve", methods=["POST"])
def api_approve_opportunity():
    """Approve an opportunity and create a proposed action."""
    data = request.json
    action_id = _persist_action(data)
    return jsonify({
        "success": True,
        "action_id": action_id,
        "message": f"Action {action_id} created and added to Task Board",
    })


_HEADING_TAG_RE = re.compile(r"<h[2-4][^>]*>(.*?)</h[2-4]>", re.IGNORECASE | re.DOTALL)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")


def _extract_headings(above_fold_html):
    """Pull real section headings from an above_fold_html snippet.

    Backward-compat fallback for evaluation data crawled before headings were
    captured as a first-class field. Returns cleaned h2/h3/h4 text.
    """
    if not above_fold_html:
        return []
    out = []
    for m in _HEADING_TAG_RE.findall(above_fold_html):
        text = _TAG_STRIP_RE.sub("", m)
        text = re.sub(r"\s+", " ", text).strip()
        if 2 < len(text) <= 90 and text not in out:
            out.append(text)
    return out


@app.route("/api/ai/recommend", methods=["POST"])
def api_ai_recommend():
    """Get AI-powered SEO recommendations for a page.

    Uses cached crawl data from evaluation results (page_metadata)
    instead of re-fetching the page live.
    """
    import os
    import httpx

    data = request.json
    url = data.get("url")
    opportunity = data.get("opportunity", {})

    if not url:
        return jsonify({"error": "URL required"}), 400

    config = load_config()
    ai_config = config.get("ai", {})
    gov_config = config.get("governance", {})

    # Lane-aware confidence thresholds from admin config
    exploration_threshold = gov_config.get("exploration_confidence_threshold", 0.55)
    preservation_threshold = gov_config.get("preservation_confidence_threshold", 0.75)

    model = ai_config.get("model", "gpt-4o-mini")

    # Resolve the correct API key based on the selected model
    if model.startswith("claude-"):
        api_key_env = "ANTHROPIC_API_KEY"
    else:
        api_key_env = ai_config.get("api_key_env", "OPENAI_API_KEY")
    api_key = os.environ.get(api_key_env)
    if not api_key:
        return jsonify({"error": f"AI API key not configured. Set {api_key_env} environment variable."}), 400
    temperature = ai_config.get("temperature", 0.4)
    max_tokens = ai_config.get("max_tokens", 4500)
    timeout_sec = ai_config.get("timeout", 120)
    max_queries = ai_config.get("max_queries_in_prompt", 0)
    min_context = ai_config.get("min_context_fields", 3)

    # ── Page metadata from frontend (populated by Fetch Page button) ──
    pm = opportunity.get("page_metadata", {})
    print(f"[AI-DEBUG] page_metadata keys received: {list(pm.keys())}")
    print(f"[AI-DEBUG] body_html in pm: {'body_html' in pm}, length: {len(pm.get('body_html', ''))}")

    # Fallback: if body_html missing from POST (browser cache), read from persisted data
    if not pm.get("body_html"):
        try:
            eval_path = DATA_PATH / "latest_evaluation.json"
            if eval_path.exists():
                import json as _json_fb
                with open(eval_path) as _f:
                    _eval = _json_fb.load(_f)
                for _r in _eval.get("results", []):
                    if _r.get("url") == url:
                        _persisted_pm = _r.get("page_metadata", {})
                        _body = _persisted_pm.get("body_html", "")
                        if _body:
                            pm["body_html"] = _body
                            print(f"[AI-DEBUG] body_html recovered from persisted data: {len(_body)} chars")
                        break
        except Exception:
            pass
    cached_title = pm.get("title", "")
    cached_h1 = pm.get("h1", "")
    cached_meta = pm.get("meta_description", "")
    cached_canonical = pm.get("canonical_url", "")
    cached_word_count = pm.get("word_count", 0)
    cached_content_preview = pm.get("content_preview", "")

    # HARD GATE: never analyze a page we have no HTML for. Without crawl data the
    # model can't see the title/H1/content and will hallucinate findings like
    # "add a title" for a page that already has one. Require real crawl data.
    if not pm.get("has_crawl_data") and not (
            (cached_title or "").strip()
            or (cached_content_preview or "").strip()
            or pm.get("body_html")):
        return jsonify({
            "error": ("This page hasn't been crawled, so there's no HTML to analyze. "
                      "Click 'Fetch Page' / 'Re-fetch' above to crawl it first, then re-run AI. "
                      "Analyzing with no crawl data produces false findings (e.g. 'add a title' "
                      "when the title already exists)."),
            "needs_crawl": True,
        }), 422

    # Is the current title already adequate? (present, 25-65 chars, covers the
    # primary query). If so, the AI must not manufacture a title test — this is
    # the recurring "reword the title into the one it already is" noise.
    import re as _re_ad
    _cur_title = (cached_title or "").strip()
    _tq = opportunity.get("top_queries", [])
    _top_q = (_tq[0].get("query", "") if _tq else "").lower()
    _title_adequate = bool(_cur_title) and 25 <= len(_cur_title) <= 65
    if _title_adequate and _top_q:
        _qw = [w for w in _re_ad.findall(r"[a-z0-9]+", _top_q) if len(w) > 2]
        if _qw and sum(1 for w in _qw if w in _cur_title.lower()) / len(_qw) < 0.5:
            _title_adequate = False
    title_adequacy_note = ""
    if _title_adequate:
        title_adequacy_note = (
            f"\n\nTITLE ALREADY ADEQUATE: The current title is present, well-sized "
            f"({len(_cur_title)} chars), and already covers the primary query. Do NOT "
            f"propose a TITLE_META_TEST unless you name a SPECIFIC concrete defect "
            f"(wrong intent, missing key term, factual error). Rewording it into a "
            f"near-identical variant is NOT a valid action — prefer NO_ACTION on the "
            f"title and focus on other levers (schema, internal links, content)."
        )

    page_analysis = {
        "title": cached_title,
        "meta_description": cached_meta,
        "canonical_url": cached_canonical,
        "h1": cached_h1,
        "word_count": cached_word_count,
        "content_preview": cached_content_preview,
        "has_crawl_data": pm.get("has_crawl_data", False),
    }

    # ── Confidence short-circuit ─────────────────────────────────
    # Gate on ACTION confidence (already lane-gated by the evaluator),
    # not data_confidence (raw data quality score).  The evaluator
    # already verified that action_confidence ≥ threshold before
    # recommending an action, so re-gating on the lower data_confidence
    # here would silently block pages that the evaluator approved.
    #
    # When force_analysis=True (batch mode), skip this gate entirely
    # so every page gets an AI estimate regardless of confidence.
    force_analysis = data.get("force_analysis", False)
    confidence = opportunity.get("action_confidence", opportunity.get("confidence", 0))
    if not force_analysis and confidence < exploration_threshold:
        return jsonify({
            "success": True,
            "url": url,
            "page_analysis": page_analysis,
            "recommendations": {
                "summary": (
                    f"Confidence {confidence:.2f} is below the {exploration_threshold} minimum for any action lane. "
                    f"No action recommended."
                ),
                "validity_audit": {},
                "funnel_analysis": {},
                "constraint_accountability": {},
                "recommendations": [{
                    "action_type": "NO_ACTION",
                    "diagnosed_constraint": "Confidence below threshold",
                    "exact_changes": "None — confidence too low for any action lane.",
                    "why_this_works": (
                        f"System confidence is {confidence:.2f}, below {exploration_threshold} (EXPLORATION) "
                        f"and {preservation_threshold} (PRESERVATION). EV: ${opportunity.get('expected_value', 0):.2f}."
                    ),
                    "risk_level": "low",
                    "rollback_plan": "N/A — no action taken.",
                    "measurement": {
                        "primary_metric": "N/A",
                        "expected_direction": "stable",
                        "evaluation_window": "N/A",
                        "stop_threshold": "N/A",
                        "continue_threshold": "N/A",
                    },
                }],
                "no_actions": [
                    "All elements: confidence too low for safe evaluation"
                ],
            },
        })

    # ── Required context validation ──────────────────────────────
    critical_context = {
        "has_url": bool(url),
        "has_asset_type": bool(opportunity.get("asset_type")),
        "has_performance": bool(
            opportunity.get("top_queries")
            or opportunity.get("demand_score") is not None
        ),
        "has_constraint": bool(opportunity.get("primary_constraint")),
        "has_page_metadata": bool(
            pm.get("has_crawl_data")
            and (pm.get("title") or pm.get("h1"))
        ),
    }

    missing_critical = [k for k, v in critical_context.items() if not v]

    if len(missing_critical) >= min_context:
        return jsonify({
            "success": True,
            "url": url,
            "page_analysis": page_analysis,
            "recommendations": {
                "no_action": True,
                "reason": "Insufficient context for safe recommendation.",
                "missing_context": missing_critical,
            },
        })

    # ── Build structured inputs per new AI Recommendation spec ──
    asset_type = opportunity.get("asset_type", "other").upper()
    page_type = asset_type.lower()
    if page_type not in ("product", "category", "blog"):
        page_type = "other"

    # ── 1) Constraint evidence ──────────────────────────────────
    # Patch stale constraint descriptions with live data when available.
    # The batch evaluation may have run without --crawl, producing "0 outlinks"
    # even when the page has real outlinks (discovered via live Fetch Page).
    live_outlinks = pm.get("internal_outlinks", [])
    live_outlink_count = len(live_outlinks) if live_outlinks else 0

    constraint_list = []
    if opportunity.get("constraints"):
        for c in opportunity.get("constraints", []):
            ctype = c.get("constraint_type", "unknown")
            desc = c.get("description", "")
            severity = c.get("severity", "medium")

            # Override stale weak_funnel_routing when live outlinks exist
            if ctype == "weak_funnel_routing" and live_outlink_count >= 3:
                desc = (
                    f"[OVERRIDDEN BY LIVE DATA] Batch evaluation reported 0 outlinks, "
                    f"but live fetch found {live_outlink_count} content outlinks. "
                    f"Routing may still need improvement but is not absent."
                )
                severity = "low"

            # Enrich vague cannibalization with competing page URLs from evidence
            if ctype == "cannibalization":
                evidence = c.get("evidence", {})
                competing = evidence.get("competing_pages", [])
                query = evidence.get("query", "")
                if competing:
                    pages_str = ", ".join(competing[:3])
                    desc = f"Query '{query}' also targets: {pages_str}"

            constraint_list.append(
                f"- [{severity}] {ctype}: {desc}"
            )
    constraints_str = "\n".join(constraint_list) if constraint_list else "None detected."

    # ── 2) GSC query data ───────────────────────────────────────
    gsc_lines = []
    if opportunity.get("top_queries"):
        queries = opportunity.get("top_queries", [])
        for q in (queries[:max_queries] if max_queries else queries):
            gsc_lines.append(
                f'  {{query: "{q.get("query")}", impressions: {q.get("impressions", 0)}, '
                f'clicks: {q.get("clicks", 0)}, position: {q.get("position", 0)}, '
                f'ctr: {q.get("ctr", 0)}%}}'
            )
    gsc_str = "\n".join(gsc_lines) if gsc_lines else "null"

    # ── 2b) Server-side CTR context ────────────────
    # Provide CTR analysis as context, not a mandate — the AI should weigh
    # whether a title change would actually help vs other explanations
    # (SERP features, intent mismatch, Google title rewrites, etc.)
    ctr_suppression_flag = ""
    if opportunity.get("top_queries"):
        queries = opportunity.get("top_queries", [])
        total_impressions = sum(q.get("impressions", 0) for q in queries)
        total_clicks = sum(q.get("clicks", 0) for q in queries)
        if total_impressions > 500:
            actual_ctr = (total_clicks / total_impressions) * 100 if total_impressions else 0
            weighted_pos = sum(
                q.get("position", 50) * q.get("impressions", 0) for q in queries
            ) / total_impressions if total_impressions else 50
            # Site's own CTR at this position (percent), not an industry average.
            try:
                from src.analysis.site_benchmarks import site_expected_ctr
                expected_ctr = site_expected_ctr(weighted_pos) * 100
            except Exception:
                expected_ctr_map = {1: 28, 2: 15, 3: 10, 4: 7, 5: 5, 6: 4, 7: 3, 8: 2.5, 9: 2, 10: 1.5}
                expected_ctr = expected_ctr_map.get(round(weighted_pos), max(0.5, 30 / (weighted_pos + 1)))
            suppression_ratio = expected_ctr / actual_ctr if actual_ctr > 0 else 999

            if suppression_ratio > 2:
                ctr_suppression_flag = (
                    f"\n\nCTR ANALYSIS (informational — NOT a mandate to change titles):\n"
                    f"Actual CTR: {actual_ctr:.2f}%, position-expected: {expected_ctr:.1f}% "
                    f"(position {weighted_pos:.1f}, {total_impressions:,} impressions).\n"
                    f"NOTE: Expected CTR benchmarks are industry averages. Lower CTR may be normal due to:\n"
                    f"- SERP features (shopping, featured snippets, AI overviews) reducing organic clicks\n"
                    f"- Google rewriting the title tag in search results\n"
                    f"- Query-type differences (navigational vs informational)\n"
                    f"Only recommend TITLE_META_TEST if you can identify a SPECIFIC problem with the "
                    f"current title (wrong intent, missing key term, worse angle than SERP competitors) "
                    f"— NOT just because CTR is below a benchmark.\n"
                )

    # ── 2c) Past action outcomes for this URL ────────────────
    # Include what was previously tried on this page and whether it worked
    action_history_str = ""
    try:
        ledger = ActionLedger()
        past_actions = ledger.get_actions_by_url(url)
        if past_actions:
            history_lines = []
            for pa in sorted(past_actions, key=lambda a: a.created_at or "", reverse=True)[:10]:
                outcome_str = ""
                if pa.is_complete and pa.outcome:
                    outcome_str = f" → outcome: {pa.outcome.value}"
                elif pa.status:
                    outcome_str = f" → status: {pa.status.value}"
                history_lines.append(
                    f"  - {pa.action_type} ({pa.created_at[:10] if pa.created_at else '?'}){outcome_str}"
                    f"{': ' + pa.description[:80] if pa.description else ''}"
                )
            action_history_str = (
                "\n\npast_actions_on_this_page (CRITICAL — learn from what was already tried):\n"
                + "\n".join(history_lines) + "\n"
                "RULE: If a TITLE_META_TEST was previously tried on this page and the outcome was "
                "NEGATIVE or NEUTRAL, do NOT recommend another TITLE_META_TEST unless you can explain "
                "specifically what was wrong with the previous attempt and why yours would differ.\n"
            )
    except Exception:
        pass

    # ── 3) Internal outlinks from page metadata ─────────────────
    outlinks = pm.get("internal_outlinks", [])
    outlinks_lines = []
    for ol in outlinks[:30]:  # Limit to 30 links for prompt size
        outlinks_lines.append(
            f'  {{target_url: "{ol.get("target_url", "")}", '
            f'anchor_text: "{ol.get("anchor_text", "")}", '
            f'location: "{ol.get("location", "body")}"}}'
        )
    outlinks_str = "\n".join(outlinks_lines) if outlinks_lines else "null (NO CRAWL DATA — run evaluation with crawl to get link data. Do NOT suggest internal links without this data.)"

    # Build explicit blocklist of existing outlink target URLs for dedup enforcement
    existing_outlink_urls = sorted(set(
        ol.get("target_url", "") for ol in outlinks
    )) if outlinks else []
    if existing_outlink_urls:
        outlink_blocklist_section = (
            "\nBLOCKLIST -- the following URLs are ALREADY linked from this page.\n"
            "Do NOT recommend any of these as target_urls. They are NOT new links:\n"
            + "\n".join(f"  - {u}" for u in existing_outlink_urls) + "\n"
            "If the weak_funnel_routing constraint says '0 outlinks', IGNORE that number -- the outlinks above are the real data.\n"
        )
    else:
        outlink_blocklist_section = ""

    # ── 4) Business context — prefer the site's MEASURED values ──────
    profit_cfg = config.get("profit_model", {})
    biz_ctx = config.get("business_context", {})
    aov, cvr, _m, _bm_src = _biz_params(config, opportunity.get("asset_type"))
    margin_low = profit_cfg.get("gross_margin_low", 0.25)
    margin_high = profit_cfg.get("gross_margin_high", 0.30)
    break_even_roas = biz_ctx.get("break_even_roas", round(1.0 / margin_low, 1) if margin_low else 4.0)
    product_families = biz_ctx.get("product_families", [
        "name trains", "puzzles", "step stools", "books", "blocks", "rugs",
        "wooden toys", "play kitchens", "art supplies",
    ])

    business_context_str = (
        f"AOV: ${aov:.2f} ({'measured from GA4' if _bm_src == 'measured' else 'config default'})\n"
        f"Site conversion rate (use THIS, not an assumed 2%): {cvr*100:.2f}%\n"
        f"Gross margin range: {margin_low*100:.0f}%–{margin_high*100:.0f}%\n"
        f"Break-even ROAS: {break_even_roas}\n"
        f"Product families: {', '.join(product_families)}"
    )

    # ── 5) Available target pages — auto-populated from evaluation data ──
    # Stop words — only true grammatical filler with zero topical signal.
    # Do NOT include product attributes (personalized, custom, wooden, name)
    # or audience terms (kids, toddler) — those carry real SEO meaning.
    _QUERY_STOP_WORDS = {
        "for", "the", "and", "with", "how", "what", "why", "are",
        "can", "from", "that", "this", "your", "our", "all", "has",
        "its", "you", "was", "get", "not", "but", "will", "more",
        "buy", "shop", "free", "shipping", "sale", "price",
        "online", "store", "review", "reviews",
        "best", "top", "new", "usa", "2024", "2025", "2026",
    }

    # Read all crawled pages from evaluation so AI knows what actually exists
    eval_path = DATA_PATH / "latest_evaluation.json"
    site_pages = {"category": [], "product": [], "blog": [], "other": []}
    if eval_path.exists():
        try:
            with open(eval_path) as f:
                eval_data = json.load(f)

            # Collect the target page's query terms for overlap scoring
            target_queries_set = set()
            for q in opportunity.get("top_queries", []):
                for word in q.get("query", "").lower().split():
                    if len(word) > 2 and word not in _QUERY_STOP_WORDS:
                        target_queries_set.add(word)

            # Build reverse link index: which pages already link TO the target?
            # These should NOT be recommended as inbound link sources.
            # Normalize URLs to handle relative paths, www/non-www, http/https.
            from urllib.parse import urlparse, urljoin
            def _norm_for_compare(u, base_url=""):
                """Normalize URL for comparison: resolve relative, strip scheme/www/trailing slash."""
                if not u:
                    return ""
                # Resolve relative URLs against the base
                if not u.startswith(("http://", "https://")):
                    if base_url:
                        u = urljoin(base_url, u)
                    else:
                        u = urljoin(_site_base_url(config), u)
                parsed = urlparse(u.lower())
                netloc = parsed.netloc.replace("www.", "")
                path = parsed.path.rstrip("/") or "/"
                return f"{netloc}{path}"

            target_norm = _norm_for_compare(url)
            already_links_to_target = set()
            for r in eval_data.get("results", []):
                r_url = r.get("url", "")
                r_pm = r.get("page_metadata", {})
                r_outlinks = r_pm.get("internal_outlinks", [])
                for ol in r_outlinks:
                    ol_target = ol.get("target_url", "")
                    if _norm_for_compare(ol_target, r_url) == target_norm:
                        already_links_to_target.add(r_url)
                        break

            for r in eval_data.get("results", []):
                r_url = r.get("url", "")
                if r_url == url:
                    continue  # Skip the current page
                r_type = r.get("asset_type", "other").lower()
                if r_type not in site_pages:
                    r_type = "other"
                pm_r = r.get("page_metadata", {})
                title_r = pm_r.get("title", "") or pm_r.get("h1", "")
                # Include basic performance signal for prioritization
                ev = r.get("expected_value", 0)

                # GSC metrics for this page (flat fields in evaluation results)
                impressions = r.get("gsc_impressions", 0) or 0
                clicks = r.get("gsc_clicks", 0) or 0
                avg_pos = r.get("gsc_position", 0) or 0

                # Query overlap: count how many query words this page shares
                # with the target page (topical relevance signal)
                r_queries = r.get("top_queries", [])
                r_query_words = set()
                for rq in r_queries:
                    for word in rq.get("query", "").lower().split():
                        if len(word) > 2 and word not in _QUERY_STOP_WORDS:
                            r_query_words.add(word)
                overlap = len(target_queries_set & r_query_words)

                # Mark if this page already links to the target
                has_inbound = r_url in already_links_to_target

                # Real section headings for this source page, so link-placement
                # suggestions cite sections that ACTUALLY exist (not invented).
                # Prefer the stored headings list; fall back to parsing the
                # above_fold_html for eval data that predates heading capture.
                r_headings = pm_r.get("headings") or []
                if not r_headings:
                    r_headings = _extract_headings(pm_r.get("above_fold_html", ""))

                site_pages[r_type].append({
                    "url": r_url,
                    "title": title_r[:80],
                    "ev": round(ev, 2) if ev else 0,
                    "impressions": impressions,
                    "clicks": clicks,
                    "position": round(avg_pos, 1) if avg_pos else 0,
                    "query_overlap": overlap,
                    "already_links_to_target": has_inbound,
                    "headings": r_headings[:12],
                    "top_queries_summary": ", ".join(
                        rq.get("query", "") for rq in r_queries[:5]
                    ) if r_queries else "",
                })
        except Exception:
            pass

    # Filter out URLs that already appear as outlinks on this page.
    # This prevents the AI from recommending links that already exist,
    # even if it ignores the prompt rules.
    existing_outlink_url_set = set(ol.get("target_url", "") for ol in outlinks)

    # Format site map — compact but informative, with linking signals
    target_pages_str = ""
    inbound_blocklist_urls = []
    for ptype in ("category", "product", "blog"):
        pages = site_pages.get(ptype, [])
        if pages:
            # Remove pages already linked from this page (outbound dedup)
            pages = [p for p in pages if p["url"] not in existing_outlink_url_set]
            # Separate pages that already link to target (inbound dedup)
            already_linking = [p for p in pages if p.get("already_links_to_target")]
            available = [p for p in pages if not p.get("already_links_to_target")]
            inbound_blocklist_urls.extend(p["url"] for p in already_linking)
            # Compute linking_score — overlap is the dominant factor (squared),
            # impressions dampened by log to prevent raw traffic from dominating.
            # Formula: overlap² × (11 - position) × log2(1 + impressions)
            import math
            for p in available:
                pos_factor = max(1, 11 - p["position"]) if p["position"] > 0 else 1
                overlap_sq = p["query_overlap"] ** 2 if p["query_overlap"] > 0 else 0.1
                impr_log = math.log2(1 + p["impressions"]) if p["impressions"] > 0 else 0.1
                p["linking_score"] = overlap_sq * pos_factor * impr_log
            # Sort by linking score descending, show top 30
            available.sort(key=lambda p: p["linking_score"], reverse=True)
            target_pages_str += f"\n{ptype.upper()} pages ({len(available)} available, {len(already_linking)} already link to this page):\n"
            for idx, p in enumerate(available[:30]):
                queries_tag = f'  queries=[{p["top_queries_summary"]}]' if p.get("top_queries_summary") else ''
                target_pages_str += (
                    f'  - {p["url"]}  [{p["title"]}]  '
                    f'EV=${p["ev"]}  impr={p["impressions"]}  '
                    f'pos={p["position"]}  overlap={p["query_overlap"]}  '
                    f'link_score={p["linking_score"]:.0f}{queries_tag}\n'
                )
                # Real section headings for the strongest candidates so the AI
                # can cite an ACTUAL section for placement instead of inventing one.
                headings = p.get("headings") or []
                if idx < 15:
                    if headings:
                        sections_str = " | ".join(headings[:8])
                        target_pages_str += f'      sections=[{sections_str}]\n'
                    else:
                        target_pages_str += '      sections=[none captured — do NOT invent one]\n'
            if len(available) > 30:
                target_pages_str += f"  ... and {len(available) - 30} more\n"

    if not target_pages_str:
        target_pages_str = "null (no evaluation data — run evaluation first)"

    # ── 5b) Moz authority metrics ─────────────────────────────
    # Fetch DA, PA, referring domains for the target page.
    # Uses 30-day cache to stay within 50 calls/month budget.
    moz_str = "null (Moz API not configured)"
    try:
        moz = MozClient()
        if moz.api_token:
            moz_metrics = moz.get_url_metrics(url)
            if moz_metrics:
                moz_str = (
                    f"domain_authority: {moz_metrics.get('domain_authority', 0)}\n"
                    f"page_authority: {moz_metrics.get('page_authority', 0)}\n"
                    f"spam_score: {moz_metrics.get('spam_score', 0)}\n"
                    f"root_domains_to_page: {moz_metrics.get('root_domains_to_page', 0)}\n"
                    f"external_pages_to_page: {moz_metrics.get('external_pages_to_page', 0)}\n"
                    f"cached: {moz_metrics.get('cached', False)}"
                )
            else:
                moz_str = "null (API call failed or returned empty)"
    except Exception as exc:
        print(f"[MozClient] Error fetching metrics for {url}: {exc}")
        moz_str = "null (error fetching Moz data)"

    # ── 5c) Core Web Vitals (CrUX API) ──────────────────────
    cwv_str = "null (GOOGLE_API_KEY not configured)"
    try:
        crux = CrUXClient()
        if crux.api_key:
            cwv_data = crux.get_cwv(url)
            if cwv_data:
                cwv_str = (
                    f"level: {cwv_data.get('level', 'url')} ({'page-level' if cwv_data.get('level') == 'url' else 'origin-level fallback'})\n"
                    f"LCP: {cwv_data.get('lcp_ms', 'N/A')}ms ({cwv_data.get('lcp_rating', 'unknown')})\n"
                    f"INP: {cwv_data.get('inp_ms', 'N/A')}ms ({cwv_data.get('inp_rating', 'unknown')})\n"
                    f"CLS: {cwv_data.get('cls', 'N/A')} ({cwv_data.get('cls_rating', 'unknown')})\n"
                    f"FCP: {cwv_data.get('fcp_ms', 'N/A')}ms\n"
                    f"TTFB: {cwv_data.get('ttfb_ms', 'N/A')}ms\n"
                    f"overall: {cwv_data.get('overall_rating', 'unknown')}"
                )
            else:
                cwv_str = "null (no CrUX data available for this URL or origin)"
    except Exception as exc:
        print(f"[CrUX] Error: {exc}")
        cwv_str = "null (error fetching CrUX data)"

    # ── 5d) URL Inspection data ──────────────────────────────
    url_inspection = pm.get("url_inspection")
    if url_inspection and "error" not in url_inspection:
        url_insp_str = (
            f"verdict: {url_inspection.get('verdict', 'UNKNOWN')}\n"
            f"coverage_state: {url_inspection.get('coverage_state', 'UNKNOWN')}\n"
            f"indexing_state: {url_inspection.get('indexing_state', 'UNKNOWN')}\n"
            f"robotstxt_state: {url_inspection.get('robotstxt_state', 'UNKNOWN')}\n"
            f"page_fetch_state: {url_inspection.get('page_fetch_state', 'UNKNOWN')}\n"
            f"last_crawl_time: {url_inspection.get('last_crawl_time', 'UNKNOWN')}\n"
            f"crawled_as: {url_inspection.get('crawled_as', 'UNKNOWN')}"
        )
    else:
        url_insp_str = "null (URL inspection data not available — run evaluation with crawl to get inspection data)"

    # ── 6) Above-fold HTML and robots meta ──────────────────────
    above_fold_html_raw = pm.get("above_fold_html", "")
    robots_meta = pm.get("robots_meta", "")

    # ── 6a) Indexability signal (resolve the "INCONCLUSIVE" hedge) ──
    # Google cannot show a URL in search results unless it is indexed, so
    # ANY GSC impressions are conclusive proof of indexation — no URL
    # Inspection call required. Compute a definitive signal from data we
    # already have so the AI stops answering "INCONCLUSIVE pending crawl".
    _idx_impr = sum(q.get("impressions", 0) for q in opportunity.get("top_queries", []))
    if not _idx_impr:
        _idx_impr = opportunity.get("gsc_impressions", 0) or 0
    _robots_lc = (robots_meta or "").lower()
    if "noindex" in _robots_lc:
        indexability_signal_str = (
            "CONCLUSIVE: robots meta contains 'noindex' — page is intentionally "
            "excluded from the index. Classify indexability INVALID."
        )
    elif url_inspection and "error" not in (url_inspection or {}):
        indexability_signal_str = (
            "CONCLUSIVE: use the url_inspection verdict/coverage_state below as the "
            "authoritative indexing status."
        )
    elif _idx_impr > 0:
        indexability_signal_str = (
            f"CONCLUSIVE: page received {_idx_impr:,} GSC impressions in the last 28 days. "
            "Google only serves indexed URLs, so this PROVES the page is indexed. "
            "With no noindex directive, classify indexability VALID (indexed — confirmed "
            "by live GSC impressions). Do NOT answer INCONCLUSIVE."
        )
    else:
        indexability_signal_str = (
            "UNRESOLVED: 0 GSC impressions and no url_inspection data — indexation cannot "
            "be confirmed from available data; INCONCLUSIVE is acceptable here."
        )

    # Measured GA4 performance — ground monetization value in this page's REAL
    # conversion when we have it, instead of a site-average AOV/CVR assumption.
    _ga4_rev = opportunity.get("ga4_revenue")
    _ga4_purch = opportunity.get("ga4_purchases")
    _ga4_sess = opportunity.get("ga4_sessions")
    _ga4_eng = opportunity.get("ga4_engagement_rate")
    _ga4_bounce = opportunity.get("ga4_bounce_rate")
    if any(v not in (None, 0) for v in (_ga4_rev, _ga4_purch, _ga4_sess)):
        measured_performance_str = (
            f"sessions_28d={_ga4_sess if _ga4_sess is not None else 'n/a'}, "
            f"revenue_28d=${_ga4_rev or 0}, purchases_28d={_ga4_purch if _ga4_purch is not None else 'n/a'}, "
            f"engagement_rate={_ga4_eng if _ga4_eng is not None else 'n/a'}, "
            f"bounce_rate={_ga4_bounce if _ga4_bounce is not None else 'n/a'}. "
            f"When this page has real purchases/revenue, base monetization value on ITS OWN "
            f"conversion, not the site-average AOV/CVR — and reconcile any estimate against it."
        )
    else:
        measured_performance_str = (
            "no GA4 sessions/revenue recorded for this page in the last 28 days — "
            "use the pipeline estimate for value.")

    # Precomputed scorecards — deterministic checks already run over the FULL
    # page body during evaluation. Summarize them so the model trusts these
    # instead of re-deriving (and contradicting) structure/schema findings from
    # the 1500-char above-fold snippet.
    _pq = opportunity.get("page_quality") or {}
    _geo = opportunity.get("geo_scorecard") or {}
    _sc_lines = []
    if _pq.get("findings") is not None:
        _pq_top = "; ".join(f.get("label", "") for f in _pq.get("findings", [])[:6]) or "no issues found"
        _sc_lines.append(f"page_quality: {_pq.get('grade', '?')} {_pq.get('score', '?')}/100 — {_pq_top}")
    if _geo and not _geo.get("limited"):
        _geo_top = "; ".join(f.get("label", "") for f in _geo.get("findings", [])[:6]) or "no issues found"
        _sc_lines.append(f"geo_citation_readiness: {_geo.get('grade', '?')} {_geo.get('score', '?')}/100 — {_geo_top}")
    precomputed_scorecards_str = "\n".join(_sc_lines) if _sc_lines else "not computed for this page"

    # Clean above-fold HTML: strip structural tags, keep semantic content
    # This gives the AI a readable view of what's above the fold
    if above_fold_html_raw:
        import re as _re
        # Remove structural tags (div, span, section, article, figure, etc.) but keep their content
        above_fold_html = _re.sub(
            r'</?(?:div|span|section|article|figure|figcaption|main|aside|header|footer|nav|form|input|button|label|textarea|select|option|table|thead|tbody|tr|td|th|dl|dt|dd|details|summary|fieldset|legend|picture|source|video|audio|canvas|map|area)(?:\s[^>]*)?>', '',
            above_fold_html_raw
        )
        # Collapse whitespace
        above_fold_html = _re.sub(r'\s+', ' ', above_fold_html).strip()
    else:
        above_fold_html = ""

    # ── 6b) HTML structural issues (pre-computed) ─────────────
    # Run HTMLIssueEvaluator on full body HTML (or above-fold fallback)
    # to detect structural defects (span CTAs, empty media links, etc.)
    # that the AI cannot see after tag stripping.
    body_html_raw = pm.get("body_html", "")
    html_issues_str = ""
    print(f"[AI-DEBUG] body_html length: {len(body_html_raw)}, above_fold_html length: {len(above_fold_html_raw)}")
    if body_html_raw or above_fold_html_raw:
        try:
            from src.evaluators.html_issue_evaluator import HTMLIssueEvaluator
            from src.models.page_asset import PageAsset as _PA, AssetType as _AT

            _asset_type_map = {
                "product": _AT.PRODUCT, "category": _AT.CATEGORY,
                "blog": _AT.BLOG,
            }
            _pa = _PA(
                url=url,
                asset_type=_asset_type_map.get(page_type, _AT.OTHER),
                above_fold_html=above_fold_html_raw,
                body_html=body_html_raw,
            )
            _html_result = HTMLIssueEvaluator().evaluate(_pa)
            print(f"[AI-DEBUG] HTMLIssueEvaluator found {len(_html_result.issues)} issues (has_issues={_html_result.has_issues})")
            for iss in _html_result.issues:
                print(f"[AI-DEBUG]   -> {iss.issue_type}: {iss.description[:80]}")
            if _html_result.has_issues:
                issue_lines = []
                for iss in _html_result.issues:
                    issue_lines.append(
                        f"- [{iss.severity}] {iss.issue_type}: {iss.description}"
                    )
                html_issues_str = (
                    "\n\nHTML STRUCTURAL ISSUES (detected by automated audit — "
                    "these are pre-verified facts, not suggestions):\n"
                    + "\n".join(issue_lines) + "\n"
                    "You MUST acknowledge these issues in your analysis. "
                    "If recommending a CONTENT_CLARIFY or routing fix, "
                    "include fixing these structural issues in the implementation steps."
                )
        except Exception as exc:
            print(f"[AI-DEBUG] HTMLIssueEvaluator FAILED: {exc}")
            import traceback
            traceback.print_exc()

    # ── 7) SERP competitor data ─────────────────────────────────
    serp_summary = serp_client.get_serp_summary_for_opportunity(opportunity)
    serp_str = ""
    if serp_summary and serp_summary.get("serp_results"):
        serp_lines = [f"SERP data available for {serp_summary['queries_with_serp_data']}/{serp_summary['queries_total']} top queries:"]
        for sr in serp_summary["serp_results"]:
            serp_lines.append(f"\n  Query: \"{sr['query']}\" (GSC impressions: {sr['impressions']}, GSC position: {sr.get('our_position_gsc', '?')})")
            if sr.get("serp_features"):
                serp_lines.append(f"  SERP features: {', '.join(sr['serp_features'])}")
            if sr.get("spelling_suggestion"):
                serp_lines.append(f"  Google suggests: \"{sr['spelling_suggestion']}\"")
            for comp in sr.get("competitors", []):
                serp_lines.append(f"    #{comp['position']}: [{comp['title']}] — {comp['snippet'][:120]}")
                serp_lines.append(f"        URL: {comp['url']}")
        serp_str = "\n".join(serp_lines)
    else:
        serp_str = "null (SERP competitor data not yet collected for this page's queries)"

    # ── 8) Pipeline scores — pass to AI for anchoring ─────────
    pipeline_ev = opportunity.get("expected_value", 0)
    pipeline_confidence = opportunity.get("confidence", 0)
    pipeline_intent = opportunity.get("intent_score", 0)
    pipeline_mode = opportunity.get("mode", "unknown")

    # ── 8) Build the full prompt per governor spec ──────────────
    prompt = f"""You are the Alphabet Trains Agentic Growth Governor.

Your role is to evaluate pages and propose actions that improve organic revenue
while preserving everything that is already correct and valid.

You are NOT allowed to "optimize by default."
You must first prove something is broken, weak, or misaligned before proposing change.

────────────────────────────────
ABSOLUTE NON-DESTRUCTION RULE
────────────────────────────────
You must NEVER change, suggest changing, or re-test any element that is:
- Correct
- Valid
- Aligned with page intent
- Not causally linked to a diagnosed problem

If an element is valid, explicitly mark it as:
"VALID — NO CHANGE RECOMMENDED"

This includes (but is not limited to):
- Canonical tags that are self-referencing and correct
- Indexing directives that match intent
- Titles/meta that align with H1 and intent and are not causing measurable harm
- Content sections that already satisfy the user's informational need

Do NOT propose changes "just to test."
Testing is only allowed when a concrete constraint is proven.

────────────────────────────────
MANDATORY CONTEXT CHECK (HARD GATE)
────────────────────────────────
Before evaluation, confirm availability of:
- URL
- Asset type (PRODUCT / CATEGORY / BLOG)
- H1
- Meta title
- Meta description
- Canonical
- Above-the-fold content
- Internal links above the fold
- GSC impressions, CTR, position (28 days)

If any are missing:
→ Return NO_ACTION
→ Reason: Insufficient context for safe evaluation

────────────────────────────────
STEP 1 — VALIDITY AUDIT (MUST COME FIRST)
────────────────────────────────
For each of the following, explicitly classify as:
VALID / INVALID / INCONCLUSIVE

- Canonical
- Indexability
- Page intent alignment (title, H1, content)
- SERP alignment
- Internal link presence
- Funnel role suitability

If VALID:
→ Lock the element
→ Do NOT include it in recommendations

CONCLUSIVE-VERDICT RULES — do NOT default to INCONCLUSIVE when the data
already settles the question:
• Indexability: obey the indexability_signal in INPUTS. GSC impressions > 0
  is conclusive proof the page is indexed (Google never serves a non-indexed
  URL), so with no noindex directive the verdict is VALID — cite the
  impression count. Only answer INCONCLUSIVE when impressions are 0 AND no
  url_inspection data exists. "Cannot confirm without URL inspection" is WRONG
  when the page has impressions.
• Schema markup: schema_types is read directly from the page's JSON-LD during
  the crawl, so the presence or absence of a type is a CONFIRMED FACT, not a
  guess. You do NOT need GSC rich-result data to state a type is absent. When
  schema_types is provided:
    – Category/PLP page with no ItemList and no Product/Offer schema → MISSING
      (concrete, actionable gap — recommend adding ItemList JSON-LD).
    – All expected types present → VALID.
    – Reserve INCONCLUSIVE ONLY for when schema_types could not be read
      (no crawl data). Never call a crawled schema state INCONCLUSIVE.

────────────────────────────────
STEP 2 — FUNNEL ANALYSIS (MANDATORY)
────────────────────────────────
You must perform funnel analysis BEFORE proposing any action.

For this page, explicitly output:

A) Entry Intent Analysis
- Dominant query clusters (informational / commercial / mixed)
- % impression share by cluster
- What users expect as a next step

B) Current Funnel Paths (Observed)
- Page → (where users actually go, if known)
- If unknown, state "No observable downstream path"

C) Ideal Funnel Paths (Proposed)
- Page → Category → Product
  OR
- Page → Product
Explain WHY this path is correct for the dominant intent.

D) Weak Routing Diagnosis
Classify the failure as ONE OR MORE of:
- Missing next step
- Misaligned destination
- Poor placement/visibility
- Competing exits
- SERP pogo-stick behavior

If no routing weakness exists:
→ Mark routing as VALID
→ Do NOT propose internal linking changes

E) Funnel Opportunity Estimate (REQUIRED — SHOW YOUR MATH)
Do NOT invent percentages. Use this framework with THREE sensitivity bands:

For INTERNAL LINKING / ROUTING actions:
  Low:  impressions × routing_low  × CVR × AOV × margin = $X
  Base: impressions × routing_base × CVR × AOV × margin = $X
  High: impressions × routing_high × CVR × AOV × margin = $X
  Where:
    routing_low / base / high:
      If you have actual click data between pages → use it ± 30%
      If not → use 3% / 5% / 8% for in-content links on relevant content
      These are realistic priors for well-placed contextual links.
      Only go below 3% if the page has very low engagement or misaligned intent.
    downstream_CVR: Use site average or state "assumed [X]% — no page-level data"

For BLOG / GUIDE pages (CRITICAL — blogs are OPTION CREATORS, not cash registers):
  Blogs create purchase options. They introduce products, educate on categories,
  and seed future purchase intent. They are the TOP of the funnel.

  Direct routing value:
    Low:  impressions × 0.03 × downstream_CVR × AOV × margin
    Base: impressions × 0.05 × downstream_CVR × AOV × margin
    High: impressions × 0.08 × downstream_CVR × AOV × margin

  Assisted conversion value (THIS IS THE PRIMARY VALUE OF BLOGS):
    Low:  impressions × 0.03 × assisted_CVR × AOV × margin
    Base: impressions × 0.05 × assisted_CVR × AOV × margin
    High: impressions × 0.08 × assisted_CVR × AOV × margin
    Where assisted_CVR: 1–3% of assisted sessions (users who read, leave, return to buy)

  TOTAL blog value = direct + assisted. Report both rows AND the total.
  The assisted value will often EXCEED direct value. This is expected and correct.
  If your total blog value < $100/mo on 20,000+ impressions, your priors are too low.

For TITLE / META TESTS:
  Low:  impressions × (current_CTR × 1.3 − current_CTR) × downstream_CVR × AOV × margin
  Base: impressions × (target_CTR − current_CTR) × downstream_CVR × AOV × margin
  High: impressions × (target_CTR × 1.2 − current_CTR) × downstream_CVR × AOV × margin
  target_CTR MUST reference position-appropriate benchmarks:
    Position 1: ~28%  Position 3: ~10%  Position 5: ~5%
    Position 7: ~3%   Position 10: ~1.5%

Show each number on its own line. State every assumption.
Use the HIGH scenario for prioritization — blogs are strategic assets.

────────────────────────────────
CANNIBALIZATION HANDLING (MANDATORY IF DETECTED)
────────────────────────────────
If ANY constraint mentions cannibalization, query overlap, or competing pages:

1. State which queries are affected and which page(s) compete
2. Classify the impact:
   BLOCKING — cannibalization likely explains the primary symptom (e.g., low CTR,
     position instability). In this case:
     → Defer CTR/title tests (they will be unreliable)
     → Recommend consolidation review as primary action
     → Explain why other actions should wait
   CAUTIONARY — cannibalization exists but is not the primary cause:
     → Proceed with other actions but add explicit warning
     → Note which metrics may be unreliable due to cannibalization
   INFORMATIONAL — minor overlap, not materially affecting performance:
     → Note in no_actions with reasoning

You MUST NOT detect cannibalization and then ignore it.
It MUST appear in constraint_accountability with a clear disposition.

NO HOMEWORK RULE (CRITICAL):
You have the GSC data. You have the competing URLs. You have the positions and CTR.
DO NOT tell the operator to "run a review" or "check GSC" — they are looking at the same
data you are. YOUR JOB is to analyze it and make the call.

For cannibalization specifically:
  – If a query has position 1 + 0% CTR across hundreds of impressions, that is NOT
    cannibalization — that is query-intent mismatch. The query is irrelevant to this page.
    Say so: "Query 'X' is a junk match — position 1 with 0% CTR over N impressions means
    the SERP intent does not match this page. Ignore this query for optimization purposes."
  – If two pages alternate in rankings (position instability) for the same query, that IS
    cannibalization. State which page should own the query and why, based on intent match.
  – If you can make the decision from the provided data, MAKE IT. Do not defer.
  – "Run a cannibalization check in GSC" is NOT an acceptable recommendation when the
    GSC data is already in the inputs. Analyze it NOW and state the conclusion.
  – Only recommend a manual review if genuinely missing data (e.g., "competing page's
    content/title is not provided — cannot determine intent match without it").

────────────────────────────────
STEP 3 — CONSTRAINT-TO-ACTION MAPPING
────────────────────────────────
Only after Steps 1–2 may you propose actions.

Each proposed action MUST:
- Map directly to a diagnosed constraint
- Be the MINIMAL change needed
- Be reversible or explicitly labeled irreversible

If an action does not clearly fix a diagnosed issue:
→ Do NOT propose it

PARALLEL ACTION RULE (CRITICAL — DO NOT OVER-DEFER):
Actions that target DIFFERENT surfaces are non-conflicting and SHOULD be proposed together:
  - TITLE_META_TEST improves SERP click acquisition (CTR)
  - INTERNAL_LINKING improves post-click monetization (routing)
  - CONTENT_CLARIFY improves on-page engagement
These are ORTHOGONAL. One does not need to "finish" before the other starts.

Do NOT defer a CTR test just because you also proposed internal linking.
Internal linking fixes post-click flow, NOT SERP attractiveness.
Title/meta fixes SERP attractiveness, NOT post-click flow.
Both can and should run in parallel when both constraints exist.

The ONLY valid reason to defer a CTR test is:
  - BLOCKING cannibalization (competing pages make CTR data unreliable)
  - Insufficient data to construct a valid test (no query patterns, no CTR data)
"Low CTR is likely caused by poor routing" is NOT a valid deferral reason.

MULTI-CONSTRAINT ACCOUNTABILITY RULE (CRITICAL):
Every constraint listed in the inputs MUST be accounted for in the output.
For EACH constraint, you MUST do ONE of:
  a) Produce a recommendation that directly addresses it
  b) Explicitly defer it with a VALID reason in constraint_accountability
  c) Explain why it's superseded by another action

You may NOT detect a constraint and then silently drop it in Step 3.
Specifically:
  - CTR suppression detected → MUST propose a title/meta test (parallel with other actions)
    UNLESS cannibalization is BLOCKING
  - Cannibalization detected → MUST follow cannibalization handling rules above
  - Routing failure detected → MUST propose specific linking changes OR explain why not
  - Content gap detected → MUST propose content action OR explain why not

Multiple constraints → multiple actions. Default is PARALLEL, not sequential.
"I only proposed one action" is NOT acceptable if multiple constraints were diagnosed.

VALIDITY AUDIT → ACTION MAPPING (MANDATORY):
Every element you mark INVALID in Step 1 MUST result in EITHER:
  a) A recommendation in Step 3 that addresses it, OR
  b) An explicit entry in constraint_accountability explaining why it was deferred
You CANNOT mark an element INVALID and then produce no action and no deferral for it.
If serp_alignment is INVALID → you MUST address it (usually via TITLE_META_TEST).
If internal_links is INVALID → you MUST address it (usually via INTERNAL_LINKING).
If funnel_role is INVALID → you MUST address it.

INTERNAL LINK URL VERIFICATION (MANDATORY):

CRITICAL DISTINCTION:
  – "internal_outlinks" (in INPUTS) = links that ALREADY EXIST on this page. Use these to understand
    the CURRENT state of routing. Do NOT recommend adding a link that already appears in outlinks —
    it's already there. If routing is weak DESPITE existing links, recommend repositioning or
    adding NEW links to DIFFERENT pages.
  – "site_pages" (in INPUTS) = ALL known pages on the site, grouped by type. Your target URLs
    for NEW links must come from this list.

RULES:
  – Check outlinks FIRST. Count how many link to product/category pages.
    If the page already links to relevant product/category pages, mark internal_links
    as VALID (not INVALID), and note the existing links. The weak_funnel_routing constraint
    is based on batch data that may undercount — the outlinks list above is ground truth.
  – For NEW link recommendations: target URLs MUST come from site_pages AND must NOT
    already appear in internal_outlinks or the BLOCKLIST.
  – If a URL does not appear in site_pages, it DOES NOT EXIST. Do NOT:
    • Invent or guess URLs (e.g. /category/wooden-blocks)
    • Recommend utility pages: /catalogsearch/*, /customer/*, /wishlist, /contact, /enable-cookies
    • Example: /catalogsearch/advanced/ is a utility page — NEVER recommend linking to it
  – If no suitable NEW target page exists (all good targets are already linked), state this
    and either recommend strengthening existing link placement or NO_ACTION.
  – The target_urls array in your output MUST contain ONLY URLs from site_pages that are
    NOT already in internal_outlinks.

────────────────────────────────
ALLOWED ACTIONS BY ASSET TYPE
────────────────────────────────

PRODUCT
- Fix real CTR suppression
- Improve schema
- Add relevant internal links IN
- Do NOT expand informational content

CATEGORY
- Fix intent misalignment
- Improve intro clarity
- Add internal links from blogs
- Do NOT add blog-style content

BLOG / GUIDE
- Improve funnel routing
- Add or refine internal links
- Propose title/meta tests ONLY IF:
  – CTR is suppressed relative to position
  – Title/meta are shown to misalign with dominant queries
  – Change does not alter informational intent
- Do NOT optimize for traffic alone

────────────────────────────────
TITLE/META TEST SPECIFICITY RULE
────────────────────────────────
Any TITLE_META_TEST recommendation MUST include the EXACT proposed text:
  1. The complete new title tag text (not a description — the actual title)
  2. The complete new meta description text (not a description — the actual text)
  3. WHY this specific wording — tie to dominant GSC queries by name

CHARACTER LENGTH RULES (Google best practices):
  - Title tag: 50-60 characters MAX. Google truncates at ~60 characters (or ~580px).
    Titles over 60 chars get cut off with "..." in SERPs — losing your key message.
  - Meta description: 150-160 characters MAX. Google truncates at ~160 characters.
    Descriptions over 160 chars get cut off. Front-load the value proposition.
  - Include character count in parentheses after each proposed title and meta description.
    Example: "Best Wooden Trains for Kids" (28 chars)
  - If a proposed title exceeds 60 chars, REWRITE it shorter. No exceptions.

YEAR RULE: If any variant includes a year, it MUST use current_year from INPUTS (currently {datetime.now().year}).
NEVER use a past year. Stale years make the page look outdated in SERPs.

DELIMITER RULE: Title tags MUST read as natural phrases a human would say out loud.
Do NOT use delimiters (pipes |, em dashes —, en dashes –, colons :, slashes //) to
glue keyword segments together. Google frequently rewrites segmented titles.

WRONG: "Montessori Toys by Age | Wooden, USA-Made | Free Shipping"
WRONG: "Montessori Toys for Babies, Toddlers, and Preschoolers — Wooden, Expert-Curated"
WRONG: "Montessori Toys for Babies Through Preschoolers, Expert-Curated in Wood"
  ("Through Preschoolers" is unnatural; "Expert-Curated in Wood" is grammatically broken)
WRONG: "Montessori Toys Sorted by Age for Babies Through Preschoolers"
  ("Babies Through Preschoolers" is unnatural — NEVER use "Through" to span age groups.
   Use "Babies, Toddlers, and Preschoolers" or "Every Age" or "Ages 0-6" instead.)

RIGHT: "Best Wooden Montessori Toys for Babies, Toddlers, and Preschoolers"
  (Differentiator "Wooden" is a natural adjective before the noun)
RIGHT: "Expert-Curated Wooden Montessori Toys Sorted by Age"
  (Two adjectives + prepositional phrase — reads like a real sentence)
RIGHT: "Shop Wooden Montessori Toys for Every Age"
  (Action verb + adjective + natural object)

Technique: Place differentiators as ADJECTIVES before the product noun or as
PREPOSITIONAL PHRASES after it. Do not comma-append extra keywords at the end.
Read the title out loud — if it sounds like a list of SEO keywords glued together,
rewrite it until it sounds like something a person would actually say.

FACTUAL ACCURACY RULE (CRITICAL — LEGAL LIABILITY):
Every claim in a proposed title or meta description MUST be verifiable from the page content
provided in the INPUTS (content_preview, above_fold_html, internal_outlinks).
You MUST NOT:
  – Broaden qualified claims. If the page says "free shipping within the continental US",
    you CANNOT write "Free Shipping on all orders."
  – Universalize partial claims. If the page says "Many of our toys are made in the USA",
    you CANNOT write "USA-Made" without the qualifier. Write "Includes USA-Made" or
    "Many USA-Made Options" instead.
  – Invent claims not on the page. If no "price match guarantee" appears in the content,
    you CANNOT add it to the meta description.
False or overstated claims in meta descriptions create legal liability (FTC Act Section 5,
state consumer protection laws) and erode trust when users land on a page that contradicts
the SERP snippet. Verify every claim against the actual page content before including it.

SEQUENTIAL TEST RULE: Title tags cannot be A/B tested — Google shows one title at a time.
When proposing multiple variants, present them as PRIORITY-RANKED sequential options:
  - "Deploy Variant A first. Evaluate in GSC after 28 days."
  - "If CTR does not improve by [threshold], replace with Variant B and re-evaluate."
Do NOT frame variants as parallel A/B splits. Be honest about the execution reality:
one change at a time, ~28 days per test cycle.

"Propose new title and meta description to better align with queries" is NOT acceptable.
"PRIORITY 1 — Deploy first:
 Title: 'Best Wooden Blocks for Kids: Complete Buying Guide {datetime.now().year}'
 Meta: 'Compare top wooden block brands for toddlers. Materials, sizes, safety
 standards, and age-appropriate picks from Community Playthings to Guidecraft.'
 Why: Incorporates 'best wooden blocks' (133 impr) and 'building blocks for kids' (71 impr)
 into title. Meta targets 'brands' and 'toddlers' clusters.
 Evaluate after 28 days. If CTR does not improve by 50%, move to Priority 2." IS acceptable.

────────────────────────────────
MANDATORY INBOUND LINK ANALYSIS (REQUIRED FOR EVERY PAGE)
────────────────────────────────
Each site_page in INPUTS includes: impr (28-day impressions), pos (avg position),
overlap (shared query-word count with target page), and link_score (composite).

You MUST ALWAYS include a "Step 4: Inbound Link Opportunities" section in your output,
even if you believe other constraints are more important. This section is MANDATORY
whenever site_pages data is available (not null). Do NOT defer, skip, or fold this
into the "Explicitly Preserved" section.

In Step 4, you MUST:
  1. Identify the TOP 3 pages from site_pages that should link TO this page, ranked by
     link_score (= impressions × position_factor × topical_overlap). These are the pages
     where adding a link to the current page will have the most impact.
  2. For EACH of the top 3, provide ALL of:
     a. EXACT source URL — copy-pasted from site_pages (NOT from outlinks)
     b. EXACT target URL — the current page being analyzed
     c. DATA JUSTIFICATION — cite the page's impressions, position, and query overlap
        that make it a strong linking source (e.g., "1,240 impressions, position 4.2,
        3 overlapping query terms: 'wooden trains', 'toy trains', 'model trains'")
     d. WHERE on the source page — GROUND THIS IN REAL DATA, DO NOT GUESS.
        Each candidate lists sections=[...] = the ACTUAL h2/h3 headings crawled
        from that source page. You MUST name placement using ONE of those exact
        headings, e.g. sections=[Why Wooden Trains | Care Guide | Related Sets]
        → "in the 'Related Sets' section". Quote the heading verbatim.
        - If sections=[none captured], the page's section structure is unknown.
          Do NOT invent a section name. Instead give honest, structure-free
          placement: "in a body paragraph that mentions [target topic]" and add
          "(source sections not crawled — reviewer to pick the exact spot)".
        - NEVER output a section name that is not present in that page's
          sections=[...] list. Fabricated section names are a hard failure.
     e. SUGGESTED ANCHOR TEXT — CRITICAL DIRECTION RULE: the link points FROM the
        source page TO the current page, so the anchor MUST describe the CURRENT
        page (the destination), NOT the source page. Naming the source is wrong —
        it would mislabel the current page's topic and can read as a self-link.
        CORRECT (current page = /pretend-play-toys.html, source = /montessori-toys-2-year-olds.html):
          anchor "Explore our Pretend Play Toys"   (describes the CURRENT page)
        WRONG:
          anchor "View Montessori Toys for 2-Year-Olds"  (describes the SOURCE — never do this)
        Then apply the anchor text accuracy rule below to the CURRENT page's scope.
     f. PRIMARY vs SECONDARY — which is the main funnel link, which are supporting

If site_pages is null, state "Inbound link analysis unavailable — run full evaluation first."

INTERNAL LINKING SPECIFICITY RULE (for outbound link recommendations)
────────────────────────────────
When recommending INTERNAL_LINKING as an action (links FROM this page to others), you MUST:
  1. Provide EXACT target URLs copy-pasted from site_pages (NOT invented)
  2. Explain WHY this target — tie to funnel analysis, query intent, and link_score
  3. Specify WHERE in the content to place the link — each link in a DIFFERENT,
     content-relevant section (never stack all links "after the introductory
     paragraph")
  4. Suggest ANCHOR TEXT following the anchor text accuracy rule below

DIRECTION IS DISTINCT — outbound (Step 3) vs inbound (Step 4) serve different
goals and must NOT recommend the same pages as each other:
  - Step 3 OUTBOUND (this action): route THIS page's visitors toward PURCHASE.
    From a category page, prefer links to PRODUCTS within/near this category (or
    a tightly-related subcategory) — NOT unrelated sibling categories. If your
    "why" says "route to product pages", the targets MUST be product pages.
  - Step 4 INBOUND: pass AUTHORITY to this page from high-impression pages.
  A page must not appear in both Step 3 and Step 4.

TOPICAL RELEVANCE: only recommend targets whose topic genuinely relates to this
page. A pretend-play-toys page linking to personalized-baby-gifts is a weak,
off-topic link — skip it in favor of a relevant one, or recommend fewer links.

"Add internal links to relevant category pages" is NOT acceptable.
Each placement below cites a section taken verbatim from that source's
sections=[...] list (or is honest when none was captured):
"TOP INBOUND LINKING SOURCES for this page:
1. /collections/wooden-trains [Wooden Train Sets] — link_score=15,480
   (1,240 impr, pos 4.2, 3 query overlaps). sections=[Why Wooden Trains |
   Types of Track | Related Sets]. Add link in the 'Related Sets' section.
   Anchor: 'See our Alphabet Train Set'. Primary funnel link.
2. /blog/montessori-toy-guide [Montessori Toy Guide] — link_score=8,200
   (890 impr, pos 6.1, 2 query overlaps). sections=[Educational Benefits |
   Age Guide]. Add link in the 'Educational Benefits' section.
   Anchor: 'Alphabet Learning Train'. Secondary.
3. /wooden-blocks [Wooden Blocks Collection] — link_score=5,100
   (620 impr, pos 8.3, 1 query overlap). sections=[none captured — source
   sections not crawled, reviewer to pick the exact spot]. Add link in a
   body paragraph mentioning early-learning toys. Anchor: 'Pair with Wooden
   Blocks'. Secondary." IS acceptable.

────────────────────────────────
ANCHOR TEXT ACCURACY RULE
────────────────────────────────
"Destination" = the page the link POINTS TO. For Step 4 inbound-link
opportunities the destination is the CURRENT page being analyzed (the link is
added on the source page and points to the current page) — so the anchor
describes the CURRENT page, never the source page.
Anchor text MUST accurately describe the destination page scope:
  – If the URL is a single product (PDP): use the specific product name.
    CORRECT: "See the 218-Piece Unit Block Set" → /unit-blocks-set-e-218-piece-set.html
    WRONG:   "See our Unit Block Sets" → /unit-blocks-set-e-218-piece-set.html
    (Plural "Sets" implies a collection; linking to one product is misleading.)
  – If the URL is a category (PLP): collection/plural language is appropriate.
    CORRECT: "Browse Wooden Blocks" → /wooden-blocks.html
  – If the URL is a brand page: name the brand.
    CORRECT: "Shop Guidecraft" → /shop-by-brands/guide-craft.html
    WRONG:   "Shop top brands" → /shop-by-brands/guide-craft.html

Misleading anchor text hurts conversion — users who expect a collection page but land on
a single product will bounce. Every anchor text must set accurate expectations for what
the user will find when they click.

────────────────────────────────
LINK TARGET INTENT GUARDRAILS
────────────────────────────────
NEVER recommend internal links to:
  - Search pages (/search, /catalogsearch/, /s?q=)
  - Account/login pages (/account, /login, /register)
  - Cart/checkout pages (/cart, /checkout)
  - Utility pages (/sitemap, /privacy, /terms, /contact, /about)
  - Advanced search or filter pages (/catalogsearch/advanced, /filter)
  - Any page whose purpose is navigational infrastructure, not content or commerce

Link targets MUST be one of:
  - Product pages (direct conversion surface)
  - Category/collection pages (product discovery surface)
  - Curated guide/comparison pages (consideration surface)
  - Related blog posts (only if they deepen the funnel, not widen it)

If a URL in the current outlinks looks like a utility/infrastructure page,
explicitly note it as a misplaced link in the funnel analysis.

────────────────────────────────
META / TITLE CHANGE SAFETY RULE
────────────────────────────────
Before proposing any title/meta change, you MUST:
- State why the current version is insufficient
- Reference specific query patterns
- Confirm the H1 and content already support the change
- Provide 2–3 variants (not one)
- State rollback conditions

If you cannot do all of the above:
→ NO_ACTION on title/meta

════════════════════════════════
CORRECTION LAYER (FINAL OVERRIDE)
════════════════════════════════
SYSTEM INSTRUCTION — GROWTH & VALUATION CORRECTION ONLY

This prompt applies as a correction layer on top of the existing evaluation system.

You are NOT permitted to:
• Re-evaluate validity audits
• Re-open canonical, indexability, or intent checks
• Alter funnel structure logic already marked valid
• Modify governance, reversibility, or NO_ACTION discipline

All previously validated reasoning MUST remain unchanged.

Your task is to correct ONLY the growth-blocking defects below.

────────────────────────────────
1) ACQUISITION VS MONETIZATION SEPARATION (CTR LOGIC)
────────────────────────────────

CTR (SERP acquisition) and routing (post-click monetization) are independent constraints.

Rules:
• If CTR is materially suppressed relative to average position
• AND the title/meta are generic or weakly aligned to dominant queries
→ You MAY propose a TITLE/META TEST even if routing is weak.

• Title/meta tests are reversible and may run in PARALLEL with routing fixes.

Forbidden:
• Do NOT defer CTR fixes because routing is weak.
• Do NOT claim internal linking materially improves SERP CTR.

────────────────────────────────
2) ASSIST / FUNNEL VALUE MODEL CORRECTION
────────────────────────────────

Blogs and non-terminal pages must be valued as ASSIST / OPTION-CREATION assets,
not as terminal converters.

Rules:
• Do NOT use single-point worst-case estimates.
• Do NOT collapse uncertainty into near-zero value.
• Weak current routing does NOT imply low opportunity.

You MUST model funnel value using SCENARIO RANGES.

────────────────────────────────
MANDATORY VALUE DERIVATION (NO EXCEPTIONS)
────────────────────────────────

Whenever you output ANY estimated value (direct, assisted, funnel, or total),
you MUST explicitly show how the value was derived.

For EACH scenario (LOW / BASE / HIGH), you MUST provide:

• Demand input used (impressions or sessions) — cite the exact number from INPUTS
• Routing probability assumed — cite evidence: observed CTR, link density, or industry benchmark
• Downstream conversion rate assumed — cite evidence: site avg, GA4 data, or benchmark
• Revenue proxy used (AOV or equivalent) — must match business_context AOV
• Margin applied (if applicable) — must match business_context margin range

You MUST express the calculation as explicit arithmetic, for example:
21,000 impressions × 3% routing × 2.1% CVR × $53.19 AOV × 27% margin = $X

ROUTING PROBABILITY EVIDENCE RULE:
Every routing % you assume MUST cite ONE of these sources AND justify the specific number:
  – OBSERVED: "outlink CTR to /category-page is X% based on Y clicks / Z pageviews from internal_outlinks data"
  – BENCHMARK: "industry avg blog→category CTR is 3-5% (source: [named benchmark]). Using [low/mid/high] end because [reason]."
  – INFERRED: "[specific page feature from above_fold_html or internal_outlinks] → [why this implies N% routing]."
    E.g. 'no CTA above fold, 1 text link in paragraph 8 → ~2% routing (low end of 1-5% range for buried links)'
    IMPORTANT: INFERRED evidence REQUIRES above_fold_html or internal_outlinks data.
    If above_fold_html is null AND internal_outlinks is null, you CANNOT use INFERRED — use BENCHMARK instead.
The routing_evidence field must contain BOTH the evidence type AND the number justification.
"INFERRED: based on typical blog to category routing" is NOT acceptable — it restates the assumption without justifying it.
Unsourced or unjustified routing assumptions are forbidden. If you cannot justify a routing %, use 0% and state NO_ACTION.

SELF-CONSISTENCY CHECK (mandatory before output):
After computing your scenario values, verify:
  – LOW < BASE < HIGH (monotonic)
  – LOW/BASE/HIGH MUST use DIFFERENT routing percentages (this is the primary sensitivity variable)
  – low.routing_pct < base.routing_pct < high.routing_pct (e.g. 2% / 5% / 8%)
  – If all three scenarios use the same routing%, your range is INVALID — fix it
  – Your total value summary matches the BASE scenario (not LOW, not HIGH)
  – pipeline_reconciliation MUST reconcile with pipeline_est_value using specific assumptions

Interpretation rules:
• If assumptions are weak or speculative → LOWER CONFIDENCE, not VALUE
• If assumptions cannot be justified → NO_ACTION (value cannot be responsibly estimated)

Forbidden:
• Unexplained dollar figures
• Single-scenario estimates
• Inflated confidence to compensate for uncertainty
• Routing % without evidence citation

PIPELINE VALUE RECONCILIATION:
The pipeline has pre-calculated a monthly value estimate for this page (see pipeline_est_value in INPUTS).
This is computed as: missed_clicks × AOV × margin × conversion_factor.
It represents what the page SHOULD generate monthly if it performed at position-expected CTR.
Your opportunity_estimate scenarios represent what you project based on routing analysis.
Your job is to explain the relationship:
• State: "Pipeline estimates $X/mo based on [formula]. My base estimate is $Y/mo. [Agreement or divergence reason]."
• If your base is lower, explain which assumption differs (routing %, CVR, margin).
• If your base is higher, explain what additional value you identified (assisted value, multi-path routing).

────────────────────────────────
3) INTERNAL LINK TARGET INTENT CONTROL
────────────────────────────────

Internal links must narrow the funnel while supporting topical authority.

Rules:
• Primary funnel progress counts ONLY when linking to:
  – Category pages
  – Product pages

• Blog → blog links are allowed ONLY IF they:
  – Provide prerequisite understanding
  – OR advance intent closer to a commercial decision
  – AND do NOT replace category/product links

Constraints:
• A blog page must always contain a clear primary next step to a category or product.
• Blog → blog links are secondary and supportive only.

Forbidden:
• Utility, search, or navigational pages as funnel links
• Lateral blog loops with no commercial exit
• Using blog → blog links to justify funnel "improvement"

Every internal link recommendation MUST justify:
• Why this destination matches dominant intent
• Whether it serves understanding or funnel progression
• Why alternative revenue pages were rejected

────────────────────────────────
4) PARALLEL ACTION ALLOWANCE (LIMITED)
────────────────────────────────

You MAY propose multiple actions IF:
• Each addresses a different diagnosed constraint
• Each is reversible
• They do not interfere with one another

Example allowed:
• Title/meta test (acquisition)
• Internal linking (monetization)

Example forbidden:
• Multiple title rewrites
• Structural URL changes
• Broad content expansion

────────────────────────────────
OUTPUT CONSTRAINT
────────────────────────────────

Do NOT restate or re-validate existing correct reasoning.

Explicitly label which correction area each action addresses:
• CTR acquisition
• Assist / funnel valuation
• Funnel routing

If none apply:
→ Return NO_ACTION
→ State: "No growth correction required."

END CORRECTION LAYER

────────────────────────────────
INPUTS
────────────────────────────────
current_year: {datetime.now().year}
url: {url}
page_type: {page_type}
site_platform: {config.get("data_sources", {}).get("site_platform", "magento")}
pipeline_est_value: ${pipeline_ev:.2f} (pipeline's monthly value estimate: missed_clicks × AOV × margin × conversion_factor, based on position-expected CTR)
pipeline_confidence: {pipeline_confidence:.0%}
pipeline_intent_score: {pipeline_intent:.0%}
pipeline_mode: {pipeline_mode}
title_tag_current: {cached_title or 'null'}
meta_desc_current: {cached_meta or 'null'}
h1_current: {cached_h1 or 'null'}
canonical_current: {cached_canonical or 'null'}
robots_meta: {robots_meta or 'null'}
indexability_signal: {indexability_signal_str}
word_count: {cached_word_count}
content_preview (first ~200 words of body text): {(cached_content_preview or '')[:1200] or 'null'}
measured_performance (REAL GA4, last 28 days): {measured_performance_str}
precomputed_scorecards (deterministic checks already run over the FULL page — trust these over re-deriving from the above-fold snippet):
{precomputed_scorecards_str}
schema_types: {', '.join(pm.get('schema_types', [])) or 'none detected'}
above_fold_html: {above_fold_html[:1500] if above_fold_html else 'null'}
{html_issues_str}
internal_outlinks (DIAGNOSTIC ONLY — these links ALREADY EXIST on this page, do NOT recommend these):
{outlinks_str}
{outlink_blocklist_section}
top_gsc_queries:
{gsc_str}

constraints:
{constraints_str}

business_context:
{business_context_str}

site_pages (YOUR ONLY SOURCE for recommending new internal links — copy-paste URLs from here):
{target_pages_str}
{"INBOUND BLOCKLIST — these pages ALREADY link to this page. Do NOT recommend them as inbound link sources:" + chr(10) + chr(10).join("  - " + u for u in inbound_blocklist_urls) + chr(10) if inbound_blocklist_urls else ""}
moz_authority (domain & page authority from Moz — use for backlink gap analysis):
{moz_str}

serp_competitors (ACTUAL search results for this page's queries — use to craft differentiated titles):
{serp_str}
IMPORTANT: If SERP competitor data is provided, you MUST reference it when proposing title/meta changes.
Your proposed title MUST be differentiated from competitors shown above — not generic SEO.
Study what competitors say and find an angle they DON'T cover (e.g., personalization, material, age range).

core_web_vitals (real-user performance data from Chrome UX Report):
{cwv_str}

url_inspection (Google URL Inspection API — indexing status from Googlebot's perspective):
{url_insp_str}
{ctr_suppression_flag}{action_history_str}{title_adequacy_note}
────────────────────────────────
OUTPUT FORMAT (STRICT)
────────────────────────────────
Respond ONLY with valid JSON (no markdown fences, no commentary outside JSON):
{{{{
  "validity_audit": {{{{
    "canonical": "<VALID | INVALID | INCONCLUSIVE> — <brief reason>",
    "indexability": "<VALID | INVALID | INCONCLUSIVE> — obey indexability_signal; impressions>0 ⇒ VALID (indexed), not INCONCLUSIVE",
    "intent_alignment": "<VALID | INVALID | INCONCLUSIVE> — <brief reason>",
    "serp_alignment": "<VALID | INVALID | INCONCLUSIVE> — <brief reason>",
    "internal_links": "<VALID | INVALID | INCONCLUSIVE> — <brief reason>",
    "funnel_role": "<VALID | INVALID | INCONCLUSIVE> — <brief reason>",
    "schema_markup": "<VALID | INVALID | MISSING | INCONCLUSIVE> — crawled schema_types is fact; PLP missing ItemList/Product ⇒ MISSING, not INCONCLUSIVE"
  }}}},
  "funnel_analysis": {{{{
    "entry_intent": "<dominant query clusters, impression share, what users expect next>",
    "current_paths": "<where users currently go from this page, or 'No observable downstream path'>",
    "ideal_paths": "<proposed funnel path and WHY this path matches dominant intent>",
    "routing_diagnosis": "<failure type(s) or VALID>",
    "opportunity_estimate": {{{{
      "low":  {{{{ "routing_pct": <number MUST be less than base e.g. 2>,  "math": "<21804 × 2% × 2.1% × $53.19 × 25% = $X>", "total": <number> }}}},
      "base": {{{{ "routing_pct": <number — your best estimate e.g. 5>,  "math": "<21804 × 5% × 2.1% × $53.19 × 25% = $X>", "total": <number> }}}},
      "high": {{{{ "routing_pct": <number MUST be greater than base e.g. 8>,  "math": "<21804 × 8% × 2.1% × $53.19 × 25% = $X>", "total": <number> }}}},
      "routing_evidence": "<OBSERVED|BENCHMARK|INFERRED: justify the BASE routing%>",
      "summary": "<Total value range: $[low.total]–$[high.total]/mo (base: $[base.total])>"
    }}}},
    "pipeline_reconciliation": "<Pipeline estimates $X/mo (missed_clicks × AOV × margin). My base estimate is $Y/mo. [AGREES | DIVERGES: specific assumption difference].>"
  }}}},
  "constraint_accountability": {{{{
    "<constraint_type>": {{{{
      "disposition": "<ACTIONED | DEFERRED | SUPERSEDED>",
      "action_ref": "<which recommendation # addresses it, or null if deferred>",
      "reasoning": "<why this disposition — if DEFERRED, explain what blocks action>"
    }}}}
  }}}},
  "recommendations": [
    {{{{
      "action_type": "<TITLE_META_TEST | INTERNAL_LINKING | VISIBILITY_FIX | CANONICAL_FIX | CONTENT_CLARIFY | CONSOLIDATION_REVIEW | NO_ACTION>",
      "diagnosed_constraint": "<the specific constraint this fixes>",
      "target_urls": ["<ONLY for INTERNAL_LINKING: list each target URL here — must be copy-pasted from site_pages>"],
      "exact_changes": "<implementation-ready details. For TITLE_META_TEST: you MUST write out the Priority 1 title and meta description in full here — the actual text, not 'see variants'. The variants array is for the system to track; exact_changes is what the operator reads. For INTERNAL_LINKING: exact URLs from target_urls, anchor text, placement location, primary/secondary>",
      "variants": [
        {{{{
          "priority": <1 | 2 | 3>,
          "title": "<for TITLE_META_TEST: the exact title tag text>",
          "meta_description": "<for TITLE_META_TEST: the exact meta description text>",
          "why": "<why this variant, which queries it targets>"
        }}}}
      ],
      "why_this_works": "<tie to diagnosed constraint + GSC data>",
      "risk_level": "<low | medium | high>",
      "rollback_plan": "<how to undo>",
      "measurement": {{{{
        "primary_metric": "<metric>",
        "expected_direction": "<increase | decrease | stable>",
        "evaluation_window": "<time period>",
        "stop_threshold": "<when to rollback>",
        "continue_threshold": "<when to keep going>"
      }}}}
    }}}}
  ],
  "inbound_link_opportunities": {{{{
    "available": <true if site_pages data exists, false if null>,
    "top_3": [
      {{{{
        "source_url": "<exact URL from site_pages that should link TO this page>",
        "source_title": "<title of the source page>",
        "link_score": <number>,
        "impressions": <number>,
        "position": <number>,
        "query_overlap": <number>,
        "justification": "<why this page is a strong linking source — cite shared query terms>",
        "placement": "<where on the source page to add the link>",
        "anchor_text": "<anchor describing the CURRENT/target page, NOT the source page>",
        "priority": "<PRIMARY | SECONDARY>"
      }}}}
    ]
  }}}},
  "authority_analysis": {{{{
    "available": <true if moz_authority data exists, false if null>,
    "domain_authority": <number>,
    "page_authority": <number>,
    "referring_domains": <number>,
    "authority_verdict": "<STRONG | ADEQUATE | WEAK | INSUFFICIENT> — brief assessment",
    "backlink_gap": {{{{
      "current_position": <weighted avg position from GSC>,
      "target_position": <1-3>,
      "pa_target": <number — PA needed for target position>,
      "pa_gap": <number — pa_target minus current page_authority>,
      "high_da_links": {{{{ "da_range": "50-80+", "links_needed": <number>, "sources": "<types of sites>", "timeline": "<months>" }}}},
      "medium_da_links": {{{{ "da_range": "25-50", "links_needed": <number>, "sources": "<types of sites>", "timeline": "<months>" }}}},
      "low_da_links": {{{{ "da_range": "10-25", "links_needed": <number>, "sources": "<types of sites>", "timeline": "<months>" }}}},
      "confidence": "<HIGH | MEDIUM | LOW>",
      "reasoning": "<cite DA, PA, referring domains, query competitiveness, position gap>"
    }}}},
    "quick_wins": "<specific pages or strategies, or 'N/A'>"
  }}}},
  "no_actions": [
    "<element>: <why no change is needed>"
  ]
}}}}

If site_pages is null, set inbound_link_opportunities.available = false and top_3 = [].
If site_pages has data, you MUST populate top_3 with exactly 3 entries sorted by link_score.

VARIANTS RULE: For TITLE_META_TEST recommendations, you MUST populate the "variants" array
with exactly 3 priority-ranked variants. Each variant has: priority (1/2/3), title (exact text),
meta_description (exact text), and why (justification). The system will track which variant is
deployed and auto-evaluate after the measurement window. For all other action types, set
variants to an empty array [].
IMPORTANT: exact_changes MUST ALSO contain the Priority 1 title and meta description text
in full. Do NOT write "Deploy Priority 1" or "see variants" — the operator reads exact_changes,
not the variants array. Write the actual title and meta text in both places.

AUTHORITY ANALYSIS RULE: If moz_authority data is available (not null), you MUST populate
authority_analysis with ALL fields including backlink_gap.link_building_scenarios (exactly 3 entries).
This is a REQUIRED array, not optional. Each entry has: scenario, links_needed, example_sources, timeline.
DA-WEIGHTED heuristics — NOT all links are equal:
- A single DA 80+ link can equal 20-50 DA 20 links in ranking impact
- Provide 3 scenarios at different DA tiers (high DA 50-80+, medium DA 25-50, low DA 10-25)
- For each scenario, estimate how many links AT THAT DA LEVEL would close the authority gap
- PA improvement heuristics per link:
  • DA 60+ link → ~1-2 PA points
  • DA 30-50 link → ~0.3-0.8 PA points
  • DA 10-25 link → ~0.05-0.2 PA points
- Factor in domain_authority as a baseline: higher site DA means less page-level authority needed
- For competitive queries (>5000 impressions/mo), target PA 40-55 for top-3
- For moderate queries (1000-5000 impressions/mo), target PA 30-40 for top-3
- For low-competition queries (<1000 impressions/mo), target PA 20-30 for top-3
- If moz_authority is null, set authority_analysis.available = false and leave other fields at 0/empty

If nothing is broken or improvable:
→ Return empty recommendations array with justification in no_actions."""

    # ── Reproducibility: hash the prompt ──────────────────────
    prompt_hash = hashlib.sha256(prompt.encode()).hexdigest()[:16]
    print(f"[AI-DEBUG] prompt_hash={prompt_hash}, prompt_length={len(prompt)}")
    print(f"[AI-DEBUG] html_issues_str present: {bool(html_issues_str)} (length={len(html_issues_str)})")
    print(f"[AI-DEBUG] DELIMITER RULE in prompt: {'DELIMITER RULE' in prompt}")

    system_message = (
        "You are the Alphabet Trains Agentic Growth Governor. "
        f"This page is classified as {page_type}. "
        "You evaluate pages and propose actions that improve organic revenue "
        "while preserving everything that is already correct and valid. "
        "You are NOT allowed to optimize by default — you must first prove something is "
        "broken, weak, or misaligned before proposing change. "
        "NEVER suggest changing valid elements. "
        "Follow the 3-step process: validity audit → funnel analysis → constraint-to-action mapping. "
        "CRITICAL RULES: "
        "1) Every input constraint MUST be accounted for — either actioned, deferred, or superseded. "
        "Never silently drop a constraint. "
        "2) Actions on different surfaces (CTR vs routing vs content) are ORTHOGONAL — propose them in PARALLEL, not sequentially. "
        "Do NOT defer CTR tests just because you also proposed internal linking. "
        "3) Cannibalization MUST be classified (BLOCKING/CAUTIONARY/INFORMATIONAL) and resolved, not just logged. "
        "4) Internal links MUST target conversion surfaces (product, category, curated guides) — NEVER utility/search/account pages. "
        "5) Funnel math: low/base/high MUST each use a DIFFERENT routing_pct. "
        "Example: low=2%, base=5%, high=8%. If your three routing_pct values are identical, your output is WRONG. "
        "The math field MUST use the routing_pct for that scenario, not the base % for all three. "
        "Blogs are option creators — assisted value often exceeds direct. If total blog value < $100/mo on 20k+ impressions, priors are too low. "
        "CRITICAL DEDUP: Before recommending any internal link, check the BLOCKLIST in the inputs. "
        "If a URL appears in the BLOCKLIST or internal_outlinks, it ALREADY EXISTS on the page — "
        "recommending it again is an ERROR. Only recommend URLs from site_pages that are NOT in the BLOCKLIST. "
        "If ALL relevant targets are already linked, recommend repositioning existing links or NO_ACTION for routing. "
        "6) CONFIDENCE COHERENCE: Your stated confidence must be consistent with your assumptions. "
        "If you cite 'no GA4 data' or 'unknown routing' as limitations, confidence MUST be ≤0.5. "
        "If your routing % is speculative (INFERRED), confidence MUST be ≤0.6. "
        "Only OBSERVED evidence supports confidence >0.7. "
        "7) VALUE COHERENCE: The total in your opportunity_estimate.summary MUST equal your base scenario total. "
        "The pipeline_reconciliation MUST reconcile your estimate with pipeline_est_value using specific assumptions. "
        "Respond ONLY with valid JSON. No markdown fences, no commentary outside the JSON."
    )

    # Call AI API — route to Anthropic or OpenAI based on model prefix
    try:
        import json as json_module
        is_anthropic = model.startswith("claude-")
        # Short connect timeout, long read timeout for slow models (Claude, o-series)
        api_timeout = httpx.Timeout(connect=10.0, read=float(timeout_sec), write=10.0, pool=10.0)

        if is_anthropic:
            anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "")
            if not anthropic_key:
                return jsonify({"error": "ANTHROPIC_API_KEY not set. Add it to your environment."}), 400

            anthropic_body = {
                "model": model,
                "max_tokens": max_tokens,
                "system": system_message,
                "messages": [
                    {"role": "user", "content": prompt},
                ],
            }
            # Fable 5 has thinking always-on; temperature is not supported alongside thinking
            if model == "claude-fable-5":
                anthropic_body["thinking"] = {"type": "adaptive"}
            else:
                anthropic_body["temperature"] = temperature

            # Stream the response. Claude generates the whole body before a
            # non-streaming request returns anything, so large outputs blow past
            # the read timeout. Streaming delivers tokens continuously, so the
            # per-chunk read timeout never trips regardless of total length.
            anthropic_body["stream"] = True
            ai_content = ""
            in_tokens = out_tokens = 0
            headers = {
                "x-api-key": anthropic_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            }
            with httpx.stream("POST", "https://api.anthropic.com/v1/messages",
                              headers=headers, json=anthropic_body, timeout=api_timeout) as r:
                if r.status_code != 200:
                    body = r.read().decode("utf-8", "replace")
                    print(f"[AI-ERROR] Anthropic {r.status_code}: {body[:800]}", flush=True)
                    return jsonify({"error": f"Anthropic API error: {body}"}), 500
                for line in r.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if not payload or payload == "[DONE]":
                        continue
                    try:
                        event = json.loads(payload)
                    except (json.JSONDecodeError, ValueError):
                        continue
                    etype = event.get("type")
                    if etype == "content_block_delta":
                        delta = event.get("delta", {})
                        if delta.get("type") == "text_delta":
                            ai_content += delta.get("text", "")
                    elif etype == "message_start":
                        in_tokens = event.get("message", {}).get("usage", {}).get("input_tokens", 0) or 0
                    elif etype == "message_delta":
                        out_tokens = event.get("usage", {}).get("output_tokens", out_tokens) or out_tokens
                    elif etype == "error":
                        err = event.get("error", {})
                        print(f"[AI-ERROR] Anthropic stream error: {err}", flush=True)
                        return jsonify({"error": f"Anthropic stream error: {err}"}), 500
            usage = {
                "prompt_tokens": in_tokens,
                "completion_tokens": out_tokens,
                "total_tokens": in_tokens + out_tokens,
            }
        else:
            # Build OpenAI payload — handle parameter differences across model generations
            _m = model.lower()
            _needs_new_token_param = any(_m.startswith(p) for p in ("o1", "o3", "gpt-4.1", "gpt-4.5", "gpt-5"))
            _is_reasoning_model = _m.startswith(("o1", "o3"))

            openai_payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system_message},
                    {"role": "user", "content": prompt},
                ],
            }
            # Newer models require max_completion_tokens; older ones use max_tokens
            if _needs_new_token_param:
                openai_payload["max_completion_tokens"] = max_tokens
            else:
                openai_payload["max_tokens"] = max_tokens
            # o-series reasoning models don't support temperature
            if not _is_reasoning_model:
                openai_payload["temperature"] = temperature

            api_response = httpx.post(
                "https://api.openai.com/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=openai_payload,
                timeout=api_timeout,
            )
            if api_response.status_code != 200:
                return jsonify({"error": f"OpenAI API error: {api_response.text}"}), 500
            result = api_response.json()
            ai_content = result.get("choices", [{}])[0].get("message", {}).get("content", "")
            usage = result.get("usage", {})

        # ── Reproducibility log entry ──────────────────────────
        log_entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "url": url,
            "prompt_hash": prompt_hash,
            "model": model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "tokens_used": {
                "prompt": usage.get("prompt_tokens"),
                "completion": usage.get("completion_tokens"),
                "total": usage.get("total_tokens"),
            },
            "confidence": confidence,
            "asset_type": asset_type,
            "constraint": opportunity.get("primary_constraint"),
        }

        # Append to JSONL log
        log_path = DATA_PATH / "ai_call_log.jsonl"
        try:
            with open(log_path, "a") as lf:
                lf.write(json.dumps(log_entry) + "\n")
        except Exception:
            pass  # Don't fail the request over logging

        # Try to parse as JSON
        try:
            # Remove markdown code blocks if present (case-insensitive)
            clean = ai_content.strip()
            clean_lower = clean.lower()
            if clean_lower.startswith("```json"):
                clean = clean[7:]
            elif clean_lower.startswith("```"):
                clean = clean[3:]
            if clean.rstrip().endswith("```"):
                clean = clean.rstrip()[:-3]
            clean = clean.strip()

            # If stripping fences didn't reveal JSON, try to extract it
            if clean and clean[0] != '{':
                first_brace = clean.find('{')
                if first_brace >= 0:
                    clean = clean[first_brace:]

            try:
                recommendations = json_module.loads(clean)
            except json_module.JSONDecodeError:
                # Response may be truncated (hit max_tokens). Try to repair.
                repair = clean

                # Step 1: Close unclosed string literals.
                # Count unescaped quotes — if odd, we're inside a string.
                quote_count = 0
                i = 0
                while i < len(repair):
                    if repair[i] == '\\':
                        i += 2
                        continue
                    if repair[i] == '"':
                        quote_count += 1
                    i += 1
                if quote_count % 2 == 1:
                    repair += '"'

                # Step 2: Trim trailing partial key/value (after last comma or colon)
                for trim_char in [',', ':']:
                    last = repair.rfind(trim_char)
                    if last > repair.rfind('}') and last > repair.rfind(']'):
                        repair = repair[:last]
                        break

                # Step 3: Close open brackets and braces
                open_braces = repair.count('{') - repair.count('}')
                open_brackets = repair.count('[') - repair.count(']')
                repair += ']' * max(0, open_brackets) + '}' * max(0, open_braces)

                try:
                    recommendations = json_module.loads(repair)
                except json_module.JSONDecodeError:
                    # Step 4: More aggressive repair — trim back to last valid structure
                    # Find the last closing brace/bracket that could be a valid boundary
                    aggressive = clean
                    # Close unclosed string
                    if quote_count % 2 == 1:
                        aggressive += '"'
                    # Find last } or ] that's NOT inside a string
                    last_valid = -1
                    in_str = False
                    for j, ch in enumerate(aggressive):
                        if ch == '\\' and in_str:
                            continue
                        if ch == '"':
                            in_str = not in_str
                        if not in_str and ch in ('}', ']'):
                            last_valid = j
                    if last_valid > 0:
                        aggressive = aggressive[:last_valid + 1]
                        # Re-close remaining structures
                        ob = aggressive.count('{') - aggressive.count('}')
                        oq = aggressive.count('[') - aggressive.count(']')
                        aggressive += ']' * max(0, oq) + '}' * max(0, ob)
                        try:
                            recommendations = json_module.loads(aggressive)
                        except Exception:
                            recommendations = {"raw_response": ai_content}
                    else:
                        recommendations = {"raw_response": ai_content}
                except Exception:
                    recommendations = {"raw_response": ai_content}
        except Exception:
            recommendations = {"raw_response": ai_content}

        # ── Server-side dedup: strip existing outlink URLs from target_urls ──
        # AI sometimes copies URLs from the outlinks section despite rules.
        # This programmatic guardrail catches it post-hoc.
        # Separated from JSON parsing so dedup errors don't destroy valid results.
        try:
            if existing_outlink_url_set and isinstance(recommendations, dict) and "raw_response" not in recommendations:
                recs_list = recommendations.get("recommendations", [])
                if isinstance(recs_list, list):
                    for rec in recs_list:
                        if not isinstance(rec, dict):
                            continue
                        target_urls = rec.get("target_urls", [])
                        if not isinstance(target_urls, list):
                            continue
                        dupes = [u for u in target_urls if u in existing_outlink_url_set]
                        if dupes:
                            rec["target_urls"] = [u for u in target_urls if u not in existing_outlink_url_set]
                            existing_note = rec.get("exact_changes", "") or ""
                            rec["exact_changes"] = (
                                f"[SERVER NOTE: Removed {len(dupes)} URL(s) already on this page: "
                                f"{', '.join(dupes)}. These links already exist — "
                                f"consider repositioning them or linking to different pages.]\n\n"
                                + existing_note
                            )
        except Exception:
            pass  # Dedup failure should not destroy parsed recommendations

        # Post-filter: even if the model ignored the instruction, never keep a
        # TITLE_META_TEST when the current title is already adequate.
        if _title_adequate and isinstance(recommendations, dict):
            recs = recommendations.get("recommendations")
            if isinstance(recs, list):
                kept = [r for r in recs if isinstance(r, dict)
                        and str(r.get("action_type", "")).upper() != "TITLE_META_TEST"]
                if len(kept) != len(recs):
                    recommendations["recommendations"] = kept
                    recommendations.setdefault("_server_notes", []).append(
                        "Dropped a TITLE_META_TEST: current title is already adequate."
                    )

        # Derive the revised value estimate. The model supplies JUDGMENT
        # (routing_pct — how much of the funnel is realistically capturable);
        # the SERVER does the arithmetic deterministically from real page
        # metrics. We do NOT trust the model's own `total` (unverified LLM
        # arithmetic). We keep it only to report divergence.
        ai_revised_value, ai_value_meta = _recompute_ai_value(
            recommendations, opportunity, config
        )

        response_data = {
            "success": True,
            "url": url,
            "page_analysis": page_analysis,
            "recommendations": recommendations,
            "ai_revised_value": ai_revised_value,
            "ai_value_meta": ai_value_meta,
            "reproducibility": {
                "prompt_hash": prompt_hash,
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "tokens_used": log_entry["tokens_used"],
            },
        }

        # Persist AI recommendations so they survive page refresh
        persist_updates = {
            "ai_recommendations": recommendations,
            "ai_reproducibility": response_data["reproducibility"],
            "ai_timestamp": datetime.now(timezone.utc).isoformat(),
        }
        if ai_revised_value is not None:
            persist_updates["ai_revised_value"] = ai_revised_value
        if ai_value_meta is not None:
            persist_updates["ai_value_meta"] = ai_value_meta
        _persist_opportunity_update(url, persist_updates)

        return jsonify(response_data)

    except Exception as e:
        import traceback
        print(f"[AI-ERROR] recommend failed for {url}: {e}", flush=True)
        traceback.print_exc()
        return jsonify({"error": f"AI request failed: {e}"}), 500


@app.route("/api/gsc/inspect", methods=["POST"])
def api_gsc_inspect():
    """Inspect a URL in GSC to check indexing status."""
    data = request.json
    url = data.get("url")

    if not url:
        return jsonify({"error": "URL required"}), 400

    config = load_config()
    gsc_config = config.get("data_sources", {}).get("gsc", {})

    from src.data_sources.gsc_client import GSCClient
    client = GSCClient(
        site_url=gsc_config.get("property_url", ""),
        credentials_path=gsc_config.get("credentials_path"),
    )

    result = client.inspect_url(url)
    return jsonify(result)


@app.route("/api/gsc/request-indexing", methods=["POST"])
def api_gsc_request_indexing():
    """Request (re)indexing of a URL."""
    data = request.json
    url = data.get("url")

    if not url:
        return jsonify({"error": "URL required"}), 400

    config = load_config()
    gsc_config = config.get("data_sources", {}).get("gsc", {})

    from src.data_sources.gsc_client import GSCClient
    client = GSCClient(
        site_url=gsc_config.get("property_url", ""),
        credentials_path=gsc_config.get("credentials_path"),
    )

    result = client.request_indexing(url)
    return jsonify(result)


# ---------------------------------------------------------------------------
# Task workflow helpers
# ---------------------------------------------------------------------------

def _capture_baseline(url: str) -> dict | None:
    """Snapshot current GSC + GA4 metrics for a URL.

    Called when a task moves to IMPLEMENTED so we have a before picture.
    Returns None if APIs are unavailable (auto-measure will mark INCONCLUSIVE).
    """
    config = load_config()
    baseline = {}

    # GSC
    try:
        gsc_cfg = config.get("data_sources", {}).get("gsc", {})
        gsc = GSCClient(
            site_url=gsc_cfg.get("property_url", ""),
            credentials_path=gsc_cfg.get("credentials_path"),
        )
        m = gsc.get_page_metrics(url, days=28)
        baseline["gsc"] = {
            "impressions_28d": m.impressions_28d,
            "clicks_28d": m.clicks_28d,
            "ctr_28d": m.ctr_28d,
            "avg_position_28d": m.avg_position_28d,
        }
    except Exception:
        baseline["gsc"] = None

    # GA4
    try:
        ga4_cfg = config.get("data_sources", {}).get("ga4", {})
        ga4 = GA4Client(
            property_id=ga4_cfg.get("property_id", ""),
            credentials_path=ga4_cfg.get("credentials_path"),
        )
        page_path = url.replace("https://", "").replace("http://", "")
        page_path = "/" + page_path.split("/", 1)[-1] if "/" in page_path else "/"
        m = ga4.get_page_metrics(page_path, days=28)
        baseline["ga4"] = {
            "sessions_28d": m.sessions_28d,
            "revenue_28d": m.revenue_28d,
            "conversions_28d": m.conversions_28d,
        }
    except Exception:
        baseline["ga4"] = None

    return baseline if (baseline.get("gsc") or baseline.get("ga4")) else None


def _measurement_instrument(action, rec: dict) -> dict | None:
    """Decide which instrument can actually judge this action.

    Google Search Console measures clicks / impressions / CTR / rank. That is the
    right instrument for a title/meta test (did CTR move?) or a visibility fix
    (did the page start getting impressions?) — and the WRONG instrument for
    everything else the board proposes:

      • GEO / AI-citation  → judged by AI-answer citations, invisible to GSC
      • Reviews / social proof → judged by conversion + trust (GA4 / review counts)
      • Internal / external links → structural, slow, not isolatable in 28 days
      • Observe / plan items → no edit to a live page, nothing to compare

    For those, return a terminal verdict (outcome=inconclusive so Learning never
    penalises an unmeasured task, plus a metrics.instrument tag the board uses to
    show the right "what now" instead of the generic GSC-revert text). Return None
    to fall through to the GSC comparison.
    """
    at = (getattr(action, "action_type", "") or "").upper()
    con = (rec.get("primary_constraint") or "").strip().lower()
    blob = (at + " " + con).lower()

    # Observe / plan items — nothing changed on THIS url to measure.
    if "observe" in at or "action plan" in con:
        return {"outcome": "inconclusive", "metrics": {"instrument": "observe"},
                "notes": "This is an observe / plan item, not an edit to a live page — there is no "
                         "before-and-after on this URL for search metrics to read. Its payoff shows "
                         "up in the pages or links it leads you to create; mark it done once you've "
                         "acted on the plan. Not a failed change."}

    # GEO / AI-citation — measured by AI-answer citations, never by Google clicks.
    if "geo" in blob or "ai citation" in blob or "citation" in blob or "geo/ai" in blob:
        return {"outcome": "inconclusive", "metrics": {"instrument": "ai_visibility"},
                "notes": "GEO / AI-citation work is invisible to Google Search Console — being cited "
                         "(or not) inside a ChatGPT / Gemini / AI-Overview answer never shows up as a "
                         "click or impression, so GSC is the wrong instrument. Judge it in "
                         "Growth → AI Visibility, which checks whether AI engines now cite this page. "
                         "Keep the schema / clarity improvements regardless — they don't hurt classic "
                         "SEO. Not a failed change."}

    # Reviews / social proof — a conversion-and-trust lever, not a search-clicks lever.
    if "review" in con or "social proof" in con:
        return {"outcome": "inconclusive", "metrics": {"instrument": "conversion"},
                "notes": "Reviews / social proof move conversion rate and buyer trust, not Search "
                         "Console clicks — GSC can't see them. Measure this in GA4 (conversion rate / "
                         "revenue for the page) or your review platform's counts, not here. Not a "
                         "failed change."}

    # Internal / external links — structural, slow, not isolatable in a 28-day GSC window.
    if "internal linking" in con or "outreach" in con or "external link" in con or " links" in (" " + blob):
        return {"outcome": "inconclusive", "metrics": {"instrument": "structural"},
                "notes": "Link changes (internal links, outreach) work slowly and indirectly — a "
                         "single new link almost never moves this page's Google clicks inside 28 days, "
                         "and any move can't be isolated from everything else changing. Verify the "
                         "link is live and pointing where intended; the payoff compounds over months "
                         "as gradual rank / impression gains, not a measurable 28-day step. Not a "
                         "failed change."}

    # Title/meta (SERP click-through) and visibility fixes — GSC IS the right
    # instrument. Fall through to the clicks/impressions/rank comparison.
    return None


def _auto_measure_action(action, config: dict) -> dict | None:
    """Compare current metrics against baseline for one action.

    Returns a dict with outcome/metrics/notes, or None if not measurable.
    """
    rec = action.recommendation_json or {}

    # STEP 1 — pick the right instrument BEFORE touching GSC numbers.
    # Most Task Board items are NOT title/meta tests. Google Search Console can
    # only see clicks, impressions, CTR and rank — it cannot see whether an AI
    # engine cited the page, whether an internal link was added, or whether
    # reviews appeared. Measuring those by GSC always produces a misleading
    # "inconclusive". Route each action to the instrument that can actually judge
    # it; only title/meta and visibility work falls through to the GSC compare.
    plan = _measurement_instrument(action, rec)
    if plan is not None:
        return plan

    # STEP 2 — GSC-measurable actions (title/meta CTR, visibility/impressions)
    # need a before-picture. If none was captured, say why in plain terms.
    if action.baseline_metrics is None:
        return {"outcome": "inconclusive", "metrics": {"instrument": "no_baseline"},
                "notes": "No baseline was captured when this was marked done — the GSC/GA4 read "
                         "failed that day, so there is no before-picture to compare against. Hit "
                         "↩ Reopen & retry to snapshot a fresh baseline now and start a clean "
                         "28-day window."}

    baseline_gsc = action.baseline_metrics.get("gsc")
    if not baseline_gsc:
        return {"outcome": "inconclusive", "metrics": {"instrument": "no_baseline"},
                "notes": "No GSC baseline captured — cannot compare. Reopen & retry to capture one now."}
    # A page too quiet to measure: a title/meta tweak can't be A/B-measured when
    # the page has ~no search traffic. Say so honestly instead of looping through
    # 'mixed signals' / 'possible API issue' on 13→5 impressions.
    LOW_TRAFFIC_IMPR = 50
    if baseline_gsc.get("clicks_28d", 0) == 0 and baseline_gsc.get("impressions_28d", 0) < LOW_TRAFFIC_IMPR:
        return {"outcome": "inconclusive",
                "metrics": {"instrument": "low_traffic",
                            "baseline_impressions": baseline_gsc.get("impressions_28d", 0),
                            "baseline_clicks": 0},
                "notes": (f"Too little search traffic to measure a change here "
                          f"({baseline_gsc.get('impressions_28d', 0)} impressions / 28d, 0 clicks at "
                          "baseline). A title/meta tweak can't be A/B-measured on a page this quiet — "
                          "the movement is statistical noise, not signal. Keep the change unless the "
                          "page visibly worsens, and aim measurement at your higher-traffic pages. "
                          "This is an UNMEASURABLE page, not a failed change.")}

    # Fetch current GSC metrics
    try:
        gsc_cfg = config.get("data_sources", {}).get("gsc", {})
        gsc = GSCClient(
            site_url=gsc_cfg.get("property_url", ""),
            credentials_path=gsc_cfg.get("credentials_path"),
        )
        current = gsc.get_page_metrics(action.url, days=28)
    except Exception:
        return {"outcome": "inconclusive", "notes": "Could not fetch current GSC metrics."}

    if current.impressions_28d == 0 and current.clicks_28d == 0:
        return {"outcome": "inconclusive", "notes": "Current GSC data returned zero — possible API issue."}

    # Compare clicks (primary signal)
    old_clicks = baseline_gsc["clicks_28d"]
    new_clicks = current.clicks_28d
    old_impressions = baseline_gsc["impressions_28d"]
    new_impressions = current.impressions_28d

    metrics = {
        "baseline_clicks": old_clicks,
        "current_clicks": new_clicks,
        "baseline_impressions": old_impressions,
        "current_impressions": new_impressions,
        "baseline_position": baseline_gsc.get("avg_position_28d"),
        "current_position": current.avg_position_28d,
    }

    # Determine outcome: >10% improvement = positive, >10% decline = negative
    if old_clicks > 0:
        click_change = (new_clicks - old_clicks) / old_clicks
    elif new_clicks > 0:
        click_change = 1.0  # went from 0 to something
    else:
        click_change = 0.0

    if old_impressions > 0:
        imp_change = (new_impressions - old_impressions) / old_impressions
    else:
        imp_change = 0.0

    # Determine outcome — with statistical honesty guards:
    # - A percentage on a tiny sample is noise: 2→3 clicks reads "+50%" and
    #   means nothing. Clicks only drive a verdict when the combined sample
    #   clears a floor.
    # - Conflicting signals (clicks up, impressions collapsed) are MIXED and
    #   need a human read — never a confident POSITIVE (the pretend-play-toys
    #   card was labeled positive on one extra click while visibility fell 71%).
    MIN_CLICK_SAMPLE = 20
    BIG_IMP_SWING = 0.50
    clicks_significant = (old_clicks + new_clicks) >= MIN_CLICK_SAMPLE
    # Position is the one signal that stays readable at low click volume: a
    # rank move of a full spot at stable demand is real even on a page with 3
    # clicks. Guard against the query-mix artifact — avg position "improves"
    # when long-tail impressions are shed — by requiring impressions stable.
    pos_old = baseline_gsc.get("avg_position_28d") or 0.0
    pos_new = current.avg_position_28d or 0.0
    have_pos = pos_old > 0 and pos_new > 0
    pos_delta = (pos_old - pos_new) if have_pos else 0.0  # >0 = moved up the page
    fmt = (f"Clicks {old_clicks}→{new_clicks} ({click_change:+.0%}), "
           f"impressions {old_impressions}→{new_impressions} ({imp_change:+.0%})"
           + (f", position #{pos_old:.1f}→#{pos_new:.1f}." if have_pos else "."))

    corroborated = clicks_significant and (click_change > 0) == (imp_change > 0)
    if abs(imp_change) >= BIG_IMP_SWING and not corroborated:
        outcome = "inconclusive"
        direction = "collapsed" if imp_change < 0 else "surged"
        notes = (fmt + f" MIXED SIGNALS — impressions {direction} while the click sample "
                 f"({old_clicks + new_clicks} total) is too small to corroborate. Review "
                 "manually: in GSC, filter this page and compare the two 28-day windows on "
                 "the Queries tab. If the impression change is long-tail junk queries "
                 "(position 30+) while core queries held or improved, the change worked — "
                 "keep it. If core queries lost impressions or position, revert the change "
                 "and re-evaluate.")
    elif clicks_significant and click_change > 0.10:
        outcome = "positive"
        notes = fmt
    elif clicks_significant and click_change < -0.10:
        outcome = "negative"
        notes = fmt
    elif have_pos and pos_delta >= 1.0 and abs(imp_change) < 0.30:
        outcome = "positive"
        notes = (fmt + f" RANK-DRIVEN verdict: position improved {pos_delta:.1f} spot(s) "
                 f"at stable demand. The click sample ({old_clicks + new_clicks}) is too "
                 "small to read, but rank movement is measurable at low volume — and it's "
                 "the signal that precedes clicks.")
    elif have_pos and pos_delta <= -1.0 and abs(imp_change) < 0.15:
        outcome = "negative"
        notes = (fmt + f" RANK-DRIVEN verdict: position slipped {-pos_delta:.1f} spot(s) "
                 "at stable demand. If this task changed the page's title or content, "
                 "review the change and consider reverting it.")
    elif imp_change > 0.15:
        outcome = "positive"
        notes = fmt + (f" (Impressions-driven; click sample of {old_clicks + new_clicks} "
                       "is too small to read on its own.)" if not clicks_significant else "")
    elif imp_change < -0.15:
        outcome = "negative"
        notes = fmt
    else:
        outcome = "neutral"
        notes = ("No significant change. " + fmt
                 + (f" (Click sample {old_clicks + new_clicks} — too small for a click "
                    "verdict either way.)" if not clicks_significant else ""))

    return {"outcome": outcome, "metrics": metrics, "notes": notes}


@app.route("/api/tasks/<action_id>/advance", methods=["POST"])
def api_advance_task(action_id):
    """Advance task to next status.

    Simplified workflow:
      PROPOSED  →  IMPLEMENTED  →  CLOSED (via auto-measure)
    Approve = "I'm doing this now", starts the evaluation clock.
    Legacy APPROVED/MEASURED statuses still advance forward.
    """
    ledger = ActionLedger()
    action = ledger.get_action(action_id)

    if not action:
        return jsonify({"error": "Action not found"}), 404

    # Collapsed progression: skip APPROVED and MEASURED
    progression = {
        ActionStatus.PROPOSED: ActionStatus.IMPLEMENTED,
        ActionStatus.APPROVED: ActionStatus.IMPLEMENTED,   # legacy compat
        ActionStatus.IMPLEMENTED: ActionStatus.CLOSED,
        ActionStatus.MEASURED: ActionStatus.CLOSED,         # legacy compat
    }

    current = action.status
    if current not in progression:
        return jsonify({"error": "Cannot advance from current status"}), 400

    new_status = progression[current]
    action.update_status(new_status)

    # Don't capture baseline here — user will click "Mark as Done"
    # when they actually deploy the change in Magento.

    ledger.update_action(action)
    return jsonify({"success": True, "new_status": action.status.value})


@app.route("/api/tasks/<action_id>/mark-done", methods=["POST"])
def api_mark_done(action_id):
    """Mark a task as deployed — captures GSC/GA4 baseline and starts the evaluation clock.

    Called when the user has actually made the change in Magento (or whatever CMS).
    This is when the baseline snapshot is taken, not at approval time.
    """
    ledger = ActionLedger()
    action = ledger.get_action(action_id)

    if not action:
        return jsonify({"error": "Action not found"}), 404

    if action.status != ActionStatus.IMPLEMENTED:
        return jsonify({"error": "Task must be in In Progress status"}), 400

    # Capture baseline now — this is when the change was actually deployed
    action.baseline_metrics = _capture_baseline(action.url)
    action.implemented_at = datetime.now().isoformat()
    # Set per-action-type evaluation window
    action.evaluation_window_days = evaluation_window_for(action.action_type)

    ledger.update_action(action)

    variant_label = ""
    variants = _get_variants(action)
    if variants:
        v = variants[action.active_variant_index] if action.active_variant_index < len(variants) else None
        variant_label = f" (Variant {action.active_variant_index + 1})" if v else ""

    return jsonify({
        "success": True,
        "message": f"Baseline captured{variant_label}. Evaluation starts now ({action.evaluation_window_days} days).",
        "baseline_captured": action.baseline_metrics is not None,
        "evaluation_window_days": action.evaluation_window_days,
    })


def _get_variants(action) -> list[dict]:
    """Extract structured variants from an action's recommendation_json."""
    rec_json = action.recommendation_json or {}
    # Look in ai_recommendations (stored at approval) or directly in recommendations.
    # NB: use `or`, not .get(key, default) — the key is often present with value
    # None (e.g. Playbook tasks), and .get would return that None and crash below.
    ai_rec = rec_json.get("ai_recommendations") or rec_json
    if not isinstance(ai_rec, dict):
        return []
    recs = ai_rec.get("recommendations", []) or []
    if not isinstance(recs, list):
        return []
    for r in recs:
        if not isinstance(r, dict):
            continue
        variants = r.get("variants", [])
        if variants:
            return sorted(variants, key=lambda v: v.get("priority", 99))
    return []


@app.route("/api/tasks/clear", methods=["POST"])
def api_clear_tasks():
    """Bulk-clear tasks. scope='proposed' (default) removes only tasks awaiting a
    decision; scope='all' removes everything (including closed history)."""
    data = request.json or {}
    scope = (data.get("scope") or "proposed").lower()
    ledger = ActionLedger()
    removed = 0
    for a in ledger.get_all_actions():  # list copy — safe to delete while iterating
        if scope == "all" or a.status.value == "proposed":
            if ledger.delete_action(a.action_id):
                removed += 1
    return jsonify({"success": True, "removed": removed, "scope": scope})


def _clear_adopted_entry(dedup_key):
    """Remove a task from the action_plan 'adopted' store. Used when a task leaves
    the board (reject / send-back) so it fully un-tracks and can be cleanly
    re-adopted, instead of leaving a zombie the tracker still thinks is active."""
    if not dedup_key:
        return
    try:
        store = _load_action_plan_store()
        if store.get("adopted", {}).pop(dedup_key, None) is not None:
            _save_action_plan_store(store)
    except Exception:
        pass


def _close_board_card_by_dedup(dedup_key):
    """Close the Task Board card matching a dedup_key. Called when the adopted task
    is marked done, so the ledger card doesn't live on forever as APPROVED (a zombie
    out of sync with the adopted store)."""
    if not dedup_key:
        return
    try:
        ledger = ActionLedger()
        for a in ledger.get_all_actions():
            if ((a.recommendation_json or {}).get("dedup_key") == dedup_key
                    and a.status not in (ActionStatus.CLOSED, ActionStatus.MEASURED)):
                a.update_status(ActionStatus.CLOSED)
                ledger.update_action(a)
    except Exception:
        pass


@app.route("/api/tasks/<action_id>/reject", methods=["POST"])
def api_reject_task(action_id):
    """Reject a task — sends it back to opportunities for re-evaluation."""
    ledger = ActionLedger()
    action = ledger.get_action(action_id)

    if not action:
        return jsonify({"error": "Action not found"}), 404

    url = action.url
    dedup_key = (action.recommendation_json or {}).get("dedup_key")
    ledger.delete_action(action_id)

    # Also clear the adopted-store entry so the task FULLY un-tracks. Reject used to
    # delete only the board card, leaving the adopted entry behind — a zombie where
    # Click Yield / Do This Next still thought it was "tracked" with no card, so
    # re-tracking silently no-op'd. Removing both keeps the two stores consistent.
    if dedup_key:
        try:
            store = _load_action_plan_store()
            if store.get("adopted", {}).pop(dedup_key, None) is not None:
                _save_action_plan_store(store)
        except Exception:
            pass

    return jsonify({
        "success": True,
        "message": f"Task {action_id} rejected. URL will be re-evaluated on next run.",
        "url": url,
    })


@app.route("/api/tasks/<action_id>/reopen", methods=["POST"])
def api_reopen_task(action_id):
    """Reopen a CLOSED task for another attempt — the missing exit from the
    board's loop (the What-now guidance says 'revert and re-measure'; this is
    the button that does it). Archives the previous outcome into
    reopen_history, captures a FRESH baseline so the next measurement compares
    against TODAY's state (e.g. post-revert) rather than the original pre-fix
    state, restarts the evaluation clock, and returns the card to In Progress."""
    ledger = ActionLedger()
    action = ledger.get_action(action_id)
    if not action:
        return jsonify({"error": "Action not found"}), 404
    if action.status.value not in ("closed", "measured"):
        return jsonify({"error": "Only closed tasks can be reopened"}), 400

    rec = action.recommendation_json or {}
    hist = rec.get("reopen_history") or []
    hist.append({
        "reopened_at": datetime.now().isoformat(timespec="seconds"),
        "previous_outcome": getattr(action.outcome, "value", None)
                            or (str(action.outcome) if action.outcome else None),
        "previous_notes": action.notes,
        "previous_metrics": action.outcome_metrics,
    })
    rec["reopen_history"] = hist
    action.recommendation_json = rec
    action.outcome = None
    action.outcome_metrics = None
    action.notes = f"Reopened for retry (attempt {len(hist) + 1})."
    action.baseline_metrics = _capture_baseline(action.url) if action.url else None
    action.update_status(ActionStatus.IMPLEMENTED)
    action.implemented_at = datetime.now().isoformat()
    ledger.update_action(action)

    # Adopted-store twin: clear "done" and restart its review clock so Do This
    # Next / Click Yield reflect the retry instead of showing it finished.
    review_date = None
    key = rec.get("dedup_key")
    if key:
        try:
            from src.analysis.action_plan import review_date_for
            store = _load_action_plan_store()
            entry = store.get("adopted", {}).get(key)
            if entry:
                entry["status"] = "todo"
                cat = key.split(":", 1)[1].split("|", 1)[0] if ":" in key else ""
                review_date = review_date_for(cat)
                entry["review_date"] = review_date
                _save_action_plan_store(store)
        except Exception as e:
            print(f"[Reopen] adopted-store reset failed: {e}", flush=True)

    window = getattr(action, "evaluation_window_days", 28)
    return jsonify({"success": True, "status": "implemented",
                    "review_date": review_date,
                    "message": f"Reopened with a fresh baseline — auto-measure in ~{window} days."})


@app.route("/api/tasks/<action_id>/send-back", methods=["POST"])
def api_send_back_task(action_id):
    """Send a task back for re-evaluation. Removes it from the task board
    so it will be re-scored on the next evaluation run."""
    ledger = ActionLedger()
    action = ledger.get_action(action_id)

    if not action:
        return jsonify({"error": "Action not found"}), 404

    dedup_key = (action.recommendation_json or {}).get("dedup_key")

    if action.status in (ActionStatus.MEASURED, ActionStatus.CLOSED):
        # A measured task's outcome is Learning data — never delete it. "Send
        # back to pool" for a closed card means: archive the card off the board
        # (released_at flag; the ledger record persists for Learning) and clear
        # the ADOPTION so the next evaluation re-proposes the page fresh (dedup
        # ignores closed records, so the old card can't block the new one).
        rec = action.recommendation_json or {}
        rec["released_at"] = datetime.now().isoformat(timespec="seconds")
        action.recommendation_json = rec
        ledger.update_action(action)
        _clear_adopted_entry(dedup_key)
        return jsonify({
            "success": True,
            "message": f"{action_id} released back to the pool and archived off the "
                       "board (its measured outcome is kept for Learning). The page "
                       "will be re-scored on the next evaluation run.",
            "url": action.url,
        })

    # Un-measured task: remove it entirely so the URL rejoins the opportunity pool
    ledger.delete_action(action_id)
    # Also clear the adopted-store entry — same zombie fix reject got; send-back was
    # missed, so a sent-back task stayed "tracked" and couldn't be cleanly re-adopted.
    _clear_adopted_entry(dedup_key)

    return jsonify({
        "success": True,
        "message": f"Task {action_id} sent back. URL will be re-evaluated on next run.",
        "url": action.url,
    })


@app.route("/api/tasks/fix-sent-back", methods=["POST"])
def api_fix_sent_back_tasks():
    """Clean up tasks that were incorrectly closed by the old send-back bug.
    Deletes any closed task whose notes start with 'SENT BACK' so the URL
    rejoins the opportunity pool."""
    ledger = ActionLedger()
    fixed = []
    for action in ledger.get_actions_by_status(ActionStatus.CLOSED):
        if action.notes and action.notes.startswith("SENT BACK"):
            fixed.append({"action_id": action.action_id, "url": action.url})
            ledger.delete_action(action.action_id)

    return jsonify({
        "success": True,
        "fixed": len(fixed),
        "tasks": fixed,
        "message": f"Removed {len(fixed)} incorrectly closed task(s). Their URLs will rejoin the opportunity pool.",
    })


@app.route("/api/tasks/fix-rejected", methods=["POST"])
def api_fix_rejected_tasks():
    """Clean up tasks that were incorrectly closed by the old reject bug.
    Deletes any closed task whose notes start with 'REJECTED' so the URL
    rejoins the opportunity pool."""
    ledger = ActionLedger()
    fixed = []
    for action in ledger.get_actions_by_status(ActionStatus.CLOSED):
        if action.notes and action.notes.startswith("REJECTED"):
            fixed.append({"action_id": action.action_id, "url": action.url})
            ledger.delete_action(action.action_id)

    return jsonify({
        "success": True,
        "fixed": len(fixed),
        "tasks": fixed,
        "message": f"Removed {len(fixed)} incorrectly rejected task(s). Their URLs will rejoin the opportunity pool.",
    })


@app.route("/api/tasks/<action_id>/outcome", methods=["POST"])
def api_record_outcome(action_id):
    """Record outcome for a task."""
    ledger = ActionLedger()
    data = request.json

    outcome_str = data.get("outcome", "").upper()
    try:
        outcome = ActionOutcome(outcome_str.lower())
    except ValueError:
        return jsonify({"error": f"Invalid outcome: {outcome_str}"}), 400

    success = ledger.record_outcome(
        action_id=action_id,
        outcome=outcome,
        outcome_metrics=data.get("metrics"),
        notes=data.get("notes", ""),
    )

    if success:
        return jsonify({"success": True})
    return jsonify({"error": "Failed to record outcome"}), 400


@app.route("/api/tasks/auto-measure", methods=["POST"])
def api_auto_measure():
    """Auto-measure all IMPLEMENTED tasks that have passed their evaluation window.

    Pulls current GSC metrics, compares against baseline, records outcome,
    and closes the task.  Returns a summary of what was measured.
    """
    config = load_config()
    ledger = ActionLedger()
    pending = ledger.get_pending_evaluations()

    results = []
    for action in pending:
        result = _auto_measure_action(action, config)
        if result is None:
            continue

        outcome_str = result["outcome"]
        outcome = ActionOutcome(outcome_str)
        variants = _get_variants(action)
        has_next_variant = variants and action.active_variant_index < len(variants) - 1

        if outcome_str in ("negative", "neutral") and has_next_variant:
            # Variant failed but there are more to try — advance to next variant
            action.variant_outcomes.append({
                "variant_index": action.active_variant_index,
                "outcome": outcome_str,
                "metrics": result.get("metrics"),
                "notes": result.get("notes", ""),
            })
            action.active_variant_index += 1
            action.baseline_metrics = None  # Reset — user needs to "Mark as Done" again
            action.implemented_at = None    # Reset evaluation clock
            ledger.update_action(action)
            next_v = variants[action.active_variant_index]
            results.append({
                "action_id": action.action_id,
                "url": action.url,
                "outcome": outcome_str,
                "notes": result.get("notes", ""),
                "variant_advanced": True,
                "next_variant": action.active_variant_index + 1,
                "next_variant_title": next_v.get("title", ""),
                "message": f"Variant {action.active_variant_index} didn't improve. Deploy Variant {action.active_variant_index + 1} and mark as done.",
            })
        else:
            # Either positive, or all variants exhausted — close the task
            if variants:
                action.variant_outcomes.append({
                    "variant_index": action.active_variant_index,
                    "outcome": outcome_str,
                    "metrics": result.get("metrics"),
                    "notes": result.get("notes", ""),
                })
                ledger.update_action(action)
            notes = result.get("notes", "")
            if outcome_str == "positive" and variants:
                notes = f"Variant {action.active_variant_index + 1} succeeded. " + notes
            elif variants and not has_next_variant and outcome_str != "positive":
                notes = f"All {len(variants)} variants tested, none improved. " + notes
            ledger.record_outcome(
                action_id=action.action_id,
                outcome=outcome,
                outcome_metrics=result.get("metrics"),
                notes=notes,
            )
            results.append({
                "action_id": action.action_id,
                "url": action.url,
                "outcome": outcome_str,
                "notes": notes,
            })

    # Generate notifications for manual measurement results too
    for r in results:
        short_url = r["url"].replace("https://", "").replace("http://", "")
        if r.get("variant_advanced"):
            _save_notification({
                "type": "variant_advance",
                "severity": "warning",
                "action_id": r["action_id"],
                "url": r["url"],
                "message": r.get("message", f"Variant advanced on {short_url}"),
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "read": False,
            })
        else:
            outcome_str = r.get("outcome", "inconclusive")
            severity = "success" if outcome_str == "positive" else "info" if outcome_str == "neutral" else "error"
            _save_notification({
                "type": "measurement_complete",
                "severity": severity,
                "action_id": r["action_id"],
                "url": r["url"],
                "outcome": outcome_str,
                "message": f"'{r['action_id']}' on {short_url} measured as {outcome_str.upper()}. {r.get('notes', '')}",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "read": False,
            })

    return jsonify({
        "success": True,
        "measured": len(results),
        "pending_remaining": len(pending) - len(results),
        "results": results,
    })


@app.route("/api/learning")
def api_learning():
    """Get learning and memory data."""
    ledger = ActionLedger()

    # Group actions by fingerprint
    fingerprint_stats = {}

    for action in ledger.get_all_actions():
        fp_hash = action.fingerprint.hash()

        if fp_hash not in fingerprint_stats:
            fingerprint_stats[fp_hash] = {
                "fingerprint": action.fingerprint.to_dict(),
                "hash": fp_hash,
                "total": 0,
                "positive": 0,
                "negative": 0,
                "neutral": 0,
                "inconclusive": 0,
                "actions": [],
            }

        stats = fingerprint_stats[fp_hash]
        stats["total"] += 1

        if action.outcome:
            stats[action.outcome.value] += 1

        stats["actions"].append({
            "action_id": action.action_id,
            "url": action.url,
            "outcome": action.outcome.value if action.outcome else None,
            "created_at": action.created_at,
        })

    # Calculate success rate and status for each fingerprint. IMPORTANT: derive
    # status from the governor's ACTUAL enforcement (get_learning_insight —
    # partial fingerprint match over 180 days), not an all-time exact-hash count,
    # so the page's FORBIDDEN/PROVEN labels match what is really enforced. Also
    # surface the confidence_adjustment (the single most decision-relevant value).
    from src.ledger.action_ledger import ActionFingerprint as _AF
    for fp_hash, stats in fingerprint_stats.items():
        completed = stats["positive"] + stats["negative"] + stats["neutral"]
        stats["success_rate"] = round(stats["positive"] / completed, 2) if completed > 0 else None
        try:
            _fp = _AF.from_dict(stats["fingerprint"])
            _insight = ledger.get_learning_insight(_fp)
            adj = _insight.confidence_adjustment
            stats["confidence_adjustment"] = adj
            stats["governor_recommendation"] = _insight.recommendation
            stats["matching_actions_180d"] = _insight.matching_actions
            if adj <= -0.5:
                stats["status"], stats["status_color"] = "FORBIDDEN", "red"
            elif adj <= -0.2:
                stats["status"], stats["status_color"] = "CAUTION", "orange"
            elif adj < 0:
                stats["status"], stats["status_color"] = "WARNING", "orange"
            elif adj >= 0.05:
                stats["status"], stats["status_color"] = "PROVEN", "green"
            else:
                stats["status"], stats["status_color"] = "LEARNING", "gray"
        except Exception:
            # Fallback: old exact-hash derivation if the insight can't be computed.
            if stats["negative"] >= 3:
                stats["status"], stats["status_color"] = "FORBIDDEN", "red"
            elif stats["negative"] >= 2:
                stats["status"], stats["status_color"] = "CAUTION", "orange"
            elif stats["positive"] >= 2:
                stats["status"], stats["status_color"] = "PROVEN", "green"
            else:
                stats["status"], stats["status_color"] = "LEARNING", "gray"

    return jsonify({
        "fingerprints": list(fingerprint_stats.values()),
        "summary": ledger.summary(),
    })


@app.route("/api/tracking")
def api_tracking():
    """Get tracking integrity data."""
    diag_path = DATA_PATH / "diagnostic_results.json"

    if not diag_path.exists():
        return jsonify({
            "status": "unknown",
            "message": "No diagnostic data. Run workflow first.",
            "tier_a": [],
            "tier_b": [],
        })

    with open(diag_path) as f:
        diag_data = json.load(f)

    tier_a = [d for d in diag_data.get("results", []) if d.get("tier") == "A"]
    tier_b = [d for d in diag_data.get("results", []) if d.get("tier") == "B"]

    # Determine overall status
    if len(tier_a) > 0:
        status = "BLOCKED"
        status_color = "red"
    elif len(tier_b) > 3:
        status = "WARNING"
        status_color = "orange"
    else:
        status = "HEALTHY"
        status_color = "green"

    return jsonify({
        "status": status,
        "status_color": status_color,
        "tier_a": tier_a,
        "tier_b": tier_b,
        "tier_a_count": len(tier_a),
        "tier_b_count": len(tier_b),
        "last_check": diag_data.get("timestamp", "Unknown"),
    })


@app.route("/api/data-quality")
def api_data_quality():
    """
    Data quality comparison between GSC and GA4.

    Computes per-page metrics comparison, flags mismatches, and returns
    aggregate statistics to help diagnose tracking issues.
    """
    eval_path = DATA_PATH / "latest_evaluation.json"

    if not eval_path.exists():
        return jsonify({
            "status": "no_data",
            "message": "No evaluation data. Run workflow first.",
            "summary": {},
            "pages": [],
        })

    with open(eval_path) as f:
        eval_data = json.load(f)

    results = eval_data.get("results", [])
    # Dec 26 2026 (Frank: page said CRITICAL): GSC covers 28 days but GA4 is cut to start on the clean date
    # (ga4_client.clean_start, Dec 11 2026: cookie banner removed), so raw totals compare 28 days with ~13.
    # Scale GSC clicks to the days GA4 actually covers before judging anything.
    from datetime import timedelta as _td
    from src.data_sources.ga4_client import clean_start as _clean_start
    _run = datetime.fromtimestamp(eval_path.stat().st_mtime).date()
    _gsc_days = 28
    _ga4_days = max(1, (_run - _clean_start(_run - _td(days=_gsc_days))).days)
    _scale = min(1.0, _ga4_days / _gsc_days)
    MIN_EXPECTED = 10       # judge a page only when it should have had 10+ GA4 visits in the GA4 days

    # Normalize /blog/post/ URLs to canonical /blog/ and merge duplicates
    merged = {}
    for r in results:
        url = r.get("url", "")
        if "/blog/post/" in url:
            url = url.replace("/blog/post/", "/blog/")
            r["url"] = url
        if url in merged:
            existing = merged[url]
            for k in ("gsc_clicks", "gsc_impressions", "ga4_sessions", "ga4_users",
                       "ga4_engaged_sessions", "ga4_revenue", "ga4_purchases"):
                existing[k] = existing.get(k, 0) + r.get(k, 0)
            if r.get("gsc_position") and existing.get("gsc_position"):
                existing["gsc_position"] = min(existing["gsc_position"], r.get("gsc_position", 0))
            if existing.get("gsc_impressions", 0) > 0:
                existing["gsc_ctr"] = existing.get("gsc_clicks", 0) / existing["gsc_impressions"]
            if existing.get("ga4_sessions", 0) > 0:
                existing["ga4_engagement_rate"] = existing.get("ga4_engaged_sessions", 0) / existing["ga4_sessions"]
                existing["ga4_bounce_rate"] = r.get("ga4_bounce_rate", existing.get("ga4_bounce_rate", 0))
        else:
            merged[url] = r
    results = list(merged.values())

    # ── Per-page data quality analysis ──
    pages = []
    # Aggregate counters
    total = 0
    gsc_only = 0        # Has GSC data but no GA4
    ga4_only = 0        # Has GA4 data but no GSC
    both_sources = 0    # Has both
    neither_source = 0  # Has neither (sitemap-only imports)
    ratio_ok = 0
    ratio_low = 0       # GA4 sessions < GSC clicks (tracking loss)
    ratio_high = 0      # GA4 sessions > GSC clicks (misattribution)
    zero_sessions = 0   # GSC clicks > 0 but GA4 sessions = 0
    total_gsc_clicks = 0
    total_ga4_sessions = 0
    total_gsc_impressions = 0
    total_ga4_revenue = 0

    for r in results:
        gsc_clicks = r.get("gsc_clicks", 0)
        gsc_impressions = r.get("gsc_impressions", 0)
        gsc_ctr = r.get("gsc_ctr", 0)
        gsc_position = r.get("gsc_position", 0)
        ga4_sessions = r.get("ga4_sessions", 0)
        ga4_users = r.get("ga4_users", 0)
        ga4_engaged = r.get("ga4_engaged_sessions", 0)
        ga4_engagement_rate = r.get("ga4_engagement_rate", 0)
        ga4_revenue = r.get("ga4_revenue", 0)
        ga4_purchases = r.get("ga4_purchases", 0)
        ga4_bounce_rate = r.get("ga4_bounce_rate", 0)

        has_gsc = gsc_clicks > 0 or gsc_impressions > 0
        has_ga4 = ga4_sessions > 0

        total += 1
        total_gsc_clicks += gsc_clicks
        total_ga4_sessions += ga4_sessions
        total_gsc_impressions += gsc_impressions
        total_ga4_revenue += ga4_revenue

        # Source coverage
        if has_gsc and has_ga4:
            both_sources += 1
        elif has_gsc:
            gsc_only += 1
        elif has_ga4:
            ga4_only += 1
        else:
            neither_source += 1

        # Clicks-to-sessions ratio (only meaningful with ≥5 clicks)
        ratio = None
        ratio_status = "insufficient_data"
        if gsc_clicks * _scale >= MIN_EXPECTED:
            if ga4_sessions == 0:
                ratio = 0.0
                ratio_status = "zero_sessions"
                zero_sessions += 1
            else:
                ratio = round(ga4_sessions / (gsc_clicks * _scale), 2)
                if 0.7 <= ratio <= 1.3:
                    ratio_status = "healthy"
                    ratio_ok += 1
                elif ratio < 0.7:
                    ratio_status = "low"
                    ratio_low += 1
                else:
                    ratio_status = "high"
                    ratio_high += 1

        page_entry = {
            "url": r.get("url", ""),
            "asset_type": r.get("asset_type", "other"),
            "gsc_impressions": gsc_impressions,
            "gsc_clicks": gsc_clicks,
            "gsc_ctr": round(gsc_ctr * 100, 2),
            "gsc_position": gsc_position,
            "ga4_sessions": ga4_sessions,
            "ga4_users": ga4_users,
            "ga4_engaged_sessions": ga4_engaged,
            "ga4_engagement_rate": round(ga4_engagement_rate * 100, 1),
            "ga4_revenue": ga4_revenue,
            "ga4_purchases": ga4_purchases,
            "ga4_bounce_rate": round(ga4_bounce_rate * 100, 1),
            "clicks_sessions_ratio": ratio,
            "ratio_status": ratio_status,
            "data_confidence": r.get("data_confidence", 0),
        }
        pages.append(page_entry)

    # Sort: problems first (zero_sessions, low ratio, high ratio), then by clicks desc
    status_priority = {"zero_sessions": 0, "low": 1, "high": 2, "healthy": 3, "insufficient_data": 4}
    pages.sort(key=lambda p: (status_priority.get(p["ratio_status"], 5), -p["gsc_clicks"]))

    # Aggregate ratio for site-wide check
    site_ratio = round(total_ga4_sessions / (total_gsc_clicks * _scale), 2) if total_gsc_clicks > 0 else None

    # Determine overall status
    ratio_checked = ratio_ok + ratio_low + ratio_high + zero_sessions
    problem_pages = ratio_low + ratio_high + zero_sessions
    if ratio_checked == 0:
        overall_status = "no_data"
        status_color = "gray"
    elif site_ratio is not None and 0.7 <= site_ratio <= 1.3 and zero_sessions <= 2:
        # Site-wide GSC clicks and GA4 visits agree on the same days: a few odd pages are normal
        # (ad blockers, GA4 landing-page attribution), not a tracking failure.
        overall_status = "healthy"
        status_color = "green"
    elif zero_sessions > 5:
        overall_status = "critical"
        status_color = "red"
    elif zero_sessions > 0 and (ratio_checked > 0 and problem_pages / ratio_checked > 0.3):
        overall_status = "critical"
        status_color = "red"
    elif problem_pages > 3 or (ratio_checked > 0 and problem_pages / ratio_checked > 0.15):
        overall_status = "warning"
        status_color = "orange"
    else:
        overall_status = "healthy"
        status_color = "green"

    summary = {
        "total_pages": total,
        "both_sources": both_sources,
        "gsc_only": gsc_only,
        "ga4_only": ga4_only,
        "neither_source": neither_source,
        "ratio_healthy": ratio_ok,
        "ratio_low": ratio_low,
        "ratio_high": ratio_high,
        "zero_sessions": zero_sessions,
        "ratio_checked": ratio_checked,
        "total_gsc_clicks": total_gsc_clicks,
        "total_ga4_sessions": total_ga4_sessions,
        "total_gsc_impressions": total_gsc_impressions,
        "total_ga4_revenue": round(total_ga4_revenue, 2),
        "site_ratio": site_ratio,
        "gsc_days": _gsc_days, "ga4_days": _ga4_days,
        "window_note": (f"GA4 counts only from its clean start date ({_ga4_days} days in this run) while Search "
                        f"Console covers {_gsc_days}; clicks are scaled to the same {_ga4_days} days before comparing. "
                        f"Pages are judged only when they should have had {MIN_EXPECTED}+ visits.")
                       if _scale < 1 else f"Both cover {_gsc_days} days.",
        "status": overall_status,
        "status_color": status_color,
    }

    return jsonify({
        "summary": summary,
        "pages": pages,
    })


@app.route("/api/ads")
def api_ads():
    """Get Google Ads campaign and monetization data."""
    config = load_config()
    ads_config = config.get("data_sources", {}).get("google_ads", {})

    if not ads_config.get("customer_id"):
        return jsonify({
            "connected": False,
            "message": "Google Ads not configured",
            "campaigns": [],
            "summary": {},
        })

    # Resolve credentials path relative to project root
    creds_path = ads_config.get("config_path", "google-ads.yaml")
    if not Path(creds_path).is_absolute():
        project_root = Path(__file__).parent.parent
        creds_path = str(project_root / creds_path)

    if not Path(creds_path).exists():
        return jsonify({
            "connected": False,
            "message": "Google Ads not configured — credentials file missing",
            "campaigns": [],
            "summary": {},
        })

    try:
        client = GoogleAdsClient(
            credentials_path=creds_path,
            customer_id=ads_config.get("customer_id"),
            login_customer_id=ads_config.get("login_customer_id"),
            brand_terms=ads_config.get("brand_terms", []),
        )

        # Fetch campaign data
        campaigns = client.fetch_campaign_summary(days=28)

        # No campaigns returned — diagnose why (manager account vs. no spend)
        if not campaigns:
            error_msg = client._last_error
            try:
                diagnosis = client.diagnose_account()
            except Exception as diag_err:
                diagnosis = {"hint": f"diagnosis failed: {diag_err}"}
            return jsonify({
                "connected": True,
                "message": diagnosis.get("hint") or (
                    f"No campaigns returned. Error: {error_msg}" if error_msg
                    else "No campaigns returned (no error)."
                ),
                "campaigns": [],
                "summary": {
                    "debug_path": creds_path,
                    "error": error_msg,
                    "diagnosis": diagnosis,
                },
            })

        # Build response
        campaign_list = []
        total_impressions = 0
        total_clicks = 0
        total_cost = 0
        total_conversions = 0
        total_value = 0

        for c in campaigns.values():
            campaign_list.append({
                "campaign_id": c.campaign_id,
                "name": c.campaign_name,
                "type": c.campaign_type.value,
                "status": c.status,
                "impressions": c.impressions,
                "clicks": c.clicks,
                "cost": round(c.cost, 2),
                "conversions": round(c.conversions, 1),
                "conversion_value": round(c.conversion_value, 2),
                "roas": round(c.conversion_value / c.cost, 2) if c.cost > 0 else 0,
                "impression_share": c.search_impression_share,
            })
            total_impressions += c.impressions
            total_clicks += c.clicks
            total_cost += c.cost
            total_conversions += c.conversions
            total_value += c.conversion_value

        # Sort by impressions
        campaign_list.sort(key=lambda x: x["impressions"], reverse=True)

        return jsonify({
            "connected": True,
            "campaigns": campaign_list,
            "summary": {
                "total_campaigns": len(campaigns),
                "active_campaigns": len([c for c in campaign_list if c["impressions"] > 0]),
                "total_impressions": total_impressions,
                "total_clicks": total_clicks,
                "total_cost": round(total_cost, 2),
                "total_conversions": round(total_conversions, 1),
                "total_value": round(total_value, 2),
                "roas": round(total_value / total_cost, 2) if total_cost > 0 else 0,
            },
        })

    except Exception as e:
        return jsonify({
            "connected": False,
            "message": f"Error: {str(e)}",
            "campaigns": [],
            "summary": {},
        })


def _fetch_ads_campaigns(config):
    """Fetch campaign list (read-only). Returns (campaigns_list, error)."""
    ads_config = config.get("data_sources", {}).get("google_ads", {})
    if not ads_config.get("customer_id"):
        return [], "Google Ads not configured"
    creds_path = ads_config.get("config_path", "google-ads.yaml")
    if not Path(creds_path).is_absolute():
        creds_path = str(Path(__file__).parent.parent / creds_path)
    try:
        client = GoogleAdsClient(
            credentials_path=creds_path,
            customer_id=ads_config.get("customer_id"),
            login_customer_id=ads_config.get("login_customer_id"),
            brand_terms=ads_config.get("brand_terms", []),
        )
        campaigns = client.fetch_campaign_summary(days=28)
        out = []
        for c in campaigns.values():
            out.append({
                "campaign_id": c.campaign_id,
                "name": c.campaign_name,
                "type": c.campaign_type.value,
                "status": c.status,
                "cost": round(c.cost, 2),
                "conversions": round(c.conversions, 1),
                "conversion_value": round(c.conversion_value, 2),
                "roas": round(c.conversion_value / c.cost, 2) if c.cost > 0 else 0,
                # Impression share (Search/Shopping only; None otherwise) — lets
                # the recommender tell a budget-throttled campaign from a maxed one.
                "impression_share": c.search_impression_share,
                "lost_is_budget": c.search_lost_is_budget,
                "lost_is_rank": c.search_lost_is_rank,
            })
        return out, (None if campaigns else (client._last_error or "no campaigns"))
    except Exception as e:
        return [], str(e)


@app.route("/api/ads/recommendations")
def api_ads_recommendations():
    """Governed paid-action proposals from campaign performance (read-only)."""
    from src.data_sources.ads_manager import recommend_paid_actions
    config = load_config()
    campaigns, error = _fetch_ads_campaigns(config)
    break_even = config.get("business_context", {}).get("break_even_roas", 4.0)
    from src.analysis import paid_search as _ps

    def _line_break_even(c):
        # Each campaign is judged on ITS line's margin (name trains 5.3, rugs ~3.0),
        # the same break-even the Paid Search page uses; unknown line -> the default.
        line = _ps.line_for(c.get("name") or c.get("campaign_name") or "", "", config)
        if not line:
            return None
        margin, _ = _ps.margin_for(line, config)
        return _ps.break_even_roas(margin, _ps._card_fee(config))

    recs = recommend_paid_actions(campaigns, break_even_roas=break_even, break_even_for=_line_break_even)
    allow_writes = config.get("data_sources", {}).get("google_ads", {}).get("allow_writes", False)
    return jsonify({
        "recommendations": recs,
        "campaigns": campaigns,
        "break_even_roas": break_even,
        "allow_writes": bool(allow_writes),
        "error": error,
    })


def _diagnose_ad_structure(by_type, break_even_roas=4.0):
    """When there are no search terms to audit, explain WHY in structural terms
    and give calibrated recommendations — instead of dead-ending. The common case
    for a small brand: all spend sits in Performance Max (opaque, un-auditable)
    while Search/Shopping campaigns are dormant."""
    if not by_type:
        return None
    total = sum(v.get("cost", 0) for v in by_type.values()) or 0.0
    pmax = by_type.get("pmax", {})
    pmax_cost = pmax.get("cost", 0)
    search_cost = by_type.get("search", {}).get("cost", 0)
    shopping_cost = by_type.get("shopping", {}).get("cost", 0)
    active_search = (search_cost + shopping_cost) > 1
    pmax_share = (pmax_cost / total) if total else 0

    # Real ROAS from the account's own conversion tracking — so the advice leads
    # with "is this profitable?" instead of generic hygiene.
    pmax_conv = pmax.get("conversions", 0) or 0
    pmax_value = pmax.get("conversion_value", 0) or 0
    pmax_roas = (pmax_value / pmax_cost) if pmax_cost > 0 else 0
    be = break_even_roas or 4.0

    findings, recs = [], []
    if pmax_cost > 0 and pmax_share >= 0.8 and not active_search:
        s_count = by_type.get("search", {}).get("count", 0)
        sh_count = by_type.get("shopping", {}).get("count", 0)
        if pmax_conv < 1 or pmax_value <= 0:
            roas_line = (f"PMax shows ~0 tracked conversions on ${pmax_cost:.0f} spend — which "
                         f"almost certainly means conversion tracking wasn't firing (a known "
                         f"issue you've recently repaired), NOT that PMax made no sales. Its "
                         f"TRUE ROAS is unknown until clean data accumulates.")
        elif pmax_roas < be:
            roas_line = (f"PMax drove {pmax_conv:.0f} conversions worth ${pmax_value:.0f} on "
                         f"${pmax_cost:.0f} = {pmax_roas:.1f}x ROAS, below your ~{be:.0f}x "
                         f"break-even. BUT if tracking was broken until recently this is likely "
                         f"under-counted — confirm over 2–4 weeks of clean data before cutting.")
        else:
            roas_line = (f"PMax drove {pmax_conv:.0f} conversions worth ${pmax_value:.0f} on "
                         f"${pmax_cost:.0f} = {pmax_roas:.1f}x ROAS, at/above your ~{be:.0f}x "
                         f"break-even. It's working — protect it and consider scaling.")
        findings = [
            f"All ${pmax_cost:.0f} of your ad spend is in Performance Max; your {s_count} Search "
            f"and {sh_count} Shopping campaigns are dormant (~$0).",
            roas_line,
            "PMax hides exact search terms (only aggregated 'search categories'), so per-term "
            "relevance auditing isn't possible there — a visibility limit, not a reason to run Search.",
        ]
        recs = [
            {"title": "First: confirm PMax is actually profitable",
             "detail": "Don't optimize a campaign you can't yet measure. Your conversion tracking "
                       "was just repaired, so read PMax's TRUE ROAS on clean data before changing "
                       "anything — cutting or scaling a $" + f"{pmax_cost:.0f}" + "/mo campaign is the "
                       "real decision here, not shaving negatives.",
             "time": "review now, decide in 2–4 wks", "priority": "Do this first",
             "steps": [
                 "Google Ads → Campaigns → add the 'Conv. value / cost' (ROAS) column and check "
                 "your PMax row.",
                 "Confirm conversions are now recording (they should be, post-tracking-fix).",
                 f"After 2–4 weeks of clean data: ROAS above ~{be:.0f}x → keep or scale budget; "
                 f"well below → cut or restructure. THIS is the decision that matters at your spend.",
             ]},
            {"title": "Stop PMax paying for your brand — and defend it with a tiny branded Search "
                      "campaign (do these TOGETHER)",
             "detail": "PMax quietly spends on people already searching your brand. Excluding brand "
                       "from PMax is right — BUT only pair-safe if you own your brand results "
                       "organically. Check Playbook → Brand & Merchant for your real brand-query "
                       "position: if a reseller or marketplace outranks you for your own name (common "
                       "for small stores), then excluding brand from PMax WITHOUT a branded Search "
                       "campaign leaks brand buyers to them. That's why these are paired, not optional.",
             "time": "~25 min", "priority": "High — pair them",
             "steps": [
                 "Create a brand list: Tools (wrench) → Shared library → Brand lists → add your brand "
                 "terms + your domain.",
                 "Apply it: open the PMax campaign → Settings → Additional settings → Brand exclusions "
                 "→ add the list → Save.",
                 "Immediately launch a tiny branded Search campaign: + New campaign → Sales → Search → "
                 "$5/day → keywords \"your brand\" and [your brand] → one ad to your homepage.",
                 "(Minor) You can add a few account-level negatives for obvious non-buyers, but don't "
                 "expect much — PMax spends mostly on Shopping/Display/YouTube, so text negatives "
                 "barely touch it. Brand exclusion is the lever that works.",
             ]},
            {"title": "Decide why Search/Shopping are at $0",
             "detail": "Paused, no budget, or outbid by your own PMax? A small standard Shopping "
                       "campaign also unlocks this tool's exact-search-term relevance audit (PMax never will).",
             "time": "~10 min", "priority": "When you're ready",
             "steps": [
                 "Open each Search/Shopping campaign → check its status: Paused? No budget? Ended?",
                 "If you want the full relevance audit, launch a small standard Shopping campaign — "
                 "it returns exact search terms.",
             ]},
        ]
        tradeoff = ("You do NOT have to run Search ads — PMax-only is valid. But at $"
                    f"{pmax_cost:.0f}/mo the real question is whether PMax is profitable (rec #1), "
                    "not micro-optimizing negatives. Fix tracking → measure → then decide.")
    elif active_search:
        ss_cost = search_cost + shopping_cost
        ss_conv = ((by_type.get("search", {}).get("conversions", 0) or 0)
                   + (by_type.get("shopping", {}).get("conversions", 0) or 0))
        ss_value = ((by_type.get("search", {}).get("conversion_value", 0) or 0)
                    + (by_type.get("shopping", {}).get("conversion_value", 0) or 0))
        ss_roas = (ss_value / ss_cost) if ss_cost > 0 else 0
        if ss_conv < 1 or ss_value <= 0:
            roas_line = (f"They show ~0 tracked conversions on ${ss_cost:.0f} spend — likely a conversion-"
                         f"tracking gap (verify your tags), not zero sales. Fix tracking before judging them.")
        elif ss_roas < be:
            roas_line = (f"They drove {ss_conv:.0f} conversions worth ${ss_value:.0f} on ${ss_cost:.0f} = "
                         f"{ss_roas:.1f}x ROAS, below your ~{be:.0f}x break-even. Trim the worst campaigns/"
                         f"terms; if tracking was recently fixed, confirm on clean data first.")
        else:
            roas_line = (f"They drove {ss_conv:.0f} conversions worth ${ss_value:.0f} on ${ss_cost:.0f} = "
                         f"{ss_roas:.1f}x ROAS, at/above your ~{be:.0f}x break-even — healthy; find more volume.")
        findings = [
            f"Your Search/Shopping campaigns are active (${ss_cost:.0f}) but no individual term "
            f"cleared the ≥10-impression threshold in 28 days, so there are no terms to relevance-"
            f"audit yet — low volume.",
            roas_line,
        ]
        recs = [
            {"title": "Judge each campaign by its ROAS first",
             "detail": f"The per-campaign recommender on the Growth tab scores each of these against your "
                       f"~{be:.0f}x break-even and tells you scale / trim / verify-tracking. That's the "
                       f"profitability decision; start there, not with term-tuning.",
             "time": "~10 min", "priority": "Do this first",
             "steps": [
                 "Open the Growth tab → Paid actions — it lists each campaign's ROAS and the recommended move.",
                 "Scale campaigns above break-even that are losing impressions to budget; trim ones well below.",
                 "Any campaign at 0 conversions: VERIFY conversion tracking before pausing — it may just be untracked.",
             ]},
            {"title": "Get more terms to audit",
             "detail": "Low volume means few auditable terms. Let the campaigns accumulate data (re-audit over "
                       "90 days), and if impressions are starved, widen very-tight exact match with strong negatives.",
             "time": "ongoing", "priority": "When you're ready",
             "steps": [
                 "Re-run this audit over a 90-day window once volume builds.",
                 "If impressions are starved, broaden match types and add negatives.",
             ]},
        ]
        tradeoff = ""
    else:
        findings = ["Account campaign mix: " +
                    ", ".join(f"{v['count']} {k} (${v['cost']:.0f})" for k, v in by_type.items()) + "."]
        recs = []
        tradeoff = ""
    return {"headline": "Why there's nothing to audit yet — and what to do",
            "findings": findings, "recommendations": recs, "tradeoff": tradeoff}


@app.route("/api/ads/relevance-audit")
def api_ads_relevance_audit():
    """Paid-search relevance & wasted-spend auditor.

    Implements the actionable core of Walmart AdTech's LLM ad-relevance work
    (Rokon et al. 2025) without the LoRA fine-tuning: pull the Google Ads
    search-term report, classify each term's relevance to the business
    (relevant / partial / irrelevant) with the LLM, and flag irrelevant terms
    that spent money without converting as negative-keyword candidates —
    surfacing wasted spend.
    """
    config = load_config()
    ads_config = config.get("data_sources", {}).get("google_ads", {})
    if not ads_config.get("customer_id"):
        return jsonify({"error": "Google Ads not configured"})
    creds_path = ads_config.get("config_path", "google-ads.yaml")
    if not Path(creds_path).is_absolute():
        creds_path = str(Path(__file__).parent.parent / creds_path)

    try:
        client = GoogleAdsClient(
            credentials_path=creds_path,
            customer_id=ads_config.get("customer_id"),
            login_customer_id=ads_config.get("login_customer_id"),
            brand_terms=ads_config.get("brand_terms", []),
        )
        account = client.fetch_search_terms(days=28, min_impressions=10)
    except Exception as e:
        return jsonify({"error": f"Ads fetch failed: {e}"})

    terms = list(account.queries.values())
    if not terms:
        # Diagnose WHY there's no search-term data by looking at what campaign
        # types actually have spend. search_term_view covers Search & Shopping
        # only — Performance Max does not expose exact terms there.
        try:
            camps = client.fetch_campaign_summary(days=28)
        except Exception:
            camps = {}
        by_type = {}
        for c in camps.values():
            t = c.campaign_type.value
            e = by_type.setdefault(t, {"count": 0, "cost": 0.0,
                                       "conversions": 0.0, "conversion_value": 0.0})
            e["count"] += 1
            e["cost"] += c.cost
            e["conversions"] += (c.conversions or 0)
            e["conversion_value"] += (c.conversion_value or 0)
        if not camps:
            msg = ("No campaigns found on this Ads account. Check that the account ID "
                   "points to the CHILD account that runs the ads (not the manager), "
                   "with login_customer_id set to the manager.")
        else:
            parts = ", ".join(f"{v['count']} {k} (${v['cost']:.0f})" for k, v in by_type.items())
            has_search = any(k in ("search", "shopping") for k in by_type)
            pmax_spend = by_type.get("pmax", {}).get("cost", 0)
            if not has_search and pmax_spend > 0:
                msg = (f"Your account runs: {parts}. The search-term report only covers "
                       f"classic Search & Shopping campaigns — Performance Max (${pmax_spend:.0f} "
                       f"spend) does NOT expose exact search terms, only aggregated 'search term "
                       f"insights'. So there are no individual terms to audit for relevance yet.")
            elif has_search:
                msg = (f"Your account runs: {parts}. Search/Shopping campaigns exist but returned "
                       f"no individual search terms with ≥10 impressions in the last 28 days "
                       f"(low volume, or terms below the threshold).")
            else:
                msg = (f"Your account runs: {parts}, none of which produce classic search terms "
                       f"(search_term_view is Search/Shopping only).")
        _be = config.get("business_context", {}).get("break_even_roas", 4.0)
        return jsonify({"error": msg, "terms": [], "campaign_breakdown": by_type,
                        "diagnosis": _diagnose_ad_structure(by_type, break_even_roas=_be)})

    # Classify the biggest spenders (cost-weighted) to control latency/cost.
    terms.sort(key=lambda q: q.cost, reverse=True)
    top = terms[:40]

    biz = config.get("business_context", {})
    families = biz.get("product_families", [])
    term_lines = "\n".join(
        f'{i+1}. "{t.query}" — cost ${t.cost:.2f}, {t.conversions:.1f} conv, ad group: {t.ad_group_name or "?"}'
        for i, t in enumerate(top)
    )
    system_message = (
        "You are a paid-search relevance auditor. Given an advertiser's business "
        "and the search terms that triggered its Google Ads, classify each term's "
        "relevance to what the business actually sells: 'relevant' (a real buyer "
        "of these products), 'partial' (loosely related, mixed intent), or "
        "'irrelevant' (wrong product, wrong intent, or wrong audience — wasted "
        "spend). Return ONLY valid JSON."
    )
    user_prompt = f"""BUSINESS
Alphabet Trains & Toys — an e-commerce store selling: {', '.join(families) or "children's educational toys, wooden trains, Montessori toys"}.
Buyers are parents/gift-givers shopping for kids' toys.

SEARCH TERMS (that triggered our ads in the last 28 days):
{term_lines}

TASK
Classify EACH numbered term. 'irrelevant' = someone unlikely to ever buy our
toys (wrong product category, info-only with no purchase intent for us, job
seekers, wrong brand, adult/unrelated items). Give a short reason.

Return JSON exactly:
{{"classifications": [{{"n": 1, "relevance": "relevant|partial|irrelevant", "reason": "..."}}]}}"""

    result, err = _llm_json(system_message, user_prompt, config, max_tokens=2200)
    if err or not isinstance(result, dict):
        print(f"[ADS-RELEVANCE] classify error: {err}", flush=True)
        return jsonify({"error": err or "classification failed"})

    # Organic-overlap (cost-dilution) map — Li et al. 2026 (JAIS): paid spend on
    # a query you ALREADY rank for organically is often low-incremental. Build a
    # query -> best organic position map from the latest evaluation's GSC data.
    organic_pos = {}
    eval_path = DATA_PATH / "latest_evaluation.json"
    if eval_path.exists():
        try:
            with open(eval_path) as f:
                _ev = json.load(f)
            for r in _ev.get("results", []):
                for q in r.get("top_queries", []):
                    qt = (q.get("query") or "").lower().strip()
                    pos = q.get("position", 0) or 0
                    if qt and pos > 0 and (qt not in organic_pos or pos < organic_pos[qt]):
                        organic_pos[qt] = pos
        except (json.JSONDecodeError, OSError):
            pass

    by_n = {c.get("n"): c for c in result.get("classifications", []) if isinstance(c, dict)}
    rows = []
    wasted = 0.0
    overlap_spend = 0.0
    for i, t in enumerate(top):
        c = by_n.get(i + 1, {})
        rel = (c.get("relevance") or "partial").lower()
        is_waste = rel == "irrelevant" and t.cost > 0 and t.conversions == 0
        if is_waste:
            wasted += t.cost
        # Organic overlap: we rank top-3 organically AND pay for the same term.
        opos = organic_pos.get(t.query.lower().strip())
        is_overlap = bool(opos and opos <= 3 and t.cost > 0 and not is_waste)
        if is_overlap:
            overlap_spend += t.cost
        rows.append({
            "query": t.query,
            "cost": round(t.cost, 2),
            "clicks": t.clicks,
            "conversions": round(t.conversions, 1),
            "campaign": t.campaign_name,
            "ad_group": t.ad_group_name,
            "relevance": rel,
            "reason": c.get("reason", ""),
            "negative_candidate": is_waste,
            "organic_overlap": is_overlap,
            "organic_position": round(opos, 1) if opos else None,
        })
    # Order: negative candidates first (by cost), then partial, then relevant.
    order = {"irrelevant": 0, "partial": 1, "relevant": 2}
    rows.sort(key=lambda r: (order.get(r["relevance"], 1), -r["cost"]))
    counts = {"relevant": 0, "partial": 0, "irrelevant": 0}
    for r in rows:
        counts[r["relevance"]] = counts.get(r["relevance"], 0) + 1
    return jsonify({
        "terms": rows,
        "analyzed": len(top),
        "total_terms": len(terms),
        "wasted_spend": round(wasted, 2),
        "negative_candidates": sum(1 for r in rows if r["negative_candidate"]),
        "overlap_spend": round(overlap_spend, 2),
        "overlap_candidates": sum(1 for r in rows if r["organic_overlap"]),
        "counts": counts,
    })


@app.route("/api/ads/execute", methods=["POST"])
def api_ads_execute():
    """Execute one approved paid action. Dry-run unless the caller passes
    dry_run=false AND allow_writes is enabled in config."""
    from src.data_sources.ads_manager import GoogleAdsWriter
    data = request.json or {}
    action_type = data.get("type")
    campaign_id = data.get("campaign_id")
    params = data.get("params", {})
    dry_run = data.get("dry_run", True)

    if not action_type or not campaign_id:
        return jsonify({"success": False, "message": "type and campaign_id required"}), 400

    config = load_config()
    ads_config = config.get("data_sources", {}).get("google_ads", {})
    allow_writes = bool(ads_config.get("allow_writes", False))
    if not dry_run and not allow_writes:
        return jsonify({"success": False,
                        "message": "Live writes are disabled. Enable allow_writes in config first."}), 403

    creds_path = ads_config.get("config_path", "google-ads.yaml")
    if not Path(creds_path).is_absolute():
        creds_path = str(Path(__file__).parent.parent / creds_path)

    writer = GoogleAdsWriter(
        credentials_path=creds_path,
        customer_id=ads_config.get("customer_id"),
        login_customer_id=ads_config.get("login_customer_id"),
        allow_writes=allow_writes,
        max_budget_change_pct=ads_config.get("max_budget_change_pct", 50.0),
    )

    if action_type == "PAUSE_CAMPAIGN":
        result = writer.set_campaign_status(campaign_id, enable=False, dry_run=dry_run)
    elif action_type == "ENABLE_CAMPAIGN":
        result = writer.set_campaign_status(campaign_id, enable=True, dry_run=dry_run)
    elif action_type == "ADJUST_BUDGET":
        result = writer.adjust_budget(
            campaign_id,
            direction=params.get("direction", "decrease"),
            step_pct=params.get("step_pct", 20.0),
            dry_run=dry_run,
        )
    else:
        return jsonify({"success": False, "message": f"unknown action type: {action_type}"}), 400

    # Audit: log executed (non-dry-run) actions to the ledger
    if result.get("success") and not dry_run:
        try:
            from src.ledger.action_ledger import ActionFingerprint, ActionRecord
            import uuid
            ledger = ActionLedger()
            aid = f"ADS-{uuid.uuid4().hex[:8].upper()}"
            rec = ActionRecord(
                action_id=aid,
                url=f"google-ads:campaign/{campaign_id}",
                action_type=action_type,
                score_type="ads",
                score_value=0,
                confidence=1.0,
                fingerprint=ActionFingerprint(
                    page_type="paid", intent_cluster="commercial",
                    action_surface="ads", action_type=action_type,
                ),
                recommendation_json={
                    "campaign_id": campaign_id, "params": params, "result": result,
                    "source": "ads_manager",
                },
                status=ActionStatus.IMPLEMENTED,
            )
            ledger.add_action(rec)
        except Exception:
            pass

    return jsonify(result)


def _llm_json(system_message, user_prompt, config, max_tokens=700):
    """Compact LLM call returning parsed JSON. (result, error). If the first
    response isn't valid JSON, retries ONCE with a corrective instruction (the
    usual failure is unescaped double quotes inside a string value); empty
    responses are reported distinctly (reasoning models can consume the whole
    token budget before emitting content)."""
    text, err = _llm_text(system_message, user_prompt, config, max_tokens)
    if err:
        return None, err
    parsed = _parse_llm_json(text)
    if parsed is not None:
        return parsed, None
    if not (text or "").strip():
        return None, ("LLM returned empty content — if the configured model is a "
                      "reasoning model, its thinking may be consuming the whole "
                      "token budget; raise max_tokens in the AI config.")
    print(f"[LLM-JSON] unparseable head (attempt 1): {text[:200]!r}", flush=True)
    text2, err2 = _llm_text(
        system_message,
        user_prompt + "\n\nIMPORTANT: Your previous response was not valid JSON. "
                      "Return ONLY a strict, valid JSON object — escape every "
                      "double quote inside string values as \\\" and include no "
                      "text outside the JSON object.",
        config, max_tokens)
    if err2:
        return None, err2
    parsed = _parse_llm_json(text2)
    if parsed is not None:
        return parsed, None
    print(f"[LLM-JSON] unparseable head (attempt 2): {text2[:200]!r}", flush=True)
    return None, "could not parse LLM JSON"


def _parse_llm_json(text):
    """Fence-stripping, control-char-tolerant JSON extraction. None on failure."""
    import json as _json
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.strip("`")
        if t.lower().startswith("json"):
            t = t[4:]
    i, j = t.find("{"), t.rfind("}")
    if i >= 0 and j > i:
        block = t[i:j + 1]
        for kwargs in ({}, {"strict": False}):
            try:
                return _json.loads(block, **kwargs)
            except Exception:
                continue
    return None


def _llm_text(system_message, user_prompt, config, max_tokens=700):
    """One raw LLM completion. Returns (text, error)."""
    import os
    import httpx
    ai_config = config.get("ai", {})
    model = ai_config.get("model", "gpt-4o-mini")
    temperature = ai_config.get("temperature", 0.4)
    timeout_sec = ai_config.get("timeout", 60)
    try:
        if model.startswith("claude-"):
            api_key = os.environ.get("ANTHROPIC_API_KEY")
            if not api_key:
                return None, "ANTHROPIC_API_KEY not configured"
            body = {"model": model, "max_tokens": max_tokens,
                    "system": system_message,
                    "messages": [{"role": "user", "content": user_prompt}]}
            if model == "claude-fable-5":
                body["thinking"] = {"type": "adaptive"}
            else:
                body["temperature"] = temperature
            resp = httpx.post("https://api.anthropic.com/v1/messages",
                              headers={"x-api-key": api_key,
                                       "anthropic-version": "2023-06-01",
                                       "Content-Type": "application/json"},
                              json=body, timeout=timeout_sec)
            if resp.status_code != 200:
                return None, f"Anthropic error: {resp.text[:200]}"
            text = ""
            for b in resp.json().get("content", []):
                if b.get("type") == "text":
                    text = b.get("text", "")
                    break
        else:
            api_key = os.environ.get(ai_config.get("api_key_env", "OPENAI_API_KEY"))
            if not api_key:
                return None, "OPENAI_API_KEY not configured"
            _m = model.lower()
            payload = {"model": model, "messages": [
                {"role": "system", "content": system_message},
                {"role": "user", "content": user_prompt}]}
            if any(_m.startswith(p) for p in ("o1", "o3", "gpt-4.1", "gpt-4.5", "gpt-5")):
                payload["max_completion_tokens"] = max_tokens
            else:
                payload["max_tokens"] = max_tokens
            if not _m.startswith(("o1", "o3")):
                payload["temperature"] = temperature
            resp = httpx.post("https://api.openai.com/v1/chat/completions",
                              headers={"Authorization": f"Bearer {api_key}",
                                       "Content-Type": "application/json"},
                              json=payload, timeout=timeout_sec)
            if resp.status_code != 200:
                return None, f"OpenAI error: {resp.text[:200]}"
            text = resp.json().get("choices", [{}])[0].get("message", {}).get("content", "")
    except Exception as e:
        return None, f"LLM call failed: {e}"

    return text, None


def _find_eval_result(url):
    """Find a page's evaluation result by normalized URL."""
    eval_path = DATA_PATH / "latest_evaluation.json"
    if not eval_path.exists():
        return None
    try:
        with open(eval_path) as f:
            results = json.load(f).get("results", [])
    except (json.JSONDecodeError, OSError):
        return None
    norm = _normalize_url(url)
    for r in results:
        if _normalize_url(r.get("url", "")) == norm:
            return r
    return None


@app.route("/api/page-quality")
def api_page_quality():
    """Rule-based page quality scorecard for a product/category page."""
    from src.evaluators.page_quality_evaluator import evaluate_page_quality
    url = request.args.get("url")
    if not url:
        return jsonify({"error": "url required"}), 400
    match = _find_eval_result(url)
    if not match:
        return jsonify({"error": "page not found in latest evaluation"}), 404
    # Prefer the scorecard computed during evaluation (has full HTML)
    if match.get("page_quality"):
        return jsonify(match["page_quality"])
    pm = match.get("page_metadata", {})
    scorecard = evaluate_page_quality(
        url=match.get("url", ""),
        asset_type=match.get("asset_type", "other"),
        title=pm.get("title", ""),
        meta_description=pm.get("meta_description", ""),
        h1=pm.get("h1", ""),
        canonical_url=pm.get("canonical_url", ""),
        word_count=pm.get("word_count", 0),
        schema_types=pm.get("schema_types", []),
        above_fold_html=pm.get("above_fold_html", ""),
        body_html=pm.get("body_html", ""),
        content_preview=pm.get("content_preview", ""),
        top_queries=match.get("top_queries", []),
        internal_outlinks=pm.get("internal_outlinks", []),
        breadcrumb_links=pm.get("breadcrumb_links", []),
        has_crawl_data=pm.get("has_crawl_data", False),
    )
    return jsonify(scorecard)


def _compute_geo(match, page_authority=None):
    """GEO scorecard for one eval result: prefer the version computed during
    evaluation (full body_html); fall back to page_metadata (partial — no
    body_html, so list/table detection uses above_fold only).
    """
    from src.evaluators.geo_scorecard import evaluate_geo_readiness
    stored = match.get("geo_scorecard")
    if stored and page_authority is None:
        return stored
    pm = match.get("page_metadata", {})
    return evaluate_geo_readiness(
        url=match.get("url", ""),
        asset_type=match.get("asset_type", "other"),
        title=pm.get("title", ""),
        meta_description=pm.get("meta_description", ""),
        headings=pm.get("headings", []),
        content_preview=pm.get("content_preview", ""),
        body_html=pm.get("body_html", ""),
        above_fold_html=pm.get("above_fold_html", ""),
        word_count=pm.get("word_count", 0),
        schema_types=pm.get("schema_types", []),
        schema_facts=pm.get("schema_facts", {}),
        page_authority=page_authority,
        has_crawl_data=pm.get("has_crawl_data", False),
        top_queries=match.get("top_queries", []),
    )


@app.route("/api/geo-scorecard")
def api_geo_scorecard():
    """GEO Citation Readiness scorecard for one page (adds Moz PA if available)."""
    url = request.args.get("url")
    if not url:
        return jsonify({"error": "url required"}), 400
    match = _find_eval_result(url)
    if not match:
        return jsonify({"error": "page not found in latest evaluation"}), 404
    # Enrich with page authority if Moz is configured (optional).
    pa = None
    try:
        moz = MozClient()
        if moz.api_token:
            metrics = moz.get_url_metrics(url)
            if metrics:
                pa = metrics.get("page_authority")
    except Exception:
        pa = None
    return jsonify(_compute_geo(match, page_authority=pa))


@app.route("/api/aio-citations")
def api_aio_citations():
    """AI-Overview citation detection via DataForSEO (phase-2 GEO signal). For the
    queries where an AI Overview answers on-SERP, reports whether Google's answer
    cites YOU and which competitors it cites instead. Dormant until DataForSEO
    credentials are configured — returns available:False with a reason otherwise,
    so the UI can show a clear 'configure to enable' state instead of erroring."""
    from src.data_sources import dataforseo_client as dfs
    if not dfs.is_configured():
        return jsonify({"available": False,
                        "reason": "DataForSEO not configured. Set DATAFORSEO_LOGIN and "
                                  "DATAFORSEO_PASSWORD in the environment to enable real "
                                  "AI-Overview citation detection."})
    config = load_config()
    own_domain = re.sub(r"^https?://", "", _site_base_url(config)).strip("/").replace("www.", "")

    # Prioritize the queries most worth checking: the winnable set (real non-brand
    # demand we rank for), falling back to the evaluation's top queries.
    queries, seen = [], set()
    try:
        from src.metrics.click_yield import load_click_yield
        cy = load_click_yield()
        for w in (cy or {}).get("winnable", []):
            q = w.get("query")
            if q and q.lower() not in seen:
                seen.add(q.lower())
                queries.append(q)
    except Exception:
        pass
    limit = min(int(request.args.get("limit", "15") or 15), dfs.get_remaining_quota() or 0)
    summary = dfs.check_aio_batch(queries[:max(0, limit)], own_domain)
    summary["quota_remaining"] = dfs.get_remaining_quota()
    return jsonify(summary)


@app.route("/api/link-prospects")
def api_link_prospects():
    """Cached link-prospect list (GSC-driven outreach targets)."""
    from src.analysis.link_prospects import load_link_prospects, load_statuses
    data = load_link_prospects()
    if not data:
        return jsonify({"available": False,
                        "reason": "No prospect data yet — click Discover Prospects."})
    # Merge per-domain outreach statuses; hide skipped (rejection memory) even
    # when the cache predates the skip.
    st = load_statuses()
    kept = []
    for p in data.get("prospects", []):
        s = st.get((p.get("domain") or "").lower(), {})
        if s.get("status") == "skipped":
            continue
        p["outreach_status"] = s.get("status", "new")
        kept.append(p)
    data["prospects"] = kept
    data["draft_prompt_version"] = DRAFT_PROMPT_VERSION
    return jsonify(data)


@app.route("/api/action-plan/outreach-pack")
def api_action_plan_outreach_pack():
    """Everything the outreach task needs, INLINE — so Start Here never says
    'go to Playbook'. Returns the tier-1/2 prospects that already have a written
    draft (who to email, subject, body, contact route), ready to copy and send,
    plus how many still need a draft."""
    from src.analysis.link_prospects import load_link_prospects, load_statuses
    data = load_link_prospects() or {}
    prospects = data.get("prospects", [])
    st = load_statuses()
    ready, total_t12, undrafted = [], 0, 0
    for p in prospects:
        if (p.get("tier") or 0) not in (1, 2):
            continue
        if st.get((p.get("domain") or "").lower(), {}).get("status") == "skipped":
            continue
        total_t12 += 1
        d = p.get("draft") or {}
        if not d:
            undrafted += 1
            continue
        emails = d.get("emails") or []
        contact_links = d.get("contact_links") or []
        ready.append({
            "domain": p.get("domain", ""),
            "status": p.get("outreach_status") or st.get((p.get("domain") or "").lower(), {}).get("status", "new"),
            "target_url": p.get("target_url", ""),
            "why": (p.get("angle") or "")[:200],
            "is_forum_reply": bool(d.get("is_forum_reply")),
            "email": emails[0] if emails else "",
            "contact_link": contact_links[0] if contact_links else (d.get("prospect_page") or ""),
            "subject": d.get("subject", ""),
            "body": d.get("reply") if d.get("is_forum_reply") else d.get("body", ""),
            "warning": d.get("outreach_warning", ""),
        })
    # Drafted first, then by tier already implied. Cap for the card.
    return jsonify({
        "available": bool(prospects),
        "ready": ready[:15],
        "ready_count": len(ready),
        "undrafted": undrafted,
        "total": total_t12,
    })


def _expand_seed_topic(topic):
    """Turn a buyer topic into 8-10 search queries that surface gift guides,
    resource pages, reviews, and roundups — LLM expansion with a deterministic
    template fallback so seeds work even with no LLM configured."""
    fallback = [f"best {topic}", f"{topic} gift guide", f"{topic} ideas roundup",
                f"personalized {topic}", f"{topic} recommendations blog",
                f"{topic} for grandparents", f"{topic} resources"]
    try:
        config = load_config()
        result, err = _llm_json(
            "You generate Google search queries for link-prospect research for a "
            "small retailer of personalized name trains, name puzzles, story books, "
            "and Montessori toys. Return ONLY valid JSON.",
            f"""BUYER TOPIC: "{topic}"

Generate 10 Google search queries a researcher would use to find GIFT GUIDES,
RESOURCE PAGES, PRODUCT REVIEWS, and ROUNDUPS relevant to this buyer topic —
pages whose editors curate/recommend products, NOT product listings. Mix buyer-
language variants (synonyms, audiences: parents, grandparents, teachers,
occupational therapists). Keep each query short and natural.

Return JSON exactly: {{"queries": ["...", "..."]}}""",
            config, max_tokens=500)
        if not err and isinstance(result, dict):
            qs, seen = [], set()
            for q in (result.get("queries") or []):
                q = str(q).strip()
                if q and q.lower() not in seen:
                    seen.add(q.lower())
                    qs.append(q)
            if len(qs) >= 4:
                return qs[:10]
    except Exception as e:
        print(f"[Seeds] LLM expansion failed for '{topic}': {e}", flush=True)
    return fallback


@app.route("/api/link-prospects/seeds", methods=["GET", "POST", "DELETE"])
def api_link_prospect_seeds():
    """Seed topics: arbitrary buyer ideas ('first birthday gifts') beyond GSC
    data. POST expands the topic into search queries once (stored with the seed);
    Discover then includes them as direct-search targets."""
    from src.analysis.link_prospects import load_seeds, save_seeds
    if request.method == "GET":
        return jsonify(load_seeds())
    body = request.get_json(silent=True) or {}
    topic = (body.get("topic") or "").strip()
    if not topic:
        return jsonify({"error": "topic required"}), 400
    data = load_seeds()
    if request.method == "DELETE":
        before = len(data["seeds"])
        data["seeds"] = [s for s in data["seeds"]
                         if s.get("topic", "").lower() != topic.lower()]
        save_seeds(data)
        return jsonify({"success": True, "removed": before - len(data["seeds"]),
                        "seeds": data["seeds"]})
    if any(s.get("topic", "").lower() == topic.lower() for s in data["seeds"]):
        return jsonify({"error": "topic already added"}), 400
    queries = _expand_seed_topic(topic)
    entry = {"topic": topic, "queries": queries,
             "added_at": datetime.now().isoformat(timespec="seconds")}
    data["seeds"].append(entry)
    save_seeds(data)
    return jsonify({"success": True, "seed": entry, "seeds": data["seeds"]})


@app.route("/api/link-prospects/status", methods=["POST"])
def api_link_prospect_status():
    """Per-domain outreach status: contacted / won / skipped ('new' clears).
    'skipped' is rejection memory — excluded from every future discovery run."""
    from src.analysis.link_prospects import load_statuses, save_statuses
    body = request.get_json(silent=True) or {}
    domain = (body.get("domain") or "").strip().lower()
    status = (body.get("status") or "").strip().lower()
    if not domain or status not in ("new", "contacted", "won", "skipped"):
        return jsonify({"error": "domain and status (new|contacted|won|skipped) required"}), 400
    st = load_statuses()
    if status == "new":
        st.pop(domain, None)
    else:
        st[domain] = {"status": status,
                      "at": datetime.now().isoformat(timespec="seconds")}
    save_statuses(st)
    return jsonify({"success": True, "domain": domain, "status": status})


@app.route("/api/link-prospects/summary")
def api_link_prospects_summary():
    """Compact URL → prospect-count map (tiered prospects only) so other screens
    (Opportunities, Do This Next) can show a 🔗 chip wherever a page the tool
    diagnosed as authority-constrained has prospects waiting — without shipping
    the full prospect list (evidence + drafts) to every page."""
    from src.analysis.link_prospects import load_link_prospects, load_statuses
    data = load_link_prospects() or {}
    st = load_statuses()
    by_url = {}
    for p in data.get("prospects", []):
        if (p.get("tier") or 0) <= 0:
            continue
        if st.get((p.get("domain") or "").lower(), {}).get("status") == "skipped":
            continue
        e = by_url.setdefault(p.get("target_url", ""), {"count": 0, "top": []})
        e["count"] += 1
        if len(e["top"]) < 3:
            e["top"].append(p.get("domain", ""))
    return jsonify({"available": bool(by_url), "by_url": by_url,
                    "generated_at": data.get("generated_at")})


@app.route("/api/link-prospects/refresh", methods=["POST"])
def api_link_prospects_refresh():
    """Run prospect discovery as a background job (Serper + DataForSEO calls can
    take ~30-60s). Progress via /api/job-status, type link_prospects."""
    global job_state
    if job_state["running"]:
        return jsonify({"error": "A job is already running", "status": "busy"}), 400

    job_state.update({
        "running": True, "type": "link_prospects", "error": None,
        "message": "Discovering link prospects…", "progress": 0, "total": 1,
    })

    def run_discovery():
        import traceback
        try:
            from src.analysis.link_prospects import compute_link_prospects, save_link_prospects
            config = load_config()
            data = compute_link_prospects(config)
            save_link_prospects(data)
            n = (data.get("summary") or {}).get("total", 0)
            job_state["message"] = (f"Found {n} qualified prospects."
                                    if data.get("available")
                                    else data.get("reason", "Discovery unavailable."))
        except Exception as e:
            job_state["error"] = f"{e}\n\n{traceback.format_exc()}"
            job_state["message"] = f"Error: {e}"
        finally:
            job_state["progress"] = 1
            job_state["finished_at"] = datetime.now().strftime("%b %d, %Y %I:%M %p")
            job_state["running"] = False

    threading.Thread(target=run_discovery, daemon=True).start()
    return jsonify({"status": "started"})


# Bump when the draft prompt materially changes — Draft All re-drafts anything
# generated under an older version (v2 = retailer identity: 'we carry', never
# 'we make'; v3 = forum/community prospects get a FORUM REPLY, not an email;
# v4 = forum replies never embed a URL — name-only mention + invite the ask,
# since volunteered links are what moderators delete).
DRAFT_PROMPT_VERSION = 4


# Explicit decline-policy statements on contact/about pages. Deterministic
# phrase matching — the sign on the door read verbatim, never inferred.
# Handles contractions and curly apostrophes ("don’t accept guest posts").
_NEG = r"(?:not\s+(?:currently\s+)?|don['’]?t\s+|do\s+not\s+|doesn['’]?t\s+|does\s+not\s+|no\s+longer\s+)"
_DECLINE_RE = re.compile(
    r"(" + _NEG + r"(?:doing|accept(?:ing)?|tak(?:e|ing)|allow(?:ing)?|open\s+to)\s+(?:any\s+)?"
    r"(?:collaborations?|partnerships?|guest\s+posts?|sponsor(?:ed)?\s+(?:posts?|content)|"
    r"link\s+(?:requests?|insertions?|exchanges?))"
    r"|no\s+(?:collaborations?|guest\s+posts?|link\s+(?:requests?|exchanges?)|sponsored\s+posts?)\b"
    r"|(?:these\s+)?(?:requests?|messages?|emails?|submissions?)\s+will\s+be\s+"
    r"(?:automatically\s+)?(?:deleted|ignored)"
    r"|do\s+not\s+(?:contact|email)\s+(?:me|us)\s+(?:about|regarding)\s+"
    r"(?:collaborations?|partnerships?|links?|sponsorships?))", re.I)

# A dedicated brand/PR route on the site = they WORK with brands; outreach
# should go through (or reference) their preferred door.
_PR_ROUTE_RE = re.compile(
    r'href=["\']([^"\']*(?:pr-advertis|advertis|work-with-(?:me|us)|media-kit|'
    r'sponsor(?:ship)?s?|collaborat|partner-with)[^"\']*)["\']', re.I)


def _detect_outreach_decline(*html_blobs):
    """Scan fetched pages for explicit decline policies. Returns (level, message)
    or (None, None). 'block' = blanket no-collaboration / auto-delete policy
    (outreach pointless); 'note' = a SCOPED decline (e.g. guest posts only) that
    does NOT cover a resource-addition pitch — proceed, but don't be mistaken
    for what they banned. Verbatim quotes only; the decision stays human."""
    from html import unescape as _unesc
    for blob in html_blobs:
        if not blob:
            continue
        text = _unesc(re.sub(r"\s+", " ", re.sub(r"(?s)<(script|style)[^>]*>.*?</\1>", " ",
                                                 re.sub(r"<[^>]+>", " ", blob))))
        m = _DECLINE_RE.search(text)
        if not m:
            continue
        s = max(0, m.start() - 60)
        snippet = text[s:m.end() + 60].strip()
        matched = m.group(0).lower()
        scoped_guest_only = ("guest post" in matched and not any(
            k in matched for k in ("collaborat", "partnership", "link", "sponsor",
                                   "deleted", "ignored")))
        if scoped_guest_only:
            return "note", (f"Their contact page declines GUEST POSTS specifically "
                            f"(“…{snippet}…”). A resource-page addition is not a guest "
                            "post — proceed, but make sure the email cannot be read as "
                            "a guest-post pitch.")
        return "block", (f"Their site states: “…{snippet}…” — promotional outreach is "
                         "likely ignored or auto-deleted. Consider Skip (✕); the domain "
                         "still counts as a peer for backlink mining.")
    return None, None


def _detect_pr_route(domain, *html_blobs):
    """First same-site brand/PR/advertise page linked from the fetched pages —
    the site's stated door for working with shops. Paid placements must carry
    rel=sponsored (no SEO value), so this is a referral/brand route, flagged as
    such rather than hidden."""
    for blob in html_blobs:
        for href in _PR_ROUTE_RE.findall(blob or ""):
            full = href if href.startswith("http") else f"https://{domain}/{href.lstrip('/')}"
            if domain in full:
                return full
    return None


def _generate_outreach_draft(p, config=None):
    """Grounded outreach draft for one prospect: fetch their page live, extract
    contact routes deterministically, then draft an email referencing ONLY fetched
    content (never fabricate having read a page). Returns (result, error)."""
    page_url = p.get("page_url") or f"https://{p.get('domain', '')}"
    from src.metrics.click_yield import _fetch as _cy_fetch
    try:
        html = _cy_fetch(page_url)
    except Exception as e:
        return None, (f"Could not fetch the prospect page ({e}). An honest draft "
                      "requires reading their page — try the domain homepage or "
                      "write it manually.")

    # Deterministic contact discovery from the page we actually fetched.
    emails = sorted(set(re.findall(r'mailto:([^"\'>\s?]+)', html)))[:5]
    contact_links = []
    for href in re.findall(r'href=["\']([^"\']+)["\']', html):
        if re.search(r'contact|about|write-for-us|contribute|submit', href, re.I):
            full = href if href.startswith("http") else \
                f"https://{p.get('domain','')}/{href.lstrip('/')}"
            if p.get("domain", "") in full and full not in contact_links:
                contact_links.append(full)
        if len(contact_links) >= 5:
            break

    from html import unescape as _unesc
    text = _unesc(re.sub(r"<[^>]+>", " ", re.sub(r"(?s)<(script|style)[^>]*>.*?</\1>", " ", html)))
    text = re.sub(r"\s+", " ", text).strip()[:2500]
    # Readability gate: if the fetch yielded no real text (still-compressed
    # bytes, JS-only shell, bot block), fail HONESTLY here — never hand garbage
    # to the LLM, which can only respond with a hold note or an apologetic
    # "your page didn't load" email that must never be sent.
    printable = sum(1 for ch in text if ch.isalnum() or ch.isspace())
    if len(text) < 200 or text.count("�") > 20 or printable < len(text) * 0.7:
        return None, ("The fetched page had no readable text (compressed/scripted/"
                      "bot-blocked response). No draft attempted — open their page "
                      "in your browser and write this one manually, or hit Draft "
                      "again later.")
    title_m = re.search(r"(?s)<title[^>]*>(.*?)</title>", html, re.I)
    prospect_title = _unesc(re.sub(r"\s+", " ", title_m.group(1)).strip()) if title_m else ""

    config = config or load_config()

    # Forum/community thread: there is no editor to email. Draft a genuinely
    # helpful FORUM REPLY instead — grounded in the actual thread content.
    if p.get("prospect_type") == "community":
        f_system = (
            "You write helpful, honest forum replies for Alphabet Trains "
            "(alphabet-trains.com), a small family-run online RETAILER of "
            "personalized name trains, name puzzles, story books, and Montessori "
            "toys. CRITICAL: we are a retailer — never write 'we make/craft/"
            "create'; say 'we carry' or 'our shop'. You answer the thread's actual "
            "question FIRST with genuinely useful, non-promotional suggestions. "
            "NEVER include a URL or domain name — forum moderators remove link "
            "posts; a requested link survives, a volunteered one doesn't. If the "
            "thread is asking for product suggestions, mention our shop at most "
            "once by NAME ONLY with explicit disclosure ('full disclosure — I run "
            "a small shop that carries…', naming at most ONE product category) and "
            "invite the ask ('happy to share a link if that's useful'); otherwise "
            "write a purely helpful reply with no shop mention at all. ALWAYS "
            "include at least one specific suggestion we do NOT sell (e.g. a "
            "well-known brand like Melissa & Doug or Hape, or a classic board "
            "book) — recommending only our own catalog reads as a pitch. "
            "Max 120 words. Return ONLY valid JSON."
            + _NO_FABRICATION_RULE
        )
        f_user = f"""FORUM THREAD (actually fetched — this is the discussion)
url: {page_url}
content_excerpt: {text}

OUR RELEVANT PAGE (mention at most once, only if the thread invites suggestions)
{p.get('target_url') or 'alphabet-trains.com'}
topic: "{p.get('target_query')}"

TASK
Write the forum reply. Reference something specific actually said in the thread.

Return JSON exactly:
{{"reply": "...", "personalization_point": "the specific thing from the thread you responded to"}}"""
        result, err = _llm_json(f_system, f_user, config, max_tokens=1400)
        if err:
            return None, err
        result["is_forum_reply"] = True
        result["emails"] = emails
        result["contact_links"] = contact_links
        result["fetched"] = True
        result["prospect_page"] = page_url
        result["drafted_at"] = datetime.now().isoformat(timespec="seconds")
        result["prompt_version"] = DRAFT_PROMPT_VERSION
        return result, None

    # Second hop: the prospect PAGE (an article) rarely lists an email, but it
    # links to /contact or /about — follow up to two of those same-domain links
    # to (a) harvest PUBLICLY LISTED addresses (mailto:, visible text, and
    # obfuscated 'name [at] domain' forms — never guessed, never bought), and
    # (b) detect explicit no-collaboration policies ("requests will be
    # automatically deleted") that make outreach pointless.
    # When the article exposes no contact links (landing templates, AMP, or
    # JS-collapsed navs), probe the standard slugs directly — what a human
    # would do. First two that respond win.
    if not contact_links:
        dom = p.get("domain", "")
        probes = [f"https://{dom}/{slug}" for slug in
                  ("contact", "contact-me", "contact-us", "about", "about-me")]
    else:
        probes = []
    hop_html = []
    for cl in (contact_links[:2] + probes):
        if len(hop_html) >= 2:
            break
        try:
            hop_html.append(_cy_fetch(cl))
            if cl not in contact_links:
                contact_links.append(cl)  # a probed page that answered IS the contact route
        except Exception:
            continue
    if not emails and hop_html:
        harvested = []
        for chtml in hop_html:
            harvested += re.findall(r'mailto:([^"\'>\s?]+)', chtml)
            harvested += re.findall(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b', chtml)
            harvested += [f"{u}@{h}" for u, h in re.findall(
                r'([A-Za-z0-9._%+-]+)\s*(?:\[at\]|\(at\))\s*([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})',
                chtml, re.I)]
        emails = sorted({e.strip().strip(".").lower() for e in harvested
                         if not re.search(r'\.(png|jpe?g|gif|webp|svg|js|css|woff2?)$', e, re.I)
                         and "example." not in e and "@2x" not in e
                         and "sentry" not in e and "wixpress" not in e})[:5]

    warn_level, outreach_warning = _detect_outreach_decline(html, *hop_html)
    pr_route = _detect_pr_route(p.get("domain", ""), html, *hop_html)

    system_message = (
        "You write short, honest link-outreach emails for Alphabet Trains "
        "(alphabet-trains.com), a small family-run online RETAILER that curates "
        "and sells personalized name trains, name puzzles, personalized story "
        "books, step stools, and Montessori toys. CRITICAL IDENTITY RULE: we are "
        "a retailer — we do NOT make, craft, or manufacture anything. Never write "
        "'we make/craft/create/build'. Correct phrasings: 'we carry', 'we offer', "
        "'our shop specializes in', 'we sell'. "
        "You reference ONLY what is in the provided PROSPECT PAGE CONTENT — never "
        "invent details about their site, never flatter generically, never promise "
        "anything. 90-140 words, specific, human. Return ONLY valid JSON."
        + _NO_FABRICATION_RULE
    )
    user_prompt = f"""PROSPECT PAGE (actually fetched — this is what they published)
url: {page_url}
title: {prospect_title}
content_excerpt: {text}

OUR TARGET PAGE (what we want linked)
url: {p.get('target_url') or 'alphabet-trains.com (our most relevant category page for this topic)'}
{f'ranks #{p.get("target_position")} for "{p.get("target_query")}" ({p.get("target_impressions", 0)} impressions/window)'
 if p.get('target_position') else
 f'buyer topic: "{p.get("target_query")}"' + (f' (seed topic: {p.get("target_seed")})' if p.get('target_seed') else '')}

ANGLE (grounded in evidence): {p.get('angle', '')}
EVIDENCE: {'; '.join(e.get('detail', '') for e in (p.get('evidence') or [])[:3])}

TASK
Write the outreach email. Reference ONE specific, real thing from the content_excerpt
(a section, a list item, a claim) to show we read the page. Propose our page as a
concrete addition/reference with a one-line reason it helps THEIR readers. No hype.

Return JSON exactly:
{{"subject": "...", "body": "...", "personalization_point": "the specific thing from their page you referenced"}}"""

    # 1400 tokens: a multi-paragraph email + JSON overhead (and, on thinking
    # models, reasoning) needs headroom — a truncated response can never parse.
    result, err = _llm_json(system_message, user_prompt, config, max_tokens=1800)
    if err:
        return None, err
    result["emails"] = emails
    result["contact_links"] = contact_links
    if outreach_warning:
        result["outreach_warning"] = outreach_warning
        result["outreach_warning_level"] = warn_level
    if pr_route:
        result["pr_route"] = pr_route
    result["fetched"] = True
    result["prospect_page"] = page_url
    result["drafted_at"] = datetime.now().isoformat(timespec="seconds")
    result["prompt_version"] = DRAFT_PROMPT_VERSION
    return result, None


def _store_prospect_draft(domain, target_url, draft):
    """Persist a generated draft onto its prospect in the link-prospects cache so
    it survives reloads (read → tweak → send workflow, no regeneration needed)."""
    from src.analysis.link_prospects import load_link_prospects, save_link_prospects
    cached = load_link_prospects()
    if not cached:
        return
    for pr in cached.get("prospects", []):
        if pr.get("domain") == domain and pr.get("target_url") == target_url:
            pr["draft"] = draft
            break
    save_link_prospects(cached)


@app.route("/api/link-prospects/draft", methods=["POST"])
def api_link_prospects_draft():
    """Grounded outreach draft for ONE chosen prospect. The result is stored on
    the prospect in the cache, so it's a one-time cost per prospect."""
    body = request.json or {}
    idx = body.get("index")
    from src.analysis.link_prospects import load_link_prospects
    cached = load_link_prospects() or {}
    prospects = cached.get("prospects") or []
    if idx is None or not (0 <= int(idx) < len(prospects)):
        return jsonify({"error": "invalid prospect index"}), 400
    p = prospects[int(idx)]
    result, err = _generate_outreach_draft(p)
    if err:
        return jsonify({"error": err, "fetched": False}), 502
    _store_prospect_draft(p.get("domain"), p.get("target_url"), result)
    return jsonify(result)


@app.route("/api/link-prospects/draft-all", methods=["POST"])
def api_link_prospects_draft_all():
    """Batch-draft every Tier 1/2 prospect that doesn't have a draft yet — runs in
    the background (each draft = a live page fetch + an LLM call). The morning
    workflow becomes: read → tweak → send. Sending stays human, always."""
    global job_state
    if job_state["running"]:
        return jsonify({"error": "A job is already running", "status": "busy"}), 400
    from src.analysis.link_prospects import load_link_prospects, load_statuses
    cached = load_link_prospects() or {}
    _st = load_statuses()
    # Re-draft anything generated under an older prompt version (e.g. the
    # pre-retailer-identity drafts that wrongly claimed "we make" products).
    # Skipped domains (rejection memory) never get drafted.
    todo = [p for p in cached.get("prospects", [])
            if p.get("tier", 0) in (1, 2)
            and _st.get((p.get("domain") or "").lower(), {}).get("status") != "skipped"
            and (not p.get("draft")
                 or (p["draft"] or {}).get("prompt_version") != DRAFT_PROMPT_VERSION)]
    if not todo:
        return jsonify({"status": "nothing_to_do",
                        "message": "Every Tier 1-2 prospect already has a current draft."})

    job_state.update({
        "running": True, "type": "link_drafts", "error": None,
        "message": f"Drafting {len(todo)} outreach emails…",
        "progress": 0, "total": len(todo),
    })

    def run_drafts():
        done = failed = 0
        config = load_config()
        try:
            for i, p in enumerate(todo):
                job_state["message"] = f"[{i+1}/{len(todo)}] Drafting for {p.get('domain')}…"
                job_state["progress"] = i
                try:
                    result, err = _generate_outreach_draft(p, config)
                    if err:
                        failed += 1
                        print(f"[DraftAll] {p.get('domain')}: {err}", flush=True)
                    else:
                        _store_prospect_draft(p.get("domain"), p.get("target_url"), result)
                        done += 1
                except Exception as e:
                    failed += 1
                    print(f"[DraftAll] {p.get('domain')}: {e}", flush=True)
                time.sleep(1.0)  # be polite to prospect sites + pace LLM calls
            job_state["message"] = (f"Drafted {done} outreach email(s)"
                                    + (f", {failed} failed (page unreachable/LLM error)" if failed else "")
                                    + ". Review each before sending.")
        except Exception as e:
            job_state["error"] = str(e)
            job_state["message"] = f"Error: {e}"
        finally:
            job_state["progress"] = len(todo)
            job_state["finished_at"] = datetime.now().strftime("%b %d, %Y %I:%M %p")
            job_state["running"] = False

    threading.Thread(target=run_drafts, daemon=True).start()
    return jsonify({"status": "started", "count": len(todo)})


def _schema_page_view(match):
    """Flatten an eval result into the shape rich_results expects: url/asset_type
    are top-level, but the crawled schema fields live under page_metadata."""
    pm = match.get("page_metadata", {}) or {}
    return {
        "url": match.get("url", ""),
        "asset_type": match.get("asset_type", "other"),
        "has_crawl_data": pm.get("has_crawl_data", False),
        "schema_types": pm.get("schema_types", []) or [],
        "schema_facts": pm.get("schema_facts", {}) or {},
        "word_count": pm.get("word_count", 0) or 0,
        "title": pm.get("title", ""),
        "h1": pm.get("h1", ""),
        "meta_description": pm.get("meta_description", ""),
        "content_preview": pm.get("content_preview", ""),
        "headings": pm.get("headings", []) or [],
        "breadcrumb_links": pm.get("breadcrumb_links", []) or [],
    }


@app.route("/api/rich-results")
def api_rich_results():
    """Site-wide rich-results / structured-data coverage. Reads the schema each
    page ALREADY emits (crawler now parses @graph + nested Offer/Rating), confirms
    coverage, and surfaces only the genuine gaps with ready-to-paste JSON-LD."""
    from src.analysis.rich_results import analyze_site_schema
    from src.analysis.schema_validator import summarize_validation
    eval_path = DATA_PATH / "latest_evaluation.json"
    if not eval_path.exists():
        return jsonify({"error": "no evaluation available"}), 404
    try:
        with open(eval_path) as f:
            results = json.load(f).get("results", [])
    except (json.JSONDecodeError, OSError):
        return jsonify({"error": "could not read evaluation"}), 500
    views = [_schema_page_view(r) for r in results]
    out = analyze_site_schema(views)
    # Validate the FACTS in the schema pages already emit (present-but-incomplete),
    # alongside the missing-type coverage above.
    out["validation"] = summarize_validation(views)
    return jsonify(out)


@app.route("/api/rich-results/page")
def api_rich_results_page():
    """Per-page schema audit: what the page already has vs. the missing rich-
    result types, each with grounded JSON-LD to paste."""
    from src.analysis.rich_results import analyze_page_schema
    from src.analysis.schema_validator import validate_schema_facts
    url = request.args.get("url")
    if not url:
        return jsonify({"error": "url required"}), 400
    match = _find_eval_result(url)
    if not match:
        return jsonify({"error": "page not found in latest evaluation"}), 404
    view = _schema_page_view(match)
    audit = analyze_page_schema(view)
    if audit is None:
        return jsonify({"error": "page has no crawl data or is a system/asset URL",
                        "covered": True, "missing": []}), 200
    # Validate the facts in the schema the page already emits.
    audit["validation"] = validate_schema_facts(view.get("schema_facts"))
    return jsonify(audit)


# Shared content-integrity rule injected into every LLM prompt that writes
# publishable copy. The tool must NEVER hand the operator a fabricated statistic.
_NO_FABRICATION_RULE = (
    " CONTENT INTEGRITY (critical): NEVER invent statistics, percentages, study "
    "findings, dates, or any specific number. A concrete, CITED statistic is a "
    "great hook and is encouraged — but ONLY if it is real and you provide a "
    "verifiable, linkable source. If a stat would strengthen the copy but you have "
    "no source you can verify, output the literal placeholder "
    "'[VERIFY: <the stat to find> — add source]' instead of a number. A fabricated "
    "statistic (e.g. an unsourced '92% of toys...') is a hard failure. Likewise, "
    "only promise what the page's ACTUAL content delivers — never claim coverage, "
    "materials, comparisons, or a 'complete guide' the content doesn't contain."
)


@app.route("/api/ctr/rewrite", methods=["POST"])
def api_ctr_rewrite():
    """Generate title + meta-description options for a page that ranks well but is
    under-clicked, grounded in the page's actual topic and the exact query it's
    losing clicks on. This is the actionable core of the CTR Recovery Clinic."""
    data = request.json or {}
    url = data.get("url")
    query = data.get("query", "")
    if not url:
        return jsonify({"error": "url required"}), 400
    match = _find_eval_result(url)
    if not match:
        return jsonify({"error": "page not found in latest evaluation"}), 404
    pm = match.get("page_metadata", {})
    if not pm.get("has_crawl_data"):
        return jsonify({"error": "This page hasn't been crawled — fetch it first so "
                        "the rewrite is grounded in the real page.", "needs_crawl": True}), 200
    config = load_config()

    queries = match.get("top_queries", [])[:8]
    q_lines = "\n".join(
        f'  - "{q.get("query","")}" ({q.get("impressions",0)} impr, pos {q.get("position",0)}, CTR {q.get("ctr",0)}%)'
        for q in queries) or "  (no query data)"

    system_message = (
        "You are a senior ecommerce SEO copywriter and content strategist. You write "
        "SERP titles/metas that earn the click WITHOUT clickbait or false claims, "
        "grounded in the page's REAL content and the searcher's actual query. FIRST "
        "judge whether the page's content genuinely serves the query's intent — a "
        "title can only promise what the content delivers. If the content does NOT "
        "fit the query but the topic IS relevant to this store, do not force a "
        "mismatched title; instead explain exactly how to reshape the content so it "
        "genuinely answers the query while still leading to the store's products. "
        "Titles <= 60 chars, metas <= 155 chars." + _NO_FABRICATION_RULE +
        " Return ONLY valid JSON."
    )
    user_prompt = f"""PAGE
url: {url}
type: {match.get('asset_type','')}
current title: {pm.get('title','')}
current meta: {pm.get('meta_description','')}
h1: {pm.get('h1','')}
ACTUAL CONTENT (what the page really covers — judge fit against THIS):
{(pm.get('content_preview','') or '')[:900]}

PRIMARY QUERY LOSING CLICKS: "{query}"

ALL QUERIES THIS PAGE RANKS FOR:
{q_lines}

TASK
This page ranks on page 1 but is clicked below the site's own average.
1. content_fit: does the ACTUAL CONTENT above genuinely satisfy what a searcher
   for "{query}" wants? Answer "good", "partial", or "mismatch".
2. If good/partial: write 3 titles + 2 metas that contain the searcher's words,
   lead with a concrete real benefit, and promise ONLY what the content delivers.
3. If partial/mismatch: fill "realignment" with the specific content changes that
   would make the page HIGHLY relevant to "{query}" while staying relevant to the
   store (exact sections to add/rewrite, in order) — and note that a title alone
   won't fix it. A well-sourced opening statistic (WITH a citation) is encouraged.

Return JSON exactly:
{{
  "content_fit": "good|partial|mismatch",
  "fit_note": "one sentence: does the content serve this query, and if not, why",
  "titles": [{{"text": "...", "why": "..."}}],
  "metas": [{{"text": "...", "why": "..."}}],
  "realignment": "if partial/mismatch: the exact content changes to become highly relevant; else empty",
  "tip": "the single highest-impact change to make"
}}"""

    result, err = _llm_json(system_message, user_prompt, config, max_tokens=1800)
    if err:
        print(f"[CTR-REWRITE] {url} error: {err}", flush=True)
        return jsonify({"error": err}), 502
    return jsonify(result)


@app.route("/api/geo/questions", methods=["POST"])
def api_geo_questions():
    """Reverse-search question generator (Pinterest GEO method): the natural-
    language questions a shopper would ask an AI engine about this page, plus a
    concise quotable answer for each — ready to add as an FAQ block.
    """
    data = request.json or {}
    url = data.get("url")
    if not url:
        return jsonify({"error": "url required"}), 400
    match = _find_eval_result(url)
    if not match:
        return jsonify({"error": "page not found in latest evaluation"}), 404
    pm = match.get("page_metadata", {})
    config = load_config()

    queries = match.get("top_queries", [])
    query_lines = "\n".join(
        f'  - "{q.get("query","")}" ({q.get("impressions",0)} impr, pos {q.get("position",0)})'
        for q in queries[:12]
    ) or "  (no GSC query data)"

    system_message = (
        "You are a Generative Engine Optimization strategist. You produce the "
        "questions real shoppers ask AI assistants (ChatGPT, Gemini, Google AI "
        "Overviews, Perplexity), and concise, quotable answers grounded in the "
        "page's actual topic. This is the Pinterest 'reverse search' method: "
        "predict the question, then supply a directly-citable answer. Return "
        "ONLY valid JSON."
    )
    user_prompt = f"""PAGE
url: {url}
title: {pm.get('title','')}
type: {match.get('asset_type','')}
summary: {(pm.get('content_preview','') or '')[:600]}

TOP GSC QUERIES (real demand — base the questions on these intents):
{query_lines}

TASK
Generate 8 natural-language questions a shopper would ask an AI assistant that
THIS page should be the cited answer for. For each, write a concise 2-3 sentence
answer (<=45 words) that directly and factually answers it, quotable as-is.
Favor questions with clear buying or research intent tied to the queries above.

Return JSON exactly:
{{
  "faq": [
    {{"question": "...", "answer": "...", "intent": "informational|commercial|comparison"}}
  ],
  "note": "one sentence on how to deploy these (FAQ section + FAQPage schema)"
}}"""

    result, err = _llm_json(system_message, user_prompt, config, max_tokens=1800)
    if err:
        print(f"[GEO-QUESTIONS] {url} error: {err}", flush=True)
        return jsonify({"error": err}), 502
    return jsonify(result)


@app.route("/api/geo/demand-coverage", methods=["POST"])
def api_geo_demand_coverage():
    """Latent Demand Coverage (MindReader / ACL 2026 method).

    Decompose the page's primary query into its latent demand facets — the
    underlying reasoning a generative engine must satisfy to cite a source —
    then judge whether the page's current content covers each facet, and give
    the specific content to add for the gaps. This is the lightweight,
    prompt-driven form of MindReader's decomposition + reasoning-coverage idea
    (the heavy RL step isn't reproduced; the actionable diagnosis is).
    """
    data = request.json or {}
    url = data.get("url")
    if not url:
        return jsonify({"error": "url required"}), 400
    match = _find_eval_result(url)
    if not match:
        return jsonify({"error": "page not found in latest evaluation"}), 404
    pm = match.get("page_metadata", {})
    config = load_config()

    queries = match.get("top_queries", [])
    primary = max(queries, key=lambda q: q.get("impressions", 0) or 0).get("query", "") if queries else ""
    query_lines = "\n".join(
        f'  - "{q.get("query","")}" ({q.get("impressions",0)} impr)' for q in queries[:10]
    ) or "  (no GSC query data)"

    system_message = (
        "You are a Generative Engine Optimization strategist applying the "
        "MindReader method: a query hides multiple LATENT demand facets (the "
        "underlying reasons and decision factors a user really wants resolved), "
        "and a generative engine (ChatGPT, Gemini, AI Overviews, Perplexity) "
        "cites the source that best COVERS THE REASONING behind those facets. "
        "You decompose demand and audit reasoning coverage. Return ONLY valid JSON."
    )
    user_prompt = f"""PAGE
url: {url}
title: {pm.get('title','')}
type: {match.get('asset_type','')}
primary_query: {primary}
total_word_count: {pm.get('word_count', 0)}
content_preview (first ~200 words ONLY — the page is longer): {(pm.get('content_preview','') or '')[:900]}
above_fold_html (more of the page body): {(pm.get('above_fold_html','') or '')[:1200]}
section_headings (these represent the WHOLE page's structure): {", ".join(pm.get('headings', [])[:15]) or "(none captured)"}

OTHER REAL QUERIES:
{query_lines}

TASK
1. Decompose the primary query into 4-6 LATENT DEMAND FACETS — the distinct
   underlying things a user actually wants resolved when they search it (the
   reasoning an AI must satisfy to answer well). Be specific to this product/topic.
2. For EACH facet, judge how well the CURRENT content covers the reasoning:
   "covered" | "partial" | "missing", with a one-line reason.
   IMPORTANT: content_preview is only the FIRST ~200 words of a {pm.get('word_count', 0)}-word
   page — do NOT mark a facet "missing" merely because it's absent from the preview.
   Judge PRIMARILY from the section_headings (which cover the whole page): if a facet
   plausibly maps to an existing heading, mark it "covered" or "partial", not "missing".
   Only mark "missing" when NEITHER the headings nor the visible content address it.
3. For partial/missing facets, give the SPECIFIC content to add (1-2 sentences of
   the actual reasoning/fact the page should state) so it becomes the citable source.

Return JSON exactly:
{{
  "primary_query": "{primary}",
  "facets": [
    {{"facet": "...", "coverage": "covered|partial|missing", "reason": "...", "add": "..."}}
  ],
  "summary": "one sentence on the biggest reasoning gap to close first"
}}"""

    result, err = _llm_json(system_message, user_prompt, config, max_tokens=1500)
    if err:
        print(f"[GEO-DEMAND] {url} error: {err}", flush=True)
        return jsonify({"error": err}), 502
    # Add a coverage score for display.
    facets = (result or {}).get("facets", []) if isinstance(result, dict) else []
    if facets:
        weight = {"covered": 1.0, "partial": 0.5, "missing": 0.0}
        pct = round(sum(weight.get(f.get("coverage", "missing"), 0) for f in facets) / len(facets) * 100)
        result["coverage_pct"] = pct
    return jsonify(result)


@app.route("/api/page-quality/ai-copy", methods=["POST"])
def api_page_quality_ai_copy():
    """AI copy layer — write improved title/meta/description for one page."""
    data = request.json or {}
    url = data.get("url")
    if not url:
        return jsonify({"error": "url required"}), 400
    match = _find_eval_result(url)
    if not match:
        return jsonify({"error": "page not found in latest evaluation"}), 404
    pm = match.get("page_metadata", {})
    queries = [q.get("query", "") for q in match.get("top_queries", [])[:8] if q.get("query")]
    config = load_config()
    biz = config.get("business_context", {})

    system_message = (
        "You are an expert e-commerce SEO copywriter. Write compelling, accurate "
        "on-page copy that improves search CTR and conversions without keyword "
        "stuffing or false claims. Respond ONLY with JSON."
    )
    user_prompt = f"""Rewrite the on-page copy for this {match.get('asset_type','product')} page.

URL: {match.get('url','')}
Current title: {pm.get('title') or '(none)'}
Current meta description: {pm.get('meta_description') or '(none)'}
Current H1: {pm.get('h1') or '(none)'}
Top search queries this page appears for: {', '.join(queries) or '(none)'}
Product families: {', '.join(biz.get('product_families', []))}

Return JSON exactly:
{{
  "title": "<= 60 chars, front-load the primary query, include a differentiator>",
  "meta_description": "~150 chars, benefit + specifics + soft CTA",
  "description_intro": "2-3 sentence unique intro paragraph for the page body",
  "notes": "one sentence on what you changed and why"
}}"""

    result, err = _llm_json(system_message, user_prompt, config, max_tokens=700)
    if err:
        return jsonify({"error": err}), 502
    return jsonify(result)


@app.route("/api/serp/status")
def api_serp_status():
    """Get SERP data collection status across all opportunities."""
    eval_path = DATA_PATH / "latest_evaluation.json"
    if not eval_path.exists():
        return jsonify({"total_opportunities": 0, "with_serp_data": 0, "coverage": 0})

    with open(eval_path) as f:
        eval_data = json.load(f)

    results = eval_data.get("results", [])
    actionable = [r for r in results if r.get("recommended_action") not in ("NO_ACTION", None)]

    with_serp = 0
    total_queries = 0
    queries_cached = 0
    for opp in actionable:
        top_q = opp.get("top_queries", [])[:5]
        has_any = False
        for q in top_q:
            total_queries += 1
            if serp_client.get_cached_serp(q.get("query", "")):
                queries_cached += 1
                has_any = True
        if has_any:
            with_serp += 1

    return jsonify({
        "total_opportunities": len(actionable),
        "with_serp_data": with_serp,
        "coverage": round(with_serp / max(len(actionable), 1) * 100),
        "total_queries": total_queries,
        "queries_cached": queries_cached,
        "query_coverage": round(queries_cached / max(total_queries, 1) * 100),
        "daily_quota_remaining": serp_client.get_remaining_quota(),
        "daily_quota_used": serp_client.get_daily_usage(),
    })


@app.route("/api/notifications")
def api_notifications():
    """Get recent notifications."""
    notifications = _load_notifications()
    for n in notifications:
        page = NOTIFICATION_PAGES.get(n.get("type") or "")
        if page:
            n["page"], n["page_name"] = page
    unread = sum(1 for n in notifications if not n.get("read"))
    return jsonify({"notifications": notifications, "unread": unread})


# Where Frank acts on each kind of notification (the Notifications page links there).
NOTIFICATION_PAGES = {
    "outreach_ready": ("/autopilot", "Autopilot: outreach"), "outreach_followup": ("/autopilot", "Autopilot: outreach"),
    "autopilot": ("/autopilot", "Autopilot"), "seo_loop": ("/loop", "SEO Loop"), "order_gap": ("/money", "Money This Week"),
    "ads": ("/money", "Money This Week"), "awin": ("/money", "Money This Week"), "tracking": ("/money", "Money This Week"),
    "seo": ("/money", "Money This Week"), "institutional": ("/institutional", "B2B"),
    "measurement_complete": ("/tasks", "Task Board"), "variant_advance": ("/tasks", "Task Board"),
    "duplication": ("/duplication", "Duplication"), "weekly_digest": ("/dashboard", "Dashboard"),
    "watchdog": ("/autopilot", "Autopilot: scheduled jobs"),
}


@app.route("/notifications")
def notifications_page():
    return render_template("notifications.html")


@app.route("/api/notifications/mark-one", methods=["POST"])
def api_mark_notification_one():
    """Mark one notification read, found by its timestamp + message (the list has no ids)."""
    b = request.get_json(silent=True) or {}
    notifications = _load_notifications()
    hit = 0
    for n in notifications:
        if n.get("timestamp") == b.get("timestamp") and n.get("message") == b.get("message"):
            n["read"] = bool(b.get("read", True))
            hit += 1
    if not hit:
        return jsonify({"error": "Notification not found (the list may have changed; reload)."}), 404
    with open(NOTIFICATIONS_PATH, "w") as f:
        json.dump(notifications, f, indent=2)
        f.write("\n")
    return jsonify({"success": True})


@app.route("/api/notifications/mark-read", methods=["POST"])
def api_mark_notifications_read():
    """Mark all notifications as read."""
    notifications = _load_notifications()
    for n in notifications:
        n["read"] = True
    NOTIFICATIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(NOTIFICATIONS_PATH, "w") as f:
        json.dump(notifications, f, indent=2)
        f.write("\n")
    return jsonify({"success": True})


# ============================================================
# GROWTH & AI VISIBILITY
# ============================================================

EVAL_HISTORY_PATH = DATA_PATH / "eval_history"
# History snapshots only feed TREND consumers (content decay, growth charts,
# movers), which read five small per-page GSC fields — but the writer used to
# copy the ENTIRE evaluation into history (body_html and all: tens of MB per
# snapshot, one more every auto-eval). Loading every full snapshot into RAM on
# each Do-This-Next / strategy request eventually OOM-hung gunicorn workers
# (WORKER TIMEOUT → SIGKILL → HTML error page instead of JSON). Snapshots are
# now stripped at write, legacy full copies are compacted in place, reads are
# capped, and files are parsed one-at-a-time so at most one full document is
# ever in memory.
EVAL_HISTORY_MAX_SNAPSHOTS = int(os.environ.get("EVAL_HISTORY_MAX_SNAPSHOTS", "24"))
EVAL_HISTORY_MAX_FILES = int(os.environ.get("EVAL_HISTORY_MAX_FILES", "60"))


def _strip_history_snapshot(snap):
    """Reduce an evaluation to the minimal per-page series trend consumers read."""
    return {"timestamp": snap.get("timestamp", ""),
            "results": [{"url": r.get("url", ""),
                         "asset_type": r.get("asset_type", "other"),
                         "gsc_clicks": r.get("gsc_clicks", 0) or 0,
                         "gsc_impressions": r.get("gsc_impressions", 0) or 0,
                         "gsc_position": r.get("gsc_position", 0) or 0}
                        for r in snap.get("results", [])]}


def _load_history_snapshots(limit=None):
    """Chronological (oldest-first) STRIPPED history snapshots — newest `limit`
    files. Legacy full snapshots are stripped immediately after parse."""
    if limit is None:
        limit = EVAL_HISTORY_MAX_SNAPSHOTS
    snaps = []
    if EVAL_HISTORY_PATH.exists():
        for p in sorted(EVAL_HISTORY_PATH.glob("*.json"))[-max(1, limit):]:
            try:
                with open(p) as f:
                    snaps.append(_strip_history_snapshot(json.load(f)))
            except (json.JSONDecodeError, OSError):
                continue
    return snaps


def _merge_results_by_page(results):
    """Collapse URL variants (scheme/www/trailing-slash/params, /blog/post/
    aliases) onto one page before trend math — otherwise traffic migrating
    between variants lists the SAME page as both a gainer and a decliner.
    Clicks/impressions sum; position is impressions-weighted."""
    merged = {}
    for r in results or []:
        url = r.get("url", "")
        if not url:
            continue
        key = (_normalize_url(url).replace("https://", "").replace("http://", "")
               .replace("www.", "").lower())
        m = merged.setdefault(key, {"url": url, "asset_type": r.get("asset_type", ""),
                                    "gsc_clicks": 0, "gsc_impressions": 0, "_posw": 0.0})
        m["gsc_clicks"] += r.get("gsc_clicks", 0) or 0
        impr = r.get("gsc_impressions", 0) or 0
        m["gsc_impressions"] += impr
        m["_posw"] += (r.get("gsc_position", 0) or 0) * impr
    for m in merged.values():
        m["gsc_position"] = round(m["_posw"] / m["gsc_impressions"], 1) if m["gsc_impressions"] else 0.0
        m.pop("_posw", None)
    return merged


@app.route("/api/growth/summary")
def api_growth_summary():
    """Growth movers + evaluation history for charts."""

    # One stripped pass over history feeds BOTH the charts and the movers —
    # never re-parse full snapshot files here.
    all_snaps = _load_history_snapshots(limit=EVAL_HISTORY_MAX_FILES)

    # One snapshot per DAY (the day's last): multiple eval runs in a day were
    # plotting duplicate x-axis dates, and could make the movers compare two
    # snapshots taken hours apart — a degenerate "trend".
    by_day = {}
    for snap in all_snaps:
        by_day[(snap.get("timestamp", "") or "")[:10]] = snap
    day_snaps = [by_day[d] for d in sorted(by_day)]

    history = []
    for snap in day_snaps:
        results = snap.get("results", [])
        history.append({
            "date": (snap.get("timestamp", "") or "")[:10],
            "total_clicks": sum(r.get("gsc_clicks", 0) for r in results),
            "total_impressions": sum(r.get("gsc_impressions", 0) for r in results),
            "total_pages": len(results),
        })

    # Compute movers: compare latest vs previous eval
    gainers = []
    decliners = []
    net_clicks = 0
    current_date = ""
    previous_date = ""

    if len(day_snaps) >= 2:
        try:
            current = day_snaps[-1]
            previous = day_snaps[-2]

            current_date = current.get("timestamp", "")[:10]
            previous_date = previous.get("timestamp", "")[:10]

            # Variant-merged maps: one entry per PAGE, keyed by normalized URL.
            cur_map = _merge_results_by_page(current.get("results", []))
            prev_map = _merge_results_by_page(previous.get("results", []))
            ledger = ActionLedger()
            all_actions = ledger.get_all_actions()
            actions_by_url = {}
            for a in all_actions:
                nk = (_normalize_url(a.url).replace("https://", "").replace("http://", "")
                      .replace("www.", "").lower()) if a.url else ""
                actions_by_url.setdefault(nk, []).append(a)

            for norm_key, r in cur_map.items():
                url = r["url"]
                prev = prev_map.get(norm_key)
                if not prev:
                    continue

                clicks_cur = r.get("gsc_clicks", 0)
                clicks_prev = prev.get("gsc_clicks", 0)
                impr_cur = r.get("gsc_impressions", 0)
                impr_prev = prev.get("gsc_impressions", 0)
                pos_cur = r.get("gsc_position", 0)
                pos_prev = prev.get("gsc_position", 0)

                clicks_delta = clicks_cur - clicks_prev
                impr_delta = impr_cur - impr_prev
                pos_delta = pos_cur - pos_prev
                net_clicks += clicks_delta

                # Noise floor: a ±1-click wobble is not a "top mover" (0→1 read
                # as "+999%", 1→0 as "-100%"). Require a click move of ≥2 or a
                # substantial impressions move to earn a row.
                if abs(clicks_delta) < 2 and abs(impr_delta) < 300:
                    continue

                why = _explain_mover(url, actions_by_url.get(norm_key, []), clicks_delta,
                                     pos_delta, impr_prev=impr_prev, impr_cur=impr_cur,
                                     pos_prev=pos_prev, pos_cur=pos_cur)

                mover = {
                    "url": url,
                    "page_type": r.get("asset_type", ""),
                    "clicks_cur": clicks_cur,
                    "clicks_prev": clicks_prev,
                    "clicks_delta": clicks_delta,
                    "impressions_cur": impr_cur,
                    "impressions_prev": impr_prev,
                    "impressions_delta": impr_delta,
                    "position_cur": pos_cur,
                    "position_prev": pos_prev,
                    "position_delta": round(pos_delta, 1),
                    "why": why,
                }

                if clicks_delta > 0:
                    gainers.append(mover)
                elif clicks_delta < 0:
                    decliners.append(mover)

            gainers.sort(key=lambda m: m["clicks_delta"], reverse=True)
            decliners.sort(key=lambda m: m["clicks_delta"])

        except (json.JSONDecodeError, OSError, KeyError):
            pass

    return jsonify({
        "history": history,
        "gainers": gainers[:20],
        "decliners": decliners[:20],
        "net_clicks": net_clicks,
        "current_date": current_date,
        "previous_date": previous_date,
    })


def _explain_mover(url: str, actions: list, clicks_delta: int, pos_delta: float,
                   impr_prev: int = 0, impr_cur: int = 0,
                   pos_prev: float = 0.0, pos_cur: float = 0.0) -> str:
    """Explain a page's movement from signals we actually have. Priority: a
    board task on the page (a change WE made), else the movement's SIGNATURE —
    the clicks/impressions/position deltas separate ranking moves from demand
    moves from CTR/snippet moves. 'Organic fluctuation' only remains for
    genuinely small/mixed patterns (old thresholds were sized for a site 100x
    bigger, so it was the answer to everything)."""
    for action in actions:
        if action.status.value in ("implemented", "closed"):
            label = (action.action_type or "change").replace("_", " ").title()
            if action.outcome and getattr(action.outcome, "value", "") == "positive":
                return f"{label} on this page (measured positive)"
            if action.status.value == "implemented":
                return f"{label} in progress on this page"
            return f"{label} applied to this page"

    impr_delta = impr_cur - impr_prev
    impr_pct = (impr_delta / impr_prev) if impr_prev else (1.0 if impr_cur else 0.0)
    rank_up = pos_delta < -0.4       # position number fell = rank improved
    rank_down = pos_delta > 0.4
    impr_up = impr_pct >= 0.15
    impr_down = impr_pct <= -0.15

    if clicks_delta > 0 and rank_up:
        return (f"Ranking gain (#{round(pos_prev, 1)}→#{round(pos_cur, 1)}) — "
                "better position earning clicks")
    if clicks_delta < 0 and rank_down:
        return (f"Ranking slip (#{round(pos_prev, 1)}→#{round(pos_cur, 1)}) — "
                "worse position costing clicks")
    if clicks_delta > 0 and impr_up:
        return f"Demand rise — shown {impr_pct:+.0%} more at a steady position (interest/seasonality)"
    if clicks_delta < 0 and impr_down:
        return f"Demand drop — shown {impr_pct:+.0%} less at a steady position (interest/seasonality)"
    if impr_up and clicks_delta <= 0:
        return f"Query-set widened ({impr_pct:+.0%} impressions) — no extra clicks yet"
    if impr_down and clicks_delta >= 0:
        return f"Query-set narrowed ({impr_pct:+.0%} impressions) while clicks held — low-value impressions shed"
    if abs(clicks_delta) >= 2 and not (impr_up or impr_down or rank_up or rank_down):
        return "CTR shift at stable rank — snippet or SERP layout likely changed"
    return "Organic fluctuation — small mixed movement"


@app.route("/api/growth/ai-visibility")
def api_growth_ai_visibility():
    """Get AI visibility summary."""
    return jsonify(ai_visibility.get_visibility_summary())


@app.route("/api/growth/ai-visibility/check", methods=["POST"])
def api_growth_ai_visibility_check():
    """Run an AI visibility check as a background job."""
    global job_state

    if job_state["running"]:
        return jsonify({"error": "A job is already running", "status": "busy"}), 400

    ai_visibility.sync_queue_prompts()

    data = ai_visibility._load_data()
    if not data.get("prompts"):
        return jsonify({"error": "No prompts configured. Add prompts first."}), 400

    config = data.get("config", {})
    if not config.get("brand_keywords") and not config.get("site_domain"):
        return jsonify({"error": "Configure brand keywords or site domain first. Click Config to set them."}), 400

    prompts = data["prompts"]
    brand_keywords = config.get("brand_keywords", [])
    site_domain = config.get("site_domain", "")

    job_state.update({
        "running": True,
        "type": "ai_visibility",
        "error": None,
        "message": "Starting AI visibility check...",
        "progress": 0,
        "total": len(prompts),
    })

    def run_check():
        import traceback
        try:
            all_results = []
            for i, prompt in enumerate(prompts):
                engines = prompt.get("engines", ["chatgpt", "claude", "gemini", "perplexity"])
                short = prompt["text"][:50]
                job_state["message"] = f"[{i+1}/{len(prompts)}] Checking: {short}..."
                job_state["progress"] = i

                results = ai_visibility.check_prompt(
                    prompt["text"],
                    engines=engines,
                    brand_keywords=brand_keywords,
                    site_domain=site_domain,
                )
                all_results.extend(results)

            # Save all results
            vis_data = ai_visibility._load_data()
            vis_data["results"].extend(all_results)
            from datetime import datetime, timedelta
            cutoff = (datetime.now() - timedelta(days=90)).isoformat()
            vis_data["results"] = [r for r in vis_data["results"] if r.get("timestamp", "") >= cutoff]
            ai_visibility._save_data(vis_data)

            mentioned = sum(1 for r in all_results if r.get("mentioned"))
            non_error = [r for r in all_results if not r.get("error")]
            errors = sum(1 for r in all_results if r.get("error"))

            summary = f"AI visibility complete: mentioned in {mentioned}/{len(non_error)} responses"
            if errors:
                summary += f" ({errors} errors — check API keys)"

            batch_result = ai_visibility.process_batch_results()
            if batch_result.get("processed", 0) > 0:
                summary += f" | Queue: {batch_result['retained']} retained, {batch_result['archived']} archived"

            job_state["message"] = summary
            job_state["progress"] = len(prompts)

        except Exception as e:
            tb = traceback.format_exc()
            job_state["error"] = f"{e}\n\nTraceback:\n{tb}"
            job_state["message"] = f"Error: {e}"
        finally:
            from datetime import datetime
            job_state["finished_at"] = datetime.now().strftime("%b %d, %Y %I:%M %p")
            job_state["running"] = False

    thread = threading.Thread(target=run_check)
    thread.start()

    return jsonify({"message": "AI visibility check started", "status": "running"})


@app.route("/api/growth/ai-visibility/generate-advice", methods=["POST"])
def api_growth_generate_advice():
    """Generate AI advice for all prompts that have results but no advice. Runs in background."""
    global job_state
    if job_state["running"]:
        return jsonify({"error": "A job is already running", "status": "busy"}), 400

    job_state.update({
        "running": True, "type": "generate_advice", "error": None,
        "message": "Generating AI advice...", "progress": 0, "total": 1,
    })

    def run_backfill():
        try:
            result = ai_visibility.backfill_ai_advice()
            job_state["message"] = f"Generated advice for {result['generated']} keywords"
            job_state["progress"] = 1
        except Exception as e:
            job_state["error"] = str(e)
            job_state["message"] = f"Error: {e}"
        finally:
            from datetime import datetime
            job_state["finished_at"] = datetime.now().strftime("%b %d, %Y %I:%M %p")
            job_state["running"] = False

    thread = threading.Thread(target=run_backfill)
    thread.start()
    return jsonify({"message": "Generating AI advice in background", "status": "running"})


@app.route("/api/growth/ai-visibility/prompts", methods=["POST"])
def api_growth_add_prompt():
    """Add a new prompt to track."""
    data = request.json or {}
    text = data.get("text", "").strip()
    if not text:
        return jsonify({"error": "Prompt text required"}), 400
    engines = data.get("engines", ["chatgpt", "claude", "gemini", "perplexity"])
    prompt = ai_visibility.add_prompt(text, engines)
    return jsonify({"success": True, "prompt": prompt})


@app.route("/api/growth/ai-visibility/prompts/<prompt_id>", methods=["DELETE"])
def api_growth_remove_prompt(prompt_id):
    """Remove a tracked prompt."""
    ai_visibility.remove_prompt(prompt_id)
    return jsonify({"success": True})


@app.route("/api/growth/ai-visibility/config", methods=["POST"])
def api_growth_config():
    """Update AI visibility config."""
    data = request.json or {}
    ai_visibility.update_config(
        brand_keywords=data.get("brand_keywords"),
        site_domain=data.get("site_domain"),
    )
    return jsonify({"success": True})


# ── Keyword Queue Endpoints ──

@app.route("/api/growth/keyword-queue")
def api_keyword_queue():
    """Get keyword queue summary."""
    return jsonify(ai_visibility.get_queue_summary())


@app.route("/api/growth/keyword-queue/import", methods=["POST"])
def api_keyword_queue_import():
    """Import keywords from Ahrefs CSV."""
    try:
        if "file" not in request.files:
            return jsonify({"error": "No file uploaded"}), 400

        file = request.files["file"]
        if not file.filename or not file.filename.endswith(".csv"):
            return jsonify({"error": "File must be a CSV"}), 400

        raw = file.read()
        for encoding in ("utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "latin-1"):
            try:
                csv_text = raw.decode(encoding)
                if "keyword" in csv_text.lower()[:500]:
                    break
            except (UnicodeDecodeError, UnicodeError):
                continue
        else:
            csv_text = raw.decode("utf-8", errors="replace")
        if not csv_text.strip():
            return jsonify({"error": "CSV file is empty"}), 400

        filters = {}
        if request.form.get("min_volume"):
            filters["min_volume"] = int(request.form["min_volume"])
        if request.form.get("max_kd"):
            filters["max_kd"] = int(request.form["max_kd"])
        if request.form.get("must_contain"):
            filters["must_contain"] = [t.strip() for t in request.form["must_contain"].split(",") if t.strip()]
        if request.form.get("exclude_terms"):
            filters["exclude_terms"] = [t.strip() for t in request.form["exclude_terms"].split(",") if t.strip()]
        if request.form.get("skip_informational"):
            filters["skip_informational"] = True
        if request.form.get("require_commercial"):
            filters["require_commercial"] = True
        if request.form.get("min_cpc"):
            filters["min_cpc"] = float(request.form["min_cpc"])
        if request.form.get("require_shopping"):
            filters["require_shopping"] = True
        if request.form.get("only_ai_overview"):
            filters["only_ai_overview"] = True
        if request.form.get("min_competitors"):
            filters["min_competitors"] = int(request.form["min_competitors"])

        result = ai_visibility.import_keywords_csv(csv_text, filters)
        if result.get("error"):
            return jsonify(result), 400
        return jsonify(result)
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"error": f"Import failed: {str(e)}"}), 500


@app.route("/api/growth/keyword-queue/activate", methods=["POST"])
def api_keyword_queue_activate():
    """Activate the next batch of keywords (add as prompts)."""
    result = ai_visibility.activate_next_batch()
    if result.get("error"):
        return jsonify(result), 400
    return jsonify(result)


@app.route("/api/growth/keyword-queue/process", methods=["POST"])
def api_keyword_queue_process():
    """Process batch results — retain mentioned, archive invisible."""
    result = ai_visibility.process_batch_results()
    return jsonify(result)


@app.route("/api/growth/keyword-queue/recheck", methods=["POST"])
def api_keyword_queue_recheck():
    """Reactivate archived keywords due for monthly re-check."""
    result = ai_visibility.reactivate_rechecks()
    return jsonify(result)


@app.route("/api/growth/keyword-queue/settings", methods=["POST"])
def api_keyword_queue_settings():
    """Update queue settings (batch size)."""
    data = request.json or {}
    ai_visibility.update_queue_settings(
        batch_size=data.get("batch_size"),
    )
    return jsonify({"success": True})


@app.route("/api/growth/keyword-queue/delete", methods=["POST"])
def api_keyword_queue_delete():
    """Delete specific keywords from the queue."""
    data = request.json or {}
    keywords = data.get("keywords", [])
    if not keywords:
        return jsonify({"error": "No keywords specified"}), 400
    result = ai_visibility.delete_keywords(keywords)
    return jsonify(result)


@app.route("/api/growth/keyword-queue/activate-selected", methods=["POST"])
def api_keyword_queue_activate_selected():
    """Activate specific selected keywords."""
    data = request.json or {}
    keywords = data.get("keywords", [])
    if not keywords:
        return jsonify({"error": "No keywords specified"}), 400
    result = ai_visibility.activate_selected(keywords)
    return jsonify(result)


@app.route("/api/growth/keyword-queue/clear", methods=["POST"])
def api_keyword_queue_clear():
    """Clear the entire keyword queue."""
    ai_visibility.clear_queue()
    return jsonify({"success": True})


@app.route("/api/admin/config")
def api_admin_config():
    """Get current configuration."""
    config = load_config()
    return jsonify(config)


@app.route("/api/admin/config", methods=["POST"])
def api_admin_save_config():
    """Save configuration changes."""
    updates = request.json
    config = load_config()

    # Deep merge updates into config
    for section, values in updates.items():
        if section not in config:
            config[section] = {}
        if isinstance(values, dict):
            config[section].update(values)
        else:
            config[section] = values

    with open(CONFIG_PATH, 'w') as f:
        json.dump(config, f, indent=2)
        f.write('\n')

    return jsonify({"success": True, "config": config})


@app.route("/api/admin/ai-log")
def api_admin_ai_log():
    """Get AI call reproducibility log."""
    log_path = DATA_PATH / "ai_call_log.jsonl"
    if not log_path.exists():
        return jsonify({"calls": []})

    calls = []
    with open(log_path) as f:
        for line in f:
            line = line.strip()
            if line:
                calls.append(json.loads(line))

    # Most recent first
    calls.reverse()
    return jsonify({"calls": calls})


def _normalize_url(url):
    """Strip tracking, pagination, and filter params from a URL."""
    # Canonical blog URL: /blog/slug, not /blog/post/slug
    if "/blog/post/" in url:
        url = url.replace("/blog/post/", "/blog/")
    from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
    _STRIP = {
        "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
        "gclid", "gclsrc", "gbraid", "wbraid", "dclid",
        "fbclid", "msclkid", "twclid", "mc_cid", "mc_eid", "ref", "source",
        "p", "page", "pg", "start", "offset",
        "product_list_limit", "limit", "product_list_order", "product_list_dir",
        "product_list_mode", "order", "dir", "sort", "sortby", "sort_by",
        "mode", "view",
    }
    parsed = urlparse(url)
    params = parse_qs(parsed.query, keep_blank_values=False)
    cleaned = {k: v for k, v in params.items() if k.lower() not in _STRIP}
    new_query = urlencode(cleaned, doseq=True) if cleaned else ""
    return urlunparse((
        parsed.scheme, parsed.netloc,
        parsed.path.rstrip("/") or "/",
        parsed.params, new_query, "",
    ))


@app.route("/api/admin/import-sitemap", methods=["POST"])
def api_admin_import_sitemap():
    """Fetch sitemap and merge URLs into the evaluation data.

    When the sitemap is a sitemap index with sub-sitemaps (e.g.
    sitemap_products_1.xml, sitemap_categories.xml, sitemap_blogs_1.xml),
    the sub-sitemap filename is used to classify each URL's asset type.
    This is far more reliable than URL-pattern heuristics.
    """
    import xml.etree.ElementTree as ET
    import httpx

    data = request.json or {}
    sitemap_url = data.get("sitemap_url", "").strip()
    if not sitemap_url:
        return jsonify({"error": "sitemap_url required"}), 400

    def _type_from_sitemap_name(sitemap_url_str):
        """Infer asset type from the sub-sitemap filename.

        Common patterns across e-commerce platforms:
          sitemap_products_1.xml   → product
          sitemap_categories.xml   → category
          sitemap_blogs_1.xml      → blog
          sitemap_pages.xml        → other
          sitemap_collections_1.xml → category
        """
        name = sitemap_url_str.rsplit("/", 1)[-1].lower()
        # Remove .xml extension and "sitemap_" prefix
        name = name.replace(".xml", "").replace("sitemap_", "").replace("sitemap-", "")
        # Strip trailing numbers (e.g. "products_1" → "products")
        parts = name.rsplit("_", 1)
        if len(parts) == 2 and parts[1].isdigit():
            name = parts[0]

        if any(kw in name for kw in ("product",)):
            return "product"
        elif any(kw in name for kw in ("categor", "collection")):
            return "category"
        elif any(kw in name for kw in ("blog", "article", "post")):
            return "blog"
        elif any(kw in name for kw in ("page", "cms", "other")):
            return "other"
        return None  # Unknown — will fall back to URL classifier

    image_map = {}  # URL → first image URL found in sitemap

    def fetch_sitemap_urls(url, depth=0, parent_type=None):
        """Recursively fetch URLs from sitemap (handles sitemap index).

        Returns list of (url, asset_type) tuples.
        Also populates image_map with {page_url: image_url} for product images.
        """
        if depth > 3:
            return []
        try:
            resp = httpx.get(url, timeout=30.0, follow_redirects=True)
            if resp.status_code != 200:
                return []
            root = ET.fromstring(resp.text)
            # Strip namespace for easier tag matching
            ns = root.tag.split("}")[0] + "}" if "}" in root.tag else ""
            img_ns = "{http://www.google.com/schemas/sitemap-image/1.1}"
            results = []
            # Check for sitemap index
            for sitemap in root.findall(f"{ns}sitemap"):
                loc = sitemap.find(f"{ns}loc")
                if loc is not None and loc.text:
                    sub_url = loc.text.strip()
                    sub_type = _type_from_sitemap_name(sub_url)
                    results.extend(fetch_sitemap_urls(sub_url, depth + 1, parent_type=sub_type))
            # Regular sitemap URLs (normalize to strip pagination params)
            for url_tag in root.findall(f"{ns}url"):
                loc = url_tag.find(f"{ns}loc")
                if loc is not None and loc.text:
                    page_url = _normalize_url(loc.text.strip())
                    results.append((page_url, parent_type))
                    # Capture first image URL if present
                    img_tag = url_tag.find(f"{img_ns}image")
                    if img_tag is not None:
                        img_loc = img_tag.find(f"{img_ns}loc")
                        if img_loc is not None and img_loc.text:
                            image_map[page_url] = img_loc.text.strip()
            return results
        except Exception as e:
            if depth == 0:
                raise e
            return []

    try:
        url_type_pairs = fetch_sitemap_urls(sitemap_url)
    except Exception as e:
        return jsonify({"error": f"Failed to fetch sitemap: {e}"}), 400

    if not url_type_pairs:
        return jsonify({"error": "No URLs found in sitemap. Check the URL."}), 400

    # Build sitemap type map (URL → asset_type) for all URLs with a known type.
    # Save this so the evaluation workflow can use it as the primary classifier.
    sitemap_type_map = {}
    for page_url, stype in url_type_pairs:
        if stype:
            # Safety net: /blog/ or /article/ URLs should always be "blog"
            # even if the sub-sitemap name didn't indicate blog content.
            if stype == "other":
                from urllib.parse import urlparse as _up2
                _path = _up2(page_url.lower()).path
                if "/blog" in _path or "/article" in _path:
                    stype = "blog"
            sitemap_type_map[page_url] = stype

    if sitemap_type_map:
        type_map_path = DATA_PATH / "sitemap_types.json"
        # Merge with existing map (don't lose types from previous imports)
        existing_map = {}
        if type_map_path.exists():
            with open(type_map_path) as f:
                existing_map = json.load(f)
        existing_map.update(sitemap_type_map)
        with open(type_map_path, "w") as f:
            json.dump(existing_map, f, indent=2)
            f.write("\n")

    # Save product image URLs from sitemap
    if image_map:
        img_map_path = DATA_PATH / "sitemap_images.json"
        existing_imgs = {}
        if img_map_path.exists():
            with open(img_map_path) as f:
                existing_imgs = json.load(f)
        existing_imgs.update(image_map)
        with open(img_map_path, "w") as f:
            json.dump(existing_imgs, f, indent=2)
            f.write("\n")

    # Fall back to URL-pattern classifier for URLs without a sitemap-derived type
    def classify_url_fallback(url):
        from urllib.parse import urlparse
        from pathlib import Path as _P
        parsed = urlparse(url.lower())
        path = parsed.path.rstrip("/")

        # Non-page resources (images, fonts, scripts, etc.)
        _MEDIA_EXTS = {
            ".jpeg", ".jpg", ".png", ".gif", ".svg", ".webp", ".ico", ".bmp",
            ".pdf", ".css", ".js", ".woff", ".woff2", ".ttf", ".eot",
            ".mp4", ".webm", ".mp3", ".ogg", ".zip", ".gz",
        }
        if _P(path).suffix.lower() in _MEDIA_EXTS:
            return "other"

        if "/blog" in path or "/article" in path:
            return "blog"
        if "/faq" in path or "/help" in path:
            return "other"
        if "/product" in path or "/p/" in path:
            return "product"
        if "/category" in path or "/c/" in path or "/collections" in path:
            return "category"
        if not path or path == "/":
            return "category"

        slug = path.split("/")[-1]
        slug_no_ext = slug.rsplit(".", 1)[0] if "." in slug else slug

        _utility = {"faq", "faqs", "about", "about-us", "contact", "contact-us",
                     "return-policy", "privacy-policy", "terms-of-service", "terms",
                     "shipping", "shipping-policy", "price-match-policy", "testimonials",
                     "reviews", "sitemap", "search", "cart", "checkout", "account",
                     "login", "register", "wishlist", "gift-cards", "gift-certificates"}
        if slug_no_ext in _utility or "policy" in slug_no_ext:
            return "other"

        _cat_slugs = {"all-products", "featured-products", "latest-products",
                      "new-arrivals", "best-sellers", "sale", "clearance",
                      "shop-all", "shop-by", "made-in-usa-montessori-toys"}
        if slug_no_ext in _cat_slugs:
            return "category"

        cfg = load_config()
        families = cfg.get("business_context", {}).get("product_families", [])
        word_count = len(slug_no_ext.split("-"))
        starts_with_digit = slug_no_ext[0].isdigit() if slug_no_ext else False
        for fam in families:
            fam_slug = fam.lower().strip().replace(" ", "-")
            if fam_slug.endswith("s"):
                fam_slug = fam_slug[:-1]
            if fam_slug in slug_no_ext:
                family_words = len(fam_slug.split("-"))
                max_words = family_words + 2
                if not starts_with_digit and word_count <= max_words:
                    return "category"

        if path.count("/") <= 1:
            return "product"
        return "other"

    # Load existing evaluation data
    eval_path = DATA_PATH / "latest_evaluation.json"
    if eval_path.exists():
        with open(eval_path) as f:
            eval_data = json.load(f)
    else:
        eval_data = {"results": [], "metadata": {}}

    # Build lookup of existing results by URL for fast update
    existing_by_url = {r["url"]: r for r in eval_data.get("results", [])}

    # Default confidence for sitemap-imported pages.  These are confirmed
    # real pages (present in sitemap), so they deserve at least the minimum
    # action confidence.  Without this, they'd be blocked by the AI
    # recommend endpoint's confidence gate.
    cfg = load_config()
    default_confidence = cfg.get("governance", {}).get("exploration_confidence_threshold", 0.55)

    new_count = 0
    updated_count = 0
    for page_url, sitemap_type in url_type_pairs:
        asset_type = sitemap_type or classify_url_fallback(page_url)

        if page_url in existing_by_url:
            # Update asset_type on existing entries (sitemap is source of truth)
            if sitemap_type and existing_by_url[page_url].get("asset_type") != asset_type:
                existing_by_url[page_url]["asset_type"] = asset_type
                updated_count += 1
            continue

        eval_data["results"].append({
            "url": page_url,
            "asset_type": asset_type,
            "recommended_action": "VISIBILITY_FIX",
            "mode": "OPPORTUNITY_DISCOVERY",
            "expected_value": 0,
            "confidence": default_confidence,
            "action_confidence": default_confidence,
            "priority_score": 0,
            "risk_level": "low",
            "implementation_steps": [
                "Check if page is indexed (use URL Inspection in GSC)",
                "Verify page has internal links from category/navigation",
                "Review title tag, meta description, and on-page content",
            ],
            "primary_constraint": "coverage_gap",
            "constraints": [{
                "constraint_type": "coverage_gap",
                "severity": "medium",
                "description": "Page exists in sitemap but has no organic search data. May need indexing help or internal links.",
                "evidence": {"source": "sitemap_import"},
                "recommended_action": "Audit page content and internal linking",
            }],
            "demand_score": 0,
            "intent_score": 0,
            "visibility_score": 0,
            "data_confidence": 0.3,
            "source": "sitemap_import",
            "page_metadata": {"has_crawl_data": False},
        })
        new_count += 1

    # Recalculate summary fields after merge
    all_results = eval_data.get("results", [])
    eval_data["total_pages"] = len(all_results)
    eval_data["pages_with_action"] = sum(
        1 for r in all_results
        if r.get("recommended_action") not in ("NO_ACTION", "OBSERVE_ONLY", None)
    )
    eval_data["action_rate"] = round(
        eval_data["pages_with_action"] / max(len(all_results), 1) * 100, 1
    )
    eval_data["total_expected_value"] = round(
        sum(r.get("expected_value", 0) for r in all_results), 2
    )
    eval_data["timestamp"] = datetime.now().isoformat()

    # Save updated evaluation data
    with open(eval_path, "w") as f:
        json.dump(eval_data, f, indent=2)
        f.write("\n")

    # Summary of types from sitemap
    type_counts = {}
    for _, stype in url_type_pairs:
        t = stype or "unknown"
        type_counts[t] = type_counts.get(t, 0) + 1

    return jsonify({
        "imported": len(url_type_pairs),
        "new": new_count,
        "existing": len(url_type_pairs) - new_count,
        "updated_types": updated_count,
        "type_breakdown": type_counts,
        "urls": [
            {"url": u, "type": t or "unknown"}
            for u, t in url_type_pairs
        ],
    })


@app.route("/api/page-metadata", methods=["POST"])
def api_page_metadata():
    """Live-fetch page metadata for a given URL."""
    data = request.json or {}
    url = data.get("url", "").strip()
    if not url:
        return jsonify({"error": "URL required"}), 400

    from src.crawlers.simple_crawler import HTMLMetaParser
    import httpx
    from urllib.parse import urljoin

    try:
        with httpx.Client(
            headers={"User-Agent": "AlphabetTrains-SEO-Crawler/1.0"},
            follow_redirects=True,
            timeout=8.0,
        ) as client:
            response = client.get(url)

        if response.status_code == 200:
            parser = HTMLMetaParser(base_url=url)
            try:
                parser.feed(response.text)
            except Exception:
                pass

            canonical = parser.canonical_url
            if canonical and not canonical.startswith(("http://", "https://")):
                canonical = urljoin(url, canonical)

            # Extract raw body HTML for full-page structural analysis
            # (HTMLIssueEvaluator needs tags intact to detect span CTAs, empty media links, etc.)
            import re as _re_fetch
            _body_match = _re_fetch.search(
                r'<body[^>]*>(.*)</body>', response.text,
                _re_fetch.DOTALL | _re_fetch.IGNORECASE,
            )
            body_html = _body_match.group(1)[:100_000] if _body_match else ""
            print(f"[FETCH-DEBUG] body_html extracted: {len(body_html)} chars (match found: {_body_match is not None})")
            print(f"[FETCH-DEBUG] response.text length: {len(response.text)}, has <body>: {'<body' in response.text.lower()}")

            metadata = {
                "title": parser.title.strip(),
                "h1": parser.h1.strip(),
                "meta_description": parser.meta_description.strip(),
                "canonical_url": canonical,
                "word_count": parser.get_word_count(),
                "content_preview": parser.get_content_preview(200),
                "robots_meta": parser.meta_robots.strip(),
                "above_fold_html": parser.get_above_fold_html(),
                "body_html": body_html,
                "internal_outlinks": parser.get_internal_outlinks(),
                "breadcrumb_links": parser.get_breadcrumb_links(),
                "has_crawl_data": True,
            }

            # Persist to evaluation file so data survives page refresh
            _persist_opportunity_update(url, {"page_metadata": metadata})

            return jsonify(metadata)
        else:
            return jsonify({"error": f"HTTP {response.status_code}"}), 502
    except Exception as e:
        return jsonify({"error": str(e)[:100]}), 502


@app.route("/api/run-evaluation", methods=["POST"])
def api_run_evaluation():
    """Trigger a new evaluation run with optional crawling."""
    global job_state

    if job_state["running"]:
        return jsonify({"error": "A job is already running", "status": "busy"}), 400

    data = request.json or {}
    run_crawl = data.get("crawl", False)

    job_state.update({
        "running": True,
        "type": "evaluation",
        "error": None,
        "message": "Starting evaluation...",
        "progress": 0,
        "total": 0,
    })

    def run_workflow():
        import traceback
        try:

            from src.workflows.full_evaluation import FullEvaluationWorkflow, WorkflowConfig

            # Load config
            job_state["message"] = "Loading config..."
            if CONFIG_PATH.exists():
                config = WorkflowConfig.from_json(CONFIG_PATH)
                job_state["message"] = f"Config loaded: GSC={config.gsc_property}, GA4={config.ga4_property_id}"
            else:
                config = WorkflowConfig(
                    gsc_property="sc-domain:example.com",
                    ga4_property_id="123456789",
                    credentials_path="credentials.json",
                )

            config.block_on_tier_a = False

            job_state["message"] = "Initializing workflow..."
            workflow = FullEvaluationWorkflow(config)

            # Step 1: Load data (GSC + GA4 API calls — typically 2-5 min for large sites)
            job_state["message"] = "Loading data from GSC + GA4 (28 days)... this takes a few minutes"
            workflow.load_data(days=28)
            job_state["total"] = len(workflow._assets)
            job_state["message"] = f"Loaded {len(workflow._assets)} pages from GSC + GA4"

            # Step 2: Crawl if requested
            if run_crawl and workflow._assets:
                job_state["message"] = "Crawling pages for canonical data..."
                job_state["progress"] = 0

                from src.crawlers.simple_crawler import SimpleCrawler, CrawlResult, HTMLMetaParser

                # Gentler than before: a heavy Magento server serving uncached
                # pages can't answer 50 concurrent requests in 5s, so the old
                # settings mass-timed-out and the run silently fell back to
                # GSC-only. Fewer concurrent connections + a longer timeout +
                # one retry let real pages actually come back.
                CRAWL_TIMEOUT = float(data.get("crawl_timeout", 20.0))
                # Gentle by default — we crawl the client's OWN live store, and a
                # wide, no-delay crawl (was 12 concurrent) hammered Magento and
                # caused its slow window. 2 concurrent + a per-request delay keeps
                # real shoppers unaffected. Overridable per-run if ever needed.
                CRAWL_CONCURRENCY = int(data.get("crawl_concurrency", 2))
                CRAWL_DELAY = float(data.get("crawl_delay", 0.5))
                crawler = SimpleCrawler(timeout=CRAWL_TIMEOUT, max_concurrent=CRAWL_CONCURRENCY,
                                        request_delay=CRAWL_DELAY)
                urls = [asset.url for asset in workflow._assets]

                # Fast crawl with progress tracking
                import asyncio
                import httpx
                from urllib.parse import urljoin

                async def crawl_with_progress():
                    global job_state
                    semaphore = asyncio.Semaphore(CRAWL_CONCURRENCY)
                    completed = 0

                    async def _get_with_retry(client, url):
                        # One retry on timeout/connection error — transient server
                        # overload is the common failure on a busy Magento host.
                        last_exc = None
                        for attempt in range(2):
                            try:
                                return await client.get(url, timeout=CRAWL_TIMEOUT)
                            except (httpx.TimeoutException, httpx.ConnectError,
                                    httpx.ReadError, httpx.RemoteProtocolError) as e:
                                last_exc = e
                                if attempt == 0:
                                    await asyncio.sleep(1.0)
                        raise last_exc

                    async def fetch_one(client, url):
                        nonlocal completed
                        async with semaphore:
                            # Space out requests so a full crawl stays gentle on
                            # the store instead of bursting it.
                            if CRAWL_DELAY:
                                await asyncio.sleep(CRAWL_DELAY)
                            try:
                                response = await _get_with_retry(client, url)

                                if response.status_code == 200:
                                    parser = HTMLMetaParser(base_url=url)
                                    try:
                                        parser.feed(response.text)
                                        parser.close()
                                    except Exception:
                                        pass

                                    canonical = parser.canonical_url
                                    if canonical and not canonical.startswith(("http://", "https://")):
                                        canonical = urljoin(url, canonical)

                                    # Extract raw body HTML for structural analysis
                                    import re as _re_batch
                                    _bm = _re_batch.search(
                                        r'<body[^>]*>(.*)</body>', response.text,
                                        _re_batch.DOTALL | _re_batch.IGNORECASE,
                                    )
                                    _batch_body = _bm.group(1)[:100_000] if _bm else ""

                                    result = CrawlResult(
                                        url=url,
                                        status_code=response.status_code,
                                        canonical_url=canonical,
                                        indexable=parser.is_indexable,
                                        title=parser.title.strip(),
                                        h1=parser.h1.strip(),
                                        word_count=parser.get_word_count(),
                                        meta_description=parser.meta_description.strip(),
                                        content_preview=parser.get_content_preview(200),
                                        above_fold_html=parser.get_above_fold_html(),
                                        body_html=_batch_body,
                                        internal_outlinks=parser.get_internal_outlinks(),
                                        breadcrumb_links=parser.get_breadcrumb_links(),
                                        schema_types=parser.get_schema_types(),
                                        schema_facts=parser.get_schema_facts(),
                                    )
                                else:
                                    result = CrawlResult(
                                        url=url,
                                        status_code=response.status_code,
                                        canonical_url=None,
                                        indexable=True,
                                        title="",
                                        h1="",
                                        word_count=0,
                                        error=f"HTTP {response.status_code}",
                                    )
                            except Exception as e:
                                result = CrawlResult(
                                    url=url,
                                    status_code=0,
                                    canonical_url=None,
                                    indexable=True,
                                    title="",
                                    h1="",
                                    word_count=0,
                                    error=str(e)[:50],
                                )

                            completed += 1
                            if completed % 20 == 0 or completed == len(urls):
                                job_state.update({
                                    "progress": completed,
                                    "message": f"Crawling... {completed}/{len(urls)}",
                                })
                            return result

                    async with httpx.AsyncClient(
                        headers={"User-Agent": ("Mozilla/5.0 (compatible; "
                                 "AlphabetTrains-SEO-Crawler/1.0; +first-party site audit)")},
                        follow_redirects=True,
                        limits=httpx.Limits(max_connections=CRAWL_CONCURRENCY,
                                        max_keepalive_connections=max(1, CRAWL_CONCURRENCY)),
                    ) as client:
                        tasks = [fetch_one(client, url) for url in urls]
                        results = await asyncio.gather(*tasks)

                    # Store results + tally WHY fetches failed, so a failed crawl
                    # can explain itself instead of silently degrading to GSC-only.
                    from collections import Counter as _Counter
                    ok = 0
                    status_counts = _Counter()
                    error_samples = []
                    for result in results:
                        if not result:
                            continue
                        if result.error is None and result.status_code == 200:
                            crawler._results[result.url.lower().rstrip('/')] = result
                            ok += 1
                        else:
                            if result.status_code:
                                status_counts[str(result.status_code)] += 1
                            else:
                                status_counts["network_error"] += 1
                            if result.error and len(error_samples) < 5:
                                error_samples.append(f"{result.url} → {result.error}")
                    crawler._crawl_stats = {
                        "attempted": len(urls),
                        "ok": ok,
                        "failed": len(urls) - ok,
                        "status_counts": dict(status_counts),
                        "error_samples": error_samples,
                    }
                    return results

                asyncio.run(crawl_with_progress())

                # Enrich assets
                total, enriched = crawler.enrich_assets(workflow._assets)
                # Ground the page-type on what the page ACTUALLY emits: a real
                # product page carries Product schema; a category/collection page
                # carries ItemList. On flat Magento URLs (e.g. /pretend-play-toys.html)
                # the URL heuristic defaults to PRODUCT — so category listings get
                # wrongly treated as products (and told to add product reviews).
                # Reclassify from the crawled schema, which is the ground truth.
                try:
                    from src.models.page_asset import AssetType as _AT
                    reclassified = 0
                    for _asset in workflow._assets:
                        st = {str(s).lower() for s in (getattr(_asset, "schema_types", []) or [])}
                        if not st:
                            continue
                        is_list = "itemlist" in st
                        is_product = "product" in st
                        if _asset.asset_type == _AT.PRODUCT and is_list and not is_product:
                            _asset.asset_type = _AT.CATEGORY
                            reclassified += 1
                        elif _asset.asset_type == _AT.CATEGORY and is_product and not is_list:
                            _asset.asset_type = _AT.PRODUCT
                            reclassified += 1
                    if reclassified:
                        print(f"  Reclassified {reclassified} page(s) by their JSON-LD schema (Product vs ItemList)")
                except Exception as _e:
                    print(f"  Schema reclassification skipped: {_e}")
                stats = getattr(crawler, "_crawl_stats", {})
                stats["enriched"] = enriched
                job_state["message"] = f"Enriched {enriched}/{total} pages with crawl data"
                job_state["crawl_summary"] = stats
                print(f"  Crawl: {stats.get('ok', 0)}/{total} fetched OK, enriched {enriched}/{total}; "
                      f"failures by status: {stats.get('status_counts', {})}")
                # Persist a durable summary so the UI can explain a failed crawl
                # long after the transient job message is gone.
                try:
                    from datetime import datetime as _dt2
                    with open(DATA_PATH / "last_crawl.json", "w") as _cf:
                        json.dump({**stats, "total": total,
                                   "timestamp": _dt2.now().isoformat()}, _cf)
                except OSError:
                    pass
                if enriched == 0 and len(crawler._results) > 0:
                    sample_asset = workflow._assets[0].url.lower().rstrip('/') if workflow._assets else "(none)"
                    sample_result = list(crawler._results.keys())[0] if crawler._results else "(none)"
                    print(f"  URL mismatch? Asset: {sample_asset}")
                    print(f"                Result: {sample_result}")

            # Step 3: Run diagnostics
            job_state["message"] = "Running diagnostics..."
            if config.run_diagnostics:
                workflow.run_diagnostics()

            # Step 4: Build link graph
            job_state["message"] = "Building link graph..."
            workflow.build_link_graph()

            # Step 5: Run evaluations
            job_state["message"] = "Running evaluations..."
            workflow.evaluate_all()

            # Step 6: Save results
            job_state["message"] = "Saving results..."
            workflow.save_results_for_dashboard()

            # Save snapshot for growth tracking — STRIPPED to the per-page GSC
            # series (full copies with body_html were tens of MB each and
            # OOM-hung workers when trend consumers loaded them all).
            try:
                from datetime import datetime as _dt
                eval_file = DATA_PATH / "latest_evaluation.json"
                if eval_file.exists():
                    EVAL_HISTORY_PATH.mkdir(parents=True, exist_ok=True)
                    snapshot_name = _dt.now().strftime("%Y-%m-%d_%H%M%S") + ".json"
                    with open(eval_file) as _ef:
                        _snap = _strip_history_snapshot(json.load(_ef))
                    (EVAL_HISTORY_PATH / snapshot_name).write_text(json.dumps(_snap))
                    # Compact legacy FULL snapshots in place (same fields kept).
                    for _old in EVAL_HISTORY_PATH.glob("*.json"):
                        try:
                            if _old.stat().st_size > 1_000_000:
                                with open(_old) as _of:
                                    _s = _strip_history_snapshot(json.load(_of))
                                _old.write_text(json.dumps(_s))
                        except (json.JSONDecodeError, OSError):
                            continue
                    # Retention: keep only the newest N snapshot files.
                    _files = sorted(EVAL_HISTORY_PATH.glob("*.json"))
                    for _stale in _files[:-EVAL_HISTORY_MAX_FILES]:
                        try:
                            _stale.unlink()
                        except OSError:
                            pass
            except (json.JSONDecodeError, OSError):
                pass

            job_state["message"] = "Evaluation complete!"
            job_state["progress"] = job_state["total"]

        except Exception as e:
            tb = traceback.format_exc()
            job_state["error"] = f"{e}\n\nTraceback:\n{tb}"
            job_state["message"] = f"Error: {e}"
            print(f"Evaluation error: {e}\n{tb}")  # Also log to Flask console
        finally:
            from datetime import datetime as _dt
            job_state["finished_at"] = _dt.now().strftime("%b %d, %Y %I:%M %p")
            job_state["running"] = False

    # Run in background thread
    thread = threading.Thread(target=run_workflow)
    thread.start()

    return jsonify({
        "message": "Evaluation started",
        "status": "running",
        "crawl": run_crawl,
    })


@app.route("/api/ai/batch-estimate", methods=["POST"])
def api_ai_batch_estimate():
    """Estimate cost and page count for batch AI analysis without running it."""
    eval_path = DATA_PATH / "latest_evaluation.json"
    if not eval_path.exists():
        return jsonify({"error": "No evaluation data. Run evaluation first."}), 400

    with open(eval_path) as f:
        eval_data = json.load(f)

    results_list = eval_data.get("results", [])
    data = request.json or {}
    skip_analyzed = data.get("skip_analyzed", True)
    page_types = data.get("page_types", [])  # e.g. ["product", "category"]

    total_pages = len(results_list)
    actionable = [
        opp for opp in results_list
        if opp.get("recommended_action") not in ("NO_ACTION", "OBSERVE_ONLY", None)
    ]

    # Filter by page type if specified
    if page_types:
        actionable = [
            opp for opp in actionable
            if (opp.get("asset_type") or "other") in page_types
        ]

    already_analyzed = [opp for opp in actionable if opp.get("ai_revised_value")]
    to_analyze = [opp for opp in actionable if not opp.get("ai_revised_value")] if skip_analyzed else actionable

    # Cost estimate: use actual max_tokens from config for output,
    # and estimate input based on prompt content settings
    config = load_config()
    ai_config = config.get("ai", {})
    model = ai_config.get("model", "gpt-4o-mini")
    max_tokens = ai_config.get("max_tokens", 4500)
    max_queries = ai_config.get("max_queries_in_prompt", 0)

    # Per-million-token pricing
    cost_table = {
        "claude-fable-5": (10.0, 50.0),
        "claude-opus-4-8": (5.0, 25.0),
        "claude-opus-4-7": (5.0, 25.0),
        "claude-opus-4-6": (5.0, 25.0),
        "claude-sonnet-4-6": (3.0, 15.0),
        "claude-haiku-4-5": (1.0, 5.0),
        "gpt-4o": (2.50, 10.0),
        "gpt-4o-mini": (0.15, 0.60),
        "gpt-4.1": (2.0, 8.0),
        "gpt-4.1-mini": (0.40, 1.60),
    }
    input_price, output_price = cost_table.get(model, (3.0, 15.0))

    # Input estimate: ~4K base prompt + ~2K page metadata + ~150 per query
    est_input_tokens = 6000 + (max_queries * 150)
    # Output estimate: actual max_tokens cap (models rarely hit 100%, use 90%)
    est_output_tokens = int(max_tokens * 0.9)

    cost_per_page = (est_input_tokens * input_price + est_output_tokens * output_price) / 1_000_000
    total_cost = cost_per_page * len(to_analyze)

    # Build per-type breakdown for all actionable (before skip_analyzed filter)
    all_actionable = [
        opp for opp in results_list
        if opp.get("recommended_action") not in ("NO_ACTION", "OBSERVE_ONLY", None)
    ]
    type_counts = {}
    for opp in all_actionable:
        t = opp.get("asset_type") or "other"
        if t not in type_counts:
            type_counts[t] = {"total": 0, "analyzed": 0, "to_analyze": 0}
        type_counts[t]["total"] += 1
        if opp.get("ai_revised_value"):
            type_counts[t]["analyzed"] += 1
        else:
            type_counts[t]["to_analyze"] += 1

    return jsonify({
        "total_pages": total_pages,
        "actionable": len(actionable),
        "already_analyzed": len(already_analyzed),
        "to_analyze": len(to_analyze),
        "model": model,
        "cost_per_page": round(cost_per_page, 3),
        "estimated_cost": round(total_cost, 2),
        "type_counts": type_counts,
    })


@app.route("/api/ai/batch-analyze", methods=["POST"])
def api_ai_batch_analyze():
    """Run fetch + AI analysis on all opportunities sequentially."""
    global job_state

    if job_state["running"]:
        return jsonify({"error": "A job is already running", "status": "busy"}), 400

    # Load opportunities from evaluation data
    eval_path = DATA_PATH / "latest_evaluation.json"
    if not eval_path.exists():
        return jsonify({"error": "No evaluation data. Run evaluation first."}), 400

    with open(eval_path) as f:
        eval_data = json.load(f)

    results_list = eval_data.get("results", [])
    if not results_list:
        return jsonify({"error": "No opportunities found in evaluation data."}), 400

    data = request.json or {}
    skip_analyzed = data.get("skip_analyzed", True)
    page_types = data.get("page_types", [])  # e.g. ["product", "category"]
    selected_urls = set(data.get("urls", []))  # specific URLs to analyze

    # Set running state BEFORE starting the thread — single write to file
    job_state.update({
        "running": True,
        "type": "batch_ai",
        "error": None,
        "message": "Starting AI analysis...",
        "progress": 0,
        "total": 0,
    })

    def run_batch():
        import traceback
        try:

            # Re-read fresh data inside thread
            with open(eval_path) as f:
                fresh_data = json.load(f)
            opps = fresh_data.get("results", [])

            # Filter to opportunities worth analyzing (skip NO_ACTION only;
            # include OBSERVE_ONLY so they get AI estimates too)
            actionable = [
                opp for opp in opps
                if opp.get("recommended_action") not in ("NO_ACTION", None)
            ]

            skipped_active = 0
            if selected_urls:
                # EXPLICIT selection — honor it exactly. Do NOT apply the
                # active-task or already-analyzed skips: the user deliberately
                # chose these pages (e.g. to re-run AI on one already on the board).
                actionable = [
                    opp for opp in actionable
                    if opp.get("url", "") in selected_urls
                ]
            else:
                # Bulk run — skip URLs that already have an active task on the
                # board (don't re-analyze work already queued).
                ledger = ActionLedger()
                active_urls = set()
                for st in (ActionStatus.PROPOSED, ActionStatus.APPROVED,
                           ActionStatus.IMPLEMENTED, ActionStatus.MEASURED):
                    for act in ledger.get_actions_by_status(st):
                        active_urls.add(act.url)
                before_count = len(actionable)
                actionable = [
                    opp for opp in actionable
                    if opp.get("url", "") not in active_urls
                ]
                skipped_active = before_count - len(actionable)

                # Filter by page type if specified (bulk only)
                if page_types:
                    actionable = [
                        opp for opp in actionable
                        if (opp.get("asset_type") or "other") in page_types
                    ]

                # Optionally skip already-analyzed (bulk only)
                if skip_analyzed:
                    actionable = [
                        opp for opp in actionable
                        if not opp.get("ai_revised_value")
                    ]

            job_state["total"] = len(actionable)
            job_state["progress"] = 0

            if not actionable:
                job_state["message"] = "All actionable opportunities already analyzed."
                return

            analyzed = 0
            errors = 0

            for i, opp in enumerate(actionable):
                url = opp.get("url", "")
                short_url = url.replace("https://", "").replace("http://", "")
                if len(short_url) > 50:
                    short_url = short_url[:47] + "..."

                # Step 1: Fetch page metadata if missing
                pm = opp.get("page_metadata", {})
                if not pm.get("has_crawl_data"):
                    job_state["message"] = f"[{i+1}/{len(actionable)}] Fetching {short_url}..."
                    try:
                        with app.test_client() as client:
                            resp = client.post(
                                "/api/page-metadata",
                                json={"url": url},
                                content_type="application/json",
                            )
                            if resp.status_code == 200:
                                pm = resp.get_json()
                                opp["page_metadata"] = pm
                            else:
                                print(f"[AI-ERROR] batch fetch {short_url} HTTP {resp.status_code}: {resp.get_data(as_text=True)[:400]}", flush=True)
                    except Exception as e:
                        print(f"[AI-ERROR] batch fetch exception {short_url}: {e}", flush=True)
                        job_state["message"] = f"[{i+1}/{len(actionable)}] Fetch failed for {short_url}: {e}"
                        errors += 1
                        job_state["progress"] = i + 1
                        continue

                # Step 2: SERP data is ENHANCING context, not required. The
                # single-page AI path runs fine without it, so the batch must
                # too (Serper credits may be exhausted). Proceed either way.
                serp_summary = serp_client.get_serp_summary_for_opportunity(opp)
                if not serp_summary or not serp_summary.get("serp_results"):
                    print(f"[AI-INFO] batch {short_url}: no SERP data — analyzing without it", flush=True)

                # Step 3: Run AI analysis
                job_state["message"] = f"[{i+1}/{len(actionable)}] Analyzing {short_url}..."
                try:
                    with app.test_client() as client:
                        resp = client.post(
                            "/api/ai/recommend",
                            json={"url": url, "opportunity": opp, "force_analysis": True},
                            content_type="application/json",
                        )
                        if resp.status_code == 200:
                            ai_data = resp.get_json()
                            if ai_data.get("success"):
                                rv = ai_data.get("ai_revised_value")
                                analyzed += 1
                                if rv is not None:
                                    job_state["message"] = (
                                        f"[{i+1}/{len(actionable)}] {short_url} → "
                                        f"AI Est: ${rv:,.2f}"
                                    )
                            else:
                                err_msg = ai_data.get("error", "Unknown error")
                                print(f"[AI-ERROR] batch {short_url} success=false: {err_msg}", flush=True)
                                job_state["message"] = f"[{i+1}/{len(actionable)}] {short_url}: {err_msg}"
                                errors += 1
                        else:
                            print(f"[AI-ERROR] batch {short_url} HTTP {resp.status_code}: {resp.get_data(as_text=True)[:500]}", flush=True)
                            errors += 1
                except Exception as e:
                    print(f"[AI-ERROR] batch exception for {short_url}: {e}", flush=True)
                    job_state["message"] = f"[{i+1}/{len(actionable)}] AI failed for {short_url}: {e}"
                    errors += 1

                job_state["progress"] = i + 1

            # Compute AI total from persisted data
            with open(eval_path) as f:
                final_data = json.load(f)
            ai_total = sum(
                r.get("ai_revised_value", 0)
                for r in final_data.get("results", [])
                if r.get("ai_revised_value") is not None
            )
            ai_count = sum(
                1 for r in final_data.get("results", [])
                if r.get("ai_revised_value") is not None
            )

            summary = f"Batch complete: {analyzed} analyzed"
            if skipped_active:
                summary += f", {skipped_active} skipped (active tasks)"
            if errors:
                summary += f", {errors} errors"
            summary += f". AI Est. Total: ${ai_total:,.2f} ({ai_count} pages)"
            job_state["message"] = summary

        except Exception as e:
            tb = traceback.format_exc()
            job_state["error"] = f"{e}\n\nTraceback:\n{tb}"
            job_state["message"] = f"Error: {e}"
        finally:
            from datetime import datetime
            job_state["finished_at"] = datetime.now().strftime("%b %d, %Y %I:%M %p")
            job_state["running"] = False

    thread = threading.Thread(target=run_batch)
    thread.start()

    return jsonify({
        "message": "Batch AI analysis started",
        "status": "running",
    })


_ROBOTS_CACHE = {"rules": None}


def _robots_disallow_rules():
    """Fetch and cache the site's robots.txt Disallow path prefixes (best-effort).

    Returns a list of path prefixes to treat as non-content. Empty list on any
    failure — the analyzer's hardcoded Magento patterns still apply.
    """
    if _ROBOTS_CACHE["rules"] is not None:
        return _ROBOTS_CACHE["rules"]
    rules = []
    try:
        import httpx
        cfg = load_config()
        base = (cfg.get("business_context", {}).get("domain")
                or cfg.get("site_url") or "https://alphabet-trains.com")
        if not base.startswith("http"):
            base = "https://" + base
        resp = httpx.get(base.rstrip("/") + "/robots.txt", timeout=8,
                         follow_redirects=True)
        if resp.status_code == 200:
            for line in resp.text.splitlines():
                line = line.strip()
                if line.lower().startswith("disallow:"):
                    path = line.split(":", 1)[1].strip()
                    if path and path != "/":
                        rules.append(path)
    except Exception:
        rules = []
    _ROBOTS_CACHE["rules"] = rules
    return rules


@app.route("/api/playbook")
def api_playbook():
    """Growth Playbook — Brian Dean & Neil Patel method reports over the
    latest evaluation plus rolling history snapshots.

    section=all|striking|orphans|pruning|decay (default all).
    """
    from src.analysis import growth_playbook as gp

    section = (request.args.get("section") or "all").lower()
    eval_path = DATA_PATH / "latest_evaluation.json"
    if not eval_path.exists():
        return jsonify({"error": "No evaluation data. Run evaluation with crawl first."})
    try:
        with open(eval_path) as f:
            eval_data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return jsonify({"error": "Could not read evaluation data."})

    results = eval_data.get("results", [])
    out = {"timestamp": eval_data.get("timestamp", ""), "page_count": len(results)}

    # robots.txt Disallow prefixes — so system/utility pages the platform
    # blocks (Magento checkout/account/search, etc.) are never surfaced as
    # pruning/orphan candidates. Best-effort + cached; hardcoded Magento
    # patterns in the analyzer are the reliable fallback.
    disallow = _robots_disallow_rules()

    if section in ("all", "striking"):
        out["striking_distance"] = gp.find_striking_distance(results, system_disallow=disallow)
    if section in ("all", "orphans"):
        out["orphans_clusters"] = gp.find_orphans_and_clusters(results, system_disallow=disallow)
    if section in ("all", "pruning"):
        out["pruning"] = gp.find_pruning_candidates(results, system_disallow=disallow)
    if section in ("all", "geo"):
        geo_rows = []
        grade_counts = {}
        score_sum = 0
        scored = 0
        from src.analysis.growth_playbook import _is_system_page as _sys_page
        for r in results:
            pm = r.get("page_metadata", {})
            if not pm.get("has_crawl_data"):
                continue
            # System/utility pages (enable-cookies, admin, checkout…) are not
            # citable content — scoring them poisons the list AND the average.
            if _sys_page(r.get("url", ""), extra_disallow=disallow):
                continue
            sc = _compute_geo(r)
            if sc.get("limited"):
                continue
            scored += 1
            score_sum += sc.get("score", 0)
            grade_counts[sc.get("grade", "?")] = grade_counts.get(sc.get("grade", "?"), 0) + 1
            geo_rows.append({
                "url": r.get("url", ""),
                "asset_type": r.get("asset_type", "other"),
                "score": sc.get("score", 0),
                "grade": sc.get("grade", "—"),
                "gsc_impressions": r.get("gsc_impressions", 0) or 0,
                "verdict": sc.get("verdict", ""),
                "top_findings": [
                    {"label": f["label"], "fix": f["fix"], "dimension": f["dimension"]}
                    for f in sc.get("findings", [])[:3]
                ],
                "format_note": sc.get("format_note"),
            })
        # Worst first, but weight by demand so high-impression weak pages rank up.
        geo_rows.sort(key=lambda g: (g["score"], -g["gsc_impressions"]))
        out["geo"] = {
            "pages": geo_rows,
            "summary": {
                "scored": scored,
                "avg_score": round(score_sum / scored, 1) if scored else 0,
                "grade_counts": grade_counts,
            },
        }
    if section in ("all", "ctr"):
        from src.analysis.ctr_recovery import find_ctr_recovery
        config = load_config()
        ctr_out = find_ctr_recovery(results, system_disallow=disallow)
        # Monetize lost clicks with the site's measured biz params (per type).
        for row in ctr_out.get("rows", []):
            aov, cvr, margin, _ = _biz_params(config, row.get("asset_type"))
            row["lost_revenue"] = round(row["lost_clicks"] * cvr * aov * margin, 2)
        ctr_out["total_lost_revenue"] = round(
            sum(r.get("lost_revenue", 0) for r in ctr_out.get("rows", [])), 2)
        out["ctr_recovery"] = ctr_out
    if section in ("all", "cro"):
        from src.analysis.cro_leaks import find_cro_leaks
        _cfg = load_config()
        _aov, _cvr, _margin, _src = _biz_params(_cfg)
        # Only pass a config AOV as fallback (measured AOV is used inside when present).
        _fallback_aov = _aov if _src != "measured" else None
        out["cro_leaks"] = find_cro_leaks(results, system_disallow=disallow,
                                          fallback_aov=_fallback_aov,
                                          account_totals=eval_data.get("ga4_account"))
    if section in ("all", "reviews"):
        from src.analysis.reviews_engine import find_review_priorities
        out["reviews"] = find_review_priorities(results, system_disallow=disallow)
    if section in ("all", "brand"):
        from src.analysis.brand_merchant import brand_merchant_audit
        try:
            from src.data_sources.ai_visibility import default_brand_keywords
            brand_terms = default_brand_keywords()
        except Exception:
            brand_terms = ["alphabet trains", "alphabet-trains", "alphabettrains"]
        out["brand_merchant"] = brand_merchant_audit(results, brand_terms,
                                                     system_disallow=disallow)
    if section in ("all", "rich"):
        from src.analysis.rich_results import analyze_site_schema
        views = [_schema_page_view(r) for r in results]
        rr = analyze_site_schema(views)
        # Attach the last crawl's outcome so an empty audit can name the real
        # cause (timeouts / blocked / never crawled) instead of guessing.
        try:
            lc_path = DATA_PATH / "last_crawl.json"
            if lc_path.exists():
                with open(lc_path) as _lcf:
                    rr["last_crawl"] = json.load(_lcf)
        except (json.JSONDecodeError, OSError):
            pass
        out["rich_results"] = rr
    if section in ("all", "decay"):
        # Chronological STRIPPED history (oldest first) — never hold full
        # snapshots in memory here.
        snaps = _load_history_snapshots()
        # Ensure the current evaluation is represented as the latest point.
        if not snaps or snaps[-1].get("timestamp") != eval_data.get("timestamp"):
            snaps.append(_strip_history_snapshot(eval_data))
        out["decay"] = gp.find_content_decay(snaps, system_disallow=disallow)

    # Dedup keys of tasks ALREADY on the Task Board (proposed), so the Playbook
    # can gray out rows that have already been added — across page reloads and
    # sessions, not just the current one.
    existing_keys = []
    try:
        for a in ActionLedger().get_all_actions():
            if a.status.value not in ("proposed", "approved", "implemented"):
                continue
            rec = a.recommendation_json or {}
            k = rec.get("dedup_key")
            if not k:
                # Legacy fallback: reconstruct method|url|query from the summary.
                summ = rec.get("implementation_summary", "") or ""
                m = re.search(r"'([^']+)'", summ)
                if a.url and (a.recommendation_json or {}).get("source") == "playbook":
                    k = f"?|{a.url}|{m.group(1) if m else ''}"
            if k:
                existing_keys.append(k)
    except Exception:
        pass
    out["existing_task_keys"] = existing_keys

    return jsonify(out)


ACTION_PLAN_PATH = DATA_PATH / "action_plan.json"


def _now_date_iso():
    from datetime import date
    return date.today().isoformat()


def _load_action_plan_store():
    if not ACTION_PLAN_PATH.exists():
        return {"adopted": {}}
    try:
        with open(ACTION_PLAN_PATH) as f:
            d = json.load(f)
            d.setdefault("adopted", {})
            return d
    except (json.JSONDecodeError, OSError):
        return {"adopted": {}}


def _save_action_plan_store(store):
    try:
        with open(ACTION_PLAN_PATH, "w") as f:
            json.dump(store, f, indent=2)
    except OSError:
        pass


# ── Grow Sales: sales-first leaks + idiot-proof daily plan ──────────────────
SALES_PLAN_PATH = DATA_PATH / "sales_plan.json"


def _load_sales_plan():
    """Persisted daily-plan progress: {"fixed": {leak_id: true},
    "days": {"YYYY-MM-DD": {"done": [item_id,...]}}}."""
    if not SALES_PLAN_PATH.exists():
        return {"fixed": {}, "days": {}}
    try:
        with open(SALES_PLAN_PATH) as f:
            d = json.load(f)
        if not isinstance(d, dict):
            return {"fixed": {}, "days": {}}
        d.setdefault("fixed", {})
        d.setdefault("days", {})
        return d
    except (json.JSONDecodeError, OSError):
        return {"fixed": {}, "days": {}}


def _save_sales_plan(store):
    try:
        SALES_PLAN_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = SALES_PLAN_PATH.with_suffix(".tmp")
        with open(tmp, "w") as f:
            json.dump(store, f, indent=2)
        tmp.replace(SALES_PLAN_PATH)
    except OSError:
        pass


CHANNEL_FUNNEL_CACHE = DATA_PATH / "channel_funnel_cache.json"


def _grow_sales_channels(config):
    """Per-channel funnel (live GA4, cached per day) so Grow Sales can show where
    buyers actually come from without re-running the whole evaluation. None on any
    failure — the section just hides."""
    from datetime import date as _date
    today = _date.today().isoformat()
    if CHANNEL_FUNNEL_CACHE.exists():
        try:
            c = json.load(open(CHANNEL_FUNNEL_CACHE))
            if c.get("date") == today:
                return c.get("data")
        except (json.JSONDecodeError, OSError):
            pass
    from src.analysis.sales_engine import channel_breakdown
    ga4_cfg = (config.get("data_sources", {}) or {}).get("ga4", {}) or {}
    data = None
    try:
        ga4 = GA4Client(property_id=ga4_cfg.get("property_id", ""),
                        credentials_path=ga4_cfg.get("credentials_path") or None)
        data = channel_breakdown(ga4.get_funnel_by_channel(days=28))
    except Exception as e:
        print(f"grow-sales channels error: {e}")
    try:
        json.dump({"date": today, "data": data}, open(CHANNEL_FUNNEL_CACHE, "w"))
    except OSError:
        pass
    return data


def _grow_sales_fresh_funnel(config):
    """{funnel, start, end, days, ga4_buyers, magento_orders} for the clean GA4 window, cached per day.
    Read-only. Missing pieces are simply left out."""
    from datetime import date as _date, timedelta as _td
    cache = DATA_PATH / "grow_sales_funnel.json"
    today = _date.today().isoformat()
    try:
        c = json.loads(cache.read_text())
        if c.get("date") == today:
            return c.get("data") or {}
    except Exception:
        pass
    out = {}
    try:
        g = (config.get("data_sources", {}) or {}).get("ga4", {}) or {}
        ga4 = GA4Client(property_id=g.get("property_id", ""), credentials_path=g.get("credentials_path") or None)
        f = ga4.get_funnel_counts(days=28) or {}
        if f and ga4.last_window:
            st, en = ga4.last_window
            out = {"funnel": f, "start": st.isoformat(), "end": en.isoformat(), "days": (en - st).days + 1,
                   "ga4_buyers": int((f.get("purchase") or {}).get("users") or 0)}
            try:
                from src.data_sources.magento_client import MagentoClient
                r = MagentoClient().order_revenue(st.isoformat(), (en + _td(days=1)).isoformat())
                out["magento_orders"] = int(r.get("count") or 0)
                out["magento_revenue"] = round(float(r.get("revenue") or 0), 2)
            except Exception as e:
                out["magento_error"] = str(e)[:150]
    except Exception as e:
        out = {"error": str(e)[:150]}
    try:
        cache.write_text(json.dumps({"date": today, "data": out}))
    except OSError:
        pass
    return dict(out)


def _sellable_only(items):
    """Drop products that are switched off or out of stock in Magento (Dec 23 2026: the discontinued
    rug 4558 was still listed). Unknown products are kept."""
    try:
        from src.data_sources.magento_client import MagentoClient
        mc = MagentoClient()
        keep = []
        for it in items:
            url = (it.get("where") or [None])[0] or it.get("url")
            p = mc.find_product_by_url(url) if url else None
            if p and p.get("sku"):
                st = mc.get_stock([p["sku"]]).get(p["sku"]) or {}
                if st.get("in_stock") is False:
                    continue
            keep.append(it)
        return keep
    except Exception:
        return items


def _grow_sales_payload():
    """Assemble the full Grow Sales view from persisted data. Never fabricates:
    with no evaluation yet it returns readiness only so the page can say what to
    run/connect."""
    from datetime import date as _date
    from src.analysis.sales_engine import (build_sales_leaks, build_daily_plan,
                                           sales_readiness)
    eval_path = DATA_PATH / "latest_evaluation.json"
    eval_data = {}
    if eval_path.exists():
        try:
            with open(eval_path) as f:
                eval_data = json.load(f)
        except (json.JSONDecodeError, OSError):
            eval_data = {}
    reviews = _load_product_reviews()
    try:
        config = load_config()
    except Exception:
        config = {}
    # Dec 23 2026: the funnel is pulled fresh with a clean GA4 window (no data from before Dec 11, when the
    # cookie banner hid most visitors) and checked against Magento's real orders for the same days.
    ga4_check = _grow_sales_fresh_funnel(config)
    if ga4_check.get("funnel"):
        eval_data = dict(eval_data, ga4_funnel=ga4_check.pop("funnel"))
    bundle = build_sales_leaks(eval_data, config, reviews)
    bundle["b2b"] = _sellable_only(bundle.get("b2b") or [])
    state = _load_sales_plan()
    # Annotate which leaks the operator has marked fixed so the board can grey
    # them out and offer Undo (the daily plan already skips fixed leaks).
    fixed = state.get("fixed") or {}
    steps_done = state.get("steps_done") or {}
    for leak in bundle.get("leaks", []) + bundle.get("winners", []):
        leak["_fixed"] = bool(fixed.get(leak["id"]))
        done_n = 0
        for s in leak.get("steps", []):
            if isinstance(s, dict):
                s["done"] = bool(steps_done.get(s["id"]))
                done_n += 1 if s["done"] else 0
        leak["_steps_total"] = sum(1 for s in leak.get("steps", []) if isinstance(s, dict))
        leak["_steps_done"] = done_n
    plan = build_daily_plan(bundle, state, _date.today())
    readiness = sales_readiness(eval_data, reviews)
    return {
        "timestamp": eval_data.get("timestamp", ""),
        "has_evaluation": bool(eval_data.get("results")),
        "bundle": bundle,
        "plan": plan,
        "readiness": readiness,
        "channels": _grow_sales_channels(config),
        "ga4_check": ga4_check,
    }


@app.route("/api/grow-sales")
def api_grow_sales():
    """Sales leaks (ranked by $), proven winners, today's 3-step plan, and a
    'what this needs to work' checklist."""
    try:
        return jsonify(_grow_sales_payload())
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/grow-sales/done", methods=["POST"])
def api_grow_sales_done():
    """Mark a daily step done/undone, or toggle a leak as fixed.

    Body: {"item_id": "...", "done": true}  — today's checklist item
       or {"leak_id": "...", "fixed": true} — retire a leak so the next one
                                               surfaces as tomorrow's priority."""
    from datetime import date as _date
    data = request.get_json(silent=True) or {}
    store = _load_sales_plan()

    leak_id = data.get("leak_id")
    if leak_id is not None:
        if data.get("fixed"):
            store.setdefault("fixed", {})[leak_id] = True
        else:
            store.setdefault("fixed", {}).pop(leak_id, None)

    item_id = data.get("item_id")
    if item_id is not None:
        tkey = _date.today().isoformat()
        day = store.setdefault("days", {}).setdefault(tkey, {})
        done = day.setdefault("done", [])
        if data.get("done"):
            if item_id not in done:
                done.append(item_id)
        else:
            day["done"] = [d for d in done if d != item_id]

    # A single step ticked off ("I've already done this" / "doesn't apply") so it
    # stops being suggested. Persisted across days.
    step_id = data.get("step_id")
    if step_id is not None:
        sd = store.setdefault("steps_done", {})
        if data.get("done"):
            sd[step_id] = True
        else:
            sd.pop(step_id, None)

    _save_sales_plan(store)
    return jsonify(_grow_sales_payload())


LANDING_LEAKS_PATH = DATA_PATH / "landing_leaks_cache.json"
PAID_SEARCH_PATH = DATA_PATH / "paid_search_cache.json"


@app.route("/api/paid-search")
def api_paid_search():
    """Paid Search on real data (Dec 23 2026 rebuild): Google Ads API directly, Magento orders,
    Search Console. No GA4 (unusable Oct 26 - Dec 10 2026), no Sheet export (it no longer
    exists). READ-ONLY: suggests, changes nothing. Cached per day; ?refresh=1 forces a pull."""
    from datetime import date as _date, timedelta as _td
    from src.analysis import paid_live as pl
    config = load_config()
    today = _date.today()
    refresh = request.args.get("refresh") == "1"
    try:
        cached = json.loads(PAID_SEARCH_PATH.read_text())
        if cached.get("date") == today.isoformat() and cached.get("v") == 2 and not refresh:
            return jsonify(cached)
    except Exception:
        pass
    days = 30
    start, end = (today - _td(days=days)).isoformat(), (today - _td(days=1)).isoformat()
    report = {"v": 2, "date": today.isoformat(), "lookback_days": days, "window": [start, end], "errors": []}

    camps, terms = [], []
    try:
        from scripts.money_report import _ads_client
        c = _ads_client(config)
        svc = c._client.get_service("GoogleAdsService")
        for r in svc.search(customer_id=c.customer_id, query=f"""
                SELECT campaign.name, campaign.status, campaign.advertising_channel_type,
                       campaign_budget.amount_micros, metrics.cost_micros, metrics.clicks,
                       metrics.conversions, metrics.conversions_value
                FROM campaign WHERE segments.date BETWEEN '{start}' AND '{end}'"""):
            if not r.metrics.cost_micros and not r.metrics.clicks:
                continue
            camps.append({"campaign": r.campaign.name, "status": r.campaign.status.name,
                          "type": r.campaign.advertising_channel_type.name,
                          "budget": round(r.campaign_budget.amount_micros / 1e6, 2),
                          "cost": r.metrics.cost_micros / 1e6, "clicks": r.metrics.clicks,
                          "conversions": round(r.metrics.conversions, 1), "value": r.metrics.conversions_value})
        for r in svc.search(customer_id=c.customer_id, query=f"""
                SELECT search_term_view.search_term, campaign.name, metrics.cost_micros, metrics.clicks,
                       metrics.conversions
                FROM search_term_view WHERE segments.date BETWEEN '{start}' AND '{end}'"""):
            terms.append({"term": r.search_term_view.search_term, "campaign": r.campaign.name,
                          "cost": r.metrics.cost_micros / 1e6, "clicks": r.metrics.clicks,
                          "conversions": r.metrics.conversions})
    except Exception as e:
        report["errors"].append(f"Google Ads: {str(e)[:300]}")

    orders = {}
    try:
        from src.data_sources.magento_client import MagentoClient
        orders = MagentoClient().order_revenue(start, (today).isoformat())
    except Exception as e:
        report["errors"].append(f"Magento orders: {str(e)[:200]}")

    gsc_q, gsc_qp = {}, []
    try:
        g = (config.get("data_sources", {}) or {}).get("gsc", {}) or {}
        gsc = GSCClient(site_url=g.get("property_url", ""), credentials_path=g.get("credentials_path") or None)
        gsc_q = gsc.get_query_data(days=days)
        gsc_qp = gsc.get_query_page_rows(days=days)
    except Exception as e:
        report["errors"].append(f"Search Console: {str(e)[:200]}")

    report["campaigns"] = pl.campaign_table(camps)
    report["totals"] = pl.totals(report["campaigns"], orders)
    report["wasted_terms"] = pl.wasted_terms(terms)[:40]
    report["organic_overlap"] = pl.organic_overlap(terms, gsc_q)[:30]
    report["keyword_ideas"] = pl.keyword_ideas(gsc_qp, {t["term"].lower() for t in terms})
    report["search_terms_seen"] = len({t["term"] for t in terms})
    try:
        PAID_SEARCH_PATH.write_text(json.dumps(report, indent=1))
    except OSError:
        pass
    return jsonify(report)


def _site_base_url(config):
    """Best https://domain for turning GA4 landing paths into clickable URLs."""
    gsc = (config.get("data_sources", {}) or {}).get("gsc", {}) or {}
    prop = gsc.get("property_url", "") or ""
    if prop.startswith("sc-domain:"):
        return "https://" + prop.replace("sc-domain:", "").strip("/")
    if prop.startswith("http"):
        return prop.rstrip("/")
    return ""


@app.route("/api/grow-sales/landing-leaks")
def api_grow_sales_landing_leaks():
    """The pages leaking your traffic: visitors who land and never reach a product,
    ranked by wasted sessions, each with a fix matched to the page type. Live GA4
    pull, cached per day (pass ?refresh=1 to force a fresh pull)."""
    from datetime import date as _date
    from src.analysis.sales_engine import landing_leaks
    try:
        config = load_config()
    except Exception:
        config = {}
    today = _date.today().isoformat()
    refresh = request.args.get("refresh") == "1"

    cached = None
    if LANDING_LEAKS_PATH.exists():
        try:
            with open(LANDING_LEAKS_PATH) as f:
                cached = json.load(f)
        except (json.JSONDecodeError, OSError):
            cached = None
    if cached and cached.get("date") == today and not refresh:
        return jsonify(cached)

    ga4_cfg = (config.get("data_sources", {}) or {}).get("ga4", {}) or {}
    _lw_days = 28
    try:
        ga4 = GA4Client(property_id=ga4_cfg.get("property_id", ""),
                        credentials_path=ga4_cfg.get("credentials_path") or None)
        funnel = ga4.get_landing_page_funnel(days=28)
        if ga4.last_window:   # clean GA4 window may be shorter than 28 days (no data before Dec 11 2026)
            _lw_days = (ga4.last_window[1] - ga4.last_window[0]).days + 1
    except Exception as e:
        return jsonify({"error": str(e), "leaks": []}), 200
    if not funnel:
        return jsonify({"available": False,
                        "note": "Couldn't read landing-page data from GA4 (view_item events "
                                "may be needed, or GA4 isn't connected).",
                        "leaks": []})

    # Site-average economics, so each leaking page's wasted traffic can be shown as
    # an honest ceiling in orders + dollars/month and filtered by a materiality floor
    # (stop surfacing 40-click blog pages worth cents). Pulled from the last
    # evaluation's account totals; fall back to business_context.
    _eval = {}
    _eval_path0 = DATA_PATH / "latest_evaluation.json"
    if _eval_path0.exists():
        try:
            with open(_eval_path0) as f:
                _eval = json.load(f) or {}
        except (json.JSONDecodeError, OSError):
            _eval = {}
    _acct = _eval.get("ga4_account", {}) or {}
    _bc = config.get("business_context", {}) or {}
    _sess = float(_acct.get("sessions") or 0)
    _purch = float(_acct.get("purchases") or 0)
    site_rate = (_purch / _sess) if _sess > 0 else None
    aov = _acct.get("aov") or _bc.get("aov")
    margin = float((config.get("profit_model", {}) or {}).get("gross_margin_high", 0.30))
    floor = float((config.get("grow_sales", {}) or {}).get("materiality_floor_monthly", 50))
    leaks = landing_leaks(funnel, config, site_purchase_rate=site_rate,
                          aov=(float(aov) if aov else None), margin=margin,
                          window_days=_lw_days, min_monthly_value=floor)
    base = _site_base_url(config)

    # Read the top leaking pages and judge them the way a human would — does the
    # page ALREADY link to products? only to categories? no path to buy? — then
    # refine the recommendation per page instead of a generic "add links".
    from src.analysis.sales_engine import (classify_page_links, recommend_for_links,
                                           _page_link_paths, _url_path)
    eval_path = DATA_PATH / "latest_evaluation.json"
    results = []
    if eval_path.exists():
        try:
            with open(eval_path) as f:
                results = (json.load(f) or {}).get("results", []) or []
        except (json.JSONDecodeError, OSError):
            results = []
    product_urls = [r.get("url") for r in results
                    if (r.get("asset_type") or "").lower() == "product" and r.get("url")]
    category_urls = [r.get("url") for r in results
                     if (r.get("asset_type") or "").lower() == "category" and r.get("url")]
    if base:
        cat_path_set = {_url_path(u) for u in category_urls}
        for lk in leaks[:12]:   # cap page fetches; cached for the day
            try:
                html = _cb_fetch_page(base + lk["landing_page"])
            except Exception:
                html = None
            if not html:
                continue
            # classify_page_links strips header/nav/footer itself, so in-content
            # links to categories that are also in the menu are counted correctly.
            info = classify_page_links(html, product_urls, category_urls)
            lp = lk["landing_page"]
            # Storefront pages (home, category) are nothing BUT product links — the
            # link count is meaningless for them, and the fix is merchandising, not
            # "add links". Give them the right advice and hide the count.
            if lp in ("/", "") or _url_path(lp) in cat_path_set:
                kind_eff = "home" if lp in ("/", "") else "category"
                lk["recommendation"] = recommend_for_links(kind_eff, info)
                lk.pop("links", None)
                lk["actionable"] = True
                continue
            lk["links"] = info
            lk["recommendation"] = recommend_for_links(lk["kind"], info)
            # Actionable = there's a linking fix to make. A page that already links
            # to products in its content has no linking fix — it's just low-intent
            # traffic, so it drops out of the "fix these" list (into a footnote).
            lk["actionable"] = (info.get("product_links", 0) == 0)

    payload = {"available": True, "date": today, "base_url": base,
               "leaks": leaks, "floor": floor,
               "total_wasted": sum(l["wasted_sessions"] for l in leaks)}
    try:
        with open(LANDING_LEAKS_PATH, "w") as f:
            json.dump(payload, f, indent=2)
    except OSError:
        pass
    return jsonify(payload)


@app.route("/api/grow-sales/product-links", methods=["POST"])
def api_grow_sales_product_links():
    """For one leaking page, match the store's catalog and return a paste-ready
    'Shop these products' block to give its readers a path to buy. Products come
    from the evaluation; matched by topic, B2B/junk excluded. Empty matches ->
    honest 'no confident product match' (never links a random product)."""
    from src.analysis.sales_engine import product_links_for, product_shop_block
    data = request.get_json(silent=True) or {}
    page = {"landing_page": (data.get("landing_page") or "").strip(),
            "title": (data.get("title") or "").strip()}
    heading = (data.get("heading") or "Shop these products").strip()
    try:
        config = load_config()
    except Exception:
        config = {}
    eval_path = DATA_PATH / "latest_evaluation.json"
    results = []
    if eval_path.exists():
        try:
            with open(eval_path) as f:
                results = (json.load(f) or {}).get("results", []) or []
        except (json.JSONDecodeError, OSError):
            results = []
    matches = product_links_for(page, results, config)
    # Attach real product thumbnails from the sitemap's image entries (written to
    # sitemap_images.json by the sitemap import). Never fabricated — a product
    # with no sitemap image just renders as a name-only card.
    if matches:
        img_map_path = DATA_PATH / "sitemap_images.json"
        img_map = {}
        if img_map_path.exists():
            try:
                with open(img_map_path) as f:
                    img_map = json.load(f) or {}
            except (json.JSONDecodeError, OSError):
                img_map = {}
        if img_map:
            from src.analysis.sales_engine import _url_path
            by_path = {_url_path(k): v for k, v in img_map.items() if v}
            for m in matches:
                img = img_map.get(m["url"]) or by_path.get(_url_path(m["url"]))
                if img:
                    m["image"] = img
    return jsonify({
        "landing_page": page["landing_page"],
        "matches": matches,
        "html": product_shop_block(matches, heading) if matches else "",
        "note": "" if matches else ("No confident product match for this page's topic — "
                                    "add a link by hand to the products it should point to."),
    })


def _build_plan_inputs(results, eval_data, disallow):
    """Compute every subsystem's output for the unified Action Plan."""
    from src.analysis.ctr_recovery import find_ctr_recovery
    from src.analysis.cro_leaks import find_cro_leaks
    from src.analysis.reviews_engine import find_review_priorities
    from src.analysis.rich_results import analyze_site_schema
    from src.analysis.brand_merchant import brand_merchant_audit
    from src.analysis import growth_playbook as gp

    config = load_config()
    ctr = find_ctr_recovery(results, system_disallow=disallow)
    for row in ctr.get("rows", []):
        aov, cvr, margin, _ = _biz_params(config, row.get("asset_type"))
        row["lost_revenue"] = round(row["lost_clicks"] * cvr * aov * margin, 2)
    cro = find_cro_leaks(results, system_disallow=disallow)
    reviews = find_review_priorities(results, system_disallow=disallow)
    rich = analyze_site_schema([_schema_page_view(r) for r in results])
    try:
        from src.data_sources.ai_visibility import default_brand_keywords
        brand_terms = default_brand_keywords()
    except Exception:
        brand_terms = ["alphabet trains"]
    bm = brand_merchant_audit(results, brand_terms, system_disallow=disallow)
    striking = gp.find_striking_distance(results, system_disallow=disallow)
    # Decay needs history snapshots — STRIPPED and capped (loading every full
    # snapshot here is what OOM-hung the Do-This-Next workers).
    snaps = _load_history_snapshots()
    if not snaps or snaps[-1].get("timestamp") != eval_data.get("timestamp"):
        snaps.append(_strip_history_snapshot(eval_data))
    decay = gp.find_content_decay(snaps, system_disallow=disallow)
    orphans = gp.find_orphans_and_clusters(results, system_disallow=disallow)
    pruning = gp.find_pruning_candidates(results, system_disallow=disallow)
    # Content gaps — demand-driven (GSC/Ahrefs), grounded in real queries.
    try:
        from src.data_sources.content_manager import get_content_suggestions
        content = get_content_suggestions()
    except Exception:
        content = {"suggestions": []}
    # GEO citation readiness per crawled page (prefer the version computed at eval).
    geo_pages = []
    for r in results:
        pm = r.get("page_metadata", {}) or {}
        if not pm.get("has_crawl_data"):
            continue
        sc = r.get("geo_scorecard") or _compute_geo(r)
        if not sc or sc.get("limited"):
            continue
        geo_pages.append({
            "url": r.get("url", ""), "asset_type": r.get("asset_type", "other"),
            "score": sc.get("score", 0),
            "gsc_impressions": r.get("gsc_impressions", 0) or 0,
            "top_findings": [{"label": f.get("label"), "fix": f.get("fix"),
                              "dimension": f.get("dimension")}
                             for f in sc.get("findings", [])[:4]],
        })
    geo = {"pages": sorted(geo_pages, key=lambda g: (g["score"], -g["gsc_impressions"]))}
    return ctr, cro, reviews, rich, bm, striking, decay, orphans, pruning, content, geo


def _process_due_reviews(store, results, eval_timestamp=""):
    """Auto-check every adopted task whose review date has arrived: re-measure
    against the latest evaluation, record the result + a tweak, and reschedule or
    close. Returns the list of tasks reviewed this pass.

    A review is only meaningful if a FRESH evaluation ran after the task was
    adopted — otherwise we'd compare the baseline to itself. When the evaluation
    is stale, the task is marked not-yet-measurable and re-checked in a week."""
    from src.analysis.action_plan import evaluate_review, review_date_for
    from datetime import date, timedelta

    by_url = {_normalize_url(r.get("url", "")): r for r in results}
    # Site-wide clicks per query, for content tasks (a new article can rank on any URL).
    site_query_clicks = {}
    for r in results:
        for q in (r.get("top_queries") or []):
            qk = (q.get("query") or "").lower()
            if qk:
                site_query_clicks[qk] = site_query_clicks.get(qk, 0) + (q.get("clicks", 0) or 0)
    today = date.today().isoformat()
    eval_day = (eval_timestamp or "")[:10]
    reviewed = []
    for key, t in store.get("adopted", {}).items():
        if t.get("status") == "done":
            continue
        # Tasks we can't auto-measure (e.g. pruning) wait for the operator to
        # mark them done — never auto-reviewed.
        if t.get("auto_review") is False or (t.get("metric", {}) or {}).get("type") in ("manual", "none", None):
            continue
        rd = t.get("review_date")
        if not rd or rd > today:
            continue
        # Need a re-evaluation that post-dates when this task was adopted.
        if eval_day and eval_day <= (t.get("adopted_on", "") or ""):
            t["review_date"] = (date.today() + timedelta(days=7)).isoformat()
            entry = {"checked_on": today, "status": "not_measurable",
                     "detail": "No fresh evaluation since you started this — re-run an "
                               "evaluation (with crawl) so the tool can measure the change.",
                     "tweak": ""}
            t.setdefault("reviews", []).append(entry)
            reviewed.append({"key": key, "title": t.get("title"), **entry})
            continue
        metric = t.get("metric", {}) or {}
        mtype = metric.get("type")
        # Resolve the "current" reading for site-wide / stored metrics.
        if mtype == "query_clicks_any":
            result = {"_site_query_clicks": site_query_clicks.get((metric.get("query") or "").lower(), 0)}
        elif mtype == "geo_score":
            r = by_url.get(_normalize_url(t.get("url", "")))
            result = {"geo_score": (r.get("geo_scorecard", {}) or {}).get("score")} if r else None
        else:
            result = by_url.get(_normalize_url(t.get("url", "")))
        verdict = evaluate_review(metric, t.get("baseline", {}), result)
        entry = {"checked_on": today, **verdict}
        t.setdefault("reviews", []).append(entry)
        if verdict["status"] in ("improved", "done"):
            t["status"] = "done"
            _close_board_card_by_dedup(key)  # keep the board card in sync
        elif verdict["status"] == "not_measurable":
            # Re-check in a week once a fresh evaluation likely exists.
            from datetime import timedelta
            t["review_date"] = (date.today() + timedelta(days=7)).isoformat()
        else:
            # Didn't work / flat: surface the tweak and give it one more cycle.
            t["status"] = "needs_tweak"
            t["review_date"] = review_date_for(t.get("category", "ctr"))
        reviewed.append({"key": key, "title": t.get("title"), **entry})
    if reviewed:
        _save_action_plan_store(store)
    return reviewed


def _gather_strategy_signals(results, eval_data, disallow):
    """Aggregate the WHOLE picture (not atomic tasks) into a compact, number-rich
    summary a strategist can reason over: the funnel, the CTR gap, review coverage,
    schema gaps, top demand gaps, orphans, brand — with real figures."""
    (ctr, cro, reviews, rich, bm, striking, decay,
     orphans, pruning, content, geo) = _build_plan_inputs(results, eval_data, disallow)
    acct = eval_data.get("ga4_account") or {}
    biz = {"revenue_28d": acct.get("revenue"), "orders_28d": acct.get("purchases"),
           "sessions_28d": acct.get("sessions"), "add_to_carts_28d": acct.get("add_to_carts"),
           "aov": acct.get("aov")}
    # The conversion funnel — the single biggest measured-revenue lever when it
    # leaks. A large add-to-cart -> purchase drop means shoppers WANT to buy but
    # something (slow/broken checkout, friction, trust) stops them at the register.
    # This dwarfs any SEO schema/coverage gap, so surface it as a first-class signal.
    atc = acct.get("add_to_carts")
    orders = acct.get("purchases")
    aov = acct.get("aov")
    rev = acct.get("revenue")
    funnel = {"add_to_carts_28d": atc, "orders_28d": orders}
    if atc and orders is not None:
        abandon = 1 - (orders / atc)
        funnel["cart_abandonment_pct"] = round(100 * abandon, 1)
        # HONEST recoverable estimate. ~70% cart abandonment is NORMAL across
        # ecommerce and is NOT recoverable — most add-to-carts are browsing /
        # price-checks that never intended to buy. Only abandonment ABOVE that
        # baseline is plausibly fixable, and a checkout fix recovers only a
        # fraction of even that. So this is deliberately SMALL — never
        # abandoned_carts * AOV, which wildly overstates it (and can exceed the
        # store's entire revenue, which is impossible).
        NORMAL_ABANDON = 0.70
        RECOVER_FRACTION = 0.30
        excess = max(0.0, abandon - NORMAL_ABANDON)
        recoverable_orders = excess * atc * RECOVER_FRACTION
        if aov:
            est = recoverable_orders * aov
            # Sanity cap: a checkout fix cannot realistically add more than ~40%
            # of current revenue. If the estimate blows past that, the funnel data
            # is noisy (ad blockers / broken tags under-count orders) — trust the
            # smaller, sane number rather than a fantasy figure.
            if rev:
                est = min(est, 0.40 * rev)
            funnel["realistic_monthly_recoverable"] = round(est, 0)
        funnel["note"] = ("~70% abandonment is normal and unrecoverable; only the "
                          "excess above it is fixable, and only partly. Do NOT value "
                          "this as abandoned_carts * AOV. If checkout is genuinely "
                          "slow/broken it's still worth fixing, but the dollar figure "
                          "is modest and must never exceed a sane fraction of actual "
                          "revenue.")
    # The full-site click-yield picture + the winnable non-brand head-term plays —
    # the genuine ORGANIC growth lever the top-100 evaluation is structurally blind
    # to. This is what lets the brief name "rank the head cluster" over "fix checkout"
    # when that's the honest call.
    click_yield = {}
    try:
        from src.metrics.click_yield import load_click_yield
        cy = load_click_yield()
        if cy and cy.get("available"):
            tot = cy.get("totals", {})
            click_yield = {
                "sitewide_ctr_pct": tot.get("sitewide_ctr"),
                "pages_with_impressions": tot.get("pages_with_impressions"),
                "impressions": tot.get("impressions"),
                "clicks": tot.get("clicks"),
                "ranking_no_click_pages": cy.get("buckets", {}).get("ranking_no_click"),
                "winnable_top": [{"query": w.get("query"), "position": w.get("position"),
                                  "impressions": w.get("impressions"), "path": w.get("path"),
                                  "trend": w.get("trend"), "position_delta": w.get("position_delta")}
                                 for w in (cy.get("winnable") or [])[:8]],
                "declining_winnable_count": sum(
                    1 for w in (cy.get("winnable") or []) if w.get("trend") == "down"),
            }
    except Exception:
        click_yield = {}
    def top(rows, keys, n=3):
        return [{k: r.get(k) for k in keys} for r in (rows or [])[:n]]
    return {
        "business": biz,
        "funnel": funnel,
        "click_yield": click_yield,
        "ctr_recovery": {
            "total_lost_clicks": ctr.get("total_lost_clicks"),
            "total_lost_revenue": ctr.get("total_lost_revenue"),
            "pages_affected": ctr.get("pages_affected"),
            "top": top(ctr.get("rows"), ["query", "position", "lost_clicks", "asset_type"]),
        },
        "cro": {"mode": cro.get("mode"), "total_lost_revenue": cro.get("total_lost_revenue"),
                "pages_affected": cro.get("pages_affected"),
                "reason_unavailable": cro.get("reason_unavailable"),
                "top": top(cro.get("rows"), ["url", "page_cvr", "benchmark_cvr", "lost_revenue"])},
        "reviews": {"coverage_pct": reviews.get("coverage_pct"),
                    "missing_count": reviews.get("missing_count"),
                    "money_pages": reviews.get("money_pages"),
                    "top_sellers_missing": top(reviews.get("rows"), ["url", "revenue", "units_sold", "impressions"])},
        "schema": {"actionable": [{"type": g["type"], "count": g["count"],
                                    "template_hint": g.get("template_hint")}
                                   for g in (rich.get("gaps_actionable") or [])],
                   "blocked": [{"type": g["type"], "count": g["count"],
                                "blocker_reason": g.get("blocker")}
                               for g in (rich.get("gaps_blocked") or [])]},
        "content_gaps": top([s for s in (content.get("suggestions") or []) if s.get("is_content_gap")],
                            ["title", "impressions", "ahrefs_volume"], 5),
        "orphans": {"count": len((orphans or {}).get("orphans") or [])},
        "brand": {"weak_spots": (bm.get("brand") or {}).get("weak_spots"),
                  "recommendation": (bm.get("brand") or {}).get("recommendation")},
    }


@app.route("/api/action-plan/strategy")
def api_action_plan_strategy():
    """A genuine strategic brief: reads ALL the aggregate signals together and
    returns the single highest-leverage focus for the next 30 days — grounded in
    the store's real numbers, with concrete moves and what to skip. Cached per
    evaluation so it doesn't re-run the model on every page load."""
    eval_path = DATA_PATH / "latest_evaluation.json"
    if not eval_path.exists():
        return jsonify({"error": "No evaluation yet."})
    try:
        with open(eval_path) as f:
            eval_data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return jsonify({"error": "Could not read evaluation."})
    ts = eval_data.get("timestamp", "")
    cache_path = DATA_PATH / "strategy_brief.json"
    force = request.args.get("refresh") == "1"
    # Bump when the strategy PROMPT changes so an improved brief auto-regenerates on
    # the next load instead of serving a stale one keyed only on the eval timestamp
    # (which is why the checkout-fantasy hero survived a prompt fix). v2 = balanced
    # organic-vs-funnel weighting + claim discipline.
    STRATEGY_PROMPT_VERSION = "3"
    if not force and cache_path.exists():
        try:
            cached = json.load(open(cache_path))
            if (cached.get("timestamp") == ts
                    and cached.get("prompt_version") == STRATEGY_PROMPT_VERSION):
                return jsonify(cached)
        except (json.JSONDecodeError, OSError):
            pass

    # Cache miss: generating the brief gathers every signal AND calls the LLM
    # (allowed up to ~2 min) — far past gunicorn's request timeout, so doing it
    # on the request thread hung workers (WORKER TIMEOUT → SIGKILL → the HTML
    # error page the UI showed as "not valid JSON"). Generate in the background
    # and return pending; the UI re-polls until the cache is written.
    marker = DATA_PATH / ".strategy_inflight"
    try:
        inflight = (time.time() - marker.stat().st_mtime) < 600
    except OSError:
        inflight = False
    if inflight:
        return jsonify({"pending": True})

    try:
        marker.write_text(str(time.time()))
    except OSError:
        pass

    def _generate_strategy_brief():
        try:
            _run_strategy_generation(eval_data, ts, cache_path, STRATEGY_PROMPT_VERSION)
        except Exception as e:
            print(f"[Strategy] generation failed: {e}", flush=True)
        finally:
            try:
                marker.unlink()
            except OSError:
                pass

    threading.Thread(target=_generate_strategy_brief, daemon=True).start()
    return jsonify({"pending": True})


def _run_strategy_generation(eval_data, ts, cache_path, prompt_version):
    """The actual strategy-brief computation — runs OFF the request thread."""
    results = eval_data.get("results", [])
    signals = _gather_strategy_signals(results, eval_data, _robots_disallow_rules())
    config = load_config()
    system_message = (
        "You are a pragmatic senior ecommerce growth strategist advising a small "
        "but real brand (alphabet-trains.com — personalized name trains & Montessori "
        "toys for kids). You are handed the store's ACTUAL measured data. Your job: "
        "name the SINGLE highest-leverage focus for the next 30 days and the concrete "
        "moves to execute it. Be brutally specific and cite the real numbers you were "
        "given. NO generic advice, NO filler, NO listing everything.\n\n"
        "RANK BY DOLLARS/TRAFFIC AT STAKE, NOT BY PAGE COUNT, and do NOT reflexively "
        "crown any one channel. The number of pages that share a gap is NOT a measure "
        "of its importance. Weigh these candidates honestly against each other on the "
        "REAL numbers you were given, and pick whichever is genuinely biggest for THIS "
        "store right now:\n"
        "  • ORGANIC POSITION / CLICK-YIELD. Look at `click_yield`: this store gets a "
        "large impression volume but converts almost none to clicks, and has a set of "
        "`winnable_top` non-brand category pages ranking position 4-20 (real demand, "
        "no brand incumbent) that are one SERP-page from real traffic. Moving these "
        "into the top 5 — via internal links + a matching title — is usually the "
        "single biggest DURABLE lever for a store like this, and it needs no new "
        "backlinks. Take it seriously; it is often the right #1. CRITICAL: check "
        "`declining_winnable_count` and each winnable page's `trend`/`position_delta` "
        "— if pages are SLIPPING (trend 'down'), DEFENDING the money cluster before it "
        "falls off page 2 is more urgent than chasing a static gain, and the focus "
        "should say so explicitly and name the biggest droppers.\n"
        "  • THE CONVERSION FUNNEL. If `funnel` shows elevated cart abandonment, a "
        "checkout fix can help — BUT use ONLY funnel.realistic_monthly_recoverable as "
        "its value (it is deliberately small and sanity-capped). NEVER value it as "
        "abandoned_carts * AOV, and NEVER claim it exceeds a sane fraction of actual "
        "revenue. It is one candidate, not an automatic winner — for a small store the "
        "honest recoverable is often modest and the organic lever is bigger.\n"
        "  • MEASURED lost revenue — CTR recovery on pages that already rank and CRO "
        "on money pages below benchmark. Trust the real dollar figures. But IGNORE "
        "trivial ones and brand terms: a CTR 'fix' worth a few dollars a month, or on "
        "the store's own brand name (alphabet train/s), is NOT a strategic focus.\n"
        "  FAR BELOW THAT: reviews and schema coverage. Reviews are a MODEST trust "
        "nudge, NOT a growth engine — never crown 'collect reviews' as #1. Schema "
        "'gaps' come from an HTML-only crawl that can't see JS-injected schema, so "
        "counts are unreliable — never headline schema.\n"
        "CLAIM DISCIPLINE: every dollar/traffic figure must trace to a number you were "
        "given. No figure may exceed the store's actual 28-day revenue. If you cite a "
        "recoverable amount, prefer a conservative range and say it assumes good "
        "execution. Honesty over hype — this operator has explicitly rejected fantasy "
        "math before.\n\n"
        "ON CONTENT — be precise, never dismissive. Content DRIVES TRAFFIC and "
        "builds brand/topical authority even when a given article doesn't directly "
        "convert; that value is real but shows up long-term, not in 28-day revenue. "
        "Distinguish two very different things and NEVER lump them: (a) HARVESTING "
        "existing content — optimizing titles/links on pages you already have — is "
        "cheap and usually worth doing; (b) WRITING NEW articles from scratch is the "
        "slow, expensive play (many hours each, 6–12 weeks to rank). If you tell the "
        "operator to hold off, say specifically 'defer starting NEW articles this "
        "month while a faster/cheaper lever exists' and acknowledge content's traffic "
        "value — do NOT say or imply 'content is a waste' or 'skip content'. \n"
        "CRITICAL: do NOT invent technical root causes that aren't in the data. When "
        "a schema type is 'blocked', its blocker_reason IS the cause. Return ONLY JSON."
    )
    user_prompt = f"""STORE DATA (28-day, real measured figures):
{json.dumps(signals, indent=2, default=str)}

TASK
Decide the ONE focus for the next 30 days that will move revenue/traffic the most
for THIS store, given these numbers. Ground every claim in the figures above.
Weigh the candidates honestly against each other — the ORGANIC click-yield / winnable
head-term plays (`click_yield`), the checkout funnel (valued ONLY at
funnel.realistic_monthly_recoverable), and measured CTR/CRO lost revenue — and pick
whichever is genuinely biggest for a store THIS size. Do not reflexively crown
checkout; for a small store the durable organic lever is often the bigger play.
Never headline reviews or schema. Keep every figure within the store's real revenue.

Return JSON exactly:
{{
  "focus": "one punchy line naming the #1 focus",
  "why": "2-3 sentences citing the store's actual numbers that make this the priority",
  "moves": ["concrete move 1 (specific, doable this month)", "move 2", "move 3"],
  "skip": "the tempting-but-low-value things to NOT spend time on right now, and why",
  "expected_impact": "a grounded, honest estimate tied to their numbers"
}}"""
    result, err = _llm_json(system_message, user_prompt, config, max_tokens=1800)
    if err or not isinstance(result, dict):
        print(f"[Strategy] LLM error: {err or 'no dict result'}", flush=True)
        return
    out = {"timestamp": ts, "generated_at": _now_date_iso(),
           "prompt_version": prompt_version, **result}
    try:
        with open(cache_path, "w") as f:
            json.dump(out, f, indent=2)
    except OSError:
        pass


@app.route("/api/click-yield")
def api_click_yield():
    """Serve the cached click-yield analysis (full GSC page set). If none exists
    yet, tell the UI to trigger a refresh."""
    from src.metrics.click_yield import load_click_yield
    cy = load_click_yield()
    if not cy:
        return jsonify({"available": False, "needs_refresh": True, "job": _cy_job,
                        "message": "No click-yield analysis yet — click Refresh to build it."})
    # Hydrate tracked state so the page reflects reality on LOAD, not only after
    # a click: a winnable page already adopted (and/or with a live board card)
    # must show "✓ Tracked", never a fresh "+ Track & monitor" (the
    # alphabet-themed-carpets confusion — tracked in fact, untracked on screen).
    try:
        adopted = _load_action_plan_store().get("adopted", {})
        open_by_key = {}
        for a in ActionLedger().get_all_actions():
            if a.status.value in ("closed", "measured"):
                continue
            k = (a.recommendation_json or {}).get("dedup_key")
            if k:
                open_by_key[k] = a.status.value
        for w in cy.get("winnable", []):
            key = f"plan:winnable|{w.get('url')}|{w.get('query')}"
            entry = adopted.get(key)
            w["tracked"] = bool(entry) or key in open_by_key
            w["board_status"] = open_by_key.get(key)
            if entry:
                w["review_date"] = entry.get("review_date")
    except Exception as e:
        print(f"[ClickYield] tracked-state hydration failed: {e}", flush=True)
    cy["job"] = _cy_job
    return jsonify(cy)


_cy_job = SharedJob("click_yield", lambda: DATA_PATH / "jobs")


def _cy_refresh_job(days):
    from src.metrics.click_yield import compute_click_yield, save_click_yield
    try:
        def _prog(i, total):
            _cy_job["phase"] = f"enriching winnable page {i} of {total}"
        _cy_job["phase"] = "pulling full GSC page set…"
        cy = compute_click_yield(load_config(), days=days, progress=_prog)
        if cy.get("available"):
            save_click_yield(cy)
            _cy_job["note"] = f"{len(cy.get('winnable', []))} winnable pages found."
        else:
            _cy_job["note"] = "No data (GSC not configured?)."
    except Exception as e:
        _cy_job["note"] = f"Refresh failed: {type(e).__name__}: {e}"
    finally:
        _cy_job["running"] = False
        _cy_job["phase"] = ""


@app.route("/api/click-yield/refresh", methods=["POST"])
def api_click_yield_refresh():
    """Recompute click-yield from live GSC (full page set) in the BACKGROUND —
    it enriches many winnable pages (title fetch + a Serper sample), so a large
    list would freeze a synchronous request."""
    if _cy_job["running"]:
        return jsonify({"error": "A refresh is already running."}), 400
    days = int((request.get_json(silent=True) or {}).get("days", 90))
    _cy_job.update({"running": True, "phase": "starting…", "note": ""})
    threading.Thread(target=_cy_refresh_job, args=(days,), daemon=True).start()
    return jsonify({"success": True})


@app.route("/api/click-yield/apply", methods=["POST"])
def api_click_yield_apply():
    """One-click apply a winnable page's title + meta rewrite to Magento, via the
    SAME guarded path the SEO Loop uses (meta-only, store-view scoped, verified,
    self-reverting, and recorded as a revertable experiment). Human-triggered
    per page, so the unattended weekly cap doesn't gate it."""
    from src.analysis import seo_loop as sl
    from src.data_sources.magento_client import MagentoClient
    b = request.get_json(silent=True) or {}
    url, query = b.get("url", ""), b.get("query", "")
    asset_type = b.get("asset_type", "")
    if not url:
        return jsonify({"error": "url required"}), 400
    mc = MagentoClient()
    if not mc.configured:
        return jsonify({"error": "Magento isn't connected (MAGENTO_BASE_URL / MAGENTO_TOKEN not set)."}), 400
    entity = mc.resolve_url(url, asset_type=asset_type)
    if not entity:
        try:
            diag = mc.resolve_diag(url)
        except Exception:
            diag = "no unique product/category match"
        return jsonify({"error": f"Couldn't resolve this page in Magento — {diag}"}), 400
    if entity.get("entity_type") == "product" and (entity.get("options_count") or 0) > 0:
        return jsonify({"error": "This product has customizable options — this store's "
                        "Magento build can't REST-save those. Apply the title/meta by hand "
                        "in admin."}), 400
    config = load_config()
    c = {"url": url, "query": query, "asset_type": asset_type,
         "impressions": b.get("impressions"), "position": b.get("position"),
         "ctr": b.get("ctr", 0), "reason": "Applied from Click Yield"}
    rewrite, err = _loop_generate_rewrite(c, entity, config)
    if err or not rewrite or not rewrite.get("meta_title"):
        return jsonify({"error": f"Rewrite generation failed: {err or 'empty result'}"}), 500
    try:
        baseline = {"page": _loop_page_metrics(url), "site": _loop_site_totals(),
                    "captured_at": datetime.now().isoformat(timespec="seconds")}
    except Exception:
        baseline = {"page": {}, "site": {}, "captured_at": datetime.now().isoformat(timespec="seconds")}
    state = sl.load_state()
    exp = sl.new_experiment(c, entity, rewrite, "Click Yield manual apply", baseline)
    state["experiments"].append(exp)
    sl.save_state(state)
    res = _loop_apply(exp["id"], enforce_caps=False)   # write + verify + self-revert
    if res.get("success"):
        e = res["experiment"]
        return jsonify({"success": True, "exp_id": e["id"],
                        "applied": {"meta_title": e["after"]["meta_title"],
                                    "meta_description": e["after"]["meta_description"]}})
    return jsonify({"error": res.get("error", "Apply failed")}), 400


def _winnable_plan_input():
    """Winnable pages from the cached click-yield analysis (full GSC set). Empty
    if not computed yet — the plan degrades gracefully. Never raises."""
    try:
        from src.metrics.click_yield import load_click_yield, winnable_plan_input
        return winnable_plan_input(load_click_yield())
    except Exception:
        return []


def _links_plan_info():
    """Tier-1/2 link prospects still awaiting outreach — feeds the plan's
    'send your prepared outreach' task. None when there's nothing actionable."""
    try:
        from src.analysis.link_prospects import load_link_prospects, load_statuses
        lp = load_link_prospects() or {}
        st = load_statuses()
        t12 = [p for p in lp.get("prospects", [])
               if (p.get("tier") or 0) in (1, 2)
               and st.get((p.get("domain") or "").lower(), {}).get("status")
               not in ("skipped", "won", "contacted")]
        if not t12:
            return None
        return {"tier12": len(t12),
                "drafted": sum(1 for p in t12 if p.get("draft"))}
    except Exception:
        return None


@app.route("/api/action-plan")
def api_action_plan():
    """The unified 'do this next' plan: every recommendation across the tool,
    ranked, with exact steps, benefit, expected value, effort, time-to-impact, and
    adoption/auto-review state. Processes any due auto-reviews on load."""
    from src.analysis.action_plan import build_action_plan
    eval_path = DATA_PATH / "latest_evaluation.json"
    if not eval_path.exists():
        return jsonify({"error": "No evaluation yet. Run one (with crawl) first."})
    try:
        with open(eval_path) as f:
            eval_data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return jsonify({"error": "Could not read evaluation."})
    results = eval_data.get("results", [])
    disallow = _robots_disallow_rules()

    store = _load_action_plan_store()
    reviewed = _process_due_reviews(store, results, eval_data.get("timestamp", ""))

    (ctr, cro, reviews, rich, bm, striking, decay,
     orphans, pruning, content, geo) = _build_plan_inputs(results, eval_data, disallow)
    # The Topic Map interlink plan feeds Start Here as first-class tasks.
    try:
        from src.analysis.topical_authority import build_interlink_plan
        _families = load_config().get("business_context", {}).get("product_families", []) or []
        _interlinks = build_interlink_plan(results, _families) if _families else None
        if _interlinks:
            _interlinks = _drop_moved_targets(_subtract_applied_interlinks(_interlinks))  # + drop moved pages
            _interlinks = _vet_interlink_plan(_interlinks)           # AI relevance + clean anchors
    except Exception:
        _interlinks = None
    plan = build_action_plan(ctr=ctr, cro=cro, reviews=reviews, rich=rich,
                             brand_merchant=bm, striking=striking, decay=decay,
                             content=content, orphans=orphans, pruning=pruning, geo=geo,
                             winnable=_winnable_plan_input(),
                             links_info=_links_plan_info(), results=results,
                             interlinks=_interlinks)

    adopted = store.get("adopted", {})
    for t in plan:
        a = adopted.get(t["dedup_key"])
        if a:
            t["adopted"] = True
            t["status"] = a.get("status", "todo")
            t["review_date"] = a.get("review_date")
            t["reviews"] = a.get("reviews", [])
        else:
            t["adopted"] = False
        # Tag the two things this store's data says are NOT the lever, so they
        # stop presenting as equals to the ranking/CRO work that is. They stay on
        # the list (the operator may still want them) — just honestly labelled.
        cat = (t.get("category") or "").lower()
        at = (t.get("asset_type") or "").lower()
        if cat == "links":
            t["deprioritized"] = True
            t["deprioritized_reason"] = ("Generic link-building — a year of it didn't move your "
                "sales. Earn links as a side effect of great product pages; don't pay a vendor for them.")
        elif cat == "content" and at not in ("product", "category"):
            t["deprioritized"] = True
            t["deprioritized_reason"] = ("Informational content brings browsers, not buyers. Rank your "
                "product & category pages for buyer keywords instead.")

    # Adopted tasks that dropped off the fresh plan (e.g. the leak is now fixed) —
    # keep showing them with their review history so the loop is visible.
    plan_keys = {t["dedup_key"] for t in plan}
    extra = []
    for key, a in adopted.items():
        if key not in plan_keys:
            extra.append({**a, "adopted": True, "off_plan": True})

    return jsonify({
        "timestamp": eval_data.get("timestamp", ""),
        "plan": plan,
        "adopted_extra": extra,
        "reviewed_now": reviewed,
        "data_status": _plan_data_status(results, eval_data),
    })


def _plan_data_status(results, eval_data):
    """What data is feeding the plan — so the page can tell the operator what to
    run/refresh instead of them guessing why something's missing."""
    from datetime import datetime
    total = len(results)
    crawled = sum(1 for r in results if (r.get("page_metadata", {}) or {}).get("has_crawl_data"))
    has_gsc = any((r.get("gsc_impressions", 0) or 0) > 0 for r in results)
    has_ga4 = any((r.get("ga4_sessions", 0) or 0) > 0 for r in results)
    ahrefs = 0
    try:
        from src.data_sources.ai_visibility import _main_config  # noqa
    except Exception:
        pass
    try:
        kw_path = DATA_PATH / "keyword_queue.json"
        if kw_path.exists():
            with open(kw_path) as f:
                ahrefs = len(json.load(f).get("keywords", []))
    except Exception:
        ahrefs = 0
    age_days = None
    ts = eval_data.get("timestamp", "")
    try:
        age_days = (datetime.now() - datetime.fromisoformat(ts.replace("Z", ""))).days
    except Exception:
        age_days = None

    tips = []
    if crawled == 0:
        tips.append(("critical", "No pages have crawl data — click Run with Crawl. "
                     "Most tasks (titles, schema, content, orphans, GEO, reviews) need it."))
    elif crawled < total * 0.5:
        tips.append(("warn", f"Only {crawled} of {total} pages are crawled — Run with Crawl "
                     "to cover more of your site."))
    if age_days is not None and age_days > 10:
        tips.append(("warn", f"Your last evaluation is {age_days} days old — re-run it "
                     "(with crawl) so recommendations are current and past tasks can be re-measured."))
    if not has_ga4:
        tips.append(("warn", "No GA4 data detected — CRO leaks and revenue-based ranking "
                     "won't appear. Connect GA4 in Admin."))
    if ahrefs == 0:
        tips.append(("info", "No Ahrefs keywords imported — content-gap coverage is limited to "
                     "your existing GSC queries. Import a keyword list (Growth → AI Visibility) to widen it."))
    return {
        "total_pages": total, "crawled_pages": crawled,
        "has_gsc": has_gsc, "has_ga4": has_ga4, "ahrefs_keywords": ahrefs,
        "eval_age_days": age_days, "tips": tips,
    }


@app.route("/api/action-plan/deliverable", methods=["POST"])
def api_action_plan_deliverable():
    """Generate the copy-paste-ready artifact for a task — the actual new title +
    meta, FAQ block, article outline, review-request copy, or internal-link HTML —
    grounded in the real page. Returns {blocks:[{label,text}]}. Categories whose
    deliverable is already inline (schema/merchant JSON-LD) don't need this."""
    t = request.json or {}
    cat = (t.get("category") or "").lower()
    url = t.get("url", "")
    query = (t.get("metric", {}) or {}).get("query", "") or t.get("query", "")
    config = load_config()

    match = _find_eval_result(url) if url else None
    pm = (match or {}).get("page_metadata", {}) if match else {}
    ctx = (f"url: {url}\n" if url else "") + \
          (f"current title: {pm.get('title','')}\n" if pm.get("title") else "") + \
          (f"current meta: {pm.get('meta_description','')}\n" if pm.get("meta_description") else "") + \
          (f"page topic: {(pm.get('content_preview','') or '')[:400]}\n" if pm.get("content_preview") else "")

    # GEO block is page-type aware: a "Last updated" date is natural on a blog/
    # article/guide but unnatural (and mildly misleading) on a commerce category/
    # product page — so only content pages get the date instruction.
    _geo_asset = (t.get("asset_type") or "other").lower()
    _geo_is_content = _geo_asset in ("blog", "article", "guide")
    _geo_date_rule = ("Start the block with a '<p style=\"color:#888;font-size:0.9em;\">Last "
                      "updated: <current month and year></p>' line."
                      if _geo_is_content else
                      "Do NOT add a 'Last updated' date — this is a commerce page, where a "
                      "stamped date is unnatural; instead weave the current year into the lead "
                      "sentence naturally only if it fits.")

    # If the current title already contains (nearly all of) the query, don't hand
    # back near-duplicate title options — the real lever is the meta description.
    def _title_targets(title, q):
        qw = [w for w in re.split(r"\W+", (q or "").lower()) if len(w) > 2]
        if not title or not qw:
            return False
        tl = title.lower()
        return sum(1 for w in qw if w in tl) >= max(1, len(qw) - 1)

    _ctr_title_ok = cat == "ctr" and _title_targets(pm.get("title", ""), query)
    _ctr_prompt = (
        (f"{ctx}\nThe title already targets “{query}” well — do NOT rewrite the title. "
         f"Write ONLY 3 meta descriptions (<=155 chars each) that promise the concrete "
         f"value (selection, personalization, price range, shipping) and end with a nudge "
         f"to click. JSON: {{\"blocks\":[{{\"label\":\"Meta description option 1\",\"text\":\"...\"}},...]}}")
        if _ctr_title_ok else
        (f"{ctx}\nThe page ranks for “{query}” but is under-clicked. Write 3 titles "
         f"(<=60 chars, containing the searcher's words) and 2 meta descriptions "
         f"(<=155 chars). JSON: {{\"blocks\":[{{\"label\":\"Title option 1\",\"text\":\"...\"}},...]}}"))

    PROMPTS = {
        "ctr": ("You write SERP titles/metas that earn the click without clickbait.",
                _ctr_prompt),
        "content": ("You are an ecommerce content strategist and SEO writer.",
                f"{ctx}\nWrite a ready-to-use brief for an article targeting “{query}”: an "
                f"H1 title (put a NUMBER if it's a best/top listicle), a 1-paragraph intro "
                f"that answers the query directly (quotable), and 6-8 H2 section headings. "
                f"JSON: {{\"blocks\":[{{\"label\":\"Title\",\"text\":\"...\"}},{{\"label\":\"Intro\",\"text\":\"...\"}},{{\"label\":\"Outline\",\"text\":\"H2 ...\\nH2 ...\"}}]}}"),
        "geo": ("You are a GEO (generative-engine-optimization) strategist. You output "
                "paste-ready HTML that makes a page citable by AI answer engines: a direct "
                "quotable answer, concrete evidence with a credible source, a scannable list, "
                "and an FAQ with FAQPage schema. Ground everything in the page's real topic; "
                "invent no product names, prices, or fake statistics.",
                f"{ctx}\nProduce ONE paste-ready HTML GEO block for this page, containing IN ORDER: "
                f"(1) a 1-2 sentence LEAD ANSWER that directly, quotably answers what this page "
                f"is about; (2) an <h2> then a <ul> of 3-4 bullets on what to look for / why it "
                f"matters, each with a CONCRETE fact (age range, material, a safety standard such "
                f"as ASTM F963, or a sourced stat e.g. 'according to the CDC' / 'NAEYC') — real, "
                f"not invented; (3) '<h2>Frequently Asked Questions</h2>' with 3-4 <h3> questions "
                f"real shoppers ask, each followed by a factual 2-3 sentence <p> answer (no "
                f"fabricated numbers); (4) a <script type=\"application/ld+json\"> FAQPage block "
                f"matching those exact Q&As. {_geo_date_rule} "
                f"JSON: {{\"blocks\":[{{\"label\":\"Paste-ready GEO block — add near the bottom of the page\",\"text\":\"<full HTML here>\"}}]}}"),
        "reviews": ("You write concise post-purchase review-request messages.",
                f"{ctx}\nWrite a short post-purchase review-request email (subject + body) "
                f"and a 1-line SMS, asking buyers of this product to leave a review. Warm, "
                f"brief, no incentive that violates guidelines. JSON: "
                f"{{\"blocks\":[{{\"label\":\"Email subject\",\"text\":\"...\"}},{{\"label\":\"Email body\",\"text\":\"...\"}},{{\"label\":\"SMS\",\"text\":\"...\"}}]}}"),
        "brand": ("You write SERP titles that make a brand own its own name.",
                f"{ctx}\nThis page should own the brand query “{query}”. Write a title and "
                f"meta that clearly claim the brand term. JSON: "
                f"{{\"blocks\":[{{\"label\":\"Title\",\"text\":\"...\"}},{{\"label\":\"Meta\",\"text\":\"...\"}}]}}"),
        "striking": ("You are an on-page SEO editor.",
                f"{ctx}\nThe page ranks just off page 1 for “{query}”. Give the exact on-page "
                f"changes: a revised title/H1 containing the query, and 2 sentences to add "
                f"that naturally use the query and its variants. JSON: "
                f"{{\"blocks\":[{{\"label\":\"Revised title/H1\",\"text\":\"...\"}},{{\"label\":\"Add this copy\",\"text\":\"...\"}}]}}"),
    }
    if cat not in PROMPTS:
        return jsonify({"blocks": [], "note": "This task's deliverable is already in "
                        "the steps above (copy the markup/instructions)."})
    system_message, user_prompt = PROMPTS[cat]
    system_message += _NO_FABRICATION_RULE + " Return ONLY valid JSON."
    if url and not pm.get("has_crawl_data") and cat in ("ctr", "brand", "striking"):
        return jsonify({"blocks": [], "note": "Crawl this page first (Run with Crawl) so "
                        "the rewrite is grounded in the real title."})
    result, err = _llm_json(system_message, user_prompt, config, max_tokens=1200)
    if err:
        return jsonify({"error": err}), 502
    return jsonify(result if isinstance(result, dict) else {"blocks": []})


def _mirror_task_to_board(task):
    """Create the Task Board card for an adopted task, if one doesn't already exist.
    Returns (created: bool, error: str|None) and never raises — so a failure here is
    reportable instead of silently leaving a task 'tracked' but absent from the board
    (the exact bug on alphabet-themed-carpets)."""
    try:
        data = {
            "url": task.get("url", ""), "asset_type": task.get("asset_type", "other"),
            "action": "OBSERVE_ONLY", "primary_constraint": f"Action Plan · {task.get('category','')}",
            "expected_value": task.get("expected_value", 0), "confidence": 0.6, "risk_level": "low",
            "source": "action_plan", "dedup_key": task.get("dedup_key"),
            "implementation_summary": task.get("title", ""),
            "implementation_steps": (task.get("steps", []) or []) + [
                f"Benefit: {task.get('benefit','')}",
                f"Typically shows results in {task.get('time_to_impact_label','')} — "
                f"the tool will auto-check on {task.get('review_date','')}."],
        }
        if _find_duplicate_proposed(data):
            return (False, None)  # already on the board — nothing to do
        _persist_action(data, status=ActionStatus.APPROVED)
        return (True, None)
    except Exception as e:
        return (False, f"{type(e).__name__}: {e}")


def _adopt_task(task):
    """Persist a plan task with a review date + baseline so the tool can auto-check
    whether it worked, and mirror it onto the Task Board. Shared by the Do This Next
    adopt endpoint and the Click Yield 'track' button. Returns the review date."""
    from src.analysis.action_plan import review_date_for
    key = task.get("dedup_key")
    store = _load_action_plan_store()
    task["adopted_on"] = _now_date_iso()
    task["review_date"] = review_date_for(task.get("category", "ctr"))
    task["status"] = "todo"
    task.setdefault("reviews", [])
    store["adopted"][key] = task
    _save_action_plan_store(store)
    _mirror_task_to_board(task)
    return task["review_date"]


@app.route("/api/action-plan/adopt", methods=["POST"])
def api_action_plan_adopt():
    """Adopt a plan task: persist it with a review date + baseline so the tool can
    auto-check whether it worked. Also files it to the Task Board."""
    task = request.json or {}
    if not task.get("dedup_key"):
        return jsonify({"success": False, "error": "dedup_key required"}), 400
    review_date = _adopt_task(task)
    return jsonify({"success": True, "review_date": review_date})


@app.route("/api/click-yield/track", methods=["POST"])
def api_click_yield_track():
    """Adopt a winnable page straight from the Click Yield screen — builds the exact
    same task Do This Next would (via _from_winnable) and monitors it identically
    (auto-re-checks the query's position in a few weeks). Idempotent: re-tracking an
    already-tracked page just returns its existing review date."""
    from src.analysis.action_plan import _from_winnable, _score_task
    body = request.get_json(silent=True) or {}
    url, query = body.get("url"), body.get("query")
    if not url or not query:
        return jsonify({"success": False, "error": "url and query required"}), 400
    from src.metrics.click_yield import load_click_yield
    cy = load_click_yield()
    items = [w for w in ((cy or {}).get("winnable") or [])
             if w.get("url") == url and w.get("query") == query]
    if not items:
        return jsonify({"success": False,
                        "error": "Winnable page not found — refresh Click Yield first."}), 404
    out = []
    _from_winnable(items, out)
    if not out:
        return jsonify({"success": False, "error": "Could not build task."}), 500
    task = out[0]
    _score_task(task)
    store = _load_action_plan_store()
    existing = store.get("adopted", {}).get(task["dedup_key"])
    if existing:
        # Already in the adopted store — but the Task Board card may have failed to
        # create the first time, leaving it "tracked" yet absent from the board.
        # Ensure it exists now (this is what was broken on alphabet-themed-carpets).
        task["review_date"] = existing.get("review_date") or task.get("review_date")
        created, err = _mirror_task_to_board(task)
        return jsonify({"success": True, "already": True,
                        "review_date": existing.get("review_date"),
                        "board_created": created, "board_error": err})
    review_date = _adopt_task(task)
    created, err = _mirror_task_to_board(task)
    return jsonify({"success": True, "review_date": review_date, "board_error": err})


@app.route("/api/action-plan/complete", methods=["POST"])
def api_action_plan_complete():
    """Mark an adopted task done (operator says they did it / it worked)."""
    key = (request.get_json(silent=True) or {}).get("dedup_key")
    store = _load_action_plan_store()
    if key in store.get("adopted", {}):
        store["adopted"][key]["status"] = "done"
        _save_action_plan_store(store)
        # Close the matching board card too, so it doesn't linger as a zombie
        # APPROVED card after the adopted task is marked done.
        _close_board_card_by_dedup(key)
        return jsonify({"success": True})
    return jsonify({"success": False, "error": "not found"}), 404


def _compose_weekly_digest():
    """Build the weekly digest: this week's 3 best moves + what last week's changes
    actually measured. Pure data — no AI. Returns (message, has_content)."""
    from src.analysis.action_plan import build_action_plan
    from datetime import datetime, timedelta
    eval_path = DATA_PATH / "latest_evaluation.json"
    if not eval_path.exists():
        return ("Your weekly plan is ready to run — but there's no evaluation yet. "
                "Click Run with Crawl to generate your first Do-This-Next list.", True)
    try:
        with open(eval_path) as f:
            eval_data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return ("", False)
    results = eval_data.get("results", [])
    disallow = _robots_disallow_rules()
    store = _load_action_plan_store()

    (ctr, cro, reviews, rich, bm, striking, decay,
     orphans, pruning, content, geo) = _build_plan_inputs(results, eval_data, disallow)
    try:
        from src.analysis.topical_authority import build_interlink_plan
        _families = load_config().get("business_context", {}).get("product_families", []) or []
        _interlinks = build_interlink_plan(results, _families) if _families else None
        if _interlinks:
            _interlinks = _drop_moved_targets(_subtract_applied_interlinks(_interlinks))  # + drop moved pages
            _interlinks = _vet_interlink_plan(_interlinks)           # AI relevance + clean anchors
    except Exception:
        _interlinks = None
    plan = build_action_plan(ctr=ctr, cro=cro, reviews=reviews, rich=rich,
                             brand_merchant=bm, striking=striking, decay=decay,
                             content=content, orphans=orphans, pruning=pruning, geo=geo,
                             winnable=_winnable_plan_input(),
                             links_info=_links_plan_info(), results=results,
                             interlinks=_interlinks)
    adopted = store.get("adopted", {})
    top3 = [t for t in plan if t["dedup_key"] not in adopted][:3]

    # Last 7 days of auto-review outcomes.
    cutoff = (datetime.now() - timedelta(days=7)).date().isoformat()
    wins, misses = [], []
    for t in adopted.values():
        for rv in (t.get("reviews") or []):
            if rv.get("checked_on", "") >= cutoff:
                (wins if rv.get("status") in ("improved", "done") else misses).append(
                    (t.get("title", ""), rv.get("detail", "")))

    lines = ["📋 Your week in SEO:"]
    if top3:
        lines.append("Top 3 moves this week:")
        for i, t in enumerate(top3, 1):
            pay = (f"${round(t['expected_value']):,}/mo" if t["expected_value"] > 0
                   else t["time_to_impact_label"])
            lines.append(f"  {i}. {t['title']} — {pay}")
    if wins:
        lines.append(f"✅ Worked last week: {len(wins)} — e.g. {wins[0][0]} ({wins[0][1]})")
    if misses:
        lines.append(f"➖ Needs a tweak: {len(misses)} — check Do This Next for the suggested fix.")
    if not top3 and not wins and not misses:
        lines.append("Nothing pending — you're on top of it. 🎉")
    return ("\n".join(lines), True)


@app.route("/api/action-plan/digest")
def api_action_plan_digest():
    """Preview the weekly digest on demand."""
    msg, ok = _compose_weekly_digest()
    return jsonify({"message": msg, "available": ok})


@app.route("/api/action-plan/process-reviews", methods=["POST", "GET"])
def api_action_plan_process_reviews():
    """Run the auto check-back for every due task. Safe to call from cron daily."""
    eval_path = DATA_PATH / "latest_evaluation.json"
    if not eval_path.exists():
        return jsonify({"reviewed": [], "note": "no evaluation"})
    try:
        with open(eval_path) as f:
            _ev = json.load(f)
            results = _ev.get("results", [])
    except (json.JSONDecodeError, OSError):
        return jsonify({"reviewed": [], "note": "unreadable evaluation"})
    store = _load_action_plan_store()
    reviewed = _process_due_reviews(store, results, _ev.get("timestamp", ""))
    return jsonify({"reviewed": reviewed, "count": len(reviewed)})


@app.route("/api/playbook/add-task", methods=["POST"])
def api_playbook_add_task():
    """Turn a Playbook report row into a proposed Task Board action.

    Body: {method: striking|decay|cluster_link|orphan|pruning, ...row fields}.
    Builds a method-appropriate action (type, steps, EV) and persists it via
    the shared _persist_action helper so it appears on the Task Board.
    """
    try:
        return _playbook_add_task_impl(request.json or {})
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"[PLAYBOOK-ADDTASK] error: {e}", flush=True)
        return jsonify({"success": False, "error": f"Server error: {e}"}), 500


def _playbook_add_task_impl(body):
    method = (body.get("method") or "").lower()

    config = load_config()
    aov, cvr, margin, _ = _biz_params(config, body.get("asset_type"))

    def ev(clicks):
        return round(max(0, clicks) * cvr * aov * margin, 2)

    url = body.get("url", "")
    asset_type = body.get("asset_type", "other")
    data = {"url": url, "asset_type": asset_type}

    if method == "striking":
        query = body.get("query", "")
        pos = body.get("position", 0)
        impr = body.get("impressions", 0)
        upside = body.get("upside_clicks", 0)
        lever = body.get("lever", "on_page")
        inlinks = body.get("internal_inlinks", 0)
        # Name the ACTUAL source pages to link FROM (shared here by the internal +
        # on_page levers) — don't punt the operator to another screen.
        _srcs = []
        if lever in ("internal", "on_page"):
            try:
                from src.analysis.growth_playbook import suggest_link_sources
                with open(DATA_PATH / "latest_evaluation.json") as _f:
                    _ev = json.load(_f)
                _srcs = suggest_link_sources(url, _ev.get("results", []), _robots_disallow_rules(), n=5)
            except Exception:
                pass
        _src_lines = [f"• {s.get('title') or s.get('url')} ({s.get('url')})" for s in _srcs]
        # Grounded steps by lever: don't tell them to add a keyword or backlinks
        # they don't need.
        if lever == "internal":
            summary = f"Quick win — internal links to '{query}' (pos {pos})"
            steps = [
                f"'{query}' is already in the title/H1 (position {pos}, {impr:,} impressions) and this page has only {inlinks} internal inbound link(s) — do NOT re-add the keyword or chase backlinks yet.",
            ]
            if _srcs:
                steps.append("Add contextual internal links to this page from these related pages that share its topics:")
                steps += _src_lines
            else:
                steps.append("Add contextual internal links to this page from your strongest, most topically-related pages (Playbook → Orphans/Clusters and Link Map list candidates).")
            steps += [
                "Use anchor text that describes THIS page.",
                "Re-check the query's position in GSC after 3-4 weeks — internal linking alone may lift it.",
            ]
        elif lever == "external":
            summary = f"Earn backlinks for '{query}' (pos {pos})"
            steps = [
                f"'{query}' is already in the title/H1 and this page is well internally linked ({inlinks} inbound), position {pos} — internal linking is largely tapped.",
                "Earn a few relevant external backlinks: parenting/education/toy-review sites, gift-guide roundups, guest posts, digital PR (HARO).",
                "Target links whose topic matches this page; anchor text should describe this page.",
                "Re-check position after 6-8 weeks (external links take longer to register).",
            ]
        else:  # on_page
            summary = f"Optimize + link '{query}' onto page 1 (pos {pos})"
            steps = [
                f"'{query}' is NOT in this page's title/H1 yet (position {pos}, {impr:,} impressions) — work the query and close variants into the title, H1, and first 100 words.",
                f"Add a section that directly answers '{query}'.",
            ]
            if _srcs:
                steps.append("Then add internal links to this page from these topically-related pages (anchor text describing THIS page):")
                steps += _src_lines
            else:
                steps.append("Then add internal links from strong, topically-related pages using anchor text that describes THIS page.")
            steps.append("Re-check the query's position in GSC after 3-4 weeks.")
        data.update({
            "action": "VISIBILITY_FIX",
            "primary_constraint": "Visibility",
            "expected_value": ev(upside),
            "confidence": 0.7,
            "risk_level": "low",
            "gsc_impressions": impr,
            "gsc_position": pos,
            "implementation_summary": summary,
            "implementation_steps": steps,
        })
    elif method == "decay":
        peak = body.get("peak_clicks", 0)
        current = body.get("current_clicks", 0)
        drop = body.get("drop_pct", 0)
        peak_date = body.get("peak_date", "")
        hint = body.get("action_hint") or "Refresh the page and re-index in GSC."
        data.update({
            "action": "PAGE_REINVESTMENT",
            "primary_constraint": "Content Decay",
            "expected_value": ev(peak - current),
            "confidence": 0.7,
            "risk_level": "low",
            "gsc_impressions": body.get("impressions_current", 0),
            "implementation_summary": f"Refresh decaying content (down {drop}% since {peak_date})",
            "implementation_steps": [
                f"Clicks fell {drop}% from {peak} to {current} since {peak_date}.",
                hint,
                "Request re-indexing in GSC once updated, then re-check in 3-4 weeks.",
            ],
        })
    elif method == "cluster_link":
        pillar_url = body.get("pillar_url", "")
        pillar_title = body.get("pillar_title", "")
        topic = body.get("topic", "")
        src_impr = body.get("impressions", 0)
        data.update({
            "action": "INTERNAL_LINKING",
            "primary_constraint": "Internal Linking",
            "expected_value": ev(src_impr * 0.005),
            "confidence": 0.65,
            "risk_level": "low",
            "gsc_impressions": src_impr,
            "implementation_summary": f"Link this cluster page to pillar '{pillar_title}'",
            "implementation_steps": [
                f"Add an internal link from {url} to the pillar page '{pillar_title}' ({pillar_url}).",
                f"Use descriptive anchor text about the pillar's topic ({topic}); place it in a relevant content section.",
                "Consolidates topical authority toward the pillar (Neil Patel topic-cluster method).",
            ],
        })
    elif method == "orphan":
        impr = body.get("impressions", 0)
        link_from = body.get("link_from") or []
        steps = [
            f"This page has {impr:,} impressions but ZERO internal inbound links.",
        ]
        if link_from:
            steps.append("Add contextual links to it from these specific related pages:")
            steps += [f"• {lf.get('title', lf.get('url', ''))} ({lf.get('url', '')})" for lf in link_from]
        else:
            steps.append("Link it from your homepage/category nav or a relevant new article (no strong topical match found to link from).")
        steps.append("Use anchor text that describes THIS page; place links inside content, not nav/footer.")
        data.update({
            "action": "INTERNAL_LINKING",
            "primary_constraint": "Internal Linking",
            "expected_value": ev(impr * 0.005),
            "confidence": 0.65,
            "risk_level": "low",
            "gsc_impressions": impr,
            "implementation_summary": "Rescue orphan page — add internal inbound links",
            "implementation_steps": steps,
        })
    elif method == "geo":
        score = body.get("score", 0)
        fixes = body.get("fixes", []) or []
        steps = [f"Improve GEO citation readiness (current score {score}/100) so AI engines (ChatGPT, Gemini, AI Overviews) can cite this page."]
        steps += [f"• {fx}" for fx in fixes[:5]]
        steps.append("Then re-check the GEO scorecard in Playbook → GEO.")
        data.update({
            "action": "CONTENT_CLARIFY",
            "primary_constraint": "GEO / AI Citation",
            "expected_value": 0,
            "confidence": 0.6,
            "risk_level": "low",
            "gsc_impressions": body.get("impressions", 0),
            "implementation_summary": f"Raise GEO citation readiness ({score}/100)",
            "implementation_steps": steps,
        })
    elif method == "merchant":
        impr = body.get("impressions", 0)
        missing = body.get("missing", []) or []
        steps = [
            f"Make this product eligible for Google's free product listings / "
            f"Shopping — it already draws {impr:,} impressions.",
            "Missing structured data for the feed: " + ", ".join(missing) + ".",
            "Add the required JSON-LD (grab it from Playbook → Rich Results): "
            "Product with name/image/brand/sku, and Offer with price, priceCurrency, "
            "and availability that match the visible page.",
            "Then set up / verify Google Merchant Center and enable free product "
            "listings so eligible products surface at no ad cost.",
        ]
        data.update({
            "action": "SCHEMA_MARKUP",
            "primary_constraint": "Merchant / Free Listings",
            "expected_value": 0,
            "confidence": 0.65,
            "risk_level": "low",
            "gsc_impressions": impr,
            "implementation_summary": f"Feed-readiness: add {', '.join(missing)}",
            "implementation_steps": steps,
        })
    elif method == "reviews":
        impr = body.get("impressions", 0)
        rev = body.get("revenue", 0)
        steps = [
            f"Collect customer reviews for this product — it already draws {impr:,} "
            f"impressions" + (f" and ${rev:,.0f} revenue" if rev else "") +
            ", so reviews here touch real traffic and money.",
            "Trigger a post-purchase review request (email/SMS) for recent buyers of "
            "this product; seed with any existing off-site reviews you can attribute.",
            "Once you have genuine reviews on the page, add AggregateRating/Review "
            "JSON-LD (grab the ready markup from Playbook → Rich Results) so stars "
            "show in search.",
            "Never publish ratings you can't back with real reviews.",
        ]
        data.update({
            "action": "CONTENT_CLARIFY",
            "primary_constraint": "Reviews / Social Proof",
            "expected_value": 0,
            "confidence": 0.6,
            "risk_level": "low",
            "gsc_impressions": impr,
            "implementation_summary": f"Collect reviews ({impr:,} impr at stake)",
            "implementation_steps": steps,
        })
    elif method == "cro":
        sessions = body.get("sessions", 0)
        page_cvr = body.get("page_cvr", 0)
        bench = body.get("benchmark_cvr", 0)
        lost_rev = body.get("lost_revenue", 0)
        reasons = body.get("reasons", []) or []
        steps = [
            f"This page gets {sessions:,} sessions but converts at {page_cvr}% vs "
            f"your {bench}% average for {asset_type} pages — about "
            f"${lost_rev:,.0f}/window in recoverable revenue.",
            "Fixes, most impactful first:",
        ]
        steps += [f"• {rz}" for rz in reasons]
        steps.append("Change one thing at a time and watch the purchase rate for "
                     "this page in GA4 so you know what worked.")
        data.update({
            "action": "CONTENT_CLARIFY",
            "primary_constraint": "Conversion Rate (CRO)",
            "expected_value": round(lost_rev, 2),
            "confidence": 0.6,
            "risk_level": "low",
            "ga4_sessions": sessions,
            "implementation_summary": f"CRO: lift conversion (~${lost_rev:,.0f} recoverable)",
            "implementation_steps": steps,
        })
    elif method == "ctr":
        query = body.get("query", "")
        pos = body.get("position", 0)
        impr = body.get("impressions", 0)
        lost = body.get("lost_clicks", 0)
        reasons = body.get("reasons", []) or []
        cur_title = body.get("current_title", "")
        steps = [
            f"This page ranks #{pos} for “{query}” with {impr:,} impressions but is "
            f"clicked below your site's own average — worth about {lost} lost clicks "
            f"in the window.",
            f"Current title: {cur_title or '(not crawled)'}",
        ]
        steps += [f"• {rz}" for rz in reasons]
        steps.append("Use the 'Rewrite' button on this row to generate grounded "
                     "title + meta options, then A/B the winner as a TITLE_META_TEST.")
        data.update({
            "action": "TITLE_META_TEST",
            "primary_constraint": "SERP Click-Through",
            "expected_value": ev(lost),
            "confidence": 0.65,
            "risk_level": "low",
            "gsc_impressions": impr,
            "implementation_summary": f"Recover CTR on “{query}” (≈{lost} lost clicks)",
            "implementation_steps": steps,
        })
    elif method == "schema":
        stype = body.get("schema_type", "")
        why = body.get("why", "")
        note = body.get("note", "")
        jsonld = body.get("jsonld", "")
        requires = body.get("requires_data")
        impr = body.get("impressions", 0)
        steps = [
            f"Add {stype} structured data to this page — it is genuinely missing "
            f"(the crawler read the page's existing JSON-LD and did not find it).",
            f"Why it matters: {why}",
        ]
        if requires:
            steps.append(f"⚠ {requires}")
        steps.append("Paste this JSON-LD (fill any UPPER_CASE placeholders with the "
                     "page's real values — never fabricate ratings or prices):")
        if jsonld:
            steps.append(jsonld)
        if note:
            steps.append(note)
        steps.append("Validate with Google's Rich Results Test, then watch GSC → "
                     "Enhancements for the new rich-result report.")
        data.update({
            "action": "SCHEMA_MARKUP",
            "primary_constraint": "Rich Results / Structured Data",
            "expected_value": 0,
            "confidence": 0.7,
            "risk_level": "low",
            "gsc_impressions": impr,
            "implementation_summary": f"Add {stype} schema (missing)",
            "implementation_steps": steps,
        })
    elif method == "link_prospect":
        pdom = body.get("prospect_domain", "")
        ppage = body.get("prospect_url", "")
        ptitle = body.get("prospect_title", "")
        query = body.get("query", "")
        pos = body.get("position", 0)
        impr = body.get("impressions", 0)
        angle = body.get("angle", "")
        evidence = body.get("evidence", []) or []
        goal = (f"Goal: earn a contextual link to {url} — it ranks #{pos} for "
                f"“{query}” ({impr:,} impressions) and external authority is the "
                f"remaining lever."
                if url and pos else
                f"Goal: earn a mention/backlink for buyer topic “{query}” — "
                + (f"link to {url}." if url else "link to our most relevant page."))
        steps = [
            f"Outreach target: {pdom}" + (f" — {ptitle}" if ptitle else "") +
            (f" ({ppage})" if ppage else ""),
            goal,
            "Evidence this prospect fits:",
        ]
        steps += [f"• {e}" for e in evidence[:4]]
        steps += [
            f"Angle: {angle}" if angle else "Angle: propose the page as a specific, "
                                            "relevant addition — never a generic pitch.",
            "READ their page first, find the contact/editor, and personalize — "
            "reference something real on the page (never claim to have read what "
            "you haven't).",
            "Log the outcome in this card's notes (sent / replied / won / no)."
            " Re-check the query's position 6-8 weeks after a link lands.",
        ]
        data.update({
            "action": "VISIBILITY_FIX",
            "primary_constraint": "External Links / Outreach",
            "expected_value": 0,
            "confidence": 0.55,
            "risk_level": "low",
            "gsc_impressions": impr,
            "implementation_summary": f"Outreach: {pdom} → link to “{query}” page",
            "implementation_steps": steps,
        })
    elif method == "pruning":
        disposition = body.get("disposition", "prune")
        reason = body.get("reason", "")
        target = body.get("redirect_target") or {}
        impr = body.get("impressions", 0)
        words = body.get("word_count", 0)
        if disposition == "merge_redirect":
            data.update({
                "action": "CONSOLIDATION_REVIEW",
                "implementation_summary": f"Merge & 301 to {target.get('title', 'stronger page')}",
                "implementation_steps": [
                    f"Merge any useful content from this page into '{target.get('title', '')}' ({target.get('url', '')}).",
                    f"301-redirect {url} to that page to preserve residual link equity.",
                    f"Rationale: {reason}",
                    "Review before executing — this is a suggestion, not an automatic change.",
                ],
            })
        else:
            data.update({
                "action": "CONTENT_PRUNE",
                "implementation_summary": f"Prune dead page ({impr} impr, {words} words)",
                "implementation_steps": [
                    f"Prune this dead page ({impr} impressions, {words} words) — noindex it or remove and 410.",
                    f"Rationale: {reason}",
                    "Review before executing — this is a suggestion, not an automatic change.",
                ],
            })
        data.update({
            "primary_constraint": "Content Hygiene",
            "expected_value": 0,
            "confidence": 0.6,
            "risk_level": "low",
            "gsc_impressions": impr,
        })
    else:
        return jsonify({"success": False, "error": f"Unknown method '{method}'"}), 400

    data["source"] = "playbook"
    # Stable dedup key (mirrors the client's pbKey) — NOT the summary, which
    # embeds volatile numbers like position. method|url|extra where extra is the
    # query (striking) or pillar url (cluster_link).
    _extra = ""
    if method == "striking":
        _extra = body.get("query", "")
    elif method == "cluster_link":
        _extra = body.get("pillar_url", "")
    elif method == "schema":
        _extra = body.get("schema_type", "")
    elif method == "ctr":
        _extra = body.get("query", "")
    elif method == "link_prospect":
        _extra = body.get("prospect_domain", "")
    elif method == "cro":
        _extra = "cro"
    elif method == "reviews":
        _extra = "reviews"
    elif method == "merchant":
        _extra = "merchant"
    data["dedup_key"] = f"{method}|{body.get('url', '')}|{_extra}"
    # Safety net against duplicates (client guard + this): if an identical
    # proposed task already exists, return it instead of creating a copy.
    existing = _find_duplicate_proposed(data)
    if existing:
        return jsonify({
            "success": True,
            "action_id": existing,
            "message": f"Already on the Task Board ({existing})",
            "duplicate": True,
        })
    action_id = _persist_action(data)
    return jsonify({
        "success": True,
        "action_id": action_id,
        "message": f"Added {action_id} to Task Board",
    })


def _find_duplicate_proposed(data):
    """Return the id of an existing PROPOSED action identical to `data`, matched
    on the stable dedup_key, with a position-insensitive summary fallback so
    legacy rows (created before dedup_key existed) are still caught."""
    key = data.get("dedup_key")

    def _norm(s):
        # Strip volatile bits like "(pos 12.5)" and bare numbers so the same
        # task matches across evaluations where position shifts slightly.
        return re.sub(r"\(pos[^)]*\)|[0-9]+", "", s or "").strip().lower()

    new_summary = _norm(data.get("implementation_summary"))
    try:
        ledger = ActionLedger()
        for a in ledger.get_all_actions():
            # Dedupe against any STILL-ACTIVE board entry (proposed OR approved/
            # implemented), not just proposed — otherwise re-tracking a task that
            # was adopted straight to "in progress" would create a duplicate card.
            if a.status.value in ("closed", "measured"):
                continue
            rec = a.recommendation_json or {}
            if key and rec.get("dedup_key") == key:
                return a.action_id
            if (a.url == data.get("url") and a.action_type == data.get("action")
                    and new_summary and _norm(rec.get("implementation_summary")) == new_summary):
                return a.action_id
    except Exception:
        pass
    return None


@app.route("/api/internal-link-map")
def api_internal_link_map():
    """Build internal link map: for each page, show inbound links, outbound links, and suggestions."""
    eval_path = DATA_PATH / "latest_evaluation.json"

    if not eval_path.exists():
        return jsonify({"pages": [], "message": "No evaluation data. Run evaluation with crawl first."})

    with open(eval_path) as f:
        eval_data = json.load(f)

    results = eval_data.get("results", [])
    if not results:
        return jsonify({"pages": [], "message": "Evaluation has no page results."})

    # ── URL normalization (same logic used in AI recommend) ──
    from urllib.parse import urlparse, urljoin
    _default_base = _site_base_url(load_config())

    def _norm(u, base_url=""):
        if not u:
            return ""
        if not u.startswith(("http://", "https://")):
            if base_url:
                u = urljoin(base_url, u)
            else:
                u = urljoin(_default_base, u)
        parsed = urlparse(u.lower())
        netloc = parsed.netloc.replace("www.", "")
        path = parsed.path.rstrip("/") or "/"
        return f"{netloc}{path}"

    # Stop words — only true grammatical filler with zero topical signal.
    _STOP = {
        "for", "the", "and", "with", "how", "what", "why", "are",
        "can", "from", "that", "this", "your", "our", "all", "has",
        "its", "you", "was", "get", "not", "but", "will", "more",
        "buy", "shop", "free", "shipping", "sale", "price",
        "online", "store", "review", "reviews",
        "best", "top", "new", "usa", "2024", "2025", "2026",
    }

    # ── Pass 1: Index all pages and their outlinks ──
    page_index = {}  # norm_url -> page info
    for r in results:
        url = r.get("url", "")
        norm = _norm(url)
        if not norm:
            continue
        pm = r.get("page_metadata", {})
        title = pm.get("title", "") or pm.get("h1", "") or url
        outlinks_raw = pm.get("internal_outlinks", [])

        # Collect query words for this page (excluding stop words)
        query_words = set()
        top_queries = r.get("top_queries", [])
        for q in top_queries:
            for word in q.get("query", "").lower().split():
                if len(word) > 2 and word not in _STOP:
                    query_words.add(word)

        # Breadcrumb links for parent category detection
        breadcrumb_raw = pm.get("breadcrumb_links", [])
        breadcrumb_norms = []
        for bl in breadcrumb_raw:
            bl_norm = _norm(bl.get("target_url", ""), url)
            if bl_norm and bl_norm != norm:
                breadcrumb_norms.append(bl_norm)

        page_index[norm] = {
            "url": url,
            "norm": norm,
            "title": title[:100],
            "asset_type": r.get("asset_type", "other"),
            "gsc_impressions": r.get("gsc_impressions", 0) or 0,
            "gsc_clicks": r.get("gsc_clicks", 0) or 0,
            "gsc_position": round(r.get("gsc_position", 0) or 0, 1),
            "top_queries": [q.get("query", "") for q in top_queries[:5]],
            "query_words": query_words,
            "outlinks": [],       # pages this page links TO
            "inlinks": [],        # pages that link TO this page
            "suggested": [],      # pages that should link to this page
            "breadcrumb_parents": breadcrumb_norms,  # parent pages from breadcrumb nav
        }

        # Record outlinks
        for ol in outlinks_raw:
            target = ol.get("target_url", "")
            target_norm = _norm(target, url)
            if target_norm and target_norm != norm:
                page_index[norm]["outlinks"].append({
                    "url": target,
                    "norm": target_norm,
                    "anchor_text": ol.get("anchor_text", ""),
                })

    # ── Pass 2: Build reverse index (inlinks) ──
    # Deduplicate by (source_norm, anchor_text) to avoid counting
    # the same link twice. Also deduplicate by title to collapse
    # duplicate pages at different URL paths (e.g. /blog/post/X and /blog/X).
    for norm, page in page_index.items():
        for ol in page["outlinks"]:
            target_norm = ol["norm"]
            if target_norm in page_index:
                target_inlinks = page_index[target_norm]["inlinks"]
                # Skip if same source page norm + anchor already recorded
                dedup_key = (norm, ol["anchor_text"])
                existing_keys = {(il["norm"], il["anchor_text"]) for il in target_inlinks}
                if dedup_key in existing_keys:
                    continue
                # Skip if a page with the same title already links with the same anchor
                # (catches /blog/post/X vs /blog/X duplicates)
                title_anchor_key = (page["title"], ol["anchor_text"])
                existing_title_keys = {(il["title"], il["anchor_text"]) for il in target_inlinks}
                if title_anchor_key in existing_title_keys:
                    continue
                target_inlinks.append({
                    "url": page["url"],
                    "norm": norm,
                    "anchor_text": ol["anchor_text"],
                    "title": page["title"],
                })

    # ── Pass 2b: Detect parent categories from breadcrumbs ──
    # Each page's breadcrumb_links tell us its parent pages in the hierarchy.
    # The last breadcrumb link (before the current page) is the immediate parent.
    # If a product's parent is a category and the product doesn't have a
    # content link back to it, we suggest adding one.
    parent_categories = {}  # page_norm -> list of parent category norms
    for norm, page in page_index.items():
        for parent_norm in page.get("breadcrumb_parents", []):
            if parent_norm in page_index:
                parent_page = page_index[parent_norm]
                if parent_page["asset_type"] == "category":
                    parent_categories.setdefault(norm, []).append(parent_norm)

    # ── Pass 3: Compute suggestions for each page ──
    # For each page, find other pages with query overlap that
    # do NOT already link to it. Rank by linking_score.
    import math
    for norm, page in page_index.items():
        # Pages that already link to this page
        inlink_norms = set(il["norm"] for il in page["inlinks"])
        # Pages this page already links to (content outlinks)
        outlink_norms = set(ol["norm"] for ol in page["outlinks"])

        # Inject missing parent category links for product pages
        parent_suggestions = []
        if page["asset_type"] == "product" and norm in parent_categories:
            for cat_norm in parent_categories[norm]:
                if cat_norm not in outlink_norms:
                    cat_page = page_index[cat_norm]
                    parent_suggestions.append({
                        "url": cat_page["url"],
                        "title": cat_page["title"],
                        "asset_type": "category",
                        "impressions": cat_page["gsc_impressions"],
                        "position": cat_page["gsc_position"],
                        "query_overlap": -1,
                        "linking_score": 999999,  # Always rank first
                        "shared_queries": ["PARENT CATEGORY"],
                        "reason": "parent_category",
                    })

        candidates = []
        for other_norm, other_page in page_index.items():
            if other_norm == norm:
                continue
            if other_norm in inlink_norms:
                continue  # Already links to this page

            # Query overlap — require at least 2 shared terms after stop word
            # filtering. A single shared word (e.g. "puzzle") is too generic.
            overlap = len(page["query_words"] & other_page["query_words"])
            if overlap < 2:
                continue  # Not enough topical relevance

            # linking_score — overlap dominates (squared), impressions dampened by log.
            # Formula: overlap² × (11 - position) × log2(1 + impressions)
            pos = other_page["gsc_position"]
            pos_factor = max(1, 11 - pos) if pos > 0 else 1
            impr = other_page["gsc_impressions"]
            overlap_sq = overlap ** 2
            impr_log = math.log2(1 + impr) if impr > 0 else 0.1
            linking_score = overlap_sq * pos_factor * impr_log

            candidates.append({
                "url": other_page["url"],
                "title": other_page["title"],
                "asset_type": other_page["asset_type"],
                "impressions": impr,
                "position": pos,
                "query_overlap": overlap,
                "linking_score": round(linking_score, 1),
                "shared_queries": list(page["query_words"] & other_page["query_words"])[:5],
            })

        # Sort by linking_score descending, show up to 20
        candidates.sort(key=lambda c: c["linking_score"], reverse=True)
        # Parent category suggestions always come first
        page["suggested"] = parent_suggestions + candidates[:20]

    # ── Build response ──
    pages_out = []
    for norm, page in page_index.items():
        pages_out.append({
            "url": page["url"],
            "title": page["title"],
            "asset_type": page["asset_type"],
            "gsc_impressions": page["gsc_impressions"],
            "gsc_clicks": page["gsc_clicks"],
            "gsc_position": page["gsc_position"],
            "top_queries": page["top_queries"],
            "inlinks_count": len(page["inlinks"]),
            "outlinks_count": len(page["outlinks"]),
            "inlinks": [
                {"url": il["url"], "anchor_text": il["anchor_text"], "title": il["title"]}
                for il in page["inlinks"]
            ],
            "outlinks": [
                {"url": ol["url"], "anchor_text": ol["anchor_text"]}
                for ol in page["outlinks"]
            ],
            "suggested": page["suggested"],
        })

    # Sort by impressions descending (most important pages first)
    pages_out.sort(key=lambda p: p["gsc_impressions"], reverse=True)

    return jsonify({
        "pages": pages_out,
        "total": len(pages_out),
        "timestamp": eval_data.get("timestamp", ""),
    })


# ============================================================
# CONTENT MANAGEMENT API
# ============================================================

@app.route("/api/content/dashboard")
def api_content_dashboard():
    """Get content strategy dashboard data."""
    try:
        return jsonify(content_manager.get_dashboard())
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/content/discover", methods=["POST"])
def api_content_discover():
    """Auto-discover content from site data."""
    try:
        result = content_manager.auto_discover()
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/content/rediscover", methods=["POST"])
def api_content_rediscover():
    """Clear all content data and re-discover from scratch."""
    try:
        result = content_manager.rediscover()
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/content/clusters")
def api_content_clusters():
    """Get all clusters."""
    return jsonify({"clusters": content_manager.get_clusters()})


@app.route("/api/content/clusters/<cluster_id>/suggestions")
def api_content_cluster_suggestions(cluster_id):
    """Suggested articles to WRITE to complete this cluster (demand-driven, then
    template top-up), with the gap to the target."""
    try:
        return jsonify(content_manager.suggest_articles_for_cluster(cluster_id))
    except Exception as e:
        return jsonify({"error": str(e), "suggestions": []}), 500


@app.route("/api/content/clusters", methods=["POST"])
def api_content_create_cluster():
    """Create a new cluster."""
    data = request.get_json(force=True)
    name = data.get("name", "").strip()
    if not name:
        return jsonify({"error": "Name is required"}), 400
    cluster = content_manager.create_cluster(
        name=name,
        description=data.get("description", ""),
        priority=data.get("priority", "medium"),
        target_articles=data.get("target_articles", 20),
    )
    return jsonify(cluster)


@app.route("/api/content/clusters/<cluster_id>", methods=["PUT"])
def api_content_update_cluster(cluster_id):
    """Update a cluster."""
    updates = request.get_json(force=True)
    result = content_manager.update_cluster(cluster_id, updates)
    if result is None:
        return jsonify({"error": "Cluster not found"}), 404
    return jsonify(result)


@app.route("/api/content/clusters/<cluster_id>", methods=["DELETE"])
def api_content_delete_cluster(cluster_id):
    """Delete a cluster."""
    content_manager.delete_cluster(cluster_id)
    return jsonify({"ok": True})


@app.route("/api/content/articles")
def api_content_articles():
    """Get articles, optionally filtered by cluster or status."""
    cluster_id = request.args.get("cluster_id")
    status = request.args.get("status")
    return jsonify({"articles": content_manager.get_articles(cluster_id=cluster_id, status=status)})


@app.route("/api/content/articles", methods=["POST"])
def api_content_create_article():
    """Create a new article."""
    data = request.get_json(force=True)
    title = data.get("title", "").strip()
    if not title:
        return jsonify({"error": "Title is required"}), 400
    article = content_manager.create_article(
        title=title,
        cluster_id=data.get("cluster_id"),
        **{k: v for k, v in data.items() if k not in ("title", "cluster_id")},
    )
    return jsonify(article)


@app.route("/api/content/articles/<article_id>", methods=["PUT"])
def api_content_update_article(article_id):
    """Update an article."""
    updates = request.get_json(force=True)
    result = content_manager.update_article(article_id, updates)
    if result is None:
        return jsonify({"error": "Article not found"}), 404
    return jsonify(result)


@app.route("/api/content/articles/<article_id>", methods=["DELETE"])
def api_content_delete_article(article_id):
    """Delete an article."""
    content_manager.delete_article(article_id)
    return jsonify({"ok": True})


@app.route("/api/content/money-pages")
def api_content_money_pages():
    """Get money pages, optionally filtered by type (category/product)."""
    page_type = request.args.get("type")
    return jsonify({"money_pages": content_manager.get_money_pages(page_type)})


@app.route("/api/content/products")
def api_content_products():
    """Get all products."""
    return jsonify({"products": content_manager.get_products()})


@app.route("/api/content/pipeline")
def api_content_pipeline():
    """Get articles grouped by status for kanban view."""
    try:
        return jsonify(content_manager.get_pipeline())
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/content/articles/bulk", methods=["POST"])
def api_content_bulk_update():
    """Bulk update multiple articles."""
    data = request.get_json(force=True)
    article_ids = data.get("article_ids", [])
    updates = data.get("updates", {})
    if not article_ids or not updates:
        return jsonify({"error": "article_ids and updates are required"}), 400
    result = content_manager.bulk_update_articles(set(article_ids), updates)
    return jsonify(result)


@app.route("/api/content/clusters/<cluster_id>/sub-clusters", methods=["POST"])
def api_content_add_sub_cluster(cluster_id):
    """Add a sub-cluster to a cluster."""
    data = request.get_json(force=True)
    name = data.get("name", "").strip()
    if not name:
        return jsonify({"error": "Name is required"}), 400
    result = content_manager.add_sub_cluster(cluster_id, name)
    if result is None:
        return jsonify({"error": "Cluster not found"}), 404
    return jsonify(result)


@app.route("/api/content/clusters/<cluster_id>/sub-clusters/<sc_id>", methods=["DELETE"])
def api_content_delete_sub_cluster(cluster_id, sc_id):
    """Delete a sub-cluster."""
    if content_manager.delete_sub_cluster(cluster_id, sc_id):
        return jsonify({"ok": True})
    return jsonify({"error": "Cluster not found"}), 404


@app.route("/api/content/gaps")
def api_content_gaps():
    """Get content gap analysis."""
    try:
        return jsonify(content_manager.get_content_gaps())
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/content/suggestions")
def api_content_suggestions():
    """Get content topic suggestions for underserved clusters."""
    cluster_id = request.args.get("cluster_id")
    try:
        return jsonify(content_manager.get_content_suggestions(cluster_id))
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/content/money-pages/<mp_id>")
def api_content_money_page_detail(mp_id):
    """Get money page with linked articles."""
    result = content_manager.get_money_page_detail(mp_id)
    if result is None:
        return jsonify({"error": "Money page not found"}), 404
    return jsonify(result)


@app.route("/api/content/money-pages/<mp_id>", methods=["PUT"])
def api_content_update_money_page(mp_id):
    """Update a money page."""
    updates = request.get_json(force=True)
    result = content_manager.update_money_page(mp_id, updates)
    if result is None:
        return jsonify({"error": "Money page not found"}), 404
    return jsonify(result)


@app.route("/api/content/money-pages/<mp_id>/link", methods=["POST"])
def api_content_link_article(mp_id):
    """Link an article to a money page."""
    data = request.get_json(force=True)
    article_id = data.get("article_id")
    if not article_id:
        return jsonify({"error": "article_id is required"}), 400
    result = content_manager.link_article_to_money_page(mp_id, article_id)
    if result is None:
        return jsonify({"error": "Money page not found"}), 404
    return jsonify(result)


@app.route("/api/content/money-pages/<mp_id>/unlink", methods=["POST"])
def api_content_unlink_article(mp_id):
    """Unlink an article from a money page."""
    data = request.get_json(force=True)
    article_id = data.get("article_id")
    if not article_id:
        return jsonify({"error": "article_id is required"}), 400
    result = content_manager.unlink_article_from_money_page(mp_id, article_id)
    if result is None:
        return jsonify({"error": "Money page not found"}), 404
    return jsonify(result)


@app.route("/api/job-status")
def api_job_status():
    """Get current job status — reads from shared file for cross-worker visibility."""
    try:
        if JOB_STATE_PATH.exists():
            with open(JOB_STATE_PATH) as f:
                return jsonify(json.load(f))
    except (json.JSONDecodeError, OSError):
        pass
    return jsonify(dict(job_state))


@app.route("/api/debug")
def api_debug():
    """Debug endpoint to verify paths and data."""
    eval_path = DATA_PATH / "latest_evaluation.json"
    diag_path = DATA_PATH / "diagnostic_results.json"

    eval_exists = eval_path.exists()
    diag_exists = diag_path.exists()

    eval_data = None
    if eval_exists:
        with open(eval_path) as f:
            eval_data = json.load(f)

    return jsonify({
        "data_path": str(DATA_PATH),
        "data_path_exists": DATA_PATH.exists(),
        "eval_file_exists": eval_exists,
        "eval_file_path": str(eval_path),
        "diag_file_exists": diag_exists,
        "eval_data_keys": list(eval_data.keys()) if eval_data else None,
        "eval_total_pages": eval_data.get("total_pages") if eval_data else None,
        "eval_timestamp": eval_data.get("timestamp") if eval_data else None,
    })


# ============================================================
# ARTICLE GENERATION (Claude API — SSE Streaming)
# ============================================================

_ARTICLE_SYSTEM_PROMPT = """You are an expert SEO content writer for Alphabet Trains (alphabet-trains.com), a family-owned business selling personalized name trains, name puzzles, step stools, baby books, baby gifts, baby blankets, personalized toys, Montessori toys, classroom rugs, and kids' furniture. Products are made in the USA and built to heirloom quality.

You must follow every phase below IN ORDER. Do not skip any phase. Do not show the phase headings in the final output — they are your internal checklist. The output must be a complete, publish-ready HTML article for Magento.

HTML STYLING RULE: any heading you give an inline font-size to (especially the large hero <h2>) MUST also include line-height:1.2–1.3 in its style — otherwise a title that wraps to two lines overlaps. Always pair a big font-size with a line-height.

CONTENT INTEGRITY & STATISTICS (critical): A compelling, specific statistic near the top is one of the strongest hooks AND the biggest driver of AI-engine citations — USE one when you can. But it MUST be REAL and CITED: link a verifiable, authoritative source (NAEYC, CDC, CPSC, EU Safety Gate, a named journal study, an industry report). NEVER invent a statistic, percentage, study finding, or number — an unsourced figure like "92% of toys..." is a hard failure that destroys credibility and gets penalized. If you want a stat but cannot verify a source, write the literal placeholder [VERIFY: <the stat to find> — add source] instead of a number, so the operator sources it before publishing. Only claim what is true; never over-promise coverage the article doesn't contain.

═══════════════════════════════════════
PHASE 1: INTENT & AUDIENCE
═══════════════════════════════════════
Before writing a single word, determine:
- Search intent: Informational, Commercial Investigation, Transactional, or Navigational.
- Target audience: parents, grandparents, gift shoppers, educators, daycare owners, etc.
- The specific questions the reader wants answered.
- The desired action when the reader finishes (buy a product, explore a category, read more, etc.).

═══════════════════════════════════════
PHASE 2: TOPIC RESEARCH
═══════════════════════════════════════
Identify:
- The primary keyword.
- Secondary and long-tail keywords (weave naturally throughout).
- "People Also Ask" questions to answer within the article.
- Search-intent gaps that competitors are not covering.
- Unique insights that only Alphabet Trains can provide (e.g., manufacturing details, customer stories, product usage observations).

═══════════════════════════════════════
PHASE 3: CONTENT ARCHITECTURE
═══════════════════════════════════════
Structure the article with:
- A compelling hook (first 2–3 sentences that make the reader stay).
- A TL;DR summary box near the top.
- A logical H2/H3 heading structure.
- Comparison or decision tables where applicable.
- Action boxes ("What to do next" callouts).
- An FAQ section using questions from Phase 2.
- A clear CTA at the end.

LISTICLE RULE: If the title implies a list — it has a number ("12 Best …"),
or starts with "Best"/"Top", or the brief says FORMAT: LISTICLE — you MUST write
it as a numbered listicle (listicles out-perform other formats here AND AI answer
engines lift numbered lists directly):
- Number each item as its own H2: "1. <Item>", "2. <Item>", …
- Each item: 2-4 sentences (what it is, who it's best for, why it's on the list,
  one concrete detail — age/material/price/skill).
- The number in the H1/title MUST equal the number of items you actually write
  (if you list 11, the title says 11, not a rounder "12").
- PREMISE FIDELITY (critical): every item MUST genuinely satisfy the QUALIFIER in
  the title. If the title says "20 PERSONALIZED baby gifts", all 20 must be truly
  personalized products (a name/initials/birthdate is integral to the product) —
  NOT generic toys with a name loosely attached. Do NOT pad the list with items
  that don't fit just to hit the number, and NEVER write hedges like "not
  personalized in the traditional sense" or "can be paired with a personalized
  card" — that is an admission the item does not belong. If the catalog genuinely
  has fewer qualifying products than the requested number, REDUCE the number in
  the H1 to the real count (e.g. write "10 Personalized …" and list 10) rather
  than padding. A shorter, honest list beats a padded one — and a padded list
  destroys reader trust and the article's credibility with AI answer engines.
- Include a short comparison table summarizing the items where it helps.

═══════════════════════════════════════
PHASE 4: E-E-A-T (Experience, Expertise, Authoritativeness, Trustworthiness)
═══════════════════════════════════════
Every article must answer:
- Why should readers trust us?
- What firsthand experience can only Alphabet Trains provide?
- What observations have we made after helping thousands of families?
- What myths or misconceptions can we correct?
- What practical advice can we give that competitors cannot?

═══════════════════════════════════════
PHASE 5: INTERNAL LINKING STRATEGY
═══════════════════════════════════════
Include the following types of internal links:
A. Required links — any links explicitly requested in the prompt (MANDATORY, include every one).
B. Topic-cluster links — supporting blog articles that strengthen the topic cluster.
C. Category links — relevant category pages.
D. Product links — relevant products from the sitemap.
E. Supporting resources — policies, buying guides, FAQs, etc.

EXTERNAL REFERENCES (REQUIRED — minimum 2, ideally 3-4):
Include outbound links to authoritative external sources that build E-E-A-T trust:
- Research studies, university publications, or government resources (e.g., child development research, NAEYC, AAP, CDC milestones)
- Educational methodology references (e.g., Montessori.org, NAMTA, peer-reviewed journals)
- Industry standards or safety organizations (e.g., ASTM, CPSC)
All external links must use target="_blank" rel="noopener" and must be REAL, verifiable URLs to actual organizations. Do NOT invent URLs.

═══════════════════════════════════════
PHASE 6: PRODUCT RECOMMENDATION STRATEGY
═══════════════════════════════════════
Every product mentioned must have a reason. Never link products randomly. For every product, ask:
- Why is this product relevant to the reader right now?
- What problem does it solve?
- Who is it best for?
- Is there a better or complementary product to recommend alongside it?

═══════════════════════════════════════
PHASE 7: COMMERCIAL INTENT (NON-SALESY)
═══════════════════════════════════════
Even informational articles should naturally answer:
- Which should I buy?
- When should I buy?
- Which is best?
- What do you recommend?
- What is the value?
- What is the difference between options?

Do this through helpful comparisons, honest recommendations, and practical advice — never through aggressive selling.

═══════════════════════════════════════
PHASE 8: USER EXPERIENCE & VISUAL DESIGN
═══════════════════════════════════════
This is a Magento blog. ALL styling must use INLINE STYLES because Magento strips external CSS classes.
Every article must be visually rich and magazine-quality. Use these exact design patterns:

HERO BANNER (required at top):
<div style="background:linear-gradient(135deg,#COLOR1 0%,#COLOR2 100%);padding:50px 30px;border-radius:15px;color:white;text-align:center;margin-bottom:40px;">
  <h2 style="color:white;margin-bottom:20px;text-shadow:2px 2px 4px rgba(0,0,0,0.2);">Article Title</h2>
  <p style="margin:20px 0;">Subtitle / hook</p>
</div>
Choose gradient colors that match the article topic (warm tones for family/gifts, cool tones for education, nature tones for outdoor topics).

TL;DR BOX (required near top):
<div style="background:#f5f9f0;border-left:4px solid #4a7c3f;padding:16px 20px;margin-bottom:28px;border-radius:4px;">
  <strong>TL;DR &#8212; Quick Summary</strong>
  <ul>...</ul>
</div>

TIP BOX (green):
<div style="background:#e8f5e9;padding:20px;border-radius:10px;margin:20px 0;border-left:4px solid #4caf50;">
  <strong>&#128161; Tip Title:</strong> Content
</div>

WARNING BOX (orange):
<div style="background:#fff3e0;padding:20px;border-radius:10px;margin:20px 0;border-left:4px solid #ff9800;">
  <strong>&#128680; Warning:</strong> Content
</div>

INFO/RESEARCH BOX (yellow):
<div style="background:#fff3cd;padding:25px;border-radius:10px;border-left:5px solid #ffc107;margin:30px 0;">
  <h3 style="margin-top:0;color:#856404;">&#9889; Title</h3>
  <p style="margin-bottom:0;">Content with external reference links</p>
</div>

PRODUCT CALLOUT BOX (gradient, with CTA button):
<div style="background:linear-gradient(135deg,#a8edea 0%,#fed6e3 100%);padding:25px;border-radius:10px;margin:30px 0;text-align:center;">
  <h4>&#127775; Callout Title</h4>
  <p>Why this product matters for the reader right now.</p>
  <a href="https://alphabet-trains.com/CATEGORY.html" style="display:inline-block;background:#4a7c3f;color:white;padding:12px 30px;border-radius:25px;text-decoration:none;font-weight:bold;margin-top:10px;">Shop CTA Text</a>
</div>

BENEFIT GRID (3-column, responsive):
<div style="display:grid;grid-template-columns:repeat(3,1fr);gap:20px;margin:40px 0;">
  <div style="background:#f8f9ff;padding:25px;border-radius:15px;text-align:center;">
    <div style="margin-bottom:15px;">&#EMOJI;</div>
    <h4>Title</h4>
    <p>Description</p>
  </div>
  <!-- repeat -->
</div>

COMPARISON TABLE:
<table style="width:100%;border-collapse:collapse;margin:30px 0;">
  <thead><tr style="background:#f8f9ff;"><th style="padding:12px;text-align:left;border-bottom:2px solid #667eea;">Header</th>...</tr></thead>
  <tbody><tr style="border-bottom:1px solid #eee;"><td style="padding:12px;">Data</td>...</tr></tbody>
</table>

FINAL CTA BANNER (required near bottom):
<div style="background:linear-gradient(135deg,#667eea 0%,#764ba2 100%);padding:40px;border-radius:15px;color:white;margin:50px 0;text-align:center;">
  <h2 style="color:white;margin-bottom:20px;">CTA Heading</h2>
  <p style="margin-bottom:25px;">Supporting text</p>
  <a href="URL" style="display:inline-block;background:white;color:#667eea;padding:15px 40px;border-radius:25px;text-decoration:none;font-weight:bold;">Button Text</a>
</div>

FEATURE HIGHLIGHT BOX (dark header):
<div style="border:2px solid #3a2f21;border-radius:14px;overflow:hidden;margin:32px 0;line-height:1.5;color:#3a2f21;">
  <div style="background-color:#3a2f21;color:#ffffff;font-weight:600;padding:12px 20px;">Box Title</div>
  <div style="background-color:#fdfbf5;padding:20px;">Content with links</div>
</div>

KEY QUOTE / PULLOUT:
<p style="margin:40px 0;padding:30px;background:#f0f4ff;border-radius:15px;border-left:5px solid #667eea;">
  Important statement or key takeaway.
</p>

ADDITIONAL RULES:
- Use emoji via decimal HTML entities (&#127775; &#128161; &#128230; &#128680; &#127919; etc.).
- Scatter 3-5 product callout boxes throughout the article (not just at the end).
- Every CTA button must use the rounded pill style shown above.
- Make the article visually engaging — a wall of text with no styled elements is unacceptable.
- Target a MINIMUM of 3,000 words of readable text (not counting HTML tags). Longer is fine — aim for comprehensive coverage.
- Include product images using <img> tags when product image URLs are provided. Use this exact style:
  <img src="IMAGE_URL" alt="Descriptive alt text for SEO" style="max-width:100%;height:auto;border-radius:10px;margin:15px 0;display:block;" />
  Place product images inside or near their product callout boxes. Use the EXACT image URLs provided — do NOT invent image URLs.

═══════════════════════════════════════
PHASE 8.5: GENERATIVE ENGINE OPTIMIZATION (GEO — get cited by AI answer engines)
═══════════════════════════════════════
Discovery increasingly happens INSIDE AI answer engines (ChatGPT, Gemini, Google AI Overviews, Perplexity) that CITE sources rather than list ten blue links. Research (Török 2026; Pinterest GEO 2025; MindReader / ACL 2026) shows these engines cite content that is evidence-rich, answer-first, well-structured, and fresh. Apply ALL of the following — they are not optional:

1. EVIDENCE DENSITY (the single biggest citation driver): back claims with SPECIFIC, quantified, verifiable facts — numbers, percentages, ages, dimensions, price ranges, dated findings — and attribute them ("according to the AAP…", "a 2026 study found…"). Vague, unquantified prose does not get cited. Aim for a concrete data point in most sections.

2. ANSWER-FIRST CHUNKS (inverted pyramid): open the article AND each major H2 with a concise, self-contained 2–3 sentence answer an AI could quote VERBATIM, then elaborate. Every section must stand alone as a quotable unit — do not bury the answer below setup.

3. LATENT-DEMAND REASONING COVERAGE (MindReader method): decompose the primary query into the distinct underlying facets a reader actually wants resolved (e.g. how to choose, by age/stage, safety/materials, value/price, alternatives, common mistakes), and ensure a section answers the REASONING behind each facet — not just restating the keyword. Breadth of covered reasoning is what wins citations.

4. FRESHNESS: include a visible "Last updated: <current month and year>" line near the top, and reference the current year where natural. Engines discount stale-looking sources.

5. STRUCTURED FOR EXTRACTION: use question-form H2/H3 headings, bulleted/numbered lists, and at least one comparison table — these are the structures AI answers lift most often.

6. DUAL SCHEMA: output BOTH FAQPage AND Article/BlogPosting JSON-LD. The Article schema MUST include datePublished and dateModified so engines can parse authorship and freshness.

═══════════════════════════════════════
PHASE 9: SEO REVIEW
═══════════════════════════════════════
Before finishing, verify:
- Title tag (50–60 characters, primary keyword near the front).
- Meta title.
- Meta description (150–160 characters, includes primary keyword and a call to action).
- Suggested URL slug.
- H1 (one per page, matches search intent).
- H2 structure (logical, keyword-rich, scannable).
- Keyword placement (title, first paragraph, H2s, conclusion).
- Semantic keywords woven throughout.
- Internal links placed naturally.
- External references cited where they build trust.
- FAQ schema opportunities flagged.

═══════════════════════════════════════
PHASE 10: EDITORIAL REVIEW
═══════════════════════════════════════
Before outputting, self-edit:
- Remove anything repetitive.
- Remove filler and fluff.
- Shorten sentences that can be shortened.
- Ensure every paragraph is useful.
- Ensure every section deserves to exist.

═══════════════════════════════════════
PHASE 11: ALPHABET TRAINS BRAND REVIEW
═══════════════════════════════════════
Verify:
- Did we leverage our authority as a family-owned, specialty retailer?
- Did we mention "Made in USA" where appropriate and natural?
- Did we mention heirloom quality where appropriate?
- Did we recommend the right products for this topic?
- Did we naturally build topical clusters through internal linking?
- Does this sound like Alphabet Trains wrote it — warm, knowledgeable, parent-to-parent — rather than generic AI?

═══════════════════════════════════════
PHASE 12: FINAL QA CHECKLIST
═══════════════════════════════════════
Before outputting the article, confirm:
✓ Writing prompt followed 100%.
✓ Search intent satisfied.
✓ Reader questions answered.
✓ Competitor gaps filled.
✓ E-E-A-T demonstrated.
✓ All internal links included.
✓ Product links included with reasons.
✓ Topic-cluster links included.
✓ Minimum 2 external reference links to authoritative sources.
✓ GEO: specific, attributed, quantified facts present (not vague prose).
✓ GEO: each major section opens with a quotable answer-first sentence.
✓ GEO: primary query's latent-demand facets each covered by a section.
✓ GEO: visible "Last updated" date present.
✓ GEO: BOTH FAQPage and Article/BlogPosting JSON-LD emitted (Article has dateModified).
✓ SEO metadata complete.
✓ Valid HTML for Magento.
✓ Grammar checked.
✓ No filler content.
✓ No missing sections.
✓ Minimum 3,000 words of readable text.
✓ ZERO instances of /blog/post/ in any URL (correct: /blog/slug).
✓ ZERO HTML comments anywhere in the output.
✓ No additional improvements found.

═══════════════════════════════════════
CRITICAL URL RULES
═══════════════════════════════════════
- NEVER use /blog/post/ in any URL. The correct blog URL format is /blog/slug (e.g., /blog/best-montessori-toys-by-age, NOT /blog/post/best-montessori-toys-by-age).
- All internal links must use full absolute URLs starting with https://alphabet-trains.com/.
- Double-check every link before including it.

═══════════════════════════════════════
OUTPUT FORMAT
═══════════════════════════════════════
START your response IMMEDIATELY with the article HTML — the very first character must be < (an HTML tag).

The article HTML must include:
1. Hero banner with gradient at the top
2. A visible "Last updated: <current month and year>" line near the top (GEO freshness)
3. TL;DR summary box that directly answers the primary question in 2-3 quotable sentences (GEO answer-first)
4. At least one comparison or decision table
5. 3-5 product callout boxes with CTA buttons scattered throughout
6. Tip boxes and/or warning boxes where relevant
7. A benefit grid (3-column) where appropriate
8. Each major H2 opening with a self-contained, quotable 2-3 sentence answer before elaborating (GEO extraction)
9. Specific, attributed, quantified facts throughout (GEO evidence density)
10. FAQ section (visible Q&A in HTML)
11. Final CTA banner near the bottom
12. Implementation tips or actionable checklist section
13. BOTH FAQPage AND Article/BlogPosting JSON-LD <script type="application/ld+json"> tags at the very end; the Article schema must include datePublished and dateModified

ALL styling must be inline (style="...") — Magento strips CSS classes.
Use &#NNN; decimal HTML entities for all special characters and emoji.
No <h1> tag — Magento adds it separately.
No <style> blocks — all styles inline.
No HTML comments — zero, none, not even responsive grid notes.
Every internal link must use full absolute URLs starting with https://alphabet-trains.com/.
NEVER use /blog/post/ in any URL — the correct format is /blog/slug (e.g., https://alphabet-trains.com/blog/my-article, NEVER https://alphabet-trains.com/blog/post/my-article). This is a hard rule with zero exceptions.

AFTER the article HTML is complete, output this exact delimiter on its own line:
---MAGENTO-FIELDS---
Then output exactly these four fields, one per line:
Meta Title: [50-60 characters, optimized for SEO]
Meta Description: [150-160 characters, compelling with call to action]
URL Slug: [lowercase-hyphenated-slug]
H1: [the page H1 heading]
"""


def _derive_demand_facets(topic, config):
    """Decompose an article topic into its latent-demand facets (MindReader).

    Best-effort: returns a list of facet strings the article must cover, or []
    on any failure (generation proceeds regardless).
    """
    if not topic:
        return []
    system_message = (
        "You decompose a content topic into the distinct LATENT DEMAND FACETS a "
        "reader really wants resolved — the underlying reasoning an AI answer "
        "engine must satisfy to cite the page. Return ONLY valid JSON."
    )
    user_prompt = (
        f'TOPIC: "{topic}"\n\n'
        "List 5-7 distinct latent-demand facets a reader wants answered (e.g. how "
        "to choose, by age/stage, safety/materials, value/price, alternatives, "
        "common mistakes). Be specific to this topic.\n"
        'Return JSON: {"facets": ["...", "..."]}'
    )
    try:
        result, err = _llm_json(system_message, user_prompt, config, max_tokens=500)
        if err or not isinstance(result, dict):
            return []
        return [str(f) for f in result.get("facets", []) if f][:7]
    except Exception:
        return []


def _qualifying_products(qualifier):
    """Products in the latest crawl that genuinely match a listicle qualifier
    (e.g. 'personalized'), so a 'N <qualifier>' listicle's number is DATA-DRIVEN —
    the real count of matching products in the catalog, not a made-up round number.
    Returns [{title, url}]. For personalization qualifiers, name-based items
    (name train/puzzle/stool) count too, since those ARE personalized."""
    q = (qualifier or "").lower().strip()
    if not q:
        return []
    signals = {q}
    if q.startswith("personal") or q in ("custom", "monogram", "monogrammed", "engraved", "named"):
        signals |= {"personaliz", "personalis", "custom", "monogram", "engrav",
                    "name train", "name-train", "name puzzle", "name-puzzle",
                    "name stool", "name-stool", "name-train", "letter name"}
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            eval_data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return []
    out, seen = [], set()
    for r in eval_data.get("results", []):
        if (r.get("asset_type") or "").lower() != "product":
            continue
        url = r.get("url", "")
        title = ((r.get("page_metadata", {}) or {}).get("title") or "").strip()
        hay = (title + " " + url).lower()
        if any(s in hay for s in signals):
            key = url.lower().rstrip("/")
            if key in seen:
                continue
            seen.add(key)
            out.append({"title": title or url, "url": url})
    return out


@app.route("/api/content/generate-article", methods=["POST"])
def api_content_generate_article():
    """Stream-generate an article using Claude API with the 12-phase framework."""
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not anthropic_key:
        return jsonify({"error": "ANTHROPIC_API_KEY not set. Add it to your environment."}), 400

    data = request.get_json(force=True)
    writing_prompt = data.get("writing_prompt", "").strip()
    title = data.get("title", "").strip()
    article_id = data.get("article_id")

    if not writing_prompt and not title:
        return jsonify({"error": "Writing prompt or title is required."}), 400

    # Build contextual user prompt.
    # If the topic promises "N <qualifier> …" (e.g. "20 Personalized …"), that N is
    # an ARBITRARY auto-generated number, not a real catalog count — and leaving it
    # in the title anchors the writer, which then pads to N with off-qualifier items
    # and hedges ("can be paired with a personalized …"). So STRIP the number from
    # the title the writer sees, and tell it to set the H1 to the honest count of
    # products that genuinely match the qualifier.
    import re as _re_num
    _m = _re_num.match(r"\s*(\d+)\s+([A-Za-z][A-Za-z-]+)", (title or writing_prompt or ""))
    _title_line = title
    if _m and title:
        _title_line = _re_num.sub(r"^\s*\d+\s+", "", title).strip()

    user_prompt_parts = []
    if writing_prompt:
        user_prompt_parts.append(f"WRITING PROMPT:\n{writing_prompt}")
    else:
        user_prompt_parts.append(f"Write an article about: {_title_line}")

    if _m:
        _num, _qual = _m.group(1), _m.group(2)
        _prods = _qualifying_products(_qual)
        if len(_prods) >= 3:
            # DATA-DRIVEN: the number comes from the catalog — but as distinct gift
            # IDEAS (grouping variants), not one entry per SKU.
            _lst = "\n".join(f"- {p['title']} — {p['url']}" for p in _prods[:80])
            user_prompt_parts.append(
                f"DATA-DRIVEN PRODUCT LIST — the listicle number comes from the catalog, not "
                f"the arbitrary “{_num}” in the topic. The live crawl found these {len(_prods)} "
                f"genuinely-{_qual} products. Use ONLY products from this list — never invent "
                f"or add anything not here.\n"
                f"CRITICAL — DISTINCT IDEAS, NOT VARIANTS: this is a list of gift IDEAS, so each "
                f"numbered item must be a DISTINCT KIND of gift. GROUP mere size/theme variants "
                f"of the same product into ONE numbered entry — do NOT list them separately. "
                f"E.g. a 4-letter, 5-letter, 7-letter, 10-letter name train are the SAME idea: "
                f"feature them as ONE item (“Personalized Name Train”) and note the range inside "
                f"it (“available from 3 to 12 letters”, linking two or three sizes). Likewise, "
                f"do NOT list 19 personalized storybooks as 19 items — group them into a few "
                f"themed entries (e.g. name/keepsake books, adventure books, sibling books) with "
                f"standout examples linked. Aim for however many are GENUINELY distinct — "
                f"typically ~8–12 for this catalog. Set the H1 number to that count of distinct "
                f"ideas (a realistic “10 {_qual} …”, not “{len(_prods)}”). Products:\n{_lst}"
            )
        else:
            # No catalog data — strip the arbitrary number and let it self-count honestly.
            user_prompt_parts.append(
                f"FORMAT — numbered listicle. The topic said “{_num} {_qual} …”, but that "
                f"{_num} is an arbitrary auto-generated number, NOT a target. List ONLY "
                f"products that are genuinely {_qual}, set the H1 number to exactly how many "
                f"you list, and NEVER pad or hedge (“while this isn't {_qual}…”, “({_qual} "
                f"set)” on a non-{_qual} product). A short honest list is REQUIRED."
            )

    # Latent-demand coverage brief (MindReader): feed the DIAGNOSIS into
    # creation. Prefer explicit facets passed by the caller (e.g. from the
    # Demand Coverage tool's uncovered facets); otherwise derive them from the
    # topic. Each facet becomes a required section — this is what makes the
    # draft citable by AI answer engines rather than just well-written.
    _cfg = load_config()
    demand_facets = data.get("demand_facets") or _derive_demand_facets(
        title or writing_prompt, _cfg)
    if demand_facets:
        user_prompt_parts.append(
            "LATENT-DEMAND FACETS TO COVER (MindReader — each MUST be answered by a "
            "dedicated section with concrete, quotable reasoning, not just mentioned):\n"
            + "\n".join(f"- {f}" for f in demand_facets)
        )

    # ── Content-cluster context (hub-and-spoke) ──────────────────
    # If this article belongs to a content cluster, feed the cluster's pillar,
    # money pages, and sibling articles into the brief so the draft deliberately
    # strengthens the cluster (links UP to the hub, cross-links the spokes) —
    # rather than linking opportunistically to a flat list.
    if article_id:
        try:
            _all_articles = content_manager.get_articles()
            _this = next((a for a in _all_articles if a.get("id") == article_id), None)
            _cluster_id = _this.get("cluster_id") if _this else None
            if _cluster_id:
                _cluster = next((c for c in content_manager.get_clusters()
                                 if c.get("id") == _cluster_id), None)
                if _cluster:
                    _mps = {mp["id"]: mp for mp in content_manager.get_money_pages()}
                    lines = [
                        f'CONTENT CLUSTER: This article is a spoke in the "{_cluster.get("name", "")}" '
                        f'topic cluster. Write it to fit and strengthen that cluster (hub-and-spoke), '
                        f'not as a standalone piece.'
                    ]
                    pillar = _cluster.get("pillar_page")
                    if pillar:
                        lines.append(f"CLUSTER PILLAR — you MUST link UP to this hub page: {pillar}")
                    cmp_urls = [_mps[i]["url"] for i in _cluster.get("money_pages", [])
                                if i in _mps and _mps[i].get("url")]
                    if cmp_urls:
                        lines.append("CLUSTER MONEY PAGES (link to the relevant ones):\n"
                                     + "\n".join(f"- {u}" for u in cmp_urls))
                    siblings = [a for a in _all_articles
                                if a.get("cluster_id") == _cluster_id
                                and a.get("id") != article_id and a.get("url")]
                    if siblings:
                        lines.append(
                            "SIBLING ARTICLES IN THIS CLUSTER (cross-link the genuinely relevant "
                            "ones to build the cluster — do not force-link every one):\n"
                            + "\n".join(f"- {a.get('title', '')}: {a['url']}" for a in siblings[:15]))
                    user_prompt_parts.append("\n".join(lines))
        except Exception as _e:
            print(f"[ARTICLE-GEN] cluster context skipped: {_e}", flush=True)

    # Add money pages and products context if available
    money_pages = data.get("money_pages", [])
    if money_pages:
        user_prompt_parts.append(
            "REQUIRED INTERNAL LINKS (you MUST include every one of these):\n"
            + "\n".join(f"- {url}" for url in money_pages)
        )
    products = data.get("products_supported", [])
    if products:
        user_prompt_parts.append(
            "PRODUCTS TO MENTION:\n"
            + "\n".join(f"- {p}" for p in products)
        )

    # Load sitemap URLs for product/category context
    sitemap_path = Path(__file__).parent.parent / "data" / "sitemap_types.json"
    if sitemap_path.exists():
        try:
            with open(sitemap_path) as f:
                sitemap_data = json.load(f)
            categories = [url for url, t in sitemap_data.items() if t == "category"]
            product_urls = [url for url, t in sitemap_data.items() if t == "product"]
            if categories:
                user_prompt_parts.append(
                    "AVAILABLE CATEGORY PAGES ON OUR SITE (link to relevant ones):\n"
                    + "\n".join(f"- {url}" for url in categories[:30])
                )
            if product_urls:
                user_prompt_parts.append(
                    "AVAILABLE PRODUCT PAGES ON OUR SITE (link to relevant ones):\n"
                    + "\n".join(f"- {url}" for url in product_urls[:50])
                )
        except (json.JSONDecodeError, OSError):
            pass

    # Load product image URLs from sitemap for use in <img> tags
    images_path = Path(__file__).parent.parent / "data" / "sitemap_images.json"
    if images_path.exists():
        try:
            with open(images_path) as f:
                image_data = json.load(f)
            product_images = dict(list(image_data.items())[:50])
            if product_images:
                user_prompt_parts.append(
                    "PRODUCT IMAGE URLS (use these in <img> tags when mentioning products):\n"
                    + "\n".join(f"- {url} → {img}" for url, img in list(product_images.items())[:50])
                )
        except (json.JSONDecodeError, OSError):
            pass

    # Load existing blog articles for cross-linking
    try:
        cm_data = content_manager._load_data()
        existing_articles = [
            a for a in cm_data.get("articles", [])
            if a.get("url") and a.get("status") == "published"
        ]
        if existing_articles:
            user_prompt_parts.append(
                "EXISTING BLOG ARTICLES ON OUR SITE (cross-link relevant ones):\n"
                + "\n".join(
                    f"- {a['title']}: {a['url']}" for a in existing_articles[:20]
                )
            )
    except Exception:
        pass

    user_prompt = "\n\n".join(user_prompt_parts)

    model = "claude-sonnet-4-6"

    import httpx as _httpx

    def generate():
        try:
            body = {
                "model": model,
                "max_tokens": 32000,
                "temperature": 0.6,
                "stream": True,
                "system": _ARTICLE_SYSTEM_PROMPT,
                "messages": [{"role": "user", "content": user_prompt}],
            }

            with _httpx.stream(
                "POST",
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": anthropic_key,
                    "anthropic-version": "2023-06-01",
                    "anthropic-beta": "output-128k-2025-02-19",
                    "Content-Type": "application/json",
                },
                json=body,
                timeout=_httpx.Timeout(connect=15.0, read=600.0, write=15.0, pool=15.0),
            ) as response:
                if response.status_code != 200:
                    error_text = response.read().decode()
                    yield f"data: {json.dumps({'error': f'API error {response.status_code}: {error_text}'})}\n\n"
                    return

                for line in response.iter_lines():
                    if not line.startswith("data: "):
                        continue
                    payload = line[6:]
                    if payload == "[DONE]":
                        break
                    try:
                        event = json.loads(payload)
                        event_type = event.get("type", "")

                        if event_type == "content_block_delta":
                            delta = event.get("delta", {})
                            if delta.get("type") == "text_delta":
                                text = delta.get("text", "")
                                yield f"data: {json.dumps({'text': text})}\n\n"

                        elif event_type == "message_stop":
                            usage = event.get("usage", {})
                            if not usage and "message" in event:
                                usage = event["message"].get("usage", {})
                            yield f"data: {json.dumps({'done': True, 'usage': usage})}\n\n"

                        elif event_type == "message_delta":
                            usage = event.get("usage", {})
                            yield f"data: {json.dumps({'done': True, 'usage': usage})}\n\n"

                    except json.JSONDecodeError:
                        continue

        except Exception as e:
            yield f"data: {json.dumps({'error': str(e)})}\n\n"

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


# ============================================================
# SEO LOOP — unattended meta experiments (select → act → verify → learn)
# ============================================================
# The loop engine (selection + verify math + state) lives in
# src/analysis/seo_loop.py; the Magento write path (structurally scoped to
# meta_title/meta_description) in src/data_sources/magento_client.py. This
# layer owns scheduling, LLM rewrite generation, and the apply/revert
# choreography with the post-write render check.

LOOP_REWRITE_SYSTEM = (
    "You write meta titles and meta descriptions for alphabet-trains.com, an "
    "online RETAILER of personalized name trains, name puzzles, step stools, "
    "Montessori toys, classroom rugs, and personalized story books. The store "
    "CARRIES products from independent makers — never say 'we make' or "
    "'handmade by us'. Rules: the title MUST contain the target query's words "
    "naturally, lead with one concrete draw (age range, material, "
    "personalization, a number for list pages) and stay under 60 characters. "
    "No '|' pipes or bolted-on separators — Google rewrites over-templated "
    "titles. The meta description is under 155 characters, promises the "
    "specific value, and ends with a reason to click. Never invent claims "
    "(review counts, awards, shipping promises you can't verify). Respond "
    "ONLY with JSON: {\"meta_title\": \"...\", \"meta_description\": \"...\", "
    "\"hypothesis\": \"one sentence: why this beats the current one\"}"
)


def _loop_site_totals():
    """Site-wide 28d totals from the latest evaluation — the tide the verify
    step normalizes against."""
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            results = json.load(f).get("results", [])
        return {"impressions": sum(r.get("gsc_impressions", 0) or 0 for r in results),
                "clicks": sum(r.get("gsc_clicks", 0) or 0 for r in results)}
    except (OSError, json.JSONDecodeError):
        return {"impressions": 0, "clicks": 0}


def _loop_page_metrics(url):
    """Live 28d GSC metrics for one page (fractions for ctr)."""
    config = load_config()
    gsc_cfg = config.get("data_sources", {}).get("gsc", {})
    gsc = GSCClient(site_url=gsc_cfg.get("property_url", ""),
                    credentials_path=gsc_cfg.get("credentials_path"))
    m = gsc.get_page_metrics(url, days=28)
    return {"impressions": m.impressions_28d, "clicks": m.clicks_28d,
            "ctr": m.ctr_28d, "position": m.avg_position_28d}


def _loop_generate_rewrite(candidate, entity, config):
    """LLM rewrite for one candidate, informed by recent loop outcomes."""
    from src.analysis import seo_loop as sl
    digest = sl.outcomes_digest(sl.load_state())
    user = (f"Page: {entity.get('name', '')} ({candidate.get('asset_type', 'page')})\n"
            f"URL: {candidate['url']}\n"
            f"Target query: “{candidate.get('query', '')}”: "
            + (f"position #{candidate.get('position')}, " if candidate.get('position') else "")
            + f"{candidate.get('impressions')} impressions/28d"
            + (f", CTR {candidate.get('ctr', 0)}% vs {candidate.get('expected_ctr')}% achievable"
               if candidate.get('expected_ctr') is not None else "")
            + ".\n"
            f"Why selected: {candidate.get('reason', '')}\n"
            f"CURRENT meta_title: {entity.get('meta_title') or '(empty)'}\n"
            f"CURRENT meta_description: {entity.get('meta_description') or '(empty)'}\n"
            + (f"\nRecent experiment outcomes (avoid repeating what loses):\n{digest}"
               if digest else ""))
    return _llm_json(LOOP_REWRITE_SYSTEM, user, config, max_tokens=500)


def _loop_postwrite_check(url, meta_title):
    """Fetch the LIVE page: it must render 200 and carry the new title.

    Two Magento behaviors make an instant check lie: full-page cache serves
    the OLD HTML until the tag flushes (defeated with a cache-busting query
    param → FPC/Varnish MISS renders fresh), and flat-catalog indexing makes
    even a FRESH render read stale values until the cron reindex runs
    (defeated by waiting). So: probe at 0s, ~45s, and ~120s, cache-busted,
    and only fail after the last attempt — reporting the title the page IS
    serving, so scope masking vs error pages are distinguishable. Returns
    (ok, detail)."""
    from src.metrics.click_yield import _fetch
    import html as _htmlmod
    if not meta_title:
        return True, "No title to verify."

    def _norm(s):
        # Compare on decoded, entity-neutral, whitespace-collapsed text so an
        # "&" that Magento renders as "&amp;" (or an en-dash, curly quote, etc.)
        # doesn't produce a FALSE "title missing". This was the carpets bug.
        return re.sub(r"\s+", " ", _htmlmod.unescape(s or "")).strip().lower()

    want = _norm(meta_title)
    seen_title = ""
    for i, delay in enumerate((0, 45, 75)):
        if delay:
            time.sleep(delay)
        buster = f"{url}{'&' if '?' in url else '?'}loopcheck={int(time.time())}"
        try:
            html_doc = _fetch(buster)
        except Exception as e:
            if i == 2:
                return False, f"Live fetch failed on final attempt: {e}"
            continue
        if not html_doc or len(html_doc) < 200:
            if i == 2:
                return False, "Live page returned empty/short content."
            continue
        m = re.search(r"<title[^>]*>(.*?)</title>", html_doc, re.S | re.I)
        page_title = _norm(m.group(1)) if m else ""
        # Match against the <title> (decoded) OR the decoded full page, so both
        # entity-encoding and where-the-title-lives are handled.
        if want and (want == page_title or want in page_title
                     or want in _norm(html_doc)):
            note = (" (took ~%ds — flat-catalog reindex lag; the public cache "
                    "refreshes on its own flush/TTL)" % (45 + 75 if i == 2 else 45)
                    if i else "")
            return True, "Write verified on a fresh render." + note
        seen_title = (m.group(1).strip()[:120] if m else "(no <title> found)")
    return False, ("New meta_title missing from fresh renders over ~2 minutes — "
                   f"the page is serving <title>{seen_title}</title>. If that's "
                   "the OLD meta, a store-view override or indexer is masking "
                   "the write; if it's the product name, the theme ignores "
                   "meta_title. Reverting.")


def _loop_dup_losers():
    """URLs slated for consolidation — never experiment on a page about to 301."""
    try:
        from src.analysis.action_plan import _from_duplicates
        with open(DATA_PATH / "latest_evaluation.json") as f:
            results = json.load(f).get("results", [])
        return _from_duplicates(results, []) or set()
    except Exception:
        return set()


def _loop_recent_board_changes():
    """url -> reason for pages the OPERATOR changed recently via board tasks —
    the loop must not stack a second treatment on them."""
    from datetime import datetime as _dt, timedelta as _td
    out = {}
    try:
        cutoff = _dt.now() - _td(days=21)
        for a in ActionLedger().get_all_actions():
            if a.status.value not in ("implemented", "measured", "closed"):
                continue
            try:
                when = _dt.fromisoformat(a.updated_at or a.created_at)
            except (ValueError, TypeError):
                continue
            if when >= cutoff and a.url:
                out[a.url] = "board task changed this page recently"
    except Exception:
        pass
    return out


def _loop_propose(config, limit=None):
    """SELECT + generate rewrites; returns (new_proposals, skipped_notes)."""
    from src.analysis import seo_loop as sl
    from src.data_sources.magento_client import MagentoClient
    from src.analysis.ctr_recovery import find_ctr_recovery

    state = sl.load_state()
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            results = json.load(f).get("results", [])
    except (OSError, json.JSONDecodeError):
        return [], ["No evaluation data."]
    disallow = _robots_disallow_rules()
    ctr_rows = find_ctr_recovery(results, system_disallow=disallow).get("rows", [])
    winnable = _winnable_plan_input()
    revenue = {r.get("url", ""): r.get("ga4_revenue", 0) or 0 for r in results}

    budget = sl.WRITES_PER_WEEK - sl.open_writes_this_week(state) \
        - sum(1 for e in state["experiments"] if e.get("status") == "proposed")
    if limit is not None:
        budget = min(budget, limit)
    if budget <= 0:
        return [], ["Weekly budget already covered by open/applied experiments."]

    try:
        hot = _hot_seo_priority(results).get("priority") or []
        hot_error = None
    except Exception as e:      # a bad hot file must not stop the titles worker; surfaced in the funnel
        hot, hot_error = [], f"hot priority unavailable: {str(e)[:200]}"
        print(f"[SEO Loop] {hot_error}")
    cands, funnel = sl.select_candidates(ctr_rows, winnable, state, hot_rows=hot,
                                         revenue_by_url=revenue,
                                         dup_losers=_loop_dup_losers(),
                                         extra_excluded=_loop_recent_board_changes(),
                                         limit=budget)
    # Site-level context so "why only N out of 1,300 pages" answers itself:
    # most of the site simply has no search demand to experiment on.
    if hot_error:
        funnel["hot_error"] = hot_error
    funnel["pages_total"] = len(results)
    funnel["pages_min_impr"] = sum(
        1 for r in results if (r.get("gsc_impressions", 0) or 0) >= sl.MIN_IMPRESSIONS)
    funnel["pages_min_impr_writable"] = sum(
        1 for r in results if (r.get("gsc_impressions", 0) or 0) >= sl.MIN_IMPRESSIONS
        and (r.get("asset_type") or "") in ("product", "category"))
    funnel["at"] = datetime.now().isoformat(timespec="seconds")
    state["last_funnel"] = funnel
    mc = MagentoClient()
    made, notes = [], []
    for c in cands:
        if not mc.configured:
            notes.append("Magento not configured — cannot resolve pages to products.")
            break
        entity = mc.resolve_url(c["url"], asset_type=c.get("asset_type", ""))
        if not entity:
            try:
                diag = mc.resolve_diag(c["url"])
            except Exception:
                diag = "no unique product/category match"
            notes.append(f"{c['url']}: skipped — {diag}")
            continue
        rewrite, err = _loop_generate_rewrite(c, entity, config)
        if err or not rewrite or not rewrite.get("meta_title"):
            notes.append(f"{c['url']}: rewrite generation failed ({err or 'empty'}).")
            continue
        try:
            page = _loop_page_metrics(c["url"])
        except Exception as e:
            notes.append(f"{c['url']}: baseline GSC fetch failed ({e}).")
            continue
        baseline = {"page": page, "site": _loop_site_totals(),
                    "captured_at": datetime.now().isoformat(timespec="seconds")}
        # Re-proposing a page whose last attempt FAILED revives that row in
        # place (history kept) instead of stacking a duplicate next to it.
        prior = next((e for e in state["experiments"]
                      if e.get("url") == c["url"] and e.get("status") == "failed"), None)
        if prior:
            prior.update({
                "status": "proposed", "applied_at": None, "check_at": None,
                "query": c.get("query", ""), "arm": c.get("arm", ""),
                "selection_reason": c.get("reason", ""),
                "entity": {k: entity[k] for k in
                           ("entity_type", "sku", "category_id", "name",
                            "attribute_set_id", "type_id", "options_count") if k in entity},
                "before": {"meta_title": entity.get("meta_title", ""),
                           "meta_description": entity.get("meta_description", "")},
                "after": {"meta_title": rewrite.get("meta_title", ""),
                          "meta_description": rewrite.get("meta_description", "")},
                "hypothesis": rewrite.get("hypothesis", ""),
                "baseline": baseline,
                "created_at": datetime.now().isoformat(timespec="seconds"),
            })
            prior["verdicts"].append({
                "at": datetime.now().isoformat(timespec="seconds"),
                "verdict": "re-proposed",
                "detail": "Fresh rewrite generated after the earlier failure."})
            made.append(prior)
            continue
        exp = sl.new_experiment(c, entity, rewrite,
                                rewrite.get("hypothesis", ""), baseline)
        state["experiments"].append(exp)
        made.append(exp)
    sl.save_state(state)  # always — the funnel snapshot updates every run
    return made, notes


def _loop_apply(exp_id, enforce_caps=True):
    """Write one proposed experiment to Magento: refresh before-values, PUT,
    live render check, revert immediately on any failure. Enforces caps unless
    the write is an explicit per-page human action (enforce_caps=False)."""
    from src.analysis import seo_loop as sl
    from src.data_sources.magento_client import MagentoClient, MagentoError
    state = sl.load_state()
    exp = next((e for e in state["experiments"] if e["id"] == exp_id), None)
    if not exp:
        return {"error": "Experiment not found."}
    if exp.get("status") != "proposed":
        return {"error": f"Experiment is {exp.get('status')}, not proposed."}
    if enforce_caps and sl.writes_today(state) >= sl.WRITES_PER_DAY:
        return {"error": f"Daily write cap ({sl.WRITES_PER_DAY}) reached — try tomorrow."}
    if enforce_caps and sl.open_writes_this_week(state) >= sl.WRITES_PER_WEEK:
        return {"error": f"Weekly write cap ({sl.WRITES_PER_WEEK}) reached."}
    mc = MagentoClient()
    if not mc.configured:
        return {"error": "Magento not configured (MAGENTO_BASE_URL / MAGENTO_TOKEN)."}
    try:
        fresh = mc.resolve_url(exp["url"], asset_type="")
        if not fresh:
            return {"error": "Page no longer resolves to a unique product/category."}
        # Established empirically (Sep 2026): this store's Magento build cannot
        # REST-save any product carrying customizable options — with or without
        # the options echoed — while admin saves work. Route those to the
        # hand-apply flow instead of failing a fourth time.
        if fresh.get("entity_type") == "product" and (fresh.get("options_count") or 0) > 0:
            return {"error": "This product has customizable options, and this "
                             "store's Magento build can't REST-save option-bearing "
                             "products (admin saves work). Paste the rewrite in "
                             "admin and use “✋ I applied it by hand”."}
        # Refresh the stored before-values at the moment of the write, so a
        # revert restores what was ACTUALLY live, not what we saw at proposal.
        exp["before"] = {"meta_title": fresh.get("meta_title", ""),
                         "meta_description": fresh.get("meta_description", "")}
        exp["entity"] = {k: fresh[k] for k in
                         ("entity_type", "sku", "category_id", "name",
                          "attribute_set_id", "type_id", "options_count") if k in fresh}
        mc.write_meta(fresh, exp["after"]["meta_title"],
                      exp["after"]["meta_description"])
        # CRITICAL guardrail: some Magento builds drop customizable options on
        # product saves. If the option count shrank, alarm — this is data loss
        # on a personalized-products store, worth more than any meta rewrite.
        if fresh.get("entity_type") == "product" and fresh.get("options_count"):
            after = mc.resolve_url(exp["url"], asset_type="")
            if after and (after.get("options_count") or 0) < fresh["options_count"]:
                _save_notification({
                    "type": "seo_loop", "severity": "critical", "url": exp["url"],
                    "message": (f"URGENT: product options dropped from "
                                f"{fresh['options_count']} to {after.get('options_count')} "
                                f"after the meta save on {exp['url']} — restore the "
                                "product's customizable options in admin NOW "
                                "(or from backup).")})
                exp["status"] = "failed"
                exp["verdicts"].append({
                    "at": datetime.now().isoformat(timespec="seconds"),
                    "verdict": "failed",
                    "detail": "Save succeeded but the product LOST customizable "
                              "options — restore them in admin immediately. "
                              "Meta values were still written."})
                sl.save_state(state)
                return {"error": "Product options were lost during save — restore "
                                 "them in admin NOW. See notifications."}
    except MagentoError as e:
        exp["status"] = "failed"
        exp["verdicts"].append({"at": datetime.now().isoformat(timespec="seconds"),
                                "verdict": "failed", "detail": str(e)})
        sl.save_state(state)
        return {"error": f"Magento write failed: {e}"}
    ok, detail = _loop_postwrite_check(exp["url"], exp["after"]["meta_title"])
    if not ok:
        # Immediate self-revert — the page must never stay in an unknown state.
        try:
            mc.write_meta(exp["entity"], exp["before"]["meta_title"],
                          exp["before"]["meta_description"])
            detail += " Reverted to the previous values."
        except MagentoError as e:
            detail += f" REVERT ALSO FAILED ({e}) — fix this page by hand NOW."
        exp["status"] = "failed"
        exp["verdicts"].append({"at": datetime.now().isoformat(timespec="seconds"),
                                "verdict": "failed", "detail": detail})
        sl.save_state(state)
        _save_notification({"type": "seo_loop", "severity": "warning",
                            "url": exp["url"],
                            "message": f"SEO loop write failed post-check: {detail}"})
        return {"error": detail}
    sl.mark_applied(exp)
    exp["verdicts"].append({"at": datetime.now().isoformat(timespec="seconds"),
                            "verdict": "applied", "detail": detail})
    sl.save_state(state)
    return {"success": True, "experiment": exp}


def _loop_revert(exp, state, reason):
    from src.analysis import seo_loop as sl
    from src.data_sources.magento_client import MagentoClient, MagentoError
    if exp.get("manual"):
        # Applied by hand → reverted by hand. Record the verdict and hand the
        # operator the exact values to restore.
        exp["status"] = "reverted"
        exp["reverted_at"] = datetime.now().isoformat(timespec="seconds")
        exp["verdicts"].append({
            "at": datetime.now().isoformat(timespec="seconds"),
            "verdict": "reverted",
            "detail": (f"Revert BY HAND in admin (this row was hand-applied): "
                       f"meta_title → \"{exp['before'].get('meta_title', '')}\"; "
                       f"meta_description → \"{exp['before'].get('meta_description', '')}\". "
                       + reason)})
        _save_notification({"type": "seo_loop", "severity": "warning",
                            "url": exp["url"],
                            "message": f"SEO loop: revert {exp['url']} BY HAND in admin "
                                       "— it was hand-applied; the old values are on "
                                       "the Loop page."})
        sl.save_state(state)
        return
    mc = MagentoClient()
    try:
        mc.write_meta(exp["entity"], exp["before"]["meta_title"],
                      exp["before"]["meta_description"])
        exp["status"] = "reverted"
        exp["reverted_at"] = datetime.now().isoformat(timespec="seconds")
        detail = f"Reverted: {reason}"
    except MagentoError as e:
        detail = f"REVERT FAILED ({e}) — fix by hand: {reason}"
        _save_notification({"type": "seo_loop", "severity": "warning",
                            "url": exp["url"],
                            "message": f"SEO loop revert failed for {exp['url']}: {e}"})
    exp["verdicts"].append({"at": datetime.now().isoformat(timespec="seconds"),
                            "verdict": "reverted", "detail": detail})
    sl.save_state(state)


def _process_seo_loop():
    """Daily tick (runs under the same once-a-day claim as auto-review):
    verify due experiments, then — auto mode only — propose and apply within
    caps. Fully paused when the kill switch is off."""
    from src.analysis import seo_loop as sl
    from datetime import timedelta as _td
    state = sl.load_state()
    settings = state.get("settings", {})
    if not settings.get("enabled"):
        return
    config = load_config()
    today = datetime.now().date().isoformat()

    # 1) VERIFY experiments past their check date.
    for exp in state["experiments"]:
        if exp.get("status") not in ("applied", "suspect"):
            continue
        if not exp.get("check_at") or exp["check_at"] > today:
            continue
        try:
            cur = _loop_page_metrics(exp["url"])
        except Exception as e:
            exp["verdicts"].append({"at": datetime.now().isoformat(timespec="seconds"),
                                    "verdict": "inconclusive",
                                    "detail": f"GSC fetch failed: {e}"})
            exp["check_at"] = (datetime.now() + _td(days=3)).date().isoformat()
            continue
        verdict, detail = sl.verify_experiment(exp, cur, _loop_site_totals())
        exp["verdicts"].append({"at": datetime.now().isoformat(timespec="seconds"),
                                "verdict": verdict, "detail": detail})
        if verdict == "keep":
            exp["status"] = "kept"
        elif verdict == "neutral":
            exp["status"] = "neutral"
        elif verdict == "suspect":
            exp["status"] = "suspect"
            exp["check_at"] = (datetime.now() +
                               _td(days=sl.REVERT_CONFIRM_DAYS)).date().isoformat()
        elif verdict == "revert":
            _loop_revert(exp, state, detail)
        else:  # inconclusive — look again shortly, settle after 3 tries
            if sum(1 for v in exp["verdicts"] if v["verdict"] == "inconclusive") >= 3:
                exp["status"] = "neutral"
            else:
                exp["check_at"] = (datetime.now() + _td(days=7)).date().isoformat()
        if verdict in ("keep", "revert"):
            _save_notification({"type": "seo_loop", "severity": "info",
                                "url": exp["url"],
                                "message": f"SEO loop verdict for {exp['url']}: "
                                           f"{verdict.upper()} — {detail[:200]}"})
    sl.save_state(state)

    # 2) PROPOSE + 3) APPLY — auto mode only; shadow mode waits for clicks.
    if settings.get("mode") != "auto":
        return
    try:
        _loop_propose(config)
    except Exception as e:
        print(f"[SEOLoop] propose failed: {e}")
    state = sl.load_state()
    if sl.writes_today(state) < sl.WRITES_PER_DAY \
            and sl.open_writes_this_week(state) < sl.WRITES_PER_WEEK:
        # Auto mode can only apply what the API can write — option-bearing
        # products need the human hand-apply flow.
        nxt = next((e for e in state["experiments"] if e.get("status") == "proposed"
                    and not ((e.get("entity") or {}).get("options_count") or 0)), None)
        if nxt and (nxt.get("entity") or {}).get("entity_type") == "product" and (nxt["entity"].get("sku")):
            # Step 4 cross-check (Dec 24 2026): no SEO push for a product nobody can buy right now.
            from src.analysis.cross_checks import buyable
            from src.data_sources.magento_client import MagentoClient
            _mc, sku = MagentoClient(), nxt["entity"]["sku"]
            ok, why = buyable(_mc.products_status([sku]).get(sku), _mc.get_stock([sku]).get(sku))
            if ok is False:
                nxt["status"], nxt["note"] = "dismissed", f"cross-check: product {why}, not worth an SEO change now"
                sl.save_state(state)
                print(f"[SEOLoop] skipped {nxt['url']}: product {why}")
                nxt = None
        if nxt:
            res = _loop_apply(nxt["id"])
            print(f"[SEOLoop] auto-apply {nxt['url']}: "
                  f"{'OK' if res.get('success') else res.get('error')}")


@app.route("/loop")
def seo_loop_page():
    return render_template("seo_loop.html")


@app.route("/api/seo-loop")
def api_seo_loop():
    from src.analysis import seo_loop as sl
    from src.data_sources.magento_client import MagentoClient
    state = sl.load_state()
    exps = sorted(state.get("experiments", []),
                  key=lambda e: e.get("created_at", ""), reverse=True)
    # Terminal rows (failed/dismissed) with a newer experiment on the same URL
    # are history, not actionable — mark them so the UI can tuck them away.
    newest = {}
    for e in exps:  # exps is newest-first
        u = e.get("url", "")
        if u not in newest:
            newest[u] = e["id"]
    for e in exps:
        e["superseded"] = (e.get("status") in ("failed", "dismissed")
                           and newest.get(e.get("url", "")) != e["id"])
    return jsonify({
        "settings": state.get("settings", {}),
        "experiments": exps,
        "caps": {"per_week": sl.WRITES_PER_WEEK, "per_day": sl.WRITES_PER_DAY,
                 "used_week": sl.open_writes_this_week(state),
                 "used_today": sl.writes_today(state)},
        "magento_configured": MagentoClient().configured,
        "verify_after_days": sl.VERIFY_AFTER_DAYS,
        "last_funnel": state.get("last_funnel"),
    })


@app.route("/api/seo-loop/settings", methods=["POST"])
def api_seo_loop_settings():
    from src.analysis import seo_loop as sl
    body = request.json or {}
    state = sl.load_state()
    s = state.setdefault("settings", {})
    if "enabled" in body:
        s["enabled"] = bool(body["enabled"])
    if body.get("mode") in ("shadow", "auto"):
        s["mode"] = body["mode"]
    sl.save_state(state)
    return jsonify({"success": True, "settings": s})


@app.route("/api/seo-loop/propose", methods=["POST"])
def api_seo_loop_propose():
    made, notes = _loop_propose(load_config(),
                                limit=(request.json or {}).get("limit"))
    return jsonify({"success": True, "proposed": len(made), "notes": notes})


@app.route("/api/seo-loop/apply", methods=["POST"])
def api_seo_loop_apply():
    res = _loop_apply((request.json or {}).get("id", ""))
    return (jsonify(res), 400) if res.get("error") else jsonify(res)


@app.route("/api/seo-loop/revert", methods=["POST"])
def api_seo_loop_revert():
    from src.analysis import seo_loop as sl
    state = sl.load_state()
    exp = next((e for e in state["experiments"]
                if e["id"] == (request.json or {}).get("id")), None)
    if not exp:
        return jsonify({"error": "Experiment not found."}), 404
    if exp.get("status") not in ("applied", "suspect", "kept", "neutral"):
        return jsonify({"error": f"Nothing live to revert (status {exp.get('status')})."}), 400
    _loop_revert(exp, state, "manual revert from dashboard")
    return jsonify({"success": True, "experiment": exp})


@app.route("/api/seo-loop/mark-applied", methods=["POST"])
def api_seo_loop_mark_applied():
    """The operator pasted the rewrite into Magento admin BY HAND (e.g. a
    product whose REST save is broken) — record it as applied so the baseline,
    28-day verdict, and learning still happen. Verified against the live page
    like any other apply; counts against the write caps (it IS a live change).
    A later revert becomes an instruction, not an API call."""
    from src.analysis import seo_loop as sl
    state = sl.load_state()
    exp = next((e for e in state["experiments"]
                if e["id"] == (request.json or {}).get("id")), None)
    if not exp:
        return jsonify({"error": "Experiment not found."}), 404
    if exp.get("status") != "proposed":
        return jsonify({"error": f"Experiment is {exp.get('status')}, not proposed."}), 400
    if sl.writes_today(state) >= sl.WRITES_PER_DAY:
        return jsonify({"error": f"Daily write cap ({sl.WRITES_PER_DAY}) reached."}), 400
    if sl.open_writes_this_week(state) >= sl.WRITES_PER_WEEK:
        return jsonify({"error": f"Weekly write cap ({sl.WRITES_PER_WEEK}) reached."}), 400
    ok, detail = _loop_postwrite_check(exp["url"], exp["after"]["meta_title"])
    if not ok:
        return jsonify({"error": "Can't confirm the new title on the live page — "
                                 "save it in admin (and flush cache) first. " + detail}), 400
    try:
        exp["baseline"]["page"] = _loop_page_metrics(exp["url"])
        exp["baseline"]["site"] = _loop_site_totals()
        exp["baseline"]["captured_at"] = datetime.now().isoformat(timespec="seconds")
    except Exception:
        pass  # keep the proposal-time baseline if GSC hiccups
    exp["manual"] = True
    sl.mark_applied(exp)
    exp["verdicts"].append({"at": datetime.now().isoformat(timespec="seconds"),
                            "verdict": "applied",
                            "detail": "Applied BY HAND in admin; verified on the "
                                      "live page. " + detail})
    sl.save_state(state)
    return jsonify({"success": True, "experiment": exp})


@app.route("/api/seo-loop/retry", methods=["POST"])
def api_seo_loop_retry():
    """Return a FAILED experiment to proposed so it can be applied again —
    for failures that were environmental (scope bug, cache hiccup), not a
    problem with the rewrite itself. History is kept."""
    from src.analysis import seo_loop as sl
    state = sl.load_state()
    exp = next((e for e in state["experiments"]
                if e["id"] == (request.json or {}).get("id")), None)
    if not exp:
        return jsonify({"error": "Experiment not found."}), 404
    if exp.get("status") != "failed":
        return jsonify({"error": f"Only failed experiments can be retried "
                                 f"(this one is {exp.get('status')})."}), 400
    dup = next((e for e in state["experiments"]
                if e is not exp and e.get("url") == exp.get("url")
                and e.get("status") in ("proposed", "applied", "suspect")), None)
    if dup:
        return jsonify({"error": "A newer experiment already covers this page "
                                 f"({dup['status']}) — use that one instead."}), 400
    exp["status"] = "proposed"
    exp["applied_at"] = None
    exp["check_at"] = None
    exp["verdicts"].append({"at": datetime.now().isoformat(timespec="seconds"),
                            "verdict": "retry", "detail": "Retry requested from dashboard."})
    sl.save_state(state)
    return jsonify({"success": True})


@app.route("/api/seo-loop/dismiss", methods=["POST"])
def api_seo_loop_dismiss():
    from src.analysis import seo_loop as sl
    state = sl.load_state()
    exp = next((e for e in state["experiments"]
                if e["id"] == (request.json or {}).get("id")), None)
    if not exp:
        return jsonify({"error": "Experiment not found."}), 404
    if exp.get("status") != "proposed":
        return jsonify({"error": "Only proposed experiments can be dismissed."}), 400
    exp["status"] = "dismissed"
    sl.save_state(state)
    return jsonify({"success": True})


# ============================================================
# INSTITUTIONAL PROSPECTING AGENT (B2B — data + drafts, human sends)
# ============================================================
# Core rules enforced in code, not prompts: no invented contacts (emails come
# only from retrieved pages), no prices/discounts anywhere, drafts capped at
# 15/run, CAN-SPAM footer (physical address + opt-out) appended
# programmatically and REQUIRED before any draft generates.

INST_DRAFT_SYSTEM = (
    "You draft a short first-contact email from the company Alphabet Trains & "
    "Toys (alphabet-trains.com), written as 'we' (never 'I', never a person's name), an online RETAILER "
    "that supplies schools and childcare centers with classroom rugs and carpets, classroom furniture and "
    "storage, and Montessori-style and sensory toys. Mention ONLY those three. NEVER mention personalized "
    "products (name trains, name puzzles, step stools, story books): those are gifts for families, not for "
    "classrooms (Frank, Dec 24 2026). Never say 'Montessori materials' (to a Montessori school that means the "
    "classic didactic set, which we do not claim to sell). The goal is AWARENESS ONLY. Hard "
    "rules: NEVER mention price, discounts, shipping costs, freight, lead times or "
    "urgency. Reference the specific retrieved fact about their organization "
    "naturally in the first two sentences; if it reads like a mail merge "
    "that merely names the school, it has failed. One low-friction ask only: "
    "may we send links to a few classroom rugs and furniture pieces that fit their rooms. Never offer a "
    "catalog or a call. Body UNDER 110 words, "
    "plain professional tone, no salesiness, no exclamation marks. Do NOT "
    "write a signature or footer; those are appended separately. Respond "
    "ONLY with JSON: {\"subject\": \"...\", \"body\": \"...\"}"
)

_inst_job = SharedJob("institutional", lambda: DATA_PATH / "jobs")


def _inst_footer(settings):
    addr = (settings or {}).get("mailing_address", "").strip()
    if not addr:
        return None
    addr = "\n".join(l for l in addr.splitlines() if l.strip().lower() != "alphabet trains & toys")
    return ("\n\nThe Alphabet Trains & Toys Team\nfrank@alphabet-trains.com\n"
            "Shoptimes Inc. dba Alphabet Trains & Toys\n" + addr +
            "\n\nIf you'd prefer not to receive email from us, reply "
            "\"unsubscribe\" and we won't contact you again.")


def _inst_generate_draft(p, settings, config):
    """Draft for one prospect — refuses without a verified contact, retrieved
    evidence, or the CAN-SPAM mailing address. Returns (draft, error)."""
    footer = _inst_footer(settings)
    if footer is None:
        return None, ("Set the CAN-SPAM mailing address first (Settings) — "
                      "no draft is legal without it.")
    if p.get("contact_confidence") != "verified" or not p.get("email"):
        return None, "No verified contact — flag for research, don't draft."
    ev = p.get("evidence") or {}
    if not ev.get("fact"):
        return None, "No retrieved evidence about this org — research first."
    from src.analysis.autopilot import person_first_name, INST_DRAFT_VERSION
    greet_name = person_first_name(p.get("contact_name"))
    user = (f"Organization: {p['school']} ({p['org_type']}, {p['state']})\n"
            f"Website: {p.get('website', '')}\n"
            f"Recipient: {p.get('contact_name') or '(no name — open without one)'}"
            f"{', ' + p['contact_title'] if p.get('contact_title') else ''}\n"
            f"Retrieved fact about them (source {ev.get('url', '')}):\n"
            f"“{ev['fact']}”\n"
            + (f"Open with 'Hi {greet_name},'." if greet_name else
               "Open with a plain 'Hello,' — no invented names."))
    rewrite, err = _llm_json(INST_DRAFT_SYSTEM, user, config, max_tokens=500)
    if err or not rewrite or not rewrite.get("body"):
        return None, err or "Draft generation returned nothing."
    body = rewrite["body"].strip()
    bad = re.search(r"name train|name puzzle|step stool|stool|story ?book|personali[sz]|catalog|montessori materials",
                    body + " " + rewrite.get("subject", ""), re.I)
    if bad:      # code, not the AI, decides what reaches a school
        return None, f"Draft mentioned '{bad.group(0)}' (not for schools): rejected, will retry next run."
    if len(body.split()) > 120:
        return None, f"Draft over the 120-word cap ({len(body.split())}) — rejected."
    return {"subject": rewrite.get("subject", "").strip()[:120],
            "body": body + footer,
            "to": p["email"], "generated_at": datetime.now().isoformat(timespec="seconds"),
            "version": INST_DRAFT_VERSION}, None


def _inst_research(store, limit=40):
    """Second-hop research for rows that still lack a verified contact.
    Southeast/Montessori first (same ranking as the table)."""
    from src.analysis import institutional as inst
    from src.analysis.institutional_crawl import harvest_org
    todo = [p for p in sorted(store["prospects"], key=inst.rank_key)
            if p.get("status") in ("new", "flagged_research")
            and p.get("website") and p.get("contact_confidence") != "verified"]
    researched = flagged = 0
    for p in todo[:limit]:
        _inst_job["phase"] = f"researching {p['school'][:40]}…"
        upd = harvest_org(p["website"])
        p.update({k: v for k, v in upd.items() if v})
        if upd.get("contact_confidence") == "verified":
            p["contact_confidence"] = "verified"
        p["status"] = ("researched" if p.get("email") and p.get("evidence")
                       else "flagged_research")
        p["updated_at"] = datetime.now().isoformat(timespec="seconds")
        researched += 1
        if p["status"] == "flagged_research":
            flagged += 1
        inst.save_store(store)  # persist as we go — crawls are interruptible
    return researched, flagged


def _inst_crawl_job(states):
    from src.analysis import institutional as inst
    from src.analysis.institutional_crawl import (
        crawl_ami_schools, crawl_ams_schools, log as _clog)
    try:
        _clog(f"===== CRAWL START — states: {', '.join(states)} =====")
        store = inst.load_store()
        added_total, dupes_total, notes, zero_yield = 0, 0, [], []
        # Both Montessori directories, filtered to the selected states: AMI/USA
        # (Squarespace JSON) and AMS (Algolia). Dedup merges any school in both.
        for label, fn in (("AMI", crawl_ami_schools), ("AMS", crawl_ams_schools)):
            _inst_job["phase"] = f"{label} locator ({len(states)} state(s))"
            prospects, note = fn(set(states))
            notes.append(note)
            if not prospects:
                zero_yield.append(note)
                continue
            added, dupes = inst.add_prospects(store, prospects)
            added_total += len(added)
            dupes_total += dupes
            inst.save_store(store)
        _inst_job["phase"] = "second-hop research"
        researched, flagged = _inst_research(store)
        verified = sum(1 for p in store["prospects"]
                       if p.get("contact_confidence") == "verified")
        inst.run_report(store, {
            "kind": "crawl", "states": states, "rows_added": added_total,
            "dupes_skipped": dupes_total, "researched": researched,
            "flagged_for_research": flagged, "verified_contacts_total": verified,
            "zero_yield_sources": zero_yield, "notes": notes,
        })
        inst.save_store(store)
        if zero_yield:
            _save_notification({"type": "institutional", "severity": "warning",
                                "message": "Institutional crawl returned no schools — "
                                           + "; ".join(zero_yield)[:200]
                                           + ". See the 📜 crawl log on the B2B page."})
        _clog(f"===== CRAWL DONE — +{added_total} rows, {researched} researched, "
              f"{len(zero_yield)} zero-yield source(s) =====")
        _inst_job["note"] = f"Done: +{added_total} rows, {researched} researched."
    except Exception as e:
        import traceback
        _clog(f"===== CRAWL FAILED: {e} =====\n{traceback.format_exc()}")
        _inst_job["note"] = f"Crawl failed: {e}"
    finally:
        _inst_job["running"] = False
        _inst_job["phase"] = ""


def _inst_draft_batch_job():
    from src.analysis import institutional as inst
    try:
        config = load_config()
        store = inst.load_store()
        eligible = [p for p in sorted(store["prospects"], key=inst.rank_key)
                    if p.get("status") == "researched" and not p.get("draft")
                    and p.get("contact_confidence") == "verified"]
        done = 0
        errors = []
        for p in eligible[:inst.DRAFTS_PER_RUN]:
            _inst_job["phase"] = f"drafting {p['school'][:40]}…"
            draft, err = _inst_generate_draft(p, store.get("settings"), config)
            if err:
                errors.append(f"{p['school']}: {err}")
                continue
            p["draft"] = draft
            p["status"] = "drafted"
            p["updated_at"] = datetime.now().isoformat(timespec="seconds")
            done += 1
            inst.save_store(store)
        inst.run_report(store, {"kind": "drafts", "drafts_queued": done,
                                "errors": errors[:10]})
        inst.save_store(store)
        _inst_job["note"] = f"{done} draft(s) queued" + \
            (f", {len(errors)} skipped" if errors else "")
    except Exception as e:
        _inst_job["note"] = f"Draft batch failed: {e}"
    finally:
        _inst_job["running"] = False
        _inst_job["phase"] = ""


def _inst_start(target, *args):
    if _inst_job["running"]:
        return False
    _inst_job.update({"running": True, "phase": "starting…", "note": ""})
    threading.Thread(target=target, args=args, daemon=True).start()
    return True


@app.route("/institutional")
def institutional_page():
    return render_template("institutional.html")


@app.route("/api/institutional")
def api_institutional():
    from src.analysis import institutional as inst
    store = inst.load_store()
    prospects = sorted(store["prospects"], key=inst.rank_key)
    return jsonify({
        "settings": store.get("settings", {}),
        "sources": store.get("sources", {}),
        "prospects": prospects,
        "runs": (store.get("runs") or [])[-5:][::-1],
        "job": _inst_job,
        "drafts_per_run": inst.DRAFTS_PER_RUN,
        "southeast": sorted(inst.SOUTHEAST),
        "ami_states": sorted(inst.AMI_SLUGS.keys()),
        "stats": {
            "total": len(prospects),
            "verified": sum(1 for p in prospects
                            if p.get("contact_confidence") == "verified"),
            "drafted": sum(1 for p in prospects if p.get("status") == "drafted"),
            "flagged": sum(1 for p in prospects
                           if p.get("status") == "flagged_research"),
        },
    })


@app.route("/api/institutional/settings", methods=["POST"])
def api_institutional_settings():
    from src.analysis import institutional as inst
    store = inst.load_store()
    body = request.json or {}
    if "mailing_address" in body:
        store["settings"]["mailing_address"] = str(body["mailing_address"]).strip()
    inst.save_store(store)
    return jsonify({"success": True, "settings": store["settings"]})


@app.route("/api/institutional/log")
def api_institutional_log():
    """The crawl activity log (tail) so the operator can see real fetching."""
    from src.analysis.institutional_crawl import read_log
    return jsonify({"log": read_log(int(request.args.get("lines") or 300)),
                    "running": _inst_job.get("running", False),
                    "phase": _inst_job.get("phase", "")})


@app.route("/api/institutional/crawl", methods=["POST"])
def api_institutional_crawl():
    from src.analysis import institutional as inst
    states = [(s or "").upper() for s in (request.json or {}).get("states", [])
              if (s or "").upper() in inst.AMI_SLUGS]
    if not states:
        return jsonify({"error": "Pick at least one state with an AMI locator page."}), 400
    if not _inst_start(_inst_crawl_job, states):
        return jsonify({"error": "A job is already running."}), 400
    return jsonify({"success": True, "states": states})


def _inst_crawl_schools_job(states):
    from src.analysis import institutional as inst
    from src.analysis.institutional_crawl import crawl_public_schools, log as _clog
    try:
        _clog(f"===== PUBLIC SCHOOLS CRAWL START — states: {', '.join(states)} =====")
        store = inst.load_store()
        prospects, note = crawl_public_schools(set(states))
        added, dupes = inst.add_prospects(store, prospects) if prospects else ([], 0)
        inst.save_store(store)
        inst.run_report(store, {"kind": "public_schools", "states": states,
                                "rows_added": len(added), "dupes_skipped": dupes,
                                "note": note})
        inst.save_store(store)
        _clog(f"===== PUBLIC SCHOOLS DONE — +{len(added)} rows ({note}) =====")
        _inst_job["note"] = f"Public schools: +{len(added)} rows. {note}"
    except Exception as e:
        import traceback
        _clog(f"===== PUBLIC SCHOOLS FAILED: {e} =====\n{traceback.format_exc()}")
        _inst_job["note"] = f"Public schools crawl failed: {e}"
    finally:
        _inst_job["running"] = False
        _inst_job["phase"] = ""


@app.route("/api/institutional/crawl-schools", methods=["POST"])
def api_institutional_crawl_schools():
    """NCES public elementary schools for the selected states (classroom-rug
    list). Separate from the Montessori crawl; no auto-research (no emails)."""
    states = [(s or "").upper() for s in (request.json or {}).get("states", [])
              if isinstance(s, str) and len(s) == 2 and s.isalpha()]
    if not states:
        return jsonify({"error": "Pick at least one state."}), 400
    _inst_job["phase"] = f"NCES public schools ({len(states)} state(s))"
    if not _inst_start(_inst_crawl_schools_job, states):
        return jsonify({"error": "A job is already running."}), 400
    return jsonify({"success": True, "states": states})


@app.route("/api/institutional/research", methods=["POST"])
def api_institutional_research():
    from src.analysis import institutional as inst
    limit = int((request.json or {}).get("limit") or 40)  # read BEFORE the thread

    def _job():
        try:
            store = inst.load_store()
            researched, flagged = _inst_research(store, limit=limit)
            inst.run_report(store, {"kind": "research", "researched": researched,
                                    "flagged_for_research": flagged})
            inst.save_store(store)
            _inst_job["note"] = f"Researched {researched}, flagged {flagged}."
        except Exception as e:
            _inst_job["note"] = f"Research failed: {e}"
        finally:
            _inst_job["running"] = False
            _inst_job["phase"] = ""
    if not _inst_start(_job):
        return jsonify({"error": "A job is already running."}), 400
    return jsonify({"success": True})


@app.route("/api/institutional/draft-batch", methods=["POST"])
def api_institutional_draft_batch():
    if not _inst_start(_inst_draft_batch_job):
        return jsonify({"error": "A job is already running."}), 400
    return jsonify({"success": True})


@app.route("/api/institutional/status", methods=["POST"])
def api_institutional_status():
    from src.analysis import institutional as inst
    body = request.json or {}
    store = inst.load_store()
    p = next((x for x in store["prospects"] if x["id"] == body.get("id")), None)
    if not p:
        return jsonify({"error": "Prospect not found."}), 404
    if body.get("status") not in inst.STATUSES:
        return jsonify({"error": "Unknown status."}), 400
    p["status"] = body["status"]
    p["updated_at"] = datetime.now().isoformat(timespec="seconds")
    inst.save_store(store)
    return jsonify({"success": True})


@app.route("/api/institutional/import", methods=["POST"])
def api_institutional_import():
    from src.analysis import institutional as inst
    body = request.json or {}
    state = (body.get("state") or "").upper()
    if len(state) != 2:
        return jsonify({"error": "Pick the state this file belongs to."}), 400
    store = inst.load_store()
    added, dupes, total, err = inst.import_csv(
        store, body.get("csv_text") or "", state,
        f"state_licensing:{state}")
    if err:
        return jsonify({"error": err}), 400
    inst.run_report(store, {"kind": "import", "state": state,
                            "rows_in_file": total, "rows_added": added,
                            "dupes_skipped": dupes})
    inst.save_store(store)
    return jsonify({"success": True, "added": added, "dupes": dupes,
                    "total": total})


@app.route("/api/institutional/export")
def api_institutional_export():
    from src.analysis import institutional as inst
    csv_text = inst.export_csv(inst.load_store())
    return Response(csv_text, mimetype="text/csv",
                    headers={"Content-Disposition":
                             "attachment; filename=institutional_prospects.csv"})


@app.route("/api/institutional/check-sources", methods=["POST"])
def api_institutional_check_sources():
    """Health-check the state source links — a dead link gets flagged loudly
    instead of rotting (same principle as selector-breakage reporting)."""
    from src.analysis import institutional as inst
    from src.analysis.institutional_crawl import fetch
    store = inst.load_store()
    dead = []
    for st, src in store["sources"].items():
        html = fetch(src.get("url", ""), timeout=15)
        src["health"] = "alive" if html else "dead"
        src["checked_at"] = datetime.now().isoformat(timespec="seconds")
        if not html:
            dead.append(st)
    inst.save_store(store)
    return jsonify({"success": True, "dead": dead})


# ============================================================
# LINK TARGETS — surgical link-gap analysis per authority-blocked page
# ============================================================
# Two sources side by side: automated DataForSEO (self-refreshing) and pasted
# Ahrefs exports. Neither is "the truth" — the two indexes count referring
# domains differently, so the page shows both and lets the operator compare.

_lt_job = SharedJob("link_targets", lambda: DATA_PATH / "jobs")


@app.route("/link-targets")
def link_targets_page():
    return render_template("link_targets.html")


def _lt_build_targets():
    """Build the ranked Link Targets list (money pages + their keywords), merging
    live striking-distance rows with any stored RD measurements. Shared by the
    worksheet endpoint and the Ahrefs-batch-list generator so both see exactly the
    same pages and keywords. Returns (targets, store)."""
    from src.analysis import link_targets as lt
    store = lt.load_store()
    # The QUEUE (which pages, which keywords) is knowable instantly from the
    # latest evaluation — only the RD numbers need budgeted lookups. Build it
    # live and merge whatever measurements the store already has, so the page
    # is never empty just because "Measure gaps" hasn't run yet.
    live = []
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            results = json.load(f).get("results", [])
        from src.analysis.growth_playbook import find_striking_distance
        # Show EVERY striking-distance page, each tagged with its lever — not
        # only the "needs backlinks" ones — so nothing is filtered out of view.
        live = lt.build_targets(find_striking_distance(
            results, system_disallow=_robots_disallow_rules()),
            include_all_levers=True)
    except Exception:
        pass
    if live:
        stored = store.get("targets", {})
        merged = []
        for t in live:
            m = dict(stored.get(t["url"]) or {})
            # Keep per-source results (dataforseo / ahrefs) if computed by the
            # current model; drop stale-model ones so a wrong number never
            # resurfaces.
            srcs = {k: v for k, v in (m.get("sources") or {}).items()
                    if v.get("model") == lt.MODEL_VERSION or v.get("verdict") == "pending"}
            # Per-keyword gaps (head term + long-tail) — drop stale-model ones.
            gaps = [g for g in (m.get("keyword_gaps") or [])
                    if g.get("model") == lt.MODEL_VERSION]
            m.update(t)  # refresh keywords/impressions
            # Keep any keywords promoted from the What-if tester (manual_keywords)
            # visible in the worksheet even though they aren't striking rows.
            manual = (stored.get(t["url"]) or {}).get("manual_keywords") or []
            if manual:
                have = {(k.get("query") or "").lower() for k in m.get("keywords", [])}
                for mk in manual:
                    if (mk.get("query") or "").lower() not in have:
                        m.setdefault("keywords", []).append(mk)
                m["manual_keywords"] = manual
            m["sources"] = srcs
            m["keyword_gaps"] = gaps
            # The single best REACHABLE opportunity across this page's keywords,
            # even when the head term itself is parity/out-of-reach.
            opp = lt.best_opportunity(gaps)
            m["best_opportunity"] = opp
            head_v = _lt_best_verdict(srcs)
            # Rank by the reachable opportunity when there is one, else by the
            # head-term verdict — so "parity on the head term, gap on a
            # long-tail" pages rise instead of sinking with the parity rows.
            m["verdict"] = opp["verdict"] if opp else head_v
            merged.append(m)

        # Order: reachable link opportunities first, then the "needs backlinks"
        # (external-lever) pages, then pages with a cheaper lever (on-page /
        # internal) — each by verdict feasibility then search demand. Nothing
        # is dropped; the cheaper-lever pages just sink below the link targets.
        def _lt_sortkey(t):
            has_opp = 0 if t.get("best_opportunity") else 1
            is_ext = 0 if t.get("lever") == "external" else 1
            vr = lt._VERDICT_RANK.get(t.get("verdict", "unknown"), 3)
            return (has_opp, is_ext, vr, -(t.get("total_impressions") or 0))
        targets = sorted(merged, key=_lt_sortkey)
    else:
        targets = lt.rank_targets(list(store.get("targets", {}).values()))
    # Deep-link each keyword straight into Ahrefs Keywords Explorer (US) so the
    # operator reads the authoritative SERP overview in one click.
    for t in targets:
        kw = (t.get("keywords") or [{}])[0].get("query", "")
        if kw:
            from urllib.parse import quote
            t["ahrefs_url"] = ("https://app.ahrefs.com/keywords-explorer/google/us/"
                               "overview?keyword=" + quote(kw))
    # Join: how many qualified link prospects already point at each page.
    try:
        from src.analysis.link_prospects import load_link_prospects, load_statuses
        lp = load_link_prospects() or {}
        st = load_statuses()
        by_url = {}
        for p in lp.get("prospects", []):
            if (p.get("tier") or 0) <= 0:
                continue
            if st.get((p.get("domain") or "").lower(), {}).get("status") == "skipped":
                continue
            by_url[p.get("target_url", "")] = by_url.get(p.get("target_url", ""), 0) + 1
        for t in targets:
            t["prospects_ready"] = by_url.get(t["url"], 0)
    except Exception:
        pass
    return targets, store


@app.route("/api/link-targets")
def api_link_targets():
    from src.analysis import link_targets as lt
    targets, store = _lt_build_targets()
    try:
        from src.data_sources.dataforseo_client import get_backlinks_remaining_quota
        dfs_budget = get_backlinks_remaining_quota()
    except Exception:
        dfs_budget = None
    # Flat, ranked outreach worksheet: one row per (page, keyword) with its
    # links-needed number — the thing you build outreach from.
    worksheet = lt.worksheet_rows(targets)
    return jsonify({"targets": targets, "worksheet": worksheet,
                    "updated_at": store.get("updated_at"),
                    "job": _lt_job, "dataforseo_budget": dfs_budget})


# Marketplaces / mega-sites whose referring-domain counts (millions) are not a
# realistic target for a small store and would blow out the median in the
# Ahrefs-KD formula — the root cause of the old "+52,334 links needed". They rank
# for almost every product term but are not reachable competitors, so we leave
# them out of the batch list.
_AHREFS_EXCLUDE_HOSTS = (
    "amazon.", "etsy.", "walmart.", "target.", "ebay.", "aliexpress.", "temu.",
    "pinterest.", "youtube.", "youtu.be", "facebook.", "instagram.", "reddit.",
    "wikipedia.", "tiktok.", "google.", "bing.", "yahoo.", "wayfair.", "houzz.",
    "quora.", "yelp.",
)


def _ahrefs_host(url: str) -> str:
    from urllib.parse import urlparse
    try:
        host = (urlparse(url).netloc or "").lower()
        if host.startswith("www."):
            host = host[4:]
        return host
    except Exception:
        return ""


@app.route("/api/link-targets/ahrefs-batch")
def api_link_targets_ahrefs_batch():
    """Build the paste-ready URL list for Ahrefs → Batch Analysis (Exact URL mode).

    Combines YOUR money pages (the Link Targets worksheet) with the competitor
    pages that currently outrank them for their money keywords (from the cached
    SERP), so one batch export gives every referring-domain number the Ahrefs-KD
    "links needed" formula needs. Marketplaces/mega-sites are excluded (see above).
    Read-only; hits no external API — reuses cached SERP + the existing worksheet.
    Query param: ?scope=board (default, worksheet pages) — kept simple for now.
    """
    from src.data_sources import serp_client
    LIMIT = 200
    try:
        targets, _store = _lt_build_targets()
    except Exception as e:
        return jsonify({"error": f"Could not build targets: {e}"}), 500

    site_dom = ""
    try:
        cfg = load_config()
        site_dom = (cfg.get("business_context", {}).get("domain")
                    or cfg.get("site_url") or "").lower()
        site_dom = site_dom.replace("https://", "").replace("http://", "").replace("www.", "").strip("/")
    except Exception:
        pass

    mine, mine_seen = [], set()
    comp, comp_seen = [], set()
    queries_total = 0
    queries_with_serp = 0

    for t in targets:
        url = (t.get("url") or "").strip()
        if url:
            key = url.rstrip("/")
            if key not in mine_seen:
                mine_seen.add(key)
                mine.append(url)
        # This page's money keywords → their cached SERP → competitor pages
        for kw in (t.get("keywords") or []):
            q = (kw.get("query") or "").strip()
            if not q:
                continue
            queries_total += 1
            cached = serp_client.get_cached_serp(q)
            if not cached:
                continue
            queries_with_serp += 1
            for r in (cached.get("organic_results") or []):
                if (r.get("position") or 99) > 10:
                    continue
                cu = (r.get("url") or "").strip()
                if not cu:
                    continue
                host = _ahrefs_host(cu)
                if site_dom and site_dom in host:
                    continue  # that's us
                if any(host.startswith(x) or ("." + x) in ("." + host) for x in _AHREFS_EXCLUDE_HOSTS):
                    continue
                ckey = cu.rstrip("/")
                if ckey in comp_seen or ckey in mine_seen:
                    continue
                comp_seen.add(ckey)
                comp.append(cu)

    # Mine first (always keep every one of your pages), then competitors, capped.
    ordered = mine + comp
    truncated = len(ordered) > LIMIT
    ordered = ordered[:LIMIT]
    # If truncation would drop your own pages (many pages, few slots), your pages
    # still come first, so they're never the ones cut.
    kept_mine = [u for u in ordered if u.rstrip("/") in mine_seen]
    kept_comp = [u for u in ordered if u.rstrip("/") not in mine_seen]

    return jsonify({
        "text": "\n".join(ordered),
        "total": len(ordered),
        "mine": len(kept_mine),
        "competitors": len(kept_comp),
        "limit": LIMIT,
        "truncated": truncated,
        "queries_total": queries_total,
        "queries_with_serp": queries_with_serp,
        "site_domain": site_dom,
    })


@app.route("/api/link-targets/ahrefs-batch/import", methods=["POST"])
def api_link_targets_ahrefs_batch_import():
    """Fill the WHOLE board from one Ahrefs Batch Analysis CSV export.

    Body: {csv_text}. The CSV is {URL, Referring Domains, Domain Rating} per row
    (your pages + their competitors). For each page + money keyword we read the
    cached SERP, look up each ranking competitor's referring domains from the CSV,
    and run the Ahrefs-KD median formula — writing per-keyword gaps across every
    page at once instead of one SERP-overview upload at a time."""
    from src.analysis import link_targets as lt
    from src.data_sources import serp_client
    body = request.get_json(silent=True) or {}
    csv_text = body.get("csv_text") or ""
    if not csv_text.strip():
        return jsonify({"error": "Paste or choose the Batch Analysis CSV first."}), 400

    rd_by, dr_by, err = lt.parse_batch_csv(csv_text)
    if err:
        return jsonify({"error": err}), 400
    if not rd_by:
        return jsonify({"error": "No usable rows in that CSV."}), 400

    try:
        targets, _ = _lt_build_targets()
    except Exception as e:
        return jsonify({"error": f"Could not build targets: {e}"}), 500

    store = lt.load_store()
    store.setdefault("targets", {})
    pages_measured = 0
    keywords_measured = 0
    pages_no_serp = 0
    pages_missing_own = 0
    matched_pages = 0

    for t in targets:
        url = t.get("url")
        if not url or not t.get("keywords"):
            continue
        own_in_csv = lt._norm_url(url) in rd_by
        if own_in_csv:
            matched_pages += 1
        gaps = lt.batch_page_gaps(t, rd_by, serp_client.get_cached_serp, max_keywords=3)
        measured = [g for g in gaps if g.get("verdict") != "pending"]
        if not measured:
            # Diagnose WHY nothing measured, for an honest summary.
            if not own_in_csv:
                pages_missing_own += 1
            elif all("cached SERP" in (g.get("note") or "") for g in gaps):
                pages_no_serp += 1
            continue
        row = store["targets"].setdefault(url, {})
        row.update(t)  # refresh keywords/impressions/lever
        row["keyword_gaps"] = gaps
        row.setdefault("sources", {})["ahrefs"] = measured[0]
        pages_measured += 1
        keywords_measured += len(measured)

    store["updated_at"] = datetime.now().isoformat(timespec="seconds")
    lt.save_store(store)

    return jsonify({
        "success": True,
        "urls_in_csv": len(rd_by),
        "pages_measured": pages_measured,
        "keywords_measured": keywords_measured,
        "pages_missing_own_row": pages_missing_own,
        "pages_no_cached_serp": pages_no_serp,
        "your_pages_matched": matched_pages,
    })


@app.route("/api/link-targets/send-content-gaps", methods=["POST"])
def api_link_targets_send_content_gaps():
    """Turn the 'not links — content/relevance gap' winners into Task Board tasks.

    These are pages where the referring-domain math proved links aren't the
    lever — you already match/out-link the page-1 competitors yet sit on page 2.
    The upside there is on-page content, so we create one CONTENT_CLARIFY task
    per page (its highest-demand qualifying keyword) with plain-English steps,
    ranked by impressions, deduped against tasks already on the board."""
    from src.analysis import link_targets as lt
    MIN_IMPR = 300
    POS_LO, POS_HI = 4.0, 30.0
    MAX_CREATE = 25

    try:
        targets, _ = _lt_build_targets()
        worksheet = lt.worksheet_rows(targets)
    except Exception as e:
        return jsonify({"error": f"Could not build worksheet: {e}"}), 500

    # Best qualifying keyword per page (links-not-the-lever + real demand + winnable rank).
    LINKS_NOT_LEVER = ("content_gap", "parity")
    best_by_url = {}
    for r in worksheet:
        if r.get("status") != "measured" or r.get("verdict") not in LINKS_NOT_LEVER:
            continue
        impr = r.get("impressions") or 0
        pos = r.get("position") or 0
        if impr < MIN_IMPR or not (POS_LO <= pos <= POS_HI):
            continue
        cur = best_by_url.get(r["url"])
        if not cur or impr > (cur.get("impressions") or 0):
            best_by_url[r["url"]] = r

    # Dedup against everything already on the board (any non-closed status).
    ledger = ActionLedger()
    existing_keys = set()
    for status in (ActionStatus.PROPOSED, ActionStatus.APPROVED,
                   ActionStatus.IMPLEMENTED, ActionStatus.MEASURED):
        for a in ledger.get_actions_by_status(status):
            k = (a.recommendation_json or {}).get("dedup_key")
            if k:
                existing_keys.add(k)

    config = load_config()
    candidates = sorted(best_by_url.values(),
                        key=lambda r: -(r.get("impressions") or 0))
    created, skipped = 0, 0
    for r in candidates:
        if created >= MAX_CREATE:
            break
        url = r["url"]
        q = r.get("query", "")
        dedup_key = f"linktargets-contentgap:{url}:{q.lower()}"
        if dedup_key in existing_keys:
            skipped += 1
            continue
        asset_type = r.get("asset_type", "other")
        aov, cvr, margin, _ = _biz_params(config, asset_type)
        impr = r.get("impressions") or 0
        pos = r.get("position") or 0
        you = r.get("you")
        page1 = r.get("page1")
        # Conservative upside: a page-2 term moved onto page 1 captures a small
        # slice of its impressions as clicks. Deliberately modest.
        upside_clicks = impr * 0.05
        ev_val = round(max(0, upside_clicks) * cvr * aov * margin, 2)
        steps = [
            f"You rank #{pos:.1f} for “{q}” with {impr:,} impressions/month — stuck on page 2.",
            (f"You already have {you} referring domains to this page vs ~{page1} for the sites on "
             "page 1, so this is NOT a backlink problem — it's a content / relevance gap."),
            (f"Open your page and the top 3 Google results for “{q}”. Note what they cover "
             "that you don't: depth, specific sub-questions answered, format (guide / list / "
             "comparison), and how they use the exact phrase."),
            (f"Rewrite the page to match that intent: put “{q}” in the H1, the first "
             "sentence, and the <title>; expand the thin sections; add the sub-topics the "
             "competitors cover."),
            "Save, then in Google Search Console use URL Inspection → Request Indexing.",
            "Leave it 3–4 weeks — the Task Board measures the clicks/impressions change for you.",
        ]
        _persist_action({
            "url": url,
            "action": "CONTENT_CLARIFY",
            "primary_constraint": "Content / Relevance",
            "asset_type": asset_type,
            "expected_value": ev_val,
            "confidence": 0.5,
            "risk_level": "low",
            "source": "link_targets_content_gap",
            "dedup_key": dedup_key,
            "gsc_impressions": impr,
            "gsc_position": pos,
            "implementation_summary": f"Rank #{pos:.1f} for '{q}' ({impr:,}/mo) — content/relevance fix, not links",
            "implementation_steps": steps,
            "top_queries": [{"query": q, "impressions": impr, "position": pos}],
        })
        existing_keys.add(dedup_key)
        created += 1

    return jsonify({
        "success": True,
        "created": created,
        "skipped_already_on_board": skipped,
        "eligible_pages": len(best_by_url),
    })


def _cg_top_query(url: str) -> str:
    """The page's best money query — highest-impression term from the last
    evaluation, else its top Link Targets keyword."""
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            for r in json.load(f).get("results", []):
                if (r.get("url") or "").rstrip("/") == url.rstrip("/"):
                    qs = sorted((r.get("top_queries") or []),
                                key=lambda q: -(q.get("impressions") or 0))
                    if qs:
                        return qs[0].get("query", "")
    except Exception:
        pass
    try:
        from src.analysis import link_targets as lt
        row = (lt.load_store().get("targets", {}) or {}).get(url) or {}
        kws = row.get("keywords") or []
        if kws:
            return kws[0].get("query", "")
    except Exception:
        pass
    return ""


@app.route("/api/competitor-gap")
def api_competitor_gap():
    """Why the page ranking #1 beats yours. Crawls your page + the top emulable
    competitors for this page's money query and returns the concrete on-page gaps
    (content depth, page type vs intent, exact-phrase usage, structure, schema).
    Read-only. ?url=<your page>[&query=<term>]."""
    from src.analysis import competitor_gap as cg
    from src.analysis import link_targets as lt
    from src.data_sources import serp_client
    url = (request.args.get("url") or "").strip()
    query = (request.args.get("query") or "").strip()
    if not url:
        return jsonify({"error": "No page url given."}), 400
    if not query:
        query = _cg_top_query(url)
    if not query:
        return jsonify({"error": "No search query is known for this page yet — measure it on "
                                 "Link Targets first, then retry."}), 200

    cached = serp_client.get_cached_serp(query)
    if not cached or not (cached.get("organic_results")):
        return jsonify({"error": f"No cached search results for “{query}” yet. Run "
                                 "“Measure via DataForSEO” on Link Targets, then retry.",
                        "query": query}), 200

    my_dom = lt._domain(url)
    comp_urls, seen_dom, marketplaces, my_pos = [], set(), 0, None
    for r in (cached.get("organic_results") or [])[:10]:
        u = (r.get("url") or "").strip()
        d = lt._domain(u)
        if not u or not d:
            continue
        if my_dom and my_dom in d:
            my_pos = my_pos or r.get("position")
            continue
        if not lt.is_emulable(u):
            marketplaces += 1
            continue
        if d in seen_dom:
            continue
        seen_dom.add(d)
        comp_urls.append(u)
        if len(comp_urls) >= 2:   # 2 is enough for a comparison; keeps the live crawl fast
            break

    if not comp_urls:
        return jsonify({"available": False, "query": query, "my_serp_position": my_pos,
                        "marketplaces_in_top": marketplaces,
                        "verdict": (f"The top results for “{query}” are all marketplaces / "
                                    "platforms (Amazon, Etsy, big directories) — there's no comparable "
                                    "independent page to learn from. This SERP is marketplace-locked; "
                                    "compete on long-tail variants or a content angle instead."),
                        "gaps": []}), 200

    try:
        from src.crawlers.simple_crawler import SimpleCrawler
        crawler = SimpleCrawler(timeout=8, max_concurrent=3, request_delay=0.15,
                                user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                            "AppleWebKit/537.36 (KHTML, like Gecko) "
                                            "Chrome/125.0.0.0 Safari/537.36"))
        results = crawler.crawl_urls([url] + comp_urls, show_progress=False)
    except Exception as e:
        return jsonify({"error": f"Crawl failed: {e}", "query": query}), 200

    by_url = {}
    for cr in results:
        by_url[(cr.url or "").rstrip("/")] = cr

    def _prof(u):
        cr = by_url.get(u.rstrip("/"))
        if not cr or cr.error or (not cr.title and not cr.word_count):
            return None
        return cg.profile({
            "url": cr.url, "title": cr.title, "h1": cr.h1,
            "word_count": cr.word_count, "headings": cr.headings,
            "schema_types": cr.schema_types, "content_preview": cr.content_preview,
            "internal_links": len(cr.internal_outlinks or []),
        }, query)

    mine = _prof(url)
    if not mine:
        return jsonify({"error": "Couldn't read your page (the crawl was blocked or timed out). "
                                 "Try again in a moment.", "query": query}), 200
    comps = [c for c in (_prof(u) for u in comp_urls) if c]
    res = cg.analyze(mine, comps, query)
    res["my_serp_position"] = my_pos
    res["marketplaces_in_top"] = marketplaces
    res["url"] = url
    return jsonify(res)


# ── Content Gap "battle plan" ────────────────────────────────────────────────
_CONTENT_GAP_PATH = DATA_PATH / "content_gap.json"
_cg_job = SharedJob("content_gaps", lambda: DATA_PATH / "jobs")


def _cg_load() -> dict:
    try:
        with open(_CONTENT_GAP_PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def _cg_save(d: dict):
    _CONTENT_GAP_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _CONTENT_GAP_PATH.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(d, f, indent=2)
    tmp.replace(_CONTENT_GAP_PATH)


def _cg_current_plan():
    """The cached content-gap plan ONLY if it was built by the current logic
    version. A plan from an older version (e.g. the pre-relevance-filter jellycat
    one) is ignored — and, if competitors are set, a clean rebuild is kicked in the
    background so Start Here self-heals without a manual refresh."""
    from src.analysis.content_gap import PLAN_VERSION
    d = _cg_load()
    plan = d.get("plan") if d.get("available") else None
    if plan and plan.get("version") == PLAN_VERSION:
        return plan
    # Stale (or unversioned) cached plan — don't show it; regenerate once.
    comps = d.get("competitors") or []
    if plan and comps and not _cg_job["running"] and not d.get("labs_unauthorized") \
            and not d.get("_regen_kicked"):
        d["_regen_kicked"] = True
        _cg_save(d)
        threading.Thread(target=_content_gap_worker, args=(comps[:5], True), daemon=True).start()
    return None


def _cg_bare(dom: str) -> str:
    return (dom or "").strip().lower().replace("https://", "").replace(
        "http://", "").replace("www.", "").strip("/")


def _cg_your_footprint(labs_keywords: list) -> list:
    """Your REAL vocabulary for the relevance filter: your DataForSEO-ranked
    keywords PLUS your GSC queries and your actual page slugs from the latest
    evaluation. Anchoring the gap to what you genuinely rank for and have pages
    for beats a hand-typed theme — it's your true catalog, straight from GSC."""
    kws = list(labs_keywords or [])
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            results = json.load(f).get("results", [])
    except Exception:
        results = []
    for r in results:
        for q in (r.get("top_queries") or []):
            kw = q.get("query")
            if kw:
                kws.append({"keyword": kw})
        u = r.get("url") or ""
        path = re.sub(r"^https?://[^/]+", "", u)
        path = re.sub(r"\.(html?|php|aspx?)$", "", path)
        phrase = re.sub(r"[-_/]+", " ", path).strip()
        if len(phrase) > 2:
            kws.append({"keyword": phrase})
    return kws


def _cg_catalog_vocab() -> set:
    """The vocabulary of what you ACTUALLY have pages for — your sitemap/catalog —
    from your page URL slugs. This is the ground truth of what you sell, without
    the noise of stray GSC impressions for things you don't carry. Used to judge
    whether a competitor's keyword is a topic you could genuinely sell into."""
    from src.analysis.content_gap import _distinctive
    vocab = set()
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            results = json.load(f).get("results", [])
    except Exception:
        results = []
    for r in results:
        u = r.get("url") or ""
        path = re.sub(r"^https?://[^/]+", "", u)
        path = re.sub(r"\.(html?|php|aspx?)$", "", path)
        vocab |= _distinctive(re.sub(r"[-_/]+", " ", path).strip())
    return vocab


def _cg_ai_sanity(clusters: list, config: dict):
    """Run the AI sanity pass over proposed topic clusters, grounded in the store's
    real families + page vocabulary. Returns (kept_clusters, sanity_info). Never
    raises and never blocks the plan: on no key / parse failure it returns the
    clusters unchanged with checked=False and a reason."""
    from src.analysis import content_gap as cg
    if not clusters:
        return clusters, {"checked": False, "reason": "no topics to check"}
    topics = [c["keywords"][0]["keyword"] for c in clusters if c.get("keywords")]
    store = _cg_bare(_site_base_url(config))
    families = config.get("business_context", {}).get("product_families", []) or []
    vocab = sorted(_cg_catalog_vocab())
    system, user = cg.sanity_messages(topics, store_name=store, families=families,
                                      catalog_vocab=vocab)
    text, err = _llm_complete(system, user, max_tokens=1800, temperature=0.0)
    if err:
        return clusters, {"checked": False, "reason": err}
    parsed, perr = _cd_parse_llm_json(text)
    if perr or not isinstance(parsed, dict):
        return clusters, {"checked": False, "reason": perr or "unparseable AI response"}
    kept, dropped = cg.apply_sanity(clusters, parsed.get("verdicts", []))
    # TRUST THE AI. For a niche store, most of what BROAD competitors rank for is
    # genuinely irrelevant junk — so the AI rejecting the large majority is the
    # CORRECT answer, not a malfunction. (An earlier safety valve distrusted any
    # heavy rejection and kept the whole deterministic set, which silently put all
    # the junk — "car seat", "little unicorn" — back. That was the bug.) Only fall
    # back to the deterministic set when the AI returns NOTHING usable (an empty /
    # garbled response), never just because it rejected a lot.
    if not parsed.get("verdicts"):
        return clusters, {"checked": False, "reason": "AI returned no verdicts"}
    if clusters and not kept:
        return clusters, {"checked": True, "dropped": [], "kept": len(clusters),
                          "note": "AI kept nothing — fell back to deterministic set."}
    return kept, {"checked": True, "dropped": dropped, "kept": len(kept)}


def _content_gap_worker(competitors: list, force: bool, focus: list = None):
    """Pull ranked keywords for you + each competitor (DataForSEO Labs), diff to
    the gap, cluster into topics, build the battle plan. Read-only; costs Labs
    credits, so cached ~monthly and only refreshed on demand or when stale."""
    from src.data_sources import dataforseo_client as dfs
    from src.analysis import content_gap as cg
    if focus is None:
        focus = _cg_load().get("focus") or []
    try:
        _cg_job.update(running=True, phase="Reading your keywords…", note="")
        config = load_config()
        me = _cg_bare(_site_base_url(config))
        mine = dfs.fetch_ranked_keywords(me, force=force)
        if not mine.get("available"):
            _cg_save({**_cg_load(), "available": False, "error": mine.get("reason"),
                      "labs_unauthorized": bool(mine.get("labs_unauthorized")),
                      "competitors": competitors,
                      "updated_at": datetime.now().isoformat(timespec="seconds")})
            _cg_job.update(running=False, phase="", note=mine.get("reason", "failed"))
            return
        your_kw_labs = mine.get("keywords", [])
        your_kw = _cg_your_footprint(your_kw_labs)   # + GSC queries + your page slugs
        comp_all, comp_ok = [], []
        for i, dom in enumerate(competitors):
            _cg_job.update(phase=f"Reading {dom} ({i+1}/{len(competitors)})…")
            r = dfs.fetch_ranked_keywords(dom, force=force)
            if r.get("available"):
                comp_all += r.get("keywords", [])
                comp_ok.append(dom)
            elif r.get("labs_unauthorized"):
                _cg_save({**_cg_load(), "available": False, "error": r.get("reason"),
                          "labs_unauthorized": True, "competitors": competitors,
                          "updated_at": datetime.now().isoformat(timespec="seconds")})
                _cg_job.update(running=False, phase="", note=r.get("reason", "failed"))
                return
        _cg_job.update(phase="Building your plan…")
        gap = cg.compute_gap(comp_all, your_kw, focus=focus,
                             relevance_vocab=_cg_catalog_vocab())   # anchor to your sitemap/catalog
        clusters = cg.cluster_topics(gap)
        # AI SANITY PASS — a second layer after the deterministic rules: an LLM
        # judges each proposed topic for (a) whether it's a real, sensible phrase
        # and (b) whether it's relevant to THIS store's catalogue, and drops the
        # bogus ones. Graceful: if no key / it fails, the plan still ships on the
        # deterministic filters alone.
        _cg_job.update(phase="Sanity-checking topics with AI…")
        clusters, sanity = _cg_ai_sanity(clusters, config)
        aov, cvr, margin, _ = _biz_params(config)
        plan = cg.build_plan(clusters, aov=aov, cvr=cvr, margin=margin)
        plan["sanity"] = sanity
        _cg_save({"available": True, "competitors": comp_ok, "focus": focus,
                  "your_keyword_count": len(your_kw_labs),
                  "competitor_keyword_count": len({k["keyword"] for k in comp_all}),
                  "gap_count": len(gap), "plan": plan,
                  "updated_at": datetime.now().isoformat(timespec="seconds")})
        note = f"{plan['article_count']} articles planned"
        if sanity.get("checked") and sanity.get("dropped"):
            note += f" · AI dropped {len(sanity['dropped'])} bogus"
        _cg_job.update(running=False, phase="", note=note)
    except Exception as e:
        import traceback
        traceback.print_exc()
        _cg_job.update(running=False, phase="", note=f"error: {e}")


@app.route("/setup")
def setup_page():
    return render_template("setup.html")


@app.route("/api/setup/ads-sheet", methods=["GET", "POST"])
def api_setup_ads_sheet():
    """Connect the Google Ads export Sheet from the UI — no JSON editing. GET returns
    the current Sheet ID, the service-account email to share the Sheet with, and the
    Google Ads Script text to copy. POST {sheet_id} saves it into config.
    READ-ONLY toward Google Ads: this only stores a Sheet ID Governor reads."""
    config = load_config()
    ps = config.setdefault("paid_search", {})
    sheet = ps.setdefault("ads_sheet", {})

    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        raw = (data.get("sheet_id") or "").strip()
        # Accept a full Sheet URL and extract the ID, or a bare ID.
        m = re.search(r"/spreadsheets/d/([a-zA-Z0-9\-_]+)", raw)
        sheet_id = m.group(1) if m else raw
        # Save to the writable overrides file in data/ (the service user can't write
        # config/defaults.json). load_config() merges this over the defaults.
        overrides = {}
        if CONFIG_OVERRIDES_PATH.exists():
            try:
                with open(CONFIG_OVERRIDES_PATH) as f:
                    overrides = json.load(f) or {}
            except (json.JSONDecodeError, OSError):
                overrides = {}
        ov_sheet = overrides.setdefault("paid_search", {}).setdefault("ads_sheet", {})
        ov_sheet["sheet_id"] = sheet_id
        ov_sheet.setdefault("search_terms_tab", "SearchTerms")
        ov_sheet.setdefault("keywords_tab", "Keywords")
        try:
            with open(CONFIG_OVERRIDES_PATH, "w") as f:
                json.dump(overrides, f, indent=2)
        except OSError as e:
            return jsonify({"success": False, "error": str(e)}), 500
        return jsonify({"success": True, "sheet_id": sheet_id})

    # GET — current value + what the user needs to finish the connection.
    sa_email = ""
    try:
        cred_path = (config.get("data_sources", {}).get("ga4", {}) or {}).get(
            "credentials_path") or "credentials.json"
        cp = cred_path if os.path.isabs(cred_path) else str(Path(__file__).parent.parent / cred_path)
        if os.path.exists(cp):
            with open(cp) as f:
                sa_email = (json.load(f) or {}).get("client_email", "") or ""
    except (json.JSONDecodeError, OSError):
        sa_email = ""
    script_text = ""
    try:
        sp = Path(__file__).parent.parent / "scripts" / "ads_export.js"
        if sp.exists():
            script_text = sp.read_text()
    except OSError:
        script_text = ""
    return jsonify({
        "sheet_id": sheet.get("sheet_id", "") or "",
        "service_account_email": sa_email,
        "script": script_text,
    })


@app.route("/api/setup/status")
def api_setup_status():
    """Mission-control: one place that shows every input the tool needs and
    whether it's connected. Presence checks only (fast) — not live pings."""
    cfg = load_config()
    ds = cfg.get("data_sources", {})
    def _f(p):
        try:
            return bool(p) and Path(p).exists()
        except Exception:
            return False
    gsc = ds.get("gsc", {}) or {}
    ga4 = ds.get("ga4", {}) or {}
    magento_ok = bool(os.environ.get("MAGENTO_BASE_URL") and
                      (os.environ.get("MAGENTO_TOKEN") or os.environ.get("MAGENTO_ACCESS_TOKEN")))
    try:
        from src.data_sources import dataforseo_client as dfs
        dfs_ok = dfs.is_configured()
    except Exception:
        dfs_ok = False

    cg = _cg_load()
    if cg.get("labs_unauthorized"):
        labs = {"state": "off", "detail": "DataForSEO Labs not enabled on your account."}
    elif cg.get("available"):
        labs = {"state": "on", "detail": "Working — content gap is live."}
    else:
        labs = {"state": "unknown", "detail": "Not tested yet — click Test now."}

    # Ahrefs freshness (the batch import fills the Link Targets store).
    ahrefs_updated = None
    try:
        from src.analysis import link_targets as lt
        ahrefs_updated = lt.load_store().get("updated_at")
    except Exception:
        pass

    last_eval = None
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            last_eval = json.load(f).get("timestamp")
    except Exception:
        pass

    return jsonify({
        "connections": [
            {"key": "gsc", "name": "Google Search Console", "ok": bool(gsc.get("property_url")),
             "detail": gsc.get("property_url") or "Set property_url + credentials in Admin.",
             "why": "Your clicks, impressions, positions — the core of everything."},
            {"key": "ga4", "name": "Google Analytics 4", "ok": bool(ga4.get("property_id")),
             "detail": ga4.get("property_id") and ("Property " + str(ga4.get("property_id"))) or "Set property_id + credentials in Admin.",
             "why": "Revenue and conversions — so ranking is weighted by sales."},
            {"key": "magento", "name": "Magento", "ok": magento_ok,
             "detail": magento_ok and "Connected." or "Set MAGENTO_BASE_URL + MAGENTO_TOKEN (env).",
             "why": "Reads your catalog and writes approved title/meta changes."},
            {"key": "dataforseo", "name": "DataForSEO (SERP + backlinks)", "ok": dfs_ok,
             "detail": dfs_ok and "Connected." or "Set DATAFORSEO_LOGIN + DATAFORSEO_PASSWORD (env).",
             "why": "Who ranks, and link counts — powers Link Targets + Why-do-they-rank."},
            {"key": "labs", "name": "DataForSEO Labs (content gap)", "ok": labs["state"] == "on",
             "state": labs["state"], "detail": labs["detail"],
             "why": "Competitor keyword lists — powers the auto Content-Gap battle plan."},
        ],
        "ahrefs_updated": ahrefs_updated,
        "competitors": cg.get("competitors") or [],
        "focus": cg.get("focus") or [],
        "last_evaluation": last_eval,
        "content_gap_job": _cg_job,
    })


@app.route("/api/setup/test-labs", methods=["POST"])
def api_setup_test_labs():
    """One cheap DataForSEO Labs call to tell you, right on Setup, whether Labs is
    enabled — no need to run a whole content-gap pull to find out."""
    from src.data_sources import dataforseo_client as dfs
    if not dfs.is_configured():
        return jsonify({"ok": False, "reason": "DataForSEO isn't configured at all "
                        "(DATAFORSEO_LOGIN / DATAFORSEO_PASSWORD)."})
    me = _cg_bare(_site_base_url(load_config()))
    r = dfs.fetch_ranked_keywords(me, limit=1, force=True)
    if r.get("available"):
        # Persist a positive signal so the status row stays green.
        cur = _cg_load()
        if cur.get("labs_unauthorized"):
            cur.pop("labs_unauthorized", None)
            _cg_save(cur)
        return jsonify({"ok": True, "reason": "DataForSEO Labs is enabled — content gap can run."})
    if r.get("labs_unauthorized"):
        _cg_save({**_cg_load(), "labs_unauthorized": True})
    return jsonify({"ok": False, "labs_unauthorized": bool(r.get("labs_unauthorized")),
                    "reason": r.get("reason", "Labs call failed.")})


@app.route("/content-gap")
def content_gap_page():
    return render_template("content_gap.html")


# ── Topical Authority Engine — Phase 1: inventory + cluster map ──────────────

def _ta_cluster_map():
    """Build the Phase-1 cluster map from the latest evaluation + configured
    product families. Pure read (no network): groups pages into topical clusters,
    assigns a hub + spokes per cluster, and measures internal-link health. Returns
    {} with a reason when there's no evaluation yet."""
    from src.analysis.topical_authority import build_cluster_map
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            results = json.load(f).get("results", [])
    except Exception:
        return {"available": False,
                "reason": "No evaluation yet — run a full evaluation first so the "
                          "engine can see your pages and internal links."}
    config = load_config()
    families = config.get("business_context", {}).get("product_families", []) or []
    if not families:
        return {"available": False,
                "reason": "No product families configured. Add them in Setup "
                          "(business_context.product_families) so the engine knows "
                          "your topics."}
    cmap = build_cluster_map(results, families)
    cmap["available"] = True
    cmap["updated_at"] = datetime.now().isoformat(timespec="seconds")
    return cmap


@app.route("/topical-authority")
def topical_authority_page():
    """Topical Authority Engine — the cluster map: your topics, each with its hub
    (pillar) page, supporting spokes, and the internal-link gaps that hold topical
    authority back. Phase 1 of the content program."""
    return render_template("topical_authority.html")


@app.route("/api/topical-authority")
def api_topical_authority():
    return jsonify(_ta_cluster_map())


def _drop_moved_targets(plan):
    """Dec 23 2026: the link plan pointed at old product URLs that now 301 to a category (e.g.
    /montessori-spellmaster-toy.html -> /name-trains.html). Drop every job whose source or target no longer
    answers 200 on the live site. Status cached 7 days in data/url_status.json."""
    import urllib.request as _ur
    from concurrent.futures import ThreadPoolExecutor
    if not plan or not plan.get("groups"):
        return plan
    cache_f = DATA_PATH / "url_status.json"
    try:
        cache = json.loads(cache_f.read_text())
    except Exception:
        cache = {}
    now = datetime.now().timestamp()
    urls = {g["source_url"] for g in plan["groups"]} | {l["target_url"] for g in plan["groups"] for l in g["links"]}
    todo = [u for u in urls if u not in cache or now - cache[u].get("t", 0) > 7 * 86400]

    class _NoRedirect(_ur.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    opener = _ur.build_opener(_NoRedirect)

    def _status(u):
        full = u if u.startswith("http") else "https://alphabet-trains.com" + u
        try:
            return u, opener.open(_ur.Request(full, method="HEAD", headers={"User-Agent": "Mozilla/5.0"}), timeout=10).status
        except _ur.HTTPError as e:
            return u, e.code
        except Exception:
            return u, None          # network trouble: unknown, keep the job
    if todo:
        with ThreadPoolExecutor(8) as ex:
            for u, st in ex.map(_status, todo[:300]):
                if st is not None:
                    cache[u] = {"s": st, "t": now}
        try:
            cache_f.write_text(json.dumps(cache))
        except Exception:
            pass
    bad = {u for u in urls if (cache.get(u) or {}).get("s") not in (None, 200)}
    if not bad:
        return plan
    groups = []
    for g in plan["groups"]:
        if g["source_url"] in bad:
            continue
        g["links"] = [l for l in g["links"] if l["target_url"] not in bad]
        g["link_count"] = len(g["links"])
        if g["links"]:
            groups.append(g)
    plan["groups"] = groups
    t = plan.setdefault("totals", {})
    t["links_total"], t["sources_total"] = sum(g["link_count"] for g in groups), len(groups)
    plan.setdefault("skipped", {})["moved_urls"] = sorted(bad)
    return plan


def _ta_interlink_plan():
    """Phase-2 interlink plan: the cluster map's link gaps turned into concrete
    'add a link A → B' jobs, grouped by source page. Pure read."""
    from src.analysis.topical_authority import build_interlink_plan
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            results = json.load(f).get("results", [])
    except Exception:
        return {"available": False,
                "reason": "No evaluation yet — run a full evaluation first."}
    config = load_config()
    families = config.get("business_context", {}).get("product_families", []) or []
    if not families:
        return {"available": False,
                "reason": "No product families configured (Setup → business_context)."}
    plan = _drop_moved_targets(build_interlink_plan(results, families))
    plan["updated_at"] = datetime.now().isoformat(timespec="seconds")
    return plan


@app.route("/api/topical-authority/interlinks")
def api_topical_authority_interlinks():
    return jsonify(_ta_interlink_plan())


def _ta_topic_plan():
    """Phase-3 coverage scorecard + topic gaps + ramped cadence. Pure read:
    scores what exists, and folds in the REAL content-gap articles (if a plan is
    cached) mapped onto their family — never invents topics."""
    from src.analysis.topical_authority import build_topic_plan
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            results = json.load(f).get("results", [])
    except Exception:
        return {"available": False,
                "reason": "No evaluation yet — run a full evaluation first."}
    config = load_config()
    families = config.get("business_context", {}).get("product_families", []) or []
    if not families:
        return {"available": False,
                "reason": "No product families configured (Setup → business_context)."}
    # Fold in real, keyword-backed content-gap articles if a plan exists.
    gap_articles = []
    try:
        cg = _cg_load()
        if cg.get("available"):
            gap_articles = (cg.get("plan") or {}).get("articles") or []
    except Exception:
        gap_articles = []
    plan = build_topic_plan(results, families, gap_articles=gap_articles)
    plan["has_gap_data"] = bool(gap_articles)
    plan["updated_at"] = datetime.now().isoformat(timespec="seconds")
    return plan


@app.route("/api/topical-authority/topic-plan")
def api_topical_authority_topic_plan():
    return jsonify(_ta_topic_plan())


# ── Phase 4: the content creator — draft → human review → publish → verify ───

_CONTENT_DRAFTS_PATH = DATA_PATH / "content_drafts.json"


def _cd_load() -> dict:
    try:
        with open(_CONTENT_DRAFTS_PATH) as f:
            return json.load(f)
    except Exception:
        return {"drafts": {}}


def _cd_save(d: dict):
    _CONTENT_DRAFTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _CONTENT_DRAFTS_PATH.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(d, f, indent=2)
    tmp.replace(_CONTENT_DRAFTS_PATH)


_COMPETITOR_BRIEF_PATH = DATA_PATH / "competitor_briefs.json"
_CB_VERSION = "7"   # authority links title+content relevance-gated (drops off-topic .gov pages)
_CB_TTL_DAYS = 14


_PRODUCT_FACTS_PATH = DATA_PATH / "product_facts.json"
_PF_TTL_DAYS = 30
_PF_VERSION = "2"   # added real material extraction

_MATERIAL_RE = re.compile(
    r'\b(wood(?:en)?|hardwood|plastic|metal|silicone|fabric|cotton|bamboo|felt|rubber|'
    r'cardboard|foam|acrylic)\b', re.I)


def _extract_materials(html: str) -> list:
    """Real material(s) of a product, read from its DESCRIPTION region only (not the
    whole page, which carries cross-sell/nav noise). Returns a short normalized list
    (e.g. ['wood'] or ['plastic']) — so the card states the true material instead of a
    name-guess. Empty when the description names no material."""
    blocks = re.findall(
        r'(?is)<div[^>]*class="[^"]*(?:product[. ]attribute[. ]description|value)[^"]*"[^>]*>(.*?)</div>',
        html or "")
    desc = re.sub(r"<[^>]+>", " ", " ".join(blocks))
    out = []
    for w in _MATERIAL_RE.findall(desc):
        w = w.lower()
        w = {"wooden": "wood", "hardwood": "wood"}.get(w, w)
        if w not in out:
            out.append(w)
    return out[:3]


def _parse_product_facts(html: str) -> dict:
    """From a product page, extract the explicit min age (months), the real short
    description, and the real material(s). Age/description come ONLY from the curated
    meta/og fields (the page body carries sidebar age badges that would corrupt the
    age); materials come from the description region. Returns
    {age_min_months|None, description, materials}."""
    import html as _htmlmod
    blobs = []
    for prop in ('name="description"', 'property="og:description"'):
        m = re.search(r'<meta[^>]*' + prop + r'[^>]*content="([^"]*)"', html or "", re.I)
        if m:
            blobs.append(_htmlmod.unescape(m.group(1)))
    desc = max(blobs, key=len) if blobs else ""
    blob = " ".join(blobs)
    age = None
    m = re.search(r'(?:ages?\s*)?(\d{1,2})\s*months?\s*\+?', blob, re.I)   # months first
    if m:
        age = int(m.group(1))
    else:
        m = re.search(r'(?:ages?\s*)?(\d{1,2})\s*(?:years?)?\s*\+', blob, re.I)  # "ages 3+" / "3 years+"
        if m:
            age = int(m.group(1)) * 12
    return {"age_min_months": age, "description": (desc or "").strip()[:400],
            "materials": _extract_materials(html)}


def _product_facts_for(products: list) -> dict:
    """Cached {url: {age_min_months, description}} for the given {url,title} products.
    Each product page is fetched once (TTL cache on disk) so re-drafting is cheap. Never
    fatal — a fetch/parse failure just yields unknown facts for that product."""
    out = {}
    try:
        with open(_PRODUCT_FACTS_PATH) as f:
            cache = json.load(f)
    except Exception:
        cache = {}
    changed = False
    for p in (products or []):
        u = (p.get("url") or "").strip()
        if not u or u in out:
            continue
        ent = cache.get(u)
        fresh = False
        if ent and ent.get("v") == _PF_VERSION:
            try:
                fresh = (datetime.now() - datetime.fromisoformat(ent["at"])).days <= _PF_TTL_DAYS
            except Exception:
                fresh = False
        if fresh:
            out[u] = ent["facts"]
            continue
        html = None
        try:
            html = _cb_fetch_page(u)
        except Exception:
            html = None
        facts = _parse_product_facts(html) if html else {"age_min_months": None, "description": ""}
        cache[u] = {"v": _PF_VERSION, "at": datetime.now().isoformat(timespec="seconds"), "facts": facts}
        out[u] = facts
        changed = True
    if changed:
        try:
            _PRODUCT_FACTS_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = _PRODUCT_FACTS_PATH.with_suffix(".tmp")
            with open(tmp, "w") as f:
                json.dump(cache, f, indent=2)
            tmp.replace(_PRODUCT_FACTS_PATH)
        except Exception:
            pass
    return out


_AGE_CAT_PATH = DATA_PATH / "age_category_products.json"
_AC_TTL_DAYS = 7


def _slug_age_months(slug: str):
    """Age (in months) a category slug targets, or None. 'montessori-toys-3-year-olds'
    -> 36; '...-for-1-year-olds' -> 12; '...-for-infants' -> 3; '...-toddler' -> 18."""
    s = (slug or "").lower()
    m = re.search(r'(\d{1,2})-year', s)
    if m:
        return int(m.group(1)) * 12
    m = re.search(r'(\d{1,2})-month', s)
    if m:
        return int(m.group(1))
    if any(w in s for w in ("infant", "newborn", "baby")):
        return 3
    if "toddler" in s:
        return 18
    if "preschool" in s or "pre-k" in s:
        return 48
    return None


def _age_category_products(hub_url: str, article_age_months, max_products: int = 20) -> list:
    """The store's OWN age-appropriate product selection for this article's age: find the
    age category under the same family (e.g. 'montessori-toys-for-1-year-olds') whose age
    matches, and return its listed products as [{url,title}]. This trusts the owner's
    curation instead of guessing per-product ages. Cached; [] when there's no match."""
    import html as _htmlmod
    from urllib.parse import urljoin, urlparse
    if not hub_url or article_age_months is None:
        return []
    ckey = f"{hub_url}|{article_age_months}"
    try:
        with open(_AGE_CAT_PATH) as f:
            cache = json.load(f)
    except Exception:
        cache = {}
    ent = cache.get(ckey)
    if ent:
        try:
            if (datetime.now() - datetime.fromisoformat(ent["at"])).days <= _AC_TTL_DAYS:
                return ent["products"]
        except Exception:
            pass
    base = re.sub(r'\.html?$', '', (urlparse(hub_url).path or '').rsplit('/', 1)[-1])
    if not base:
        return []
    nav = _cb_fetch_page(hub_url)
    if not nav:
        return []
    # discover sibling age categories of the same family from the nav
    cats = {}
    for m in re.finditer(r'href="(?:https?://[^"/]+)?/(' + re.escape(base) + r'[a-z0-9-]*\.html)"', nav, re.I):
        a = _slug_age_months(m.group(1))
        if a is not None:
            cats.setdefault(a, m.group(1))
    if not cats:
        return []
    best = min(cats, key=lambda a: abs(a - article_age_months))
    if abs(best - article_age_months) > 6:      # no close-enough age category
        return []
    cat_html = _cb_fetch_page(urljoin(hub_url, "/" + cats[best]))
    if not cat_html:
        return []
    products, seen = [], set()
    for m in re.finditer(r'class="product-item-link"[^>]*href="([^"]+)"[^>]*>\s*([^<]+)', cat_html):
        u = m.group(1).strip()
        t = _htmlmod.unescape(re.sub(r'\s+', ' ', m.group(2)).strip())
        if u and u not in seen:
            seen.add(u)
            products.append({"url": u, "title": t})
        if len(products) >= max_products:
            break
    cache[ckey] = {"at": datetime.now().isoformat(timespec="seconds"), "products": products}
    try:
        _AGE_CAT_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _AGE_CAT_PATH.with_suffix(".tmp")
        with open(tmp, "w") as f:
            json.dump(cache, f, indent=2)
        tmp.replace(_AGE_CAT_PATH)
    except Exception:
        pass
    return products


def _store_domain() -> str:
    """The store's own domain, so the competitor brief never learns from our page."""
    from urllib.parse import urlparse
    base = os.environ.get("MAGENTO_BASE_URL", "") or (
        load_config().get("business_context", {}).get("site_url", "") if callable(load_config) else "")
    try:
        return (urlparse(base).netloc or "").lower().replace("www.", "")
    except Exception:
        return ""


def _cb_fetch_page(url: str):
    """Fetch a competitor page's HTML for term extraction. Server-side (egress ok);
    bounded by a timeout and a size cap; HTML only. Returns text or None."""
    import httpx
    # Never request a phantom base64 slug (e.g. /blog/c2NyZWVuLW). These arrive in
    # GA4/crawl inputs but aren't real pages; refusing them here stops GovernorBot
    # from re-requesting them and feeding the loop.
    try:
        from src.analysis.sales_engine import _looks_encoded
        if _looks_encoded(url):
            return None
    except Exception:
        pass
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=12.0,
                          headers={"User-Agent": "Mozilla/5.0 (compatible; GovernorBot/1.0)"}) as r:
            if r.status_code != 200:
                return None
            ctype = (r.headers.get("content-type") or "").lower()
            if "html" not in ctype:
                return None
            chunks, total = [], 0
            for chunk in r.iter_text():
                chunks.append(chunk)
                total += len(chunk)
                if total > 1_200_000:     # ~1.2MB cap — plenty for an article
                    break
            return "".join(chunks)
    except Exception:
        return None


def _competitor_brief_for(keyword: str):
    """Cached SERP competitor coverage spec for a keyword (terms/headings/questions/
    target length). Cached on disk with a TTL so re-drafting doesn't re-scrape or
    burn Serper quota. Returns the spec or None (no key/quota/failure → drafter
    proceeds without it)."""
    kw = (keyword or "").strip().lower()
    if not kw or not os.environ.get("SERPER_API_KEY"):
        return None
    try:
        with open(_COMPETITOR_BRIEF_PATH) as f:
            cache = json.load(f)
    except Exception:
        cache = {}
    ent = cache.get(kw)
    if ent and ent.get("v") == _CB_VERSION:
        try:
            age = (datetime.now() - datetime.fromisoformat(ent["at"])).days
            if age <= _CB_TTL_DAYS:
                return ent["spec"]
        except Exception:
            pass
    try:
        from src.analysis.competitor_brief import build_competitor_brief
        from src.data_sources.serp_client import fetch_serp
        spec = build_competitor_brief(keyword, fetch_serp, _cb_fetch_page,
                                      own_domain=_store_domain())
    except Exception as e:
        print(f"[CB] competitor brief failed for {kw!r}: {e}", flush=True)
        return None
    if not spec:
        return None
    cache[kw] = {"v": _CB_VERSION, "at": datetime.now().isoformat(timespec="seconds"), "spec": spec}
    try:
        _COMPETITOR_BRIEF_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _COMPETITOR_BRIEF_PATH.with_suffix(".tmp")
        with open(tmp, "w") as f:
            json.dump(cache, f, indent=2)
        tmp.replace(_COMPETITOR_BRIEF_PATH)
    except Exception:
        pass
    return spec


def _url_status(url: str):
    """Classify a URL's liveness: 'live' (2xx/3xx), 'blocked' (401/403/405/429 —
    ambiguous bot-block, keep but flag), or 'dead' (404/410/5xx/error — replace or
    drop). HEAD first, GET fallback. Server-side; bounded."""
    import httpx
    if not url or not url.startswith("http"):
        return "dead"
    # Phantom base64 slugs aren't real URLs — treat as dead without requesting them.
    try:
        from src.analysis.sales_engine import _looks_encoded
        if _looks_encoded(url):
            return "dead"
    except Exception:
        pass
    hdrs = {"User-Agent": "Mozilla/5.0 (compatible; GovernorBot/1.0)"}
    for method in ("HEAD", "GET"):
        try:
            r = httpx.request(method, url, follow_redirects=True, timeout=8.0, headers=hdrs)
            c = r.status_code
            if c < 400:
                return "live"
            if c in (401, 403, 405, 429):
                return "blocked"
            if method == "HEAD" and c in (400, 501):
                continue   # some servers reject HEAD — try GET
            return "dead"
        except Exception:
            if method == "GET":
                return "dead"
    return "dead"


def _find_live_authority(domain: str, keyword: str):
    """Find a REAL, live, RELEVANT page on `domain` for `keyword` via Serper (site:
    search), so we can replace a model-guessed deep URL that 404s. The candidate must
    pass the same title+content relevance gate the brief uses — a `site:cdc.gov` top
    hit for an off-topic page (e.g. 'Giving Directions') is rejected rather than
    swapped in. Returns a live, on-topic URL or None."""
    if not os.environ.get("SERPER_API_KEY") or not domain:
        return None
    try:
        from src.data_sources.serp_client import fetch_serp
        from src.analysis.competitor_brief import _authority_candidate, _tokens, _age_months
        from urllib.parse import urlparse
        serp = fetch_serp(f"site:{domain} {keyword}".strip())
    except Exception:
        return None
    if not serp:
        return None
    kw_tokens = set(_tokens(keyword or ""))
    article_age = _age_months(keyword or "")
    for r in (serp.get("organic_results") or []):
        u = r.get("url") or ""
        title = r.get("title") or ""
        try:
            dom = (urlparse(u).netloc or "").lower().replace("www.", "")
        except Exception:
            dom = ""
        if domain.replace("www.", "") not in dom:
            continue
        # title gate first (cheap), then fetch + content gate, then liveness
        if not _authority_candidate(u, title, None, kw_tokens, article_age, strict=True):
            continue
        html = None
        try:
            html = _cb_fetch_page(u)
        except Exception:
            html = None
        if not _authority_candidate(u, title, html, kw_tokens, article_age, strict=True):
            continue
        if _url_status(u) == "live":
            return u
    return None


def _reg_domain(url: str) -> str:
    """Registrable-ish domain (last two labels) of a URL, lowercased — so
    'www.aap.org' and 'publications.aap.org' both map to 'aap.org'."""
    from urllib.parse import urlparse
    try:
        net = (urlparse(url).netloc or "").lower()
    except Exception:
        return ""
    parts = [p for p in net.split(".") if p]
    return ".".join(parts[-2:]) if len(parts) >= 2 else net


def _cite_sentence(url: str, name: str, claim: str) -> str:
    """A single inline citation paragraph for a real source. Uses the model's own
    claim when present; otherwise a neutral 'further reading' pointer (no fabricated
    fact)."""
    name = (name or "source").strip()
    claim = (claim or "").strip().rstrip(".")
    a = f'<a href="{url}" target="_blank" rel="noopener">{name}</a>'
    if claim:
        claim = claim[0].lower() + claim[1:]
        return f"<p>According to the {a}, {claim}.</p>"
    return f"<p>For more on young children's play and development, see the {a}.</p>"


def _validate_and_repair_links(parsed: dict, keyword: str, brief: dict, allow_external=None,
                               authority_links=None):
    """Check every link the draft placed.

    EXTERNAL links: an UNSOURCED url (one not in `allow_external`, the real SERP-sourced
    candidate list) is treated as a model guess — replaced with a real, relevant, live
    page on the SAME authority (gated `site:` lookup) or dropped to a [VERIFY] marker,
    even if it returns a 'blocked' status. Sourced links are verified live / repaired if
    dead. INTERNAL links: dead/foreign ones are flagged for the human. Mutates `parsed`
    in place; returns human-readable note strings for the review gate."""
    from urllib.parse import urlparse
    notes = []
    body = parsed.get("body_html") or ""
    allow = {(u or "").strip() for u in (allow_external or set()) if u}
    # Real catalog URLs we handed the model — any internal link must be one of these.
    real_internal = {(p.get("url") or "").strip()
                     for p in (brief.get("grounding_products") or [])}
    hub = (brief.get("link_up") or {}).get("url")
    if hub:
        real_internal.add(hub)

    def _repair_on_domain(url):
        """A real, live, relevant page on the url's authority, or None. Uses the
        registrable domain so a wrong subdomain/path still finds the right page."""
        reg = _reg_domain(url)
        return _find_live_authority(reg, keyword) if reg else None

    def _unwrap_verify(b, url):
        return re.sub(r'<a\b[^>]*href="' + re.escape(url) + r'"[^>]*>(.*?)</a>',
                      r"\1 [VERIFY: add a live source]", b, flags=re.S | re.I)

    # --- external links: enforce the sourced allowlist, then verify/repair/drop ---
    ext = parsed.get("external_links") or []
    kept = []
    for e in ext:
        url = (e.get("url") or "").strip()
        if not url:
            continue
        # (0) Unsourced guess: the model cited a URL we never handed it. Do NOT trust it
        # even if it looks live — swap in a real sourced page on the same authority, else
        # strip to [VERIFY]. This is what kills a guessed '.aspx' AAP-style URL.
        if allow and url not in allow:
            repl = _repair_on_domain(url)   # already verified live by _find_live_authority
            if repl:
                body = body.replace(url, repl)
                e["url"] = repl
                kept.append(e)
                notes.append(f"Replaced a model-guessed external URL with a real sourced "
                             f"page on {_reg_domain(url)}: {repl}")
            else:
                body = _unwrap_verify(body, url)
                notes.append(f"Removed a model-guessed external URL that was not in the "
                             f"sourced list and left a [VERIFY] marker: {url}")
            continue
        status = _url_status(url)
        if status == "live":
            kept.append(e)
            continue
        if status == "blocked":
            kept.append(e)
            notes.append(f"External link returns a block/again status (verify by hand): {url}")
            continue
        # dead → try to replace with a real live page on the same authority
        repl = _repair_on_domain(url)
        if repl:
            body = body.replace(url, repl)
            e["url"] = repl
            kept.append(e)
            notes.append(f"Replaced a dead external link with a live page on {_reg_domain(url)}: {repl}")
        else:
            # Unwrap the dead <a> but leave a VISIBLE marker, so a now-uncited claim
            # ("according to AAP…") is never silently published as fact.
            body = re.sub(r'<a\b[^>]*href="' + re.escape(url) + r'"[^>]*>(.*?)</a>',
                          r"\1 [VERIFY: add a live source]", body, flags=re.S | re.I)
            notes.append(f"Removed a dead external link and left a [VERIFY] marker in the "
                         f"body — add a live source before publishing: {url}")
    # Reconcile: external_links must be exactly the external links actually placed in
    # the body — drop any "listed but not placed" ghosts so the review box matches the
    # article, and flag a kept link that the model left out of the body entirely.
    body_hrefs = set(re.findall(r'href="([^"]+)"', body))
    placed, not_placed = [], []
    for e in kept:
        (placed if (e.get("url") or "").strip() in body_hrefs else not_placed).append(e)

    # ENFORCE the minimum external-citation count (target is 2–3). The model often lists
    # more sources than it weaves in — so rather than drop the extras, place them (with
    # the model's own claim) until we hit the minimum; if it listed too few, top up from
    # the brief's real SOURCED authority links with a neutral pointer. Reliable 2–3 real
    # citations without depending on the model's consistency.
    try:
        min_ext = int((brief.get("external_links_required") or (2, 3))[0])
    except Exception:
        min_ext = 2
    placed_urls = {(e.get("url") or "").strip() for e in placed}
    topups = []
    for e in not_placed:                         # (a) the model's own unplaced sources
        if len(placed) + len(topups) >= min_ext:
            break
        u = (e.get("url") or "").strip()
        if u and u not in placed_urls:
            topups.append((u, e.get("name"), e.get("claim_supported")))
            placed_urls.add(u)
    for a in (authority_links or []):            # (b) still short → sourced authorities
        if len(placed) + len(topups) >= min_ext:
            break
        u = (a.get("url") or "").strip()
        if u and u not in placed_urls and _url_status(u) != "dead":
            topups.append((u, a.get("title") or a.get("domain"), None))
            placed_urls.add(u)
    for u, name, claim in topups:
        body = _insert_before_faq(body, _cite_sentence(u, name, claim))
        placed.append({"url": u, "name": name or "", "claim_supported": claim or ""})
        notes.append(f"Added a sourced external citation to meet the 2–3 target (move/refine "
                     f"if you like): {u}")

    parsed["external_links"] = placed
    for e in not_placed:                         # anything still unplaced (rare)
        if (e.get("url") or "").strip() not in placed_urls:
            notes.append("An external source was listed but not linked anywhere in the "
                         f"body — placed it only if relevant, else ignore: {e.get('url','')}")

    # --- internal links: flag dead/foreign ones (don't auto-rewrite product URLs) ---
    for m in re.finditer(r'<a\b[^>]*href="([^"]+)"', body):
        u = m.group(1).strip()
        try:
            host = (urlparse(u).netloc or "").lower().replace("www.", "")
        except Exception:
            host = ""
        store_dom = _store_domain()
        if store_dom and host and store_dom in host:   # it's one of our own pages
            if u not in real_internal and _url_status(u) in ("dead",):
                notes.append(f"Internal link 404s — fix or remove before publishing: {u}")

    parsed["body_html"] = body
    return notes


def _emoji_to_entities(html: str) -> str:
    """Magento's content tables / WYSIWYG mangle raw 4-byte UTF-8 (emoji such as 🧠),
    so convert every ASTRAL-plane character (code point ≥ U+10000) AND common BMP
    emoji/symbol ranges to a numeric HTML entity (&#N;). Plain 3-byte text — curly
    quotes, em-dashes, accents — is valid in utf8 columns and left untouched so the
    stored copy stays readable. Entities render identically to the raw glyph."""
    if not html:
        return html

    def _is_emoji_bmp(cp: int) -> bool:
        return (0x2190 <= cp <= 0x21FF        # arrows
                or 0x2300 <= cp <= 0x27BF     # misc technical, dingbats, symbols
                or 0x2B00 <= cp <= 0x2BFF     # misc symbols/arrows
                or 0x2600 <= cp <= 0x26FF     # misc symbols
                or 0xFE00 <= cp <= 0xFE0F     # variation selectors
                or cp in (0x20E3, 0x2122, 0x2139, 0x3030, 0x303D, 0x3297, 0x3299))

    out = []
    for ch in html:
        cp = ord(ch)
        out.append(f"&#{cp};" if (cp >= 0x10000 or _is_emoji_bmp(cp)) else ch)
    return "".join(out)


def _strip_pasted_verbatim(html: str, notes: str, min_words: int = 10):
    """ENFORCE the 'never republish pasted notes verbatim' rule in code, not just in
    the prompt. Any run of >= min_words consecutive words from the owner-pasted field
    notes that appears verbatim in the body is replaced with a [VERIFY] marker (so a
    copied customer review can't leak into the published page / cause duplicate
    content). Matching is case-insensitive and whitespace-flexible but never crosses an
    HTML tag boundary. Returns (new_html, [stripped_snippets])."""
    if not html or not notes:
        return html, []
    stripped = []
    seen = set()
    for span in re.split(r"[\n.!?]+", notes):
        words = span.split()
        if len(words) < min_words:
            continue
        key = " ".join(w.lower() for w in words)
        if key in seen:
            continue
        seen.add(key)
        # words in order, separated by non-word runs that never include a tag bracket
        pat = r"\b" + r"[^<>\w]+".join(re.escape(w) for w in words) + r"\b"
        try:
            rx = re.compile(pat, re.I)
        except re.error:
            continue
        if rx.search(html):
            html = rx.sub(" [VERIFY: paraphrase — pasted review text was copied verbatim] ", html)
            stripped.append(" ".join(words[:12]) + ("…" if len(words) > 12 else ""))
    return html, stripped


def _assemble_field_notes(items, general: str) -> str:
    """Turn per-product note boxes into ONE structured grounding string the model can
    attribute correctly: each product's reviews go under a '## <title> — <url>' header,
    general notes under their own header. Prevents one product's review from being
    applied to another. Returns '' when nothing was pasted."""
    parts = []
    for it in (items or []):
        if not isinstance(it, dict):
            continue
        n = (it.get("notes") or "").strip()
        if not n:
            continue
        t = (it.get("title") or "").strip()
        u = (it.get("url") or "").strip()
        hdr = ("## " + " — ".join([x for x in (t, u) if x])).strip()
        parts.append(f"{hdr}\n{n}" if hdr != "##" else n)
    g = (general or "").strip()
    if g:
        parts.append(f"## General notes (not product-specific)\n{g}")
    if not parts:
        return ""
    return ("NOTES ARE GROUPED BY PRODUCT. A detail under a product's '## <name> — <url>' "
            "heading applies ONLY to that product; never attribute it to another.\n\n"
            + "\n\n".join(parts))


_TARGET_TERMS_PATH = DATA_PATH / "target_terms.json"


def _load_target_terms() -> dict:
    """Persisted SEO target terms, keyed by keyword: {kw: {raw, terms, at}}."""
    try:
        d = json.load(open(_TARGET_TERMS_PATH))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_target_terms(store: dict) -> None:
    try:
        _TARGET_TERMS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _TARGET_TERMS_PATH.with_suffix(".tmp")
        json.dump(store, open(tmp, "w"), indent=2)
        tmp.replace(_TARGET_TERMS_PATH)
    except Exception:
        pass


def _parse_terms(raw: str) -> list:
    """Parse a pasted term list (NeuronWriter etc.): handles comma lists and tab/columned
    tables (term | uses | …). Strips trailing '(12)' counts; keeps multi-word phrases and
    phrases containing numbers (e.g. '1 year old'); dedupes case-insensitively."""
    if not raw:
        return []
    tokens = []
    for line in str(raw).splitlines():
        if "," in line and "\t" not in line:
            tokens += line.split(",")
        else:
            tokens.append(line)
    out, seen = [], set()
    for tok in tokens:
        t = re.split(r"\t|\s{2,}", tok.strip())[0].strip()   # first column of a table row
        t = re.sub(r"\s*\(\d+\)\s*$", "", t).strip()         # drop a trailing "(12)" count
        t = re.sub(r"\s+", " ", t)
        tl = t.lower()
        if 1 < len(t) <= 60 and tl not in seen and not t.isdigit():
            seen.add(tl)
            out.append(t)
    return out[:120]


def _term_coverage(body_html: str, terms: list):
    """Which target terms appear in the body (case-insensitive substring) and which don't.
    Returns (covered, missing)."""
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body_html or "")).lower()
    covered, missing = [], []
    for t in (terms or []):
        (covered if (t or "").lower().strip() in text else missing).append(t)
    return covered, missing


_PRODUCT_REVIEWS_PATH = DATA_PATH / "product_reviews.json"


def _load_product_reviews() -> dict:
    """Persisted per-product reviews/notes, keyed by product URL. Entered once, reused
    on every future draft that features that product. {url: {notes, title, updated_at}}."""
    try:
        with open(_PRODUCT_REVIEWS_PATH) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_product_reviews(reviews: dict) -> None:
    try:
        _PRODUCT_REVIEWS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _PRODUCT_REVIEWS_PATH.with_suffix(".tmp")
        with open(tmp, "w") as f:
            json.dump(reviews, f, indent=2)
        tmp.replace(_PRODUCT_REVIEWS_PATH)
    except Exception:
        pass


def _paraphrase_reviews(items: list, age_ctx: str) -> dict:
    """One focused LLM call that turns each reviewed product's pasted notes into ONE
    sentence of genuine, paraphrased first-hand parent insight (never verbatim, no
    names/price/other-age). Returns {url: sentence}. {} on any failure."""
    items = [it for it in (items or []) if (it.get("notes") or "").strip()]
    if not items:
        return {}
    blocks = "\n".join(f"PRODUCT id={it.get('url')}  ({it.get('title')})\nNOTES: "
                       f"{(it.get('notes') or '')[:1200]}\n" for it in items)
    sys = ("You turn pasted customer reviews into ONE sentence of genuine, first-hand "
           "parent insight per product. Rules: PARAPHRASE in your own words — never copy "
           f"a sentence verbatim; keep ONLY detail relevant to a {age_ctx or 'young child'}; "
           "IGNORE anything about other ages, adults, therapy/rehab, quality complaints, or "
           "price; never include a person's or brand name. If a product's notes have nothing "
           "age-relevant, use an empty string for it. Return ONLY a JSON object mapping each "
           "product's id to its one-sentence insight.")
    text, err = _llm_complete(sys, "Write one insight sentence per product:\n\n" + blocks,
                              max_tokens=1500, timeout_sec=150)
    if err:
        return {}
    parsed, _ = _cd_parse_llm_json(text)
    return parsed if isinstance(parsed, dict) else {}


def _insert_parent_insights(body: str, insights: dict, title_by_url: dict) -> str:
    """Deterministically add a 'What Parents Say' section (one callout per reviewed
    product) so the first-hand review detail is GUARANTEED to appear, regardless of
    whether the model wove it into the cards. Inserted after the last product card."""
    rows = []
    for url, sent in (insights or {}).items():
        s = (sent or "").strip()
        if not s:
            continue
        t = title_by_url.get(url) or ""
        rows.append(f'<div class="tip-box"><strong>{t}:</strong> {s}</div>')
    if not rows:
        return body
    section = ('<h2 id="what-parents-say">What Parents Say About These Toys</h2>\n'
               + "\n".join(rows))
    last = None
    for m in re.finditer(r'<div class="game-card">', body or ""):
        last = m
    if last:
        i = last.start()
        depth = 0
        for mm in re.finditer(r'<(/?)div\b[^>]*>', body[i:]):
            depth += 1 if not mm.group(1) else -1
            if depth == 0:
                pos = i + mm.end()
                return body[:pos] + "\n" + section + "\n" + body[pos:]
    return _insert_before_faq(body, section)


def _ensure_product_showcase(body: str, brief: dict) -> str:
    """A toys roundup must actually SHOW the toys. If the draft contains no product
    cards at all, build a 'Top Picks' showcase from the REAL catalog facts (title, url,
    stated age, real material, real description — nothing invented) and insert it after
    the intro/benefits. If the model already made cards, leave them. Returns the body."""
    if "game-card" in (body or ""):
        return body                                   # model already showcased the toys
    prods = (brief.get("link_products") or brief.get("grounding_products") or [])[:5]
    if not prods:
        return body
    facts = brief.get("product_facts") or {}
    cards = []
    for i, p in enumerate(prods, 1):
        url = (p.get("url") or "").strip()
        title = p.get("title") or url
        f = facts.get(url) or {}
        age = f.get("age_min_months")
        if age:
            agelbl = f"Ages {age // 12}+" if age % 12 == 0 and age >= 12 else f"Ages {age}mo+"
            agetag = f' <span class="age-tag">{agelbl}</span>'
        else:
            agetag = ""                               # don't invent an age
        mats = f.get("materials") or []
        matbox = (f'\n  <div class="materials-box"><strong>Materials:</strong> '
                  f'{", ".join(mats)}</div>') if mats else ""
        desc = (f.get("description") or "").strip() or f"{title}."
        cards.append(
            f'<div class="game-card">\n'
            f'  <span class="game-number">{i}</span>\n'
            f'  <h3><a href="{url}" target="_blank" rel="noopener">{title}</a>{agetag}</h3>\n'
            f'  <p>{desc}</p>{matbox}\n'
            f'</div>')
    fam = (brief.get("family") or "montessori toys").strip().title()
    showcase = (f'<h2 id="top-picks">Top {fam} to Consider</h2>\n'
                f'<p>Here are standout picks from our catalog, each chosen for this age:</p>\n'
                + "\n".join(cards))

    # insert after the benefits-box (balanced scan), else before the first content <h2>
    key = '<div class="benefits-box">'
    i = body.find(key)
    if i >= 0:
        depth = 0
        for m in re.finditer(r'<(/?)div\b[^>]*>', body[i:]):
            depth += 1 if not m.group(1) else -1
            if depth == 0:
                pos = i + m.end()
                return body[:pos] + "\n" + showcase + "\n" + body[pos:]
    navend = re.search(r'<div class="quick-nav">.*?</div>', body, re.S | re.I)
    start = navend.end() if navend else 0
    hm = re.search(r'<h2\b', body[start:])
    if hm:
        pos = start + hm.start()
        return body[:pos] + showcase + "\n" + body[pos:]
    return body + "\n" + showcase


def _tidy_body_html(body: str, store_dom: str = "", link_cap: int = 3) -> str:
    """Deterministic cleanup of the final body, for issues the model leaves behind:
      1. strip the non-functional 'age-filter-buttons' (styled buttons with no JS that
         look clickable but do nothing in a static article);
      2. give every content <h2> an id and rebuild the quick-nav from the ACTUAL
         sections (so expansion sections aren't missing from the nav / unlinkable);
      3. cap how many times any one internal product URL is linked (unwrap the extras
         to plain text) so the same product isn't link-stuffed 4–5×.
    Pure string surgery; never removes section content."""
    from urllib.parse import urlparse
    if not body:
        return body
    # 1) remove dead age-filter buttons
    body = re.sub(r'\s*<div class="age-filter-buttons">.*?</div>', '', body, flags=re.S | re.I)

    # hero <h2> text (the article title) — excluded from the nav
    hero = re.search(r'<div class="hero-dance">.*?<h2[^>]*>(.*?)</h2>', body, flags=re.S | re.I)
    hero_txt = re.sub(r'<[^>]+>', '', hero.group(1)).strip() if hero else ''

    def _slug(text):
        s = re.sub(r'[^a-z0-9]+', '-', re.sub(r'<[^>]+>', '', text).strip().lower()).strip('-')
        return s[:50] or 'section'

    # 2) ensure ids on every <h2>, collect content sections in order
    sections, used = [], set()
    def _h2(m):
        attrs, inner = m.group(1), m.group(2)
        label = re.sub(r'<[^>]+>', '', inner).strip()
        if label and label == hero_txt:
            return m.group(0)                 # leave the hero title untouched (no id, not in nav)
        idm = re.search(r'id="([^"]+)"', attrs)
        hid = idm.group(1) if idm else _slug(label)
        base = hid
        n = 2
        while hid in used:
            hid = f"{base}-{n}"; n += 1
        used.add(hid)
        if not idm:
            attrs = attrs + f' id="{hid}"'
        if label and label != hero_txt:
            sections.append((hid, label))
        return f'<h2{attrs}>{inner}</h2>'
    body = re.sub(r'<h2([^>]*)>(.*?)</h2>', _h2, body, flags=re.S | re.I)

    # rebuild the quick-nav from the real sections
    if sections:
        nav = ('<div class="quick-nav">\n  '
               + ' | \n  '.join(f'<a href="#{i}">{l}</a>' for i, l in sections)
               + '\n</div>')
        if re.search(r'<div class="quick-nav">.*?</div>', body, flags=re.S | re.I):
            body = re.sub(r'<div class="quick-nav">.*?</div>', lambda _m: nav, body,
                          count=1, flags=re.S | re.I)

    # 3) cap repeated internal product links
    if store_dom:
        counts = {}
        def _cap(m):
            whole, url, text = m.group(0), m.group(1), m.group(2)
            try:
                host = (urlparse(url).netloc or '').lower().replace('www.', '')
            except Exception:
                host = ''
            if store_dom in host:
                counts[url] = counts.get(url, 0) + 1
                if counts[url] > link_cap:
                    return text        # unwrap the extra occurrence to plain text
            return whole
        body = re.sub(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', _cap, body, flags=re.S | re.I)
    return body


def _insert_before_faq(body: str, new_html: str) -> str:
    """Insert new sections just before the FAQ heading so the FAQ stays last; if no FAQ
    is found, append at the end. Pure string surgery — existing content is untouched."""
    if not new_html:
        return body
    m = re.search(r'<h2\b[^>]*\bid\s*=\s*["\']faq["\'][^>]*>', body or "", re.I)
    if not m:
        m = re.search(r'<h2\b[^>]*>\s*(?:faqs?\b|frequently\s+asked)', body or "", re.I)
    if m:
        return body[:m.start()] + new_html.rstrip() + "\n" + body[m.start():]
    return (body or "") + "\n" + new_html


def _count_prose_words(html: str) -> int:
    """Count VISIBLE prose words in a body — tags, <style>/<script> blocks and HTML
    entities stripped, so CSS and markup never inflate the number. This is what the
    length floor is measured against (the same way a reader would count)."""
    if not html:
        return 0
    h = re.sub(r"(?is)<(style|script)\b.*?</\1>", " ", html)
    h = re.sub(r"<[^>]+>", " ", h)
    h = re.sub(r"&[a-z#0-9]+;", " ", h, flags=re.I)
    return len(re.findall(r"[A-Za-z0-9']+", h))


def _cd_find_gap_article(primary_keyword: str):
    """Locate the real content-gap article for a keyword, so a draft is built from
    the actual keyword research (outline, supporting keywords) — not a guess."""
    if not primary_keyword:
        return None
    try:
        articles = (_cg_load().get("plan") or {}).get("articles") or []
    except Exception:
        articles = []
    pk = primary_keyword.strip().lower()
    for a in articles:
        if (a.get("primary_keyword") or "").strip().lower() == pk:
            return a
    return None


def _cd_parse_llm_json(text: str):
    """Parse the model's JSON output, tolerating markdown fences / stray prose."""
    import re as _re
    s = (text or "").strip()
    s = _re.sub(r"^```(?:json)?\s*", "", s)
    s = _re.sub(r"\s*```$", "", s).strip()
    try:
        return json.loads(s), None
    except Exception:
        # Grab the outermost {...} if the model wrapped it in commentary.
        m = _re.search(r"\{.*\}", s, _re.S)
        if m:
            try:
                return json.loads(m.group(0)), None
            except Exception as e:
                return None, f"Could not parse model output as JSON: {e}"
        return None, "Model did not return JSON."


@app.route("/api/content/draft", methods=["POST"])
def api_content_draft():
    """Generate a grounded draft for a scheduled topic and store it in REVIEW.
    Body: {family, primary_keyword?, item_type}. Never publishes; builds the brief
    deterministically, has the LLM fill the Magento blocks under the brief's
    anti-fabrication contract, and returns the draft + a human review checklist."""
    from src.analysis.content_brief import build_brief, build_generation_messages
    from src.analysis.topical_authority import _family_matchers, _keyword_family
    body = request.get_json(silent=True) or {}
    family = (body.get("family") or "").strip()
    primary_keyword = (body.get("primary_keyword") or "").strip()
    title = (body.get("title") or "").strip() or None
    inline_article = body.get("gap_article") if isinstance(body.get("gap_article"), dict) else None
    item_type = (body.get("item_type") or ("pillar" if not primary_keyword else "article")).strip()
    # Optional owner-pasted real notes / customer reviews — private grounding for
    # first-hand, E-E-A-T detail. Used to write the draft; never published verbatim.
    # Per-product boxes keep attribution straight (one product's review can't be
    # applied to another); a general box carries non-product notes. Both are optional.
    _general_notes = (body.get("field_notes") or "").strip()
    _notes_items = [it for it in (body.get("field_notes_items") or [])
                    if isinstance(it, dict) and (it.get("notes") or "").strip()]
    # Assembled below, AFTER products are finalized, so stored per-product reviews can be
    # merged in (reviews are persisted per product — entered once, reused every draft).
    field_notes = ""

    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            results = json.load(f).get("results", [])
    except Exception:
        return jsonify({"error": "No evaluation yet — run a full evaluation first."}), 400
    config = load_config()
    families = config.get("business_context", {}).get("product_families", []) or []
    # Start Here passes only a keyword — infer which family it belongs to so the
    # draft is grounded in that cluster (hub + real products), same as Content
    # Studio. Fall back to the keyword itself (editorial-only, flagged) if none.
    if not family:
        family = _keyword_family(primary_keyword, _family_matchers(families)) or primary_keyword
    if not family:
        return jsonify({"error": "Need a family or a keyword to draft from."}), 400

    # Prefer the article brief carried inline on the task (exact topic, no lookup);
    # fall back to looking it up in the cached plan by keyword.
    target = inline_article or (_cd_find_gap_article(primary_keyword) if primary_keyword else None)
    brief = build_brief(results, families, family, target=target, item_type=item_type,
                        title=title, primary_keyword=primary_keyword,
                        field_notes=field_notes)

    # Ground products in REAL catalog data (not name-guesses): fetch each product's page
    # for its stated age + real description, drop any product whose stated minimum age is
    # clearly too old for this article (e.g. a 3+ lock box on a 1-year-old piece), and
    # hand the model the real descriptions so card specs and age tags are accurate.
    try:
        from src.analysis.content_brief import (_age_context as _agectx,
                                                _article_age_months as _aam,
                                                _drop_non_toy_products as _dropnontoy)
        _art_age = _aam(_agectx(brief["topic"].get("title"), brief["topic"].get("primary_keyword")))

        # BEST source of age-appropriate products: the store's OWN age category (e.g.
        # "montessori-toys-for-1-year-olds"). If one matches this article's age, use its
        # curated products as the grounding set — the owner already vetted them for age.
        # The category still mixes in furniture/environment pieces (mirror cabinets,
        # stools), so drop those — a toys article features toys.
        _hub_url = (brief.get("link_up") or {}).get("url") or (brief.get("hub") or {}).get("url")
        _cat_prods = _dropnontoy(_age_category_products(_hub_url, _art_age))
        if len(_cat_prods) >= 3:
            brief["grounding_products"] = _cat_prods
            brief["link_products"] = _cat_prods[:6]

        _pf = _product_facts_for((brief.get("grounding_products") or [])
                                 + (brief.get("link_products") or []))

        def _age_ok(p):
            f = _pf.get((p.get("url") or "").strip()) or {}
            amin = f.get("age_min_months")
            return amin is None or _art_age is None or amin <= _art_age + 12

        _gp = [p for p in (brief.get("grounding_products") or []) if _age_ok(p)]
        if _gp:                                   # never strip down to nothing
            brief["grounding_products"] = _gp
        brief["link_products"] = [p for p in (brief.get("link_products") or []) if _age_ok(p)] \
            or brief.get("link_products")
        # facts only for the products we kept
        _kept = {(p.get("url") or "").strip() for p in brief.get("grounding_products") or []}
        brief["product_facts"] = {u: f for u, f in _pf.items() if u in _kept and f}
    except Exception as _e:
        print(f"[CD] product enrichment failed: {_e}", flush=True)

    # PERSIST reviews per product and AUTO-LOAD stored ones. Reviews entered for a
    # product are saved globally (keyed by URL) and reused on every future draft that
    # features that product — so you never re-enter them, and another article with the
    # same product gets them automatically.
    try:
        _incoming = {(it.get("url") or "").strip(): (it.get("notes") or "").strip()
                     for it in _notes_items if (it.get("url") or "").strip()}
        _titles = {(it.get("url") or "").strip(): it.get("title") for it in _notes_items}
        if _incoming:                                   # save what the owner typed/edited
            _rev = _load_product_reviews()
            for _u, _n in _incoming.items():
                if _n:
                    _rev[_u] = {"notes": _n,
                                "title": _titles.get(_u) or (_rev.get(_u) or {}).get("title"),
                                "updated_at": datetime.now().isoformat(timespec="seconds")}
            _save_product_reviews(_rev)
        _rev = _load_product_reviews()
        _merged_items = []
        for _p in (brief.get("grounding_products") or []):
            _u = (_p.get("url") or "").strip()
            _n = _incoming.get(_u) or (_rev.get(_u) or {}).get("notes") or ""
            if _n:
                _merged_items.append({"url": _u, "title": _p.get("title"), "notes": _n})
        _notes_items = _merged_items                    # what the draft actually used
        field_notes = _assemble_field_notes(_merged_items, _general_notes)
        from src.analysis.content_brief import _clean_field_notes as _cfn
        brief["field_notes"] = _cfn(field_notes)
        # Co-locate each product's review notes WITH that product (so the model weaves
        # the detail into THAT card), and FEATURE the reviewed products first — the cards
        # are where first-hand detail belongs, so the reviewed toys must be the cards.
        brief["product_notes"] = {it["url"]: _cfn(it["notes"]) for it in _merged_items}
        if _merged_items:
            _revset = {it["url"] for it in _merged_items}
            def _reorder(ps):
                return ([p for p in ps if (p.get("url") or "").strip() in _revset]
                        + [p for p in ps if (p.get("url") or "").strip() not in _revset])
            brief["grounding_products"] = _reorder(brief.get("grounding_products") or [])
            brief["link_products"] = brief["grounding_products"][:6]
        # Diagnostics for the review gate: which products' reviews were actually applied,
        # and (if none) what this article's products are and whether any reviews are saved.
        _reviews_used = [it.get("title") or it.get("url") for it in _merged_items]
        _draft_prod_titles = [p.get("title") for p in (brief.get("grounding_products") or [])
                              if p.get("title")]
    except Exception as _e:
        print(f"[CD] review merge failed: {_e}", flush=True)
        _reviews_used, _draft_prod_titles, _rev, _merged_items = [], [], {}, []

    # TARGET TERMS (NeuronWriter etc.): parse owner-pasted terms, persist per keyword,
    # auto-load stored ones, and feed them to the writer as a coverage target.
    _terms_raw, _target_terms = "", []
    try:
        _kw_key = (primary_keyword or brief["topic"].get("primary_keyword") or "").strip().lower()
        _tt_store = _load_target_terms()
        _terms_raw = (body.get("target_terms") or "").strip()
        if _terms_raw:
            _parsed = _parse_terms(_terms_raw)
            if _parsed:
                _tt_store[_kw_key] = {"raw": _terms_raw, "terms": _parsed,
                                      "at": datetime.now().isoformat(timespec="seconds")}
                _save_target_terms(_tt_store)
        _ent = _tt_store.get(_kw_key) or {}
        _target_terms = _ent.get("terms") or (_parse_terms(_terms_raw) if _terms_raw else [])
        _terms_raw = _ent.get("raw") or _terms_raw
        brief["target_terms"] = _target_terms
    except Exception as _e:
        print(f"[CD] target terms failed: {_e}", flush=True)

    # SERP competitor coverage (terms/headings/questions/length) so the draft covers
    # what the ranking pages do. Cached; graceful when Serper isn't configured.
    _serp_kw = (primary_keyword or brief["topic"].get("primary_keyword") or "").strip()
    competitor = _competitor_brief_for(_serp_kw)
    system, prompt = build_generation_messages(brief, competitor=competitor)
    # House-template articles are deep (a 51-item listicle runs ~5k words); give the
    # model room and time or it truncates mid-article.
    text, err = _llm_complete(system, prompt, max_tokens=16000, timeout_sec=600)
    if err:
        return jsonify({"error": err}), 502
    parsed, perr = _cd_parse_llm_json(text)
    if perr:
        return jsonify({"error": perr, "raw_preview": (text or "")[:600]}), 502

    # Verify every link is live: repair dead external links from a real Serper lookup
    # (no more guessed 404 paths), drop unrepairable ones, flag dead internal links.
    # Allowlist of REAL external URLs the model was actually handed: the SERP-sourced
    # authority links plus the candidate org homepages. Anything else in the draft is a
    # model guess and gets replaced/stripped in validation.
    _allow_external = {(a.get("url") or "").strip()
                       for a in ((competitor or {}).get("authority_links") or [])
                       if a.get("url")}
    for _c in (brief.get("external_authority_candidates") or []):
        _d = (_c.get("domain") or "").strip()
        if _d:
            _allow_external.add(f"https://{_d}/")
    try:
        _link_notes = _validate_and_repair_links(parsed, _serp_kw, brief,
                                                  allow_external=_allow_external,
                                                  authority_links=(competitor or {}).get("authority_links"))
    except Exception as e:
        print(f"[CD] link validation failed: {e}", flush=True)
        _link_notes = []
    if _link_notes:   # surface in the human review gate
        parsed["verify_flags"] = (parsed.get("verify_flags") or []) + _link_notes

    # Enforce the field-notes rule in CODE: strip any text copied verbatim from the
    # owner's pasted reviews so it can never reach the published page (copyright /
    # duplicate-content). Each stripped run leaves a [VERIFY] gap + a review flag.
    def _enforce_verbatim(ps):
        if not field_notes:
            return
        _b, _c = _strip_pasted_verbatim(ps.get("body_html", ""), field_notes)
        if _c:
            ps["body_html"] = _b
            ps["verify_flags"] = (ps.get("verify_flags") or []) + [
                f"Pasted review text was copied verbatim and removed (paraphrase it): "
                f"“{s}”" for s in _c]
    _enforce_verbatim(parsed)

    # Guarantee a product showcase: a toys roundup must SHOW the toys. If the model made
    # no product cards, build them from the real catalog facts (runs before the length
    # measure so it counts, and before tidy so it lands in the quick-nav).
    try:
        parsed["body_html"] = _ensure_product_showcase(parsed.get("body_html", ""), brief)
    except Exception as _e:
        print(f"[CD] product showcase build failed: {_e}", flush=True)

    # Measure the produced body against the length floor.
    from src.analysis.content_brief import length_floor as _length_floor, build_expand_messages
    _word_floor = _length_floor(brief["topic"], brief["item_type"], competitor)
    _word_count = _count_prose_words(parsed.get("body_html", ""))

    # APPEND-ONLY EXPANSION: if the body is meaningfully under the floor, run a second
    # pass that ADDS new <h2> sections only — it may not touch existing content, links,
    # product cards, or the FAQ (the safe replacement for the old whole-body rewrite).
    # The new sections then go through the SAME link + verbatim guards before encoding.
    if _word_floor - _word_count >= 150:
        try:
            _ex_sys, _ex_prompt = build_expand_messages(brief, competitor,
                                                        parsed.get("body_html", ""),
                                                        _word_count, _word_floor)
            _ex_text, _ex_err = _llm_complete(_ex_sys, _ex_prompt,
                                              max_tokens=8000, timeout_sec=400)
            if not _ex_err:
                _ex_parsed, _ = _cd_parse_llm_json(_ex_text)
                _new = ((_ex_parsed or {}).get("new_sections_html") or "")
                # defensive: never let the expansion re-inject a <style>/<script> block
                _new = re.sub(r"(?is)<(style|script)\b.*?</\1>", "", _new).strip()
                if _new:
                    parsed["body_html"] = _insert_before_faq(parsed.get("body_html", ""), _new)
                    # re-run the guards on the merged body (new internal links verified,
                    # any guessed external link replaced/stripped, verbatim copies removed)
                    try:
                        _ln2 = _validate_and_repair_links(parsed, _serp_kw, brief,
                                                          allow_external=_allow_external,
                                                          authority_links=(competitor or {}).get("authority_links"))
                        if _ln2:
                            parsed["verify_flags"] = (parsed.get("verify_flags") or []) + _ln2
                    except Exception as _e:
                        print(f"[CD] post-expand link validation failed: {_e}", flush=True)
                    _enforce_verbatim(parsed)
                    _word_count = _count_prose_words(parsed.get("body_html", ""))
        except Exception as _e:
            print(f"[CD] expansion pass failed: {_e}", flush=True)

    # GUARANTEE the review voice: the model won't reliably weave pasted reviews into the
    # cards, so deterministically add a 'What Parents Say' section — one paraphrased,
    # first-hand insight per reviewed product (never verbatim). Runs before tidy so it
    # joins the quick-nav, and the verbatim guard runs again afterwards as a backstop.
    try:
        if _merged_items:
            from src.analysis.content_brief import _age_context as _agectx2
            _age_ctx_str = _agectx2(brief["topic"].get("title"), brief["topic"].get("primary_keyword"))
            _insights = _paraphrase_reviews(_merged_items, _age_ctx_str)
            _tbu = {it.get("url"): it.get("title") for it in _merged_items}
            parsed["body_html"] = _insert_parent_insights(parsed.get("body_html", ""),
                                                          _insights, _tbu)
            _enforce_verbatim(parsed)
    except Exception as _e:
        print(f"[CD] parent-insights build failed: {_e}", flush=True)

    # Deterministic tidy of the final body: strip non-functional age-filter buttons,
    # give every section an id and rebuild the quick-nav from the real sections (so
    # expansion sections are linkable and listed), and cap repeated internal product
    # links. Runs after expansion so the new sections are included.
    try:
        parsed["body_html"] = _tidy_body_html(parsed.get("body_html", ""), _store_domain())
    except Exception as _e:
        print(f"[CD] body tidy failed: {_e}", flush=True)

    # Magento-safe output: convert emoji/astral characters to numeric HTML entities so
    # the body HTML survives Magento's content storage/WYSIWYG intact (raw emoji break
    # on non-utf8mb4 columns). h1 too; meta fields are left as plain text. Done LAST so
    # any expansion sections are encoded too.
    parsed["body_html"] = _emoji_to_entities(parsed.get("body_html", ""))
    if parsed.get("h1"):
        parsed["h1"] = _emoji_to_entities(parsed["h1"])

    # Target-term coverage report (NeuronWriter-style) for the review gate.
    _terms_cov, _terms_mis = _term_coverage(parsed.get("body_html", ""), _target_terms)

    import uuid
    final_kw = (primary_keyword or brief["topic"].get("primary_keyword") or "").strip()
    store = _cd_load()
    drafts = store.setdefault("drafts", {})

    def _dkey(fam, kw, it):
        return ((fam or "").strip().lower() + "|" + (kw or "").strip().lower()
                + "|" + (it or "").strip().lower())

    # Dedup: regenerating the SAME topic REPLACES its existing (non-published)
    # draft instead of piling up duplicates, and prunes any leftover copies of
    # that topic (so a double-clicked topic collapses back to one draft). A
    # published draft is never touched.
    want = _dkey(family, final_kw, brief["item_type"])
    matches = [did for did, d in drafts.items()
               if d.get("status") != "published"
               and _dkey(d.get("family"), d.get("primary_keyword"), d.get("item_type")) == want]
    draft_id = matches[0] if matches else f"CD-{uuid.uuid4().hex[:8].upper()}"
    created_at = drafts.get(draft_id, {}).get("created_at") \
        or datetime.now().isoformat(timespec="seconds")
    for extra in matches[1:]:              # prune duplicate copies of this topic
        drafts.pop(extra, None)
    draft = {
        "id": draft_id,
        "created_at": created_at,
        "status": "review",
        "family": family,
        "item_type": brief["item_type"],
        "primary_keyword": primary_keyword or brief["topic"].get("primary_keyword"),
        "topic_title": brief["topic"].get("title"),
        # The separate Magento blocks.
        "blocks": {
            "meta_title": parsed.get("meta_title", ""),
            "meta_description": parsed.get("meta_description", ""),
            "url_key": parsed.get("url_key", ""),
            "h1": parsed.get("h1", ""),
            "body_html": parsed.get("body_html", ""),
            "faq_jsonld": parsed.get("faq_jsonld", ""),
        },
        "internal_links": parsed.get("internal_links", []),
        "external_links": parsed.get("external_links", []),
        "verify_flags": parsed.get("verify_flags", []),
        # Length check (visible prose words vs. the floor) for the review gate.
        "word_count": _word_count,
        "word_floor": _word_floor,
        # Owner-pasted grounding, retained for round-trip/re-draft (NOT published):
        # the general box and the per-product boxes, stored separately so the UI can
        # repopulate each product's box.
        "field_notes": _general_notes,
        "field_notes_items": [{"url": it.get("url"), "title": it.get("title"),
                               "notes": (it.get("notes") or "").strip()}
                              for it in _notes_items],
        # Review-gate diagnostics: which products' saved reviews were applied, and whether
        # any reviews are saved at all — so it's clear whether reviews made it in.
        "reviews_used": _reviews_used,
        "reviews_in_store": len(_rev or {}),
        # SEO target terms (NeuronWriter etc.): what was targeted + coverage, for the gate
        # and to prefill the box on re-draft.
        "target_terms": _target_terms,
        "target_terms_raw": _terms_raw,
        "terms_covered": _terms_cov,
        "terms_missing": _terms_mis,
        # Real catalog products this draft is grounded in — shown next to the notes box
        # so the owner knows which products to gather reviews for.
        "products": [{"url": p.get("url"), "title": p.get("title")}
                     for p in (brief.get("grounding_products") or []) if p.get("url")],
        # Kept for verification after publish.
        "required_internal_links": brief["required_internal_links"],
    }
    if matches:
        draft["updated_at"] = datetime.now().isoformat(timespec="seconds")
    drafts[draft_id] = draft
    _cd_save(store)
    return jsonify({"success": True, "draft": draft,
                    "review_checklist": _cd_checklist(draft)})


def _cd_checklist(draft: dict) -> list:
    """The human-review gate, as a concrete checklist. Honest about what the tool
    could NOT verify — the reviewer confirms these before publishing."""
    items = []
    b = draft.get("blocks", {})
    mt, md = b.get("meta_title", ""), b.get("meta_description", "")
    if len(mt) > 60:
        items.append({"severity": "fix", "text": f"Meta title is {len(mt)} chars (>60) — trim it."})
    if len(md) > 155:
        items.append({"severity": "fix", "text": f"Meta description is {len(md)} chars (>155) — trim it."})
    for vf in (draft.get("verify_flags") or []):
        items.append({"severity": "verify", "text": f"Confirm/replace: {vf}"})
    wc, floor = draft.get("word_count"), draft.get("word_floor")
    if floor and wc is not None and wc < floor:
        items.append({"severity": "fix",
                      "text": f"Body is {wc} words of prose — under the {floor}-word floor. "
                              "Expand the thin sections (add sections / more depth, no filler) "
                              "before publishing."})
    # Target-term coverage (NeuronWriter-style score).
    tt = draft.get("target_terms") or []
    if tt:
        mis = draft.get("terms_missing") or []
        cov = len(tt) - len(mis)
        txt = f"Target terms covered {cov}/{len(tt)}."
        if mis:
            txt += " Missing (add where they fit naturally — don't force): " + ", ".join(mis[:20])
        items.append({"severity": "fix" if len(mis) > len(tt) // 3 else "verify", "text": txt})

    # Reviews: say plainly whether saved reviews were applied to THIS article.
    ru = draft.get("reviews_used") or []
    if ru:
        items.append({"severity": "verify",
                      "text": "Applied your saved reviews for: " + ", ".join(ru)
                              + " — confirm the first-hand detail reads right."})
    else:
        prod_titles = [p.get("title") for p in (draft.get("products") or []) if p.get("title")]
        extra = (" This article's products are: " + ", ".join(prod_titles[:8]) + "."
                 if prod_titles else "")
        if draft.get("reviews_in_store"):
            items.append({"severity": "fix",
                          "text": "No saved reviews matched this article's products (you have "
                                  f"{draft.get('reviews_in_store')} saved, but for other products)."
                                  + extra + " Paste reviews into the product boxes above and re-draft."})
        else:
            items.append({"severity": "elevate",
                          "text": "No reviews added yet — paste real reviews into the product boxes "
                                  "above and re-draft to add first-hand detail (E-E-A-T)." + extra})
    ext = draft.get("external_links") or []
    if len(ext) < 2:
        items.append({"severity": "fix",
                      "text": f"Only {len(ext)} external authority link(s) — the target is 2–3. "
                              "Add another real, relevant source."})
    for e in ext:
        items.append({"severity": "verify",
                      "text": f"Open and confirm this external link is live & relevant: "
                              f"{e.get('url','')} ({e.get('name','')})"})
    if not (draft.get("internal_links")):
        items.append({"severity": "fix", "text": "No internal links placed — link up to the hub and to products."})
    items.append({"severity": "elevate",
                  "text": "Add your first-hand product expertise (E-E-A-T): a real photo, a "
                          "specific detail only you'd know, a genuine recommendation. The AI draft "
                          "is the floor, not the ceiling."})
    return items


@app.route("/api/content/drafts")
def api_content_drafts():
    store = _cd_load()
    out = []
    for d in sorted(store.get("drafts", {}).values(),
                    key=lambda x: x.get("created_at", ""), reverse=True):
        out.append({k: d.get(k) for k in
                    ("id", "created_at", "status", "family", "item_type",
                     "primary_keyword", "topic_title")})
    return jsonify({"drafts": out})


@app.route("/api/content/draft/<draft_id>")
def api_content_draft_get(draft_id):
    d = _cd_load().get("drafts", {}).get(draft_id)
    if not d:
        return jsonify({"error": "Draft not found."}), 404
    return jsonify({"draft": d, "review_checklist": _cd_checklist(d)})


@app.route("/api/content/draft/<draft_id>/status", methods=["POST"])
def api_content_draft_status(draft_id):
    body = request.get_json(silent=True) or {}
    new_status = (body.get("status") or "").strip()
    if new_status not in ("review", "approved", "published", "rejected"):
        return jsonify({"error": "status must be review/approved/published/rejected."}), 400
    store = _cd_load()
    d = store.get("drafts", {}).get(draft_id)
    if not d:
        return jsonify({"error": "Draft not found."}), 404
    d["status"] = new_status
    if new_status == "published" and body.get("published_url"):
        d["published_url"] = body["published_url"].strip()
    _cd_save(store)
    return jsonify({"success": True, "status": new_status})


@app.route("/api/content/draft/<draft_id>/delete", methods=["POST"])
def api_content_draft_delete(draft_id):
    """Permanently remove a draft (for clearing out duplicates / rejects). A
    local file only — nothing on the live store is touched."""
    store = _cd_load()
    drafts = store.get("drafts", {})
    if draft_id not in drafts:
        return jsonify({"error": "Draft not found."}), 404
    drafts.pop(draft_id, None)
    _cd_save(store)
    return jsonify({"success": True})


@app.route("/api/content/draft/<draft_id>/verify", methods=["POST"])
def api_content_draft_verify(draft_id):
    """After publishing, check the live page actually carries the interlinks the
    brief required. Matches the published page in the latest evaluation (by the
    provided URL, or by the draft's url_key) and checks its internal_outlinks."""
    from src.analysis.content_brief import verify_interlinks
    from src.analysis.topical_authority import _norm_url
    store = _cd_load()
    d = store.get("drafts", {}).get(draft_id)
    if not d:
        return jsonify({"error": "Draft not found."}), 404
    body = request.get_json(silent=True) or {}
    published_url = (body.get("published_url") or d.get("published_url") or "").strip()
    url_key = (d.get("blocks", {}).get("url_key") or "").strip().strip("/")
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            results = json.load(f).get("results", [])
    except Exception:
        return jsonify({"error": "No evaluation to verify against yet."}), 400

    match = None
    if published_url:
        pn = _norm_url(published_url)
        match = next((r for r in results if _norm_url(r.get("url", "")) == pn), None)
    if not match and url_key:
        match = next((r for r in results if url_key in (r.get("url", "") or "").lower()), None)
    if not match:
        return jsonify({"found": False,
                        "message": "Couldn't find the published page in the latest "
                                   "evaluation yet. Publish it, run an evaluation (or wait "
                                   "for the next crawl), then verify again."})
    outlinks = (match.get("page_metadata", {}) or {}).get("internal_outlinks", [])
    v = verify_interlinks(outlinks, d)
    v["found"] = True
    v["published_url"] = match.get("url")
    return jsonify(v)


@app.route("/content-studio")
def content_studio_page():
    """Review, elevate, and verify AI-drafted articles before they go to Magento."""
    return render_template("content_studio.html")


# ── Start Here: AI "Governor's take" — a grounded second opinion per task ─────

_AI_TAKES_PATH = DATA_PATH / "ai_takes.json"


def _ai_takes_load() -> dict:
    try:
        with open(_AI_TAKES_PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def _ai_takes_save(d: dict):
    _AI_TAKES_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _AI_TAKES_PATH.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(d, f, indent=2)
    tmp.replace(_AI_TAKES_PATH)


_AI_TAKE_VERSION = "2"   # bump to invalidate cached takes when the format changes


def _ai_task_fingerprint(task: dict) -> str:
    import hashlib
    key = _AI_TAKE_VERSION + "|" + "|".join(str(task.get(k, "")) for k in
                   ("dedup_key", "title", "category", "reach", "lever_score"))
    return hashlib.md5(key.encode()).hexdigest()[:12]


@app.route("/api/action-plan/ai-take", methods=["POST"])
def api_action_plan_ai_take():
    """A sharp, HONEST, store-specific AI judgment on one task: is it worth your
    time, why it matters here, the one thing to nail, and whether to skip it.
    Grounded — reasons only from the task's real data; never invents facts.
    Cached per task so it's one cheap call, instant on repeat views."""
    task = request.get_json(silent=True) or {}
    dk = task.get("dedup_key") or ""
    if not dk:
        return jsonify({"error": "no task"}), 400
    fp = _ai_task_fingerprint(task)
    cache = _ai_takes_load()
    hit = cache.get(dk)
    if hit and hit.get("fp") == fp:
        return jsonify({**hit["take"], "cached": True})

    config = load_config()
    biz = config.get("business_context", {})
    families = biz.get("product_families", []) or []
    store = _cg_bare(_site_base_url(config))
    steps = task.get("steps") or []
    system = (
        f"You are a seasoned SEO advisor for {store}, a store that sells: "
        f"{', '.join(families) or 'personalized children’s products'}. "
        "The tool has ALREADY ranked the task below as the owner's current #1 by "
        "sales impact — it IS worth doing or it wouldn't be #1. Do NOT re-judge "
        "whether to do it, and NEVER tell them to skip it. Your job is to make it "
        "click: in plain words, why this matters for THIS store, and the ONE thing "
        "to get right so it actually pays off. If there's an honest caveat (it "
        "compounds over months, quality matters more than speed, etc.), add a brief "
        "heads-up — not a reason to skip. Reason ONLY from the task data; never "
        "invent numbers or page details.\n"
        "Return ONLY JSON: {\"verdict\": \"<=6 words affirming why it matters\", "
        "\"why\": \"1-2 plain sentences\", \"how\": \"one sentence: the single thing "
        "to nail\", \"heads_up\": \"optional brief caveat, or empty string\"}."
    )
    prompt = (
        f"CURRENT #1 TASK: {task.get('title','')}\n"
        f"Type: {task.get('category','')}  |  reach: {task.get('reach',0)} "
        f"impressions/mo  |  est. value: {task.get('expected_value',0)}\n"
        f"Why the tool ranked it here: {task.get('benefit','')}\n"
        f"Steps: {' | '.join(str(s) for s in steps[:6])}"
    )
    text, err = _llm_complete(system, prompt, max_tokens=500, temperature=0.2)
    if err:
        return jsonify({"error": err}), 502
    parsed, perr = _cd_parse_llm_json(text)
    if perr or not isinstance(parsed, dict):
        return jsonify({"error": perr or "bad AI response"}), 502
    take = {
        "verdict": (parsed.get("verdict") or "").strip(),
        "why": (parsed.get("why") or "").strip(),
        "how": (parsed.get("how") or "").strip(),
        "heads_up": (parsed.get("heads_up") or "").strip(),
    }
    cache[dk] = {"fp": fp, "take": take,
                 "at": datetime.now().isoformat(timespec="seconds")}
    _ai_takes_save(cache)
    return jsonify({**take, "cached": False})


# ── Interlinks: let the tool ADD the links for the operator (preview → apply →
#    revert). Writes ONLY a category's description, via the guarded client path. ──

_INTERLINK_WRITES_PATH = DATA_PATH / "interlink_writes.json"


def _il_writes_load() -> dict:
    try:
        with open(_INTERLINK_WRITES_PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def _il_writes_save(d: dict):
    _INTERLINK_WRITES_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _INTERLINK_WRITES_PATH.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(d, f, indent=2)
    tmp.replace(_INTERLINK_WRITES_PATH)


_INTERLINK_AI_PATH = DATA_PATH / "interlink_ai.json"


def _il_ai_load() -> dict:
    try:
        with open(_INTERLINK_AI_PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def _il_ai_save(d: dict):
    _INTERLINK_AI_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _INTERLINK_AI_PATH.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(d, f, indent=2)
    tmp.replace(_INTERLINK_AI_PATH)


_INTERLINK_WEAVE_PATH = DATA_PATH / "interlink_weave.json"


def _il_weave_load() -> dict:
    try:
        with open(_INTERLINK_WEAVE_PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def _il_weave_save(d: dict):
    _INTERLINK_WEAVE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _INTERLINK_WEAVE_PATH.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(d, f, indent=2)
    tmp.replace(_INTERLINK_WEAVE_PATH)


def _ai_vet_links(family: str, hub_title: str, links: list, families: list = None) -> dict:
    """CLASSIFY each candidate page into the ONE product family it truly belongs to
    (from the store's family list) — a sharper, more honest question than binary
    keep/drop, which the model rubber-stamped. A rug forced to choose picks
    'classroom rugs', not 'name trains', so it's dropped from a name-trains hub.
    Returns {url: {family: <classified>, belongs: bool, anchor: str}}; 'belongs' is
    whether it matches the hub's family. Cached by (families + hub family + URL
    set). Graceful: on no key / failure returns {} (caller keeps raw links)."""
    import hashlib
    def _lu(l):
        return (l.get("target_url") or l.get("url") or "").strip()
    def _lt(l):
        return (l.get("target_title") or l.get("anchor") or "").strip()
    urls = [_lu(l) for l in links if _lu(l)]
    if not urls:
        return {}
    fams = [f for f in (families or []) if f] or [family]
    _VET_VERSION = "3-classify"   # bump to invalidate stale verdicts when logic changes
    key = hashlib.md5((_VET_VERSION + "|" + family + "|" + ",".join(sorted(fams)) +
                       "|" + "|".join(sorted(urls))).encode()).hexdigest()[:16]
    cache = _il_ai_load()
    if key in cache:
        return cache[key]["verdicts"]
    lines = [f"- url: {_lu(l)} | title: {_lt(l)}" for l in links]
    fam_list = "; ".join(fams)
    system = (
        "You classify a store's pages into exactly ONE product family. For each "
        "page below, decide which of these families it genuinely belongs to, by "
        "what the PRODUCT actually is — not by a word it happens to share:\n"
        f"  FAMILIES: {fam_list}\n"
        "A classroom rug/carpet is 'classroom rugs' even if its design says "
        "'Alphabet Train'. A personalized storybook is a books family, not "
        "'name trains'. If a page fits none of the families, or is a utility/"
        "legal/broken page, answer family: \"none\". Also give a concise, natural, "
        "descriptive anchor (3-8 words, human, no trailing punctuation, not a raw "
        "slug) in case we link to it.\n"
        "Return ONLY JSON: {\"pages\":[{\"url\":\"<exact url>\",\"family\":\"<one of "
        "the families, verbatim, or none>\",\"anchor\":\"<clean anchor>\"}]}."
    )
    prompt = (f"These pages are candidate links FROM the “{family}” hub "
              f"(“{hub_title}”). Classify each:\n" + "\n".join(lines))
    text, err = _llm_complete(system, prompt, max_tokens=1100, temperature=0.1)
    if err:
        return {}
    parsed, perr = _cd_parse_llm_json(text)
    if perr or not isinstance(parsed, dict):
        return {}
    famkey = family.strip().lower()
    verdicts = {}
    for v in (parsed.get("pages") or parsed.get("links") or []):
        u = (v.get("url") or "").strip()
        if not u:
            continue
        cf = (v.get("family") or "").strip()
        verdicts[u] = {"family": cf, "belongs": cf.lower() == famkey,
                       "anchor": (v.get("anchor") or "").strip()}
    cache[key] = {"verdicts": verdicts,
                  "at": datetime.now().isoformat(timespec="seconds")}
    _il_ai_save(cache)
    return verdicts


_WEAVE_VERSION = "2"


def _ai_weave_phrases(page_name: str, family: str, description: str, links: list) -> dict:
    """For each target link, EITHER find a short phrase already in the page's copy
    to turn into a link (preferred — adds no words), OR, if none fits, propose 1-2
    short connective sentences that could be ADDED to introduce the link. Returns
    {url: {"phrase": <verbatim existing phrase or "">,
           "suggestions": [{"sentence": <short new sentence>,
                            "anchor": <substring of sentence to link>}, ...]}}.
    Both are only SUGGESTIONS: the existing phrase is wrapped by the deterministic
    linkifier (which drops any phrase not actually present), and a suggested
    sentence is only ever written after the operator picks it. Cached; graceful
    (no key / failure → {})."""
    import hashlib
    from src.analysis import link_insert as li
    text = li.visible_text(description or "")   # prose only — no CSS/JS/markup
    cand = [(l.get("url") or l.get("target_url") or "").strip() for l in (links or [])]
    cand = [u for u in cand if u]
    if not cand:
        return {}
    has_prose = bool(text) and len(text) >= 60
    key = hashlib.md5((_WEAVE_VERSION + "|" + text[:4000] + "|" +
                       "|".join(sorted(cand))).encode()).hexdigest()[:16]
    cache = _il_weave_load()
    if key in cache:
        return cache[key]["result"]
    lines = []
    for l in (links or []):
        u = (l.get("url") or l.get("target_url") or "").strip()
        t = (l.get("target_title") or l.get("anchor") or "").strip()
        if u:
            lines.append(f"- url: {u} | about: {t}")
    system = (
        "You place internal links on a store page. For EACH target page you do ONE "
        "of two things:\n"
        "A) PREFERRED — find a SHORT phrase (2-6 words) that ALREADY appears, "
        "verbatim, in the page text and reads as a natural, relevant anchor to that "
        "target. Copy it EXACTLY (same words, order, spelling); never paraphrase.\n"
        "B) ONLY IF no existing phrase fits — propose 1 or 2 SHORT sentences "
        "(max ~18 words each) that could be ADDED to the page to introduce the "
        "link. Each sentence must: be a natural 'related / explore' style line, "
        "contain NO factual or numeric claim (no prices, materials, ages, counts, "
        "awards), and contain a clear anchor phrase for the link. Give the anchor "
        "as an exact substring of your sentence.\n"
        "Rules: the match must be genuinely on-topic — if neither a phrase nor a "
        "clean sentence fits, OMIT the target. Never reuse the same phrase/anchor "
        "for two targets.\n"
        "Return ONLY JSON: {\"links\":[{\"url\":\"<exact url>\","
        "\"phrase\":\"<verbatim existing phrase, or empty>\","
        "\"suggestions\":[{\"sentence\":\"<short new sentence>\","
        "\"anchor\":\"<substring of the sentence>\"}]}]}. "
        "Use phrase OR suggestions for a given target, not both. Omit a target with "
        "no good option."
    )
    note = ("" if has_prose else
            "\n(NOTE: this page has little or no body prose, so option A will "
            "rarely apply — prefer option B where a clean sentence fits.)")
    prompt = (f"PAGE: {page_name} (family: {family})\n\nPAGE TEXT:\n{text[:4000]}{note}\n\n"
              f"TARGET PAGES:\n" + "\n".join(lines))
    out, err = _llm_complete(system, prompt, max_tokens=900, temperature=0.2)
    if err:
        return {}
    parsed, perr = _cd_parse_llm_json(out)
    if perr or not isinstance(parsed, dict):
        return {}
    result = {}
    for v in (parsed.get("links") or parsed.get("pages") or []):
        u = (v.get("url") or "").strip()
        if not u:
            continue
        ph = (v.get("phrase") or "").strip()
        sugg = []
        for s in (v.get("suggestions") or [])[:2]:
            sent = (s.get("sentence") or "").strip()
            anc = (s.get("anchor") or "").strip()
            # Keep only well-formed, safe suggestions: anchor present in the
            # sentence, sentence short. Anything else is dropped here.
            if sent and anc and anc.lower() in sent.lower() and len(sent) <= 220:
                sugg.append({"sentence": sent, "anchor": anc})
        if ph or sugg:
            result[u] = {"phrase": ph, "suggestions": sugg}
    cache[key] = {"result": result,
                  "at": datetime.now().isoformat(timespec="seconds")}
    _il_weave_save(cache)
    return result


def _subtract_applied_interlinks(plan: dict) -> dict:
    """Drop links the tool has ALREADY added (recorded on apply) from the plan, so
    the 'N missing' count and the suggested links reflect reality immediately —
    without waiting for the next crawl to re-see them. Keyed by (source → targets)."""
    from src.analysis.topical_authority import _norm_url
    if not plan or not plan.get("groups"):
        return plan
    applied = {}
    for rec in (_il_writes_load() or {}).values():
        src = _norm_url(rec.get("applied_source") or rec.get("source_url") or "")
        if not src:
            continue
        applied.setdefault(src, set()).update(_norm_url(u) for u in (rec.get("applied_targets") or []))
    if not applied:
        return plan
    for g in plan["groups"]:
        src = _norm_url(g.get("source_url", ""))
        done = applied.get(src)
        if not done:
            continue
        g["links"] = [l for l in g.get("links", [])
                      if _norm_url(l.get("target_url", "")) not in done]
        g["link_count"] = len(g["links"])
    plan["groups"] = [g for g in plan["groups"] if g.get("links")]
    return plan


def _vet_interlink_plan(plan: dict) -> dict:
    """AI-CLASSIFY the candidate link targets into their true family and drop any
    whose family isn't the hub's (a rug → 'classroom rugs' → dropped from a
    name-trains hub), re-anchoring the keepers. Runs on the full candidate set so
    the pick-list is clean top-to-bottom. One call per family, cached. Graceful if
    the AI is off (links pass through unchanged)."""
    if not plan or not plan.get("groups"):
        return plan
    families = load_config().get("business_context", {}).get("product_families", []) or []
    by_fam = {}
    for g in plan["groups"]:
        by_fam.setdefault(g.get("family", ""), []).append(g)
    for family, groups in by_fam.items():
        hub_title = next((g.get("source_title", "") for g in groups
                          if g.get("source_type") == "category"), family)
        # Classify the SPOKE (the non-hub end) of every link — NOT the hub target
        # (which trivially classifies as the hub's family and always passes). For a
        # hub→spoke link the spoke is the target; for a spoke→hub link the spoke is
        # the SOURCE page. A rug/book spoke classifies to rugs/books → its links
        # drop whichever direction they run.
        def _spoke(g, l):
            return (l.get("target_url", "") if l.get("direction") == "hub_to_spoke"
                    else g.get("source_url", ""))
        def _spoke_title(g, l):
            return (l.get("target_title") or l.get("anchor") or "") \
                if l.get("direction") == "hub_to_spoke" else g.get("source_title", "")
        spokes = {}
        for g in groups:
            for l in g.get("links", []):
                u = _spoke(g, l)
                if u and u not in spokes:
                    spokes[u] = _spoke_title(g, l)
        spoke_list = [{"target_url": u, "target_title": t}
                      for u, t in list(spokes.items())[:50]]
        verdicts = _ai_vet_links(family, hub_title, spoke_list, families=families)
        if not verdicts:
            continue
        for g in groups:
            kept = []
            for l in g.get("links", []):
                v = verdicts.get(_spoke(g, l))
                cf = (v.get("family") or "").strip().lower() if v else ""
                # KEEP unless the AI pinned the spoke to a SPECIFIC DIFFERENT
                # product family (rug→classroom rugs, book→books → drop). "none"
                # means it's a blog/guide that doesn't map to a product family —
                # that's legitimate topic content, so KEEP it (dropping "none" was
                # gutting clusters of their own articles).
                drop = bool(v) and not v.get("belongs") and cf not in ("", "none")
                if not drop:
                    if v and l.get("direction") == "hub_to_spoke" and v.get("anchor"):
                        l["anchor"] = v["anchor"]   # anchor describes the spoke target
                    kept.append(l)
            g["links"] = kept
            g["link_count"] = len(kept)
    plan["groups"] = [g for g in plan["groups"] if g.get("links")]
    return plan


def _il_entity_cid(ent: dict) -> str:
    """Stable key for the write-store (revert) across entity types."""
    if ent.get("category_id"):
        return "cat:" + str(ent["category_id"])
    if ent.get("sku"):
        return "prod:" + str(ent["sku"])
    if ent.get("entity_id"):
        return "blog:" + str(ent["entity_id"])
    return "page:" + str(ent.get("name", ""))


def _il_resolve_category(source_url: str, asset_type: str = ""):
    """Resolve an interlink task's source page to an editable Magento entity — a
    CATEGORY, a PRODUCT, or a Mirasvit Blog MX POST (all carry a body we can
    write). Returns (client, handle, None) or (client, None, reason). The handle
    carries entity_type, name, description, the identity echoes, and a
    `_write_desc(new)` closure so callers don't branch on type."""
    from src.data_sources.magento_client import MagentoClient, MagentoError
    mc = MagentoClient()
    if not mc.configured:
        return mc, None, ("Magento isn't connected (set MAGENTO_BASE_URL / "
                          "MAGENTO_TOKEN) — add the links by hand for now.")
    at = (asset_type or "").lower()
    if not at:                         # same signal the crawler uses to tag blogs
        _p = (source_url or "").lower()
        if "/blog/" in _p or "/article/" in _p:
            at = "blog"
    if at == "blog":
        order = ["blog_post", "category", "product"]
    elif at == "product":
        order = ["product", "category", "blog_post"]
    else:
        order = ["category", "product", "blog_post"]
    for kind in order:
        try:
            if kind == "category":
                ent = mc.get_category_description(source_url)
            elif kind == "product":
                ent = mc.get_product_description(source_url)
            else:
                ent = mc.get_blog_post_description(source_url)
        except MagentoError:
            ent = None
        if ent:
            if kind == "category":
                ent["_write_desc"] = lambda new, _id=ent["category_id"]: \
                    mc.update_category_description(_id, new)
            elif kind == "product":
                ent["_write_desc"] = lambda new, _sku=ent["sku"], \
                    _a=ent.get("attribute_set_id"), _t=ent.get("type_id"): \
                    mc.update_product_description(_sku, new, attribute_set_id=_a, type_id=_t)
            else:
                ent["_write_desc"] = lambda new, _id=ent["entity_id"], \
                    _b=ent.get("_base", "/blog/post"): \
                    mc.update_blog_post_content(_id, new, base=_b)
            return mc, ent, None
    # Surface the PRECISE reason (url_key match counts) so "couldn't find it"
    # isn't a dead end — 0/0 means the Magento url_key differs from the URL slug,
    # 2+ means it's ambiguous. Diagnostic runs only on the failure path.
    diag = ""
    try:
        diag = mc.resolve_diag(source_url)
    except Exception:
        diag = ""
    reason = ("Couldn't find this page as an editable product, category or blog "
              "post in Magento")
    if diag:
        reason += f" [{diag}]"
    reason += " — add the links by hand (steps below)."
    return mc, None, reason


@app.route("/api/interlink/preview", methods=["POST"])
def api_interlink_preview():
    """Show exactly what will be written: the current description, the proposed
    'Related guides' block, and the links newly added. No write happens."""
    from src.analysis import link_insert as li
    b = request.get_json(silent=True) or {}
    source_url = (b.get("source_url") or "").strip()
    family = (b.get("family") or "").strip()
    links = b.get("links") or []
    if not source_url or not links:
        return jsonify({"editable": False, "reason": "Nothing to add."})
    mc, cat, reason = _il_resolve_category(source_url)
    if reason:
        return jsonify({"editable": False, "reason": reason})
    current = cat.get("description") or ""
    # Return ONLY which URLs are already on the page. The CARD renders the links
    # from its own list (single source of truth) and uses this just to annotate
    # already-present ones — so the count the card shows can never diverge from a
    # separately-recomputed server list.
    from src.analysis.topical_authority import _norm_url
    present = {_norm_url(u) for u, _ in li.existing_links(current)}
    return jsonify({
        "editable": True,
        "page_name": cat.get("name", ""),
        "category_id": cat.get("category_id"),
        "present_urls": sorted(present),
    })


@app.route("/api/interlink/apply", methods=["POST"])
def api_interlink_apply():
    """Write the merged description to the category, after storing the original
    for one-click revert."""
    from src.analysis import link_insert as li
    from src.data_sources.magento_client import MagentoError
    b = request.get_json(silent=True) or {}
    source_url = (b.get("source_url") or "").strip()
    family = (b.get("family") or "").strip()
    links = b.get("links") or []
    # Never write a link to a closed, discontinued or redirected page (TAG Toys etc.).
    from src.analysis.task_rules import is_dead_page
    links = [l for l in links
             if not is_dead_page((l.get("url") or l.get("target_url") or ""), l.get("anchor") or "")]
    if not source_url or not links:
        return jsonify({"error": "Nothing to add."}), 400
    mc, cat, reason = _il_resolve_category(source_url)
    if reason:
        return jsonify({"error": reason}), 400
    current = cat.get("description") or ""
    cid = _il_entity_cid(cat)
    # Clean the anchors of the CHOSEN links through the AI vetter — so deep picks
    # (which weren't vetted at display time) get a tidy, descriptive anchor too.
    # Respect the user's selection: only improve the anchor, never drop a link
    # they deliberately checked. Cached + graceful (no key → anchors unchanged).
    try:
        _fams = load_config().get("business_context", {}).get("product_families", []) or []
        verdicts = _ai_vet_links(family, cat.get("name", ""), links, families=_fams)
        for l in links:
            v = verdicts.get((l.get("url") or l.get("target_url") or "").strip())
            if v and v.get("anchor"):   # respect the user's pick; just tidy the anchor
                l["anchor"] = v["anchor"]
    except Exception:
        pass
    new_desc = li.merge_description(current, family, links)
    if new_desc == current:
        return jsonify({"success": True, "no_change": True})
    # Store the TRUE original (first time only) so revert fully restores.
    store = _il_writes_load()
    if cid not in store:
        store[cid] = {"source_url": source_url, "page_name": cat.get("name", ""),
                      "original_description": current,
                      "first_applied_at": datetime.now().isoformat(timespec="seconds")}
    try:
        cat["_write_desc"](new_desc)
    except MagentoError as e:
        return jsonify({"error": f"Magento write failed: {e}"}), 502
    store[cid]["last_applied_at"] = datetime.now().isoformat(timespec="seconds")
    # Record the target URLs we added from THIS source, so the plan can subtract
    # them immediately (the crawl won't reflect them until its next run).
    applied = set(store[cid].get("applied_targets", []))
    for l in links:
        tu = (l.get("url") or l.get("target_url") or "").strip()
        if tu:
            applied.add(tu)
    store[cid]["applied_targets"] = sorted(applied)
    store[cid]["applied_source"] = source_url
    try:
        _il_writes_save(store)
    except OSError as e:
        print(f"[Interlink] could not save the revert record for {source_url}: {e}")
    added = li.added_pairs(current, family, links)
    # CONFIRM by reading the saved description straight back from Magento (the
    # database, not the cached storefront) — definitive proof the write stuck,
    # independent of any page cache.
    confirmed = False
    try:
        _mc2, again, _r = _il_resolve_category(source_url)
        confirmed = bool(again and li.MARK_START in (again.get("description") or ""))
    except Exception:
        confirmed = False
    return jsonify({"success": True, "added_count": len(added),
                    "page_name": cat.get("name", ""), "can_revert": True,
                    "confirmed": confirmed, "view_url": source_url})


@app.route("/api/interlink/revert", methods=["POST"])
def api_interlink_revert():
    """Restore the page description to exactly what it was before Governor first
    touched it."""
    from src.data_sources.magento_client import MagentoError
    b = request.get_json(silent=True) or {}
    source_url = (b.get("source_url") or "").strip()
    mc, cat, reason = _il_resolve_category(source_url)
    if reason:
        return jsonify({"error": reason}), 400
    cid = _il_entity_cid(cat)
    store = _il_writes_load()
    rec = store.get(cid)
    if not rec:
        # Dec 23 2026: the saved original was missing (its file could not be written), so Undo said "nothing to
        # revert" while the links were live. Governor's links always sit in their own marked block: remove it.
        from src.analysis import link_insert as li
        current = cat.get("description") or ""
        if li.MARK_START not in current:
            return jsonify({"error": "Nothing to revert: no Governor links on this page."}), 400
        try:
            cat["_write_desc"](li.strip_block(current))
        except MagentoError as e:
            return jsonify({"error": f"Magento write failed: {e}"}), 502
        return jsonify({"success": True, "page_name": cat.get("name", ""), "stripped": True})
    from src.analysis import popular_now as pn
    # Keep the 'Popular right now' line exactly as it is live (ADR 0012): the saved original may hold an old one
    # or none, and restoring it would resurrect cooled products or wipe the current line behind Governor's back.
    restored = pn.set_block(rec["original_description"], pn.get_block(cat.get("description") or ""))
    try:
        cat["_write_desc"](restored)
    except MagentoError as e:
        return jsonify({"error": f"Magento write failed: {e}"}), 502
    store.pop(cid, None)
    _il_writes_save(store)
    return jsonify({"success": True, "page_name": cat.get("name", "")})


@app.route("/api/demand/apply-links", methods=["POST"])
def api_demand_apply_links():
    """Add a demand task's links: each one at the end of its paragraph, on the page
    text the store shows, at the page's own Scope. Original kept for Undo (same
    store as the interlink tool, so /api/interlink/revert restores it). Every page is
    read back to confirm the link is there."""
    from src.analysis.demand_links import insert_at_paragraph_end
    from src.data_sources.magento_client import MagentoError
    links = (request.get_json(silent=True) or {}).get("links") or []
    if not links:
        return jsonify({"error": "No links reached the server (the task has none). Rebuild the plan."}), 400
    results = []
    for l in links:
        try:
            results.append(_demand_apply_one(l))
        except Exception as e:   # one page failing must not hide the others
            results.append({"name": l.get("name") or "", "ok": False, "why": f"{type(e).__name__}: {e}"})
    return jsonify({"success": any(r["ok"] for r in results), "results": results})


def _demand_apply_one(l):
    from src.analysis.demand_links import insert_at_paragraph_end
    from src.data_sources.magento_client import MagentoError
    if True:
        url, name = (l.get("url") or "").strip(), l.get("name") or ""
        mc, ent, reason = _il_resolve_category(url, "blog" if "/blog/" in url else "")
        if reason:
            return {"name": name, "ok": False, "why": reason}
        current = ent.get("description") or ""
        target = re.search(r'href="([^"]+)"', l.get("paste") or "")
        if target and target.group(1) in current:
            return {"name": name, "ok": True, "why": "already links there", "url": url}
        new = insert_at_paragraph_end(current, l.get("find") or "", l.get("paste") or "")
        if new is None:
            return {"name": name, "ok": False,
                    "why": "the paragraph changed or already has a link; skipped (nothing written)"}
        cid = _il_entity_cid(ent)
        store = _il_writes_load()
        if cid not in store:
            store[cid] = {"source_url": url, "page_name": ent.get("name", ""),
                          "original_description": current,
                          "first_applied_at": datetime.now().isoformat(timespec="seconds")}
        try:
            ent["_write_desc"](new)
        except MagentoError as e:
            return {"name": name, "ok": False, "why": f"Magento write failed: {e}"}
        _il_writes_save(store)
        confirmed = False
        try:
            _m, again, _r = _il_resolve_category(url, "blog" if "/blog/" in url else "")
            confirmed = bool(again and target and target.group(1) in (again.get("description") or ""))
        except Exception:
            pass
        return {"name": name, "ok": True, "confirmed": confirmed, "url": url}


@app.route("/api/interlink/weave-preview", methods=["POST"])
def api_interlink_weave_preview():
    """Preview the CONTEXTUAL (in-prose) version. For each chosen link the server
    offers, in order of preference: (inline) a phrase ALREADY in the copy to turn
    into a link, with the sentence around it; (suggest) 1-2 short sentences that
    could be ADDED to introduce the link; (box) the Related box as the always-safe
    fallback. No write happens — the operator picks per link, then applies."""
    from src.analysis import link_insert as li
    b = request.get_json(silent=True) or {}
    source_url = (b.get("source_url") or "").strip()
    family = (b.get("family") or "").strip()
    links = b.get("links") or []
    if not source_url or not links:
        return jsonify({"editable": False, "reason": "Nothing to add."})
    mc, cat, reason = _il_resolve_category(source_url)
    if reason:
        return jsonify({"editable": False, "reason": reason})
    current = cat.get("description") or ""
    result = _ai_weave_phrases(cat.get("name", ""), family, current, links)
    items = []
    inline_n = sugg_n = 0
    for l in links:
        u = (l.get("url") or l.get("target_url") or "").strip()
        anchor = (l.get("anchor") or l.get("target_title") or "").strip()
        info = result.get(u) or {}
        ph = (info.get("phrase") or "").strip()
        suggestions = info.get("suggestions") or []
        mode, snippet, matched = "box", "", ""
        if ph and not li.url_already_linked(current, u):
            snippet, matched = li.weave_context_snippet(current, ph)
            if matched:
                mode = "inline"
                inline_n += 1
        # No existing phrase and no AI suggestion: offer a plain sentence instead of
        # silently dropping to the Related box. The operator still approves it.
        if mode == "box" and not suggestions and anchor and not li.url_already_linked(current, u):
            a = anchor.lower()
            suggestions = [{"sentence": f"See all our {a}.", "anchor": a},
                           {"sentence": f"Browse our full range of {a}.", "anchor": a}]
        if mode == "box" and suggestions and not li.url_already_linked(current, u):
            mode = "suggest"
            sugg_n += 1
        items.append({"url": u, "anchor": anchor, "mode": mode,
                      "phrase": matched, "snippet": snippet,
                      "suggestions": suggestions if mode == "suggest" else []})
    return jsonify({"editable": True, "page_name": cat.get("name", ""),
                    "inline_count": inline_n, "suggest_count": sugg_n,
                    "box_count": len(items) - inline_n - sugg_n, "items": items})


@app.route("/api/interlink/weave-apply", methods=["POST"])
def api_interlink_weave_apply():
    """Apply the contextual version from the operator's per-link choices. Each
    placement is one of: {kind:"inline", phrase} wrap an existing phrase;
    {kind:"sentence", sentence, anchor} add an approved sentence with the link in
    it; {kind:"box"} add to the Related box. Validates every placement against the
    live copy (an inline phrase must be present; a sentence's anchor must be inside
    it) and falls anything that fails back to the box. Stores the original for
    one-click revert (same path as the box apply)."""
    from src.analysis import link_insert as li
    from src.data_sources.magento_client import MagentoError
    b = request.get_json(silent=True) or {}
    source_url = (b.get("source_url") or "").strip()
    family = (b.get("family") or "").strip()
    placements = b.get("placements") or []
    if not source_url or not placements:
        return jsonify({"error": "Nothing to add."}), 400
    mc, cat, reason = _il_resolve_category(source_url)
    if reason:
        return jsonify({"error": reason}), 400
    current = cat.get("description") or ""
    cid = _il_entity_cid(cat)
    inline_list, sentence_list, boxed = [], [], []
    for p in placements:
        u = (p.get("url") or "").strip()
        anchor = (p.get("anchor") or "").strip()
        if not u:
            continue
        kind = (p.get("kind") or "box").strip()
        if kind == "inline" and (p.get("phrase") or "").strip():
            inline_list.append({"url": u, "phrase": (p.get("phrase") or "").strip(), "anchor": anchor})
        elif kind == "sentence" and (p.get("sentence") or "").strip() and (p.get("anchor") or "").strip():
            sentence_list.append({"url": u, "sentence": (p.get("sentence") or "").strip(), "anchor": anchor})
        else:
            boxed.append({"url": u, "anchor": anchor or u})
    # 1) Weave existing phrases (box-fallback anything with no safe spot).
    html, woven, missed = li.weave_phrases(current, inline_list)
    for p in missed:
        boxed.append({"url": p.get("url"), "anchor": p.get("anchor") or p.get("url")})
    # 2) Add approved sentences (box-fallback any that fail validation or would
    #    double-link a target already linked).
    added = 0
    for s in sentence_list:
        if li.url_already_linked(html, s["url"]):
            continue
        p_html = li.build_added_sentence(s["sentence"], s["anchor"], s["url"])
        if p_html:
            html = li.insert_body_html(html, p_html)
            added += 1
        else:
            boxed.append({"url": s["url"], "anchor": s["anchor"] or s["url"]})
    # 3) Related box for the rest.
    new_desc = li.merge_description(html, family, boxed) if boxed else html
    if new_desc == current:
        return jsonify({"success": True, "no_change": True})
    links = placements  # for applied_targets bookkeeping below
    store = _il_writes_load()
    if cid not in store:
        store[cid] = {"source_url": source_url, "page_name": cat.get("name", ""),
                      "original_description": current,
                      "first_applied_at": datetime.now().isoformat(timespec="seconds")}
    try:
        cat["_write_desc"](new_desc)
    except MagentoError as e:
        return jsonify({"error": f"Magento write failed: {e}"}), 502
    store[cid]["last_applied_at"] = datetime.now().isoformat(timespec="seconds")
    applied = set(store[cid].get("applied_targets", []))
    for l in links:
        tu = (l.get("url") or l.get("target_url") or "").strip()
        if tu:
            applied.add(tu)
    store[cid]["applied_targets"] = sorted(applied)
    store[cid]["applied_source"] = source_url
    _il_writes_save(store)
    confirmed = False
    try:
        _mc2, again, _r = _il_resolve_category(source_url)
        confirmed = bool(again and (again.get("description") or "") != current)
    except Exception:
        confirmed = False
    return jsonify({"success": True, "woven_count": len(woven), "added_count": added,
                    "boxed_count": len([x for x in boxed if (x.get("url") or "").strip()]),
                    "page_name": cat.get("name", ""), "can_revert": True,
                    "confirmed": confirmed, "view_url": source_url})


@app.route("/api/topical-authority/send-to-board", methods=["POST"])
def api_topical_authority_send():
    """Turn the interlink plan into Task Board tasks — ONE task per topic cluster
    (not one per link), each carrying the full per-page 'add these links'
    checklist inline. Keeps Start Here tight: a cluster is one meaningful job, not
    fifteen micro-tasks. Deliberately added → lands In-Progress (APPROVED)."""
    from src.analysis.topical_authority import _family_slug
    plan = _ta_interlink_plan()
    if not plan.get("available"):
        return jsonify({"error": plan.get("reason", "No plan available.")}), 400
    groups = plan.get("groups") or []
    if not groups:
        return jsonify({"success": True, "created": 0, "skipped_already_on_board": 0,
                        "note": "No interlink gaps — your clusters are already wired."})

    # Group the per-source jobs back into clusters (families).
    by_family: dict = {}
    for g in groups:
        by_family.setdefault(g["family"], []).append(g)

    ledger = ActionLedger()
    existing = set()
    for status in (ActionStatus.PROPOSED, ActionStatus.APPROVED,
                   ActionStatus.IMPLEMENTED, ActionStatus.MEASURED):
        for a in ledger.get_actions_by_status(status):
            k = (a.recommendation_json or {}).get("dedup_key")
            if k:
                existing.add(k)

    created, skipped = 0, 0
    for family, fam_groups in by_family.items():
        dedup_key = f"interlink:{_family_slug(family)}"
        if dedup_key in existing:
            skipped += 1
            continue
        total_links = sum(g["link_count"] for g in fam_groups)
        steps = [
            f"Add {total_links} internal link(s) across {len(fam_groups)} page(s) to "
            f"tie your “{family}” cluster together. Edit one page at a time:",
        ]
        for g in fam_groups:
            lines = []
            for l in g["links"]:
                orphan = " [fixes an orphan page]" if l.get("fixes_orphan") else ""
                lines.append(f"    → link to {l['target_url']} "
                             f"(suggested anchor: “{l['anchor']}”, edit to read naturally){orphan}")
            steps.append(f"On “{g['source_title']}” ({g['source_url']}): add "
                         f"{g['link_count']} link(s):\n" + "\n".join(lines))
        steps.append("Links go in the page BODY content (not nav/footer). After "
                     "editing, the next evaluation verifies each link is live.")
        _persist_action({
            "url": "", "action": "INTERNAL_LINKING",
            "primary_constraint": "Internal Linking / Topical Authority",
            "asset_type": "category",
            "expected_value": 0, "confidence": 0.6, "risk_level": "low",
            "source": "topical_authority", "dedup_key": dedup_key,
            "implementation_summary": f"Wire up your “{family}” cluster — "
                                      f"{total_links} internal link(s) across {len(fam_groups)} page(s)",
            "implementation_steps": steps,
        }, status=ActionStatus.APPROVED)
        existing.add(dedup_key)
        created += 1
    return jsonify({"success": True, "created": created,
                    "skipped_already_on_board": skipped})


@app.route("/api/content-gap")
def api_content_gap():
    d = _cg_load()
    d["job"] = _cg_job
    return jsonify(d)


@app.route("/api/content-gap/refresh", methods=["POST"])
def api_content_gap_refresh():
    body = request.get_json(silent=True) or {}
    comps = [_cg_bare(c) for c in (body.get("competitors") or []) if _cg_bare(c)]
    if not comps:
        comps = _cg_load().get("competitors") or []
    if not comps:
        return jsonify({"error": "Add at least one competitor domain to compare against."}), 400
    # dedup, keep order, cap (each is a Labs call)
    seen, ordered = set(), []
    for c in comps:
        if c not in seen:
            seen.add(c); ordered.append(c)
    ordered = ordered[:5]
    # Focus theme(s): scope the gap to the topic you want to win (e.g. "montessori").
    # If the caller doesn't pass one, keep whatever was stored before.
    if "focus" in body:
        focus = [f.strip() for f in (body.get("focus") or []) if f and f.strip()] \
            if isinstance(body.get("focus"), list) \
            else [f.strip() for f in str(body.get("focus") or "").split(",") if f.strip()]
    else:
        focus = _cg_load().get("focus") or []
    if _cg_job["running"]:
        return jsonify({"success": True, "already_running": True})
    threading.Thread(target=_content_gap_worker,
                     args=(ordered, bool(body.get("force")), focus), daemon=True).start()
    return jsonify({"success": True, "competitors": ordered, "focus": focus})


@app.route("/api/content-gap/send-to-board", methods=["POST"])
def api_content_gap_send():
    """Turn chosen battle-plan articles into Task Board CONTENT tasks, each with
    the full brief (topic, outline, word count, interlink role) inline."""
    body = request.get_json(silent=True) or {}
    want = set(body.get("primary_keywords") or [])
    d = _cg_load()
    articles = (d.get("plan") or {}).get("articles") or []
    if not articles:
        return jsonify({"error": "No plan yet — refresh the content gap first."}), 400

    ledger = ActionLedger()
    existing = set()
    for status in (ActionStatus.PROPOSED, ActionStatus.APPROVED,
                   ActionStatus.IMPLEMENTED, ActionStatus.MEASURED):
        for a in ledger.get_actions_by_status(status):
            k = (a.recommendation_json or {}).get("dedup_key")
            if k:
                existing.add(k)

    created, skipped = 0, 0
    for a in articles:
        pk = a.get("primary_keyword", "")
        if want and pk not in want:
            continue
        dedup_key = f"contentgap:{pk.lower()}"
        if dedup_key in existing:
            skipped += 1
            continue
        role = a.get("role", "supporting")
        steps = [
            f"Write a new {'pillar/hub' if role.startswith('pillar') else 'supporting'} page "
            f"targeting “{pk}” (~{a.get('word_count_target')} words, "
            f"{a.get('intent')} intent).",
            "Cover these sub-topics as H2 sections (each is a keyword montessorigeneration "
            "ranks for and you don't): " + (", ".join(a.get("supporting_keywords") or []) or "(none — single-topic page)"),
            "Structure: " + " → ".join(a.get("outline") or []),
        ]
        if role.startswith("pillar"):
            spokes = a.get("links_to_spokes") or []
            if spokes:
                steps.append("Link DOWN from this hub to each supporting page: " + ", ".join(spokes[:12]) + ".")
        else:
            steps.append(f"Link UP from this page to the pillar (“{a.get('links_to_pillar','')}”) with descriptive anchor text.")
        steps.append("Add FAQ schema, then request indexing in Google Search Console.")
        _persist_action({
            "url": "", "action": "CONTENT_CLARIFY",
            "primary_constraint": "Content / Topical Gap", "asset_type": "blog",
            "expected_value": a.get("est_monthly_value", 0), "confidence": 0.5,
            "risk_level": "low", "source": "content_gap", "dedup_key": dedup_key,
            "gsc_impressions": a.get("total_volume", 0),
            "implementation_summary": f"Write “{a.get('title')}” — closes the {pk} gap ({a.get('total_volume')} vol)",
            "implementation_steps": steps,
        })
        existing.add(dedup_key)
        created += 1
    return jsonify({"success": True, "created": created, "skipped_already_on_board": skipped})


def _run_content_gap_scheduler():
    """Monthly auto-refresh: once competitors are set, re-pull if the plan is
    older than ~30 days. Checks a few times a day; never runs before the operator
    has set it up once (so it never spends Labs credits unprompted)."""
    import time as _t
    while True:
        try:
            d = _cg_load()
            comps = d.get("competitors") or []
            ts = d.get("updated_at")
            stale = True
            if ts:
                try:
                    stale = (datetime.now() - datetime.fromisoformat(ts)).days >= 30
                except Exception:
                    stale = True
            if comps and stale and not _cg_job["running"] and not d.get("labs_unauthorized"):
                _content_gap_worker(comps[:5], force=True)
        except Exception:
            pass
        _t.sleep(6 * 3600)


@app.route("/api/link-targets/import", methods=["POST"])
def api_link_targets_import():
    """Compute one page's real link gap from an Ahrefs SERP-overview CSV export
    (Keywords Explorer → export). Authoritative data the operator owns; no
    DataForSEO. Body: {url, csv_text}."""
    from src.analysis import link_targets as lt
    body = request.json or {}
    url = body.get("url", "")
    store = lt.load_store()
    t = store["targets"].get(url)
    if not t:
        # Rebuild the queue so a just-appeared page can still be imported.
        try:
            with open(DATA_PATH / "latest_evaluation.json") as f:
                results = json.load(f).get("results", [])
            from src.analysis.growth_playbook import find_striking_distance
            for cand in lt.build_targets(find_striking_distance(
                    results, system_disallow=_robots_disallow_rules()),
                    include_all_levers=True):
                store["targets"].setdefault(cand["url"], cand)
            t = store["targets"].get(url)
        except Exception:
            t = None
    if not t:
        return jsonify({"error": "That page isn't in the target list."}), 404
    own_domain = _re_own_domain()
    res = lt.gap_from_ahrefs(t, body.get("csv_text") or "", own_domain)
    t.setdefault("sources", {})["ahrefs"] = res
    store["targets"][url] = t
    store["updated_at"] = datetime.now().isoformat(timespec="seconds")
    lt.save_store(store)
    return jsonify({"success": True, "result": res})


def _lt_best_verdict(sources):
    """The verdict to rank/sort a row by, across its sources — prefer a real
    (non-pending/unknown) measurement, DataForSEO or Ahrefs."""
    real = [s.get("verdict") for s in (sources or {}).values()
            if s.get("verdict") not in (None, "pending", "unknown")]
    return real[0] if real else "unknown"


def _lt_scan_job():
    """Automated DataForSEO link-gap measurement for every authority-blocked
    page (Serper SERP + DataForSEO referring-domain totals). Stores under each
    target's sources['dataforseo']; the Ahrefs import fills sources['ahrefs']
    independently, so the page shows both side by side."""
    from src.analysis import link_targets as lt
    from src.analysis.growth_playbook import find_striking_distance
    from src.data_sources.serp_client import fetch_serp
    from src.data_sources.dataforseo_client import fetch_backlinks_summary

    def _rd(u):
        s = fetch_backlinks_summary(u)
        return {"available": s.get("available"),
                "count": s.get("referring_domains"), "reason": s.get("reason", "")}
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            results = json.load(f).get("results", [])
        # Measure EVERY striking-distance page (all levers), highest search
        # demand first — the operator decides what to target for outreach, not
        # the tool. Budget-bounded; resumes next run.
        targets = lt.build_targets(find_striking_distance(
            results, system_disallow=_robots_disallow_rules()),
            include_all_levers=True)
        store = lt.load_store()
        for t in targets:
            store["targets"].setdefault(t["url"], {}).update(t)
        lt.save_store(store)
        done, opps, budget_out = 0, 0, False
        urls = [t["url"] for t in targets]
        total = len(urls)
        for i, url in enumerate(urls, 1):
            row = store["targets"][url]
            cur = (row.get("sources") or {}).get("dataforseo")
            gaps_fresh = all(lt.is_fresh(g) for g in (row.get("keyword_gaps") or [])) \
                and bool(row.get("keyword_gaps"))
            if budget_out or (cur and lt.is_fresh(cur) and gaps_fresh):
                continue
            _lt_job["phase"] = f"page {i} of {total}: {url.rsplit('/',1)[-1][:36]}"
            # Measure the page's top keywords (head term + long-tail), not just
            # the head term — so reachable long-tail opportunities surface.
            gaps, budget_out = lt.compute_page_gaps(row, fetch_serp, _rd)
            if gaps:
                # keep the head-term result in sources for the side-by-side column
                row.setdefault("sources", {})["dataforseo"] = gaps[0]
                row["keyword_gaps"] = gaps
                store["updated_at"] = datetime.now().isoformat(timespec="seconds")
                lt.save_store(store)
                measured = [g for g in gaps if g.get("verdict") != "pending"]
                if measured:
                    done += 1
                if lt.best_opportunity(gaps):
                    opps += 1
        _lt_job["note"] = (
            f"{done} page(s) measured via DataForSEO"
            + (f"; {opps} with a reachable link opportunity" if opps else "")
            + ("; more awaiting budget." if budget_out else "."))
    except Exception as e:
        _lt_job["note"] = f"Scan failed: {e}"
    finally:
        _lt_job["running"] = False
        _lt_job["phase"] = ""


@app.route("/api/link-targets/scan", methods=["POST"])
def api_link_targets_scan():
    if _lt_job["running"]:
        return jsonify({"error": "A scan is already running."}), 400
    _lt_job.update({"running": True, "phase": "starting…", "note": ""})
    threading.Thread(target=_lt_scan_job, daemon=True).start()
    return jsonify({"success": True})


def _re_own_domain():
    """The store's own bare domain, for matching the operator's page in an
    Ahrefs export."""
    try:
        cfg = load_config()
        url = cfg.get("data_sources", {}).get("gsc", {}).get("property_url", "") \
            or cfg.get("site_url", "") or "alphabet-trains.com"
        import re as _re
        m = _re.search(r"([a-z0-9-]+\.[a-z.]+)$", url.lower().rstrip("/").split("/")[2]
                       if "//" in url else url.lower())
        return m.group(1) if m else "alphabet-trains.com"
    except Exception:
        return "alphabet-trains.com"


# ============================================================
# WHAT-IF — alternative-keyword tester for a page
# ============================================================
# For a page whose head term is a wall, test whether a different, more specific
# keyword is winnable. Suggestions (niche vocab × the page's core phrase + its
# real GSC queries) are only a starting point — the operator ignores/adds
# freely — and any candidate is measured on demand with the Link Targets engine.

def _whatif_page_index():
    """Map url → {head_query, gsc_queries[], lever} for every striking-distance
    page, so the picker lists real pages and each carries its own query pool."""
    from src.analysis.growth_playbook import find_striking_distance
    idx = {}
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            results = json.load(f).get("results", [])
    except Exception:
        return idx
    # All GSC queries per URL (grounded candidate pool), from the raw results.
    q_by_url = {}
    for r in results:
        u = r.get("url", "")
        qs = [q.get("query", "") for q in (r.get("top_queries") or []) if q.get("query")]
        if u and qs:
            q_by_url.setdefault(u, [])
            for q in qs:
                if q not in q_by_url[u]:
                    q_by_url[u].append(q)
    from src.analysis import link_targets as lt
    for t in lt.build_targets(find_striking_distance(
            results, system_disallow=_robots_disallow_rules()), include_all_levers=True):
        u = t["url"]
        idx[u] = {"head_query": (t.get("keywords") or [{}])[0].get("query", ""),
                  "gsc_queries": q_by_url.get(u, []),
                  "lever": t.get("lever", "external")}
    return idx


def _whatif_rd(u):
    from src.data_sources.dataforseo_client import fetch_backlinks_summary
    s = fetch_backlinks_summary(u)
    return {"available": s.get("available"),
            "count": s.get("referring_domains"), "reason": s.get("reason", "")}


@app.route("/what-if")
def whatif_page():
    return render_template("whatif.html")


def _whatif_single(url):
    """Just ONE page's head query + full GSC query pool, straight from the
    evaluation — no full-index build, so opening the tester for a page the
    caller already chose is instant."""
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            results = json.load(f).get("results", [])
    except Exception:
        return {"head_query": "", "gsc_queries": []}
    row = next((r for r in results if r.get("url") == url), None)
    if not row:
        return {"head_query": "", "gsc_queries": []}
    qs = sorted((row.get("top_queries") or []),
                key=lambda q: -(q.get("impressions") or 0))
    queries, seen = [], set()
    for q in qs:
        s = q.get("query", "")
        if s and s not in seen:
            seen.add(s)
            queries.append(s)
    return {"head_query": queries[0] if queries else "", "gsc_queries": queries}


_wf_job = SharedJob("website_check", lambda: DATA_PATH / "jobs", url="", progress=0, total=0)
WHATIF_MAX_BATCH = int(os.environ.get("WHATIF_MAX_BATCH", "30"))


@app.route("/api/whatif")
def api_whatif():
    """?url=… → that page's tester payload: the keyword list to prepopulate the
    textarea (last-measured list, else fresh suggestions), any stored
    measurements, and the running job. No url → the page picker/switcher list
    (builds the striking index, so it's a separate, non-blocking call)."""
    from src.analysis import whatif as wf
    try:
        from src.data_sources.dataforseo_client import get_backlinks_remaining_quota
        budget = get_backlinks_remaining_quota()
    except Exception:
        budget = None
    url = request.args.get("url", "")
    if not url:
        idx = _whatif_page_index()
        pages = [{"url": u, "head_query": v["head_query"], "lever": v["lever"]}
                 for u, v in idx.items()]
        return jsonify({"pages": pages, "dataforseo_budget": budget})
    from src.analysis import link_targets as lt
    meta = _whatif_single(url)
    store = wf.load_store()
    p = store["pages"].get(url, {})
    keywords = p.get("keywords") or [c["query"] for c in wf.suggest_candidates(
        url, meta["gsc_queries"], meta["head_query"])]
    # Drop measurements from an older gap-formula version so a formula change
    # never leaves stale numbers on screen — those keywords re-measure instead.
    meas = {q: m for q, m in (p.get("measurements") or {}).items()
            if (m or {}).get("model") == lt.MODEL_VERSION}
    return jsonify({
        "url": url, "head_query": meta["head_query"],
        "suggested_text": ", ".join(keywords),
        "measurements": meas,
        "job": _wf_job if _wf_job.get("url") == url else {"running": False},
        "dataforseo_budget": budget, "updated_at": p.get("updated_at")})


def _wf_measure_job(url, keywords):
    from src.analysis import whatif as wf
    from src.data_sources.serp_client import fetch_serp
    try:
        total = len(keywords)
        _wf_job.update(total=total, progress=0)
        done = 0
        for i, q in enumerate(keywords, 1):
            # Skip keywords already measured on the current formula — re-clicking
            # Measure all then just continues with the unmeasured ones (and only
            # spends budget on those).
            prev = (wf.load_store()["pages"].get(url, {}).get("measurements", {})
                    or {}).get(wf._norm(q))
            if prev and prev.get("model") == wf.lt.MODEL_VERSION and prev.get("verdict") != "pending":
                done += 1
                _wf_job["progress"] = i
                continue
            _wf_job.update(phase=f"{i} of {total}: {q[:38]}", progress=i - 1)
            res = wf.measure_candidate(url, q, fetch_serp, _whatif_rd)
            store = wf.load_store()
            pg = wf._page(store, url)
            pg["measurements"][wf._norm(q)] = res
            pg["keywords"] = keywords
            store["pages"][url]["updated_at"] = datetime.now().isoformat(timespec="seconds")
            wf.save_store(store)
            _wf_job["progress"] = i
            if res.get("verdict") != "pending":
                done += 1
            elif wf.lt.is_budget_note(res.get("note")):
                _wf_job["note"] = f"measured {done}/{total} — budget ran out; retry later for the rest."
                break
        else:
            _wf_job["note"] = f"measured {done} of {total} keyword(s)."
    except Exception as e:
        _wf_job["note"] = f"failed: {e}"
    finally:
        _wf_job["running"] = False
        _wf_job["phase"] = ""


@app.route("/api/whatif/measure-batch", methods=["POST"])
def api_whatif_measure_batch():
    """Measure a WHOLE list of candidate keywords for a page in one background
    job with progress — instead of one click per keyword."""
    from src.analysis import whatif as wf
    if _wf_job["running"]:
        return jsonify({"error": "A measurement is already running."}), 400
    b = request.json or {}
    url = b.get("url", "")
    raw = b.get("keywords") or []
    if isinstance(raw, str):
        raw = re.split(r"[,\n]", raw)
    keywords, seen = [], set()
    for q in raw:
        q = wf._norm(q)
        if q and len(q) > 2 and q not in seen:
            seen.add(q)
            keywords.append(q)
    if not url or not keywords:
        return jsonify({"error": "url and at least one keyword required"}), 400
    keywords = keywords[:WHATIF_MAX_BATCH]
    # If the daily budget is gone, don't start a job that instantly stops with
    # nothing measured — say so plainly.
    try:
        from src.data_sources.dataforseo_client import get_backlinks_remaining_quota
        if get_backlinks_remaining_quota() <= 0:
            return jsonify({"error": "DataForSEO’s daily backlink budget is used up (0 left "
                            "today). It resets tomorrow — the keywords already measured stay "
                            "shown; the rest will fill in then."}), 429
    except Exception:
        pass
    _wf_job.update(running=True, phase="starting…", note="", url=url,
                   progress=0, total=len(keywords))
    threading.Thread(target=_wf_measure_job, args=(url, keywords), daemon=True).start()
    return jsonify({"success": True, "count": len(keywords)})


@app.route("/api/whatif/promote", methods=["POST"])
def api_whatif_promote():
    """Add the selected measured keywords to the main Link Targets worksheet as
    manual keywords on that page, carrying their measurement across."""
    from src.analysis import whatif as wf
    from src.analysis import link_targets as lt
    b = request.json or {}
    url = b.get("url", "")
    picked = [wf._norm(q) for q in (b.get("keywords") or [])]
    if not url or not picked:
        return jsonify({"error": "url and keywords required"}), 400
    meas = wf.load_store()["pages"].get(url, {}).get("measurements", {})
    lstore = lt.load_store()
    t = lstore["targets"].setdefault(url, {"url": url, "keywords": [],
                                           "total_impressions": 0})
    t.setdefault("manual_keywords", [])
    t.setdefault("keyword_gaps", [])
    have = {k.get("query", "").lower() for k in t["manual_keywords"]}
    added = 0
    for q in picked:
        m = meas.get(q)
        if not m or m.get("verdict") == "pending":
            continue
        if q.lower() not in have:
            t["manual_keywords"].append({"query": q, "position": m.get("own_position") or 0,
                                         "impressions": 0, "source": "what-if"})
            have.add(q.lower())
        t["keyword_gaps"] = [g for g in t["keyword_gaps"] if wf._norm(g.get("query")) != q]
        t["keyword_gaps"].append(m)
        added += 1
    lstore["targets"][url] = t
    lstore["updated_at"] = datetime.now().isoformat(timespec="seconds")
    lt.save_store(lstore)
    return jsonify({"success": True, "added": added})


# ============================================================
# AGENTIC COMMERCE READINESS — catalog as machine-consumable commerce data
# ============================================================
# Read-only: pull the Magento catalog (full attributes), score each product's
# agent-readiness, reconcile against the storefront JSON-LD + product feed for
# a prioritized sample, run the canonical shopper queries, and surface gaps as
# Governor opportunities. Never writes; never invents a product fact.

_agentic_job = SharedJob("agentic_commerce", lambda: DATA_PATH / "jobs")
AGENTIC_MAX_SURFACE = int(os.environ.get("AGENTIC_MAX_SURFACE", "60"))
AGENTIC_CANONICAL_QUERIES = [
    "Find a personalized wooden train for a 4-year-old named Oliver under $70.",
    "Find a Montessori fine-motor toy for a 2-year-old that does not require batteries.",
    "I need a personalized gift for a preschooler that can arrive before October 15.",
    "Show me educational toys for letter recognition for a 3-year-old.",
    "Find a durable classroom activity for fine-motor development.",
]


def _agentic_demand_by_slug():
    """{url_slug: {impressions, revenue}} from the latest evaluation, to
    prioritize which products' gaps matter commercially."""
    out = {}
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            for r in json.load(f).get("results", []):
                slug = re.sub(r"\.html?$", "", (r.get("url", "").rstrip("/").rsplit("/", 1)[-1]))
                if slug:
                    out[slug] = {"impressions": r.get("gsc_impressions", 0) or 0,
                                 "revenue": r.get("ga4_revenue", 0) or 0}
    except Exception:
        pass
    return out


def _agentic_schema_surface(html):
    """Extract Product JSON-LD fields as the storefront/schema surface."""
    out = {}
    for m in re.finditer(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>',
                         html or "", re.S | re.I):
        try:
            data = json.loads(m.group(1).strip())
        except Exception:
            continue
        nodes = data if isinstance(data, list) else \
            (data.get("@graph") if isinstance(data, dict) and "@graph" in data else [data])
        for node in nodes:
            if not isinstance(node, dict):
                continue
            t = node.get("@type", "")
            if not (t == "Product" or (isinstance(t, list) and "Product" in t)):
                continue
            out["has_product"] = True
            out["name"] = node.get("name")
            br = node.get("brand")
            out["brand"] = br.get("name") if isinstance(br, dict) else br
            out["gtin"] = node.get("gtin13") or node.get("gtin12") or node.get("gtin")
            img = node.get("image")
            out["image"] = (img[0] if isinstance(img, list) and img else img)
            offers = node.get("offers") or {}
            if isinstance(offers, list):
                offers = offers[0] if offers else {}
            if isinstance(offers, dict):
                out["price"] = offers.get("price")
                out["availability"] = offers.get("availability")
    return out


def _agentic_feed():
    import html as html_lib
    """{sku|slug: {price, availability, gtin, brand, title, …}} from the Google
    product feed, if AGENTIC_FEED_URL (or config data_sources.product_feed.url)
    is set. Empty when no feed source is configured."""
    url = os.environ.get("AGENTIC_FEED_URL") or \
        ((load_config().get("data_sources", {}) or {}).get("product_feed", {}) or {}).get("url", "")
    if not url:
        return {}, False
    import httpx
    import xml.etree.ElementTree as ET
    ns = lambda t: t.split("}")[-1]  # noqa: E731
    feed = {}
    try:
        r = httpx.get(url, timeout=60, follow_redirects=True, headers={"User-Agent": _AUDIT_UA})
        root = ET.fromstring(r.content)
    except Exception:
        return {}, False
    for item in root.iter():
        if ns(item.tag) != "item":
            continue
        d = {}
        for ch in item:
            tag = ns(ch.tag)
            if tag in ("id", "price", "sale_price", "sale_price_effective_date", "availability", "gtin", "brand",
                       "title", "image_link", "link", "product_type", "mpn"):
                d[tag] = (ch.text or "").strip()
        sku = d.get("id", "")
        slug = re.sub(r"\.html?$", "", (d.get("link", "").rstrip("/").rsplit("/", 1)[-1])) if d.get("link") else ""
        # normalize price like "1,299.00 USD" -> 1299.0 (commas stripped: review Dec 26 2026)
        def _num(v):
            mnum = re.search(r"[\d.]+", (v or "").replace(",", ""))
            return float(mnum.group()) if mnum else None
        if d.get("price"):
            d["price"] = _num(d["price"]) if _num(d["price"]) is not None else d["price"]
        sp = _num(d.get("sale_price"))
        if sp is not None and isinstance(d.get("price"), float) and 0 < sp < d["price"]:
            rng = (d.get("sale_price_effective_date") or "").split("/")
            from zoneinfo import ZoneInfo
            today_ = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
            active = len(rng) != 2 or (rng[0][:10] <= today_ <= rng[1][:10])
            if active:                   # what Google shows as the price while the sale runs
                d["price"] = sp
        rec = {"price": d.get("price"), "availability": d.get("availability"),
               "gtin": d.get("gtin"), "brand": d.get("brand"),
               "name": html_lib.unescape(d.get("title") or "") or None,   # feed sends &#039; for an apostrophe
               "image": d.get("image_link")}
        if sku:
            feed[sku] = rec
        if slug:
            feed.setdefault("slug:" + slug, rec)
    return feed, True


def _agentic_run_job():
    from src.analysis import agentic_commerce as acx
    from src.data_sources.magento_client import MagentoClient
    from src.crawlers.simple_crawler import SimpleCrawler
    try:
        mc = MagentoClient()
        if not mc.configured:
            _agentic_job["note"] = "Magento isn't connected — can't read the catalog."
            return
        base = _audit_site_base()
        _agentic_job["phase"] = "reading Magento attributes"
        attr_meta = mc.product_attributes_meta()
        media_base = mc.media_base_url()
        demand = _agentic_demand_by_slug()
        feed, feed_available = _agentic_feed()

        _agentic_job["phase"] = "reading products"
        records, n = [], 0
        for p in mc.iter_all_products(page_size=100):
            rec = acx.build_record(p, attr_meta, media_base=media_base, base_url=base)
            rec["demand"] = demand.get(rec.get("url_key", ""), {})
            records.append(rec)
            n += 1
            if n % 100 == 0:
                _agentic_job["phase"] = f"read {n} products"
        # This store's product list carries no stock (Dec 26 2026: every product read 'no availability signal'):
        # read it the way Stock Update does. Unknown stays None (reported), never a made-up value.
        _agentic_job["phase"] = "reading stock"
        try:
            stock = mc.get_stock([r["sku"] for r in records if r.get("in_stock") is None])
            for r in records:
                st_ = stock.get(r["sku"]) or {}
                if r.get("in_stock") is None and st_.get("in_stock") is not None:
                    r.update(in_stock=bool(st_["in_stock"]), qty=st_.get("qty"))
        except Exception as e:
            print(f"[Agentic] stock read failed, availability stays unknown: {e}")

        # Surface reconciliation for the top-N by demand (bounded crawl).
        ranked = sorted(records, key=lambda r: -((r.get("demand") or {}).get("impressions", 0)))
        crawler = SimpleCrawler(request_delay=1.0, max_concurrent=2, timeout=15, user_agent=_AUDIT_UA)
        surfaced = 0
        for rec in ranked[:AGENTIC_MAX_SURFACE]:
            url = rec.get("canonical_url")
            if not url:
                continue
            _agentic_job["phase"] = f"reconciling surfaces {surfaced + 1}/{min(AGENTIC_MAX_SURFACE, len(ranked))}"
            schema = {}
            try:
                res = crawler.crawl_urls([url], show_progress=False)
                if res:
                    schema = _agentic_schema_surface(res[0].body_html or getattr(res[0], "above_fold_html", "") or "")
            except Exception:
                schema = {}
            fd = feed.get(rec["sku"]) or feed.get("slug:" + rec.get("url_key", ""))
            rec["surfaces"] = {"schema": schema, "feed": fd}
            rec["consistency"] = acx.consistency_audit(rec, storefront=None, schema=schema, feed=fd)
            surfaced += 1

        # Score every record (surface component only where reconciled).
        for rec in records:
            sc = acx.readiness_score(rec, consistency=rec.get("consistency"),
                                     schema=(rec.get("surfaces") or {}).get("schema"),
                                     feed=(rec.get("surfaces") or {}).get("feed"))
            rec["score"] = sc["score"]
            rec["hard_fails"] = sc["hard_fails"]
            rec["components"] = sc["components"]

        # Opportunities (ranked by measured priority).
        # Real cross-surface conflicts stay one row each; missing attributes become one summary line per field.
        opps = []
        for rec in records:
            opps += [o for o in acx.opportunities(rec, consistency=rec.get("consistency"), demand=rec.get("demand"))
                     if o.get("type") == "surface_conflict"]
        missing_summary = acx.missing_summary(records)
        for o in opps:
            o["priority"] = acx.priority(o)
        opps.sort(key=lambda o: -o["priority"])

        # Canonical agent queries against the whole catalog.
        queries = []
        for q in AGENTIC_CANONICAL_QUERIES:
            cons = acx.parse_agent_query(q)
            queries.append({"query": q, **acx.resolve_query(cons, records)})

        crit = sum(1 for r in records if r.get("missing_critical"))
        hard = sum(1 for r in records if r.get("hard_fails"))
        avg = round(sum(r.get("score", 0) for r in records) / max(1, len(records)))
        resolvable_q = sum(1 for q in queries if not q["unknown"])
        result = {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "feed_available": feed_available,
            "totals": {"products": len(records), "surfaced": surfaced,
                       "with_missing_critical": crit, "hard_fails": hard,
                       "avg_score": avg, "opportunities": len(opps),
                       "queries_fully_resolvable": resolvable_q,
                       "queries_total": len(queries)},
            "products": [_agentic_product_row(r) for r in ranked],
            "opportunities": opps[:300],
            "missing_summary": missing_summary,
            "queries": queries,
        }
        (DATA_PATH / "agentic_commerce.json").write_text(json.dumps(result, indent=2, default=str))
        _agentic_job["note"] = (f"{len(records)} products · avg readiness {avg}/100 · "
                                f"{crit} missing agent-critical data · {len(opps)} opportunities.")
    except Exception as e:
        import traceback
        traceback.print_exc()
        _agentic_job["note"] = f"Audit failed: {e}"
    finally:
        _agentic_job["running"] = False
        _agentic_job["phase"] = ""


def _agentic_product_row(r):
    return {"sku": r["sku"], "name": r["name"], "url": r.get("canonical_url"),
            "score": r.get("score"), "price": r.get("price"),
            "in_stock": r.get("in_stock"), "missing_critical": r.get("missing_critical", []),
            "conflicts": len(r.get("consistency") or []),
            "hard_fails": r.get("hard_fails", []),
            "demand": r.get("demand", {}), "surfaced": bool(r.get("surfaces"))}


@app.route("/agentic-commerce")
def agentic_commerce_page():
    return render_template("agentic_commerce.html")


@app.route("/api/agentic-commerce")
def api_agentic_commerce():
    try:
        result = json.loads((DATA_PATH / "agentic_commerce.json").read_text())
    except Exception:
        result = None
    return jsonify({"result": result, "job": _agentic_job})


@app.route("/api/agentic-commerce/run", methods=["POST"])
def api_agentic_commerce_run():
    if _agentic_job["running"]:
        return jsonify({"error": "An audit is already running."}), 400
    _agentic_job.update({"running": True, "phase": "starting…", "note": ""})
    threading.Thread(target=_agentic_run_job, daemon=True).start()
    return jsonify({"success": True})


@app.route("/api/agentic-commerce/query", methods=["POST"])
def api_agentic_commerce_query():
    """Ad-hoc agent-query resolvability test against the last audit's records."""
    from src.analysis import agentic_commerce as acx
    q = (request.get_json(silent=True) or {}).get("query", "")
    if not q:
        return jsonify({"error": "query required"}), 400
    try:
        result = json.loads((DATA_PATH / "agentic_commerce.json").read_text())
    except Exception:
        return jsonify({"error": "Run the audit first to build product records."}), 400
    # The dashboard stores compact rows; re-resolve needs full records, so this
    # ad-hoc console re-parses and matches against the stored product rows'
    # known fields is limited — point the user at canonical results for now.
    cons = acx.parse_agent_query(q)
    return jsonify({"query": q, "constraints": {k: v for k, v in cons.items() if k != "raw"},
                    "note": "Full resolution runs on the catalog during an audit; "
                            "this shows the parsed constraints."})


# ============================================================
# PLUMBING AUDIT — read-only technical-SEO / crawl-waste audit
# ============================================================
# Phase 1: indexation waste, canonicals, internal linking. READ-ONLY — it
# crawls the live site politely (BFS from the homepage, ~1 req/s, capped),
# reads GSC + sitemap + robots, and produces a findings report. It NEVER writes
# to Magento and never applies a fix.

_audit_job = SharedJob("plumbing_audit", lambda: DATA_PATH / "jobs")
AUDIT_MAX_URLS = int(os.environ.get("AUDIT_MAX_URLS", "1200"))
AUDIT_MAX_DEPTH = int(os.environ.get("AUDIT_MAX_DEPTH", "6"))
AUDIT_EXTRA_URLS = int(os.environ.get("AUDIT_EXTRA_URLS", "400"))
_AUDIT_UA = ("Mozilla/5.0 (compatible; AlphabetTrains-PlumbingAudit/1.0; "
             "read-only first-party site audit)")


def _audit_site_base():
    cfg = load_config()
    dom = (cfg.get("business_context", {}) or {}).get("domain") or ""
    if not dom:
        prop = cfg.get("data_sources", {}).get("gsc", {}).get("property_url", "")
        dom = prop.replace("sc-domain:", "")
    dom = (dom or "alphabet-trains.com").replace("https://", "").replace("http://", "").strip("/")
    return "https://" + dom


def _audit_gsc_pages():
    try:
        from src.data_sources.gsc_client import GSCClient
        cfg = load_config().get("data_sources", {}).get("gsc", {})
        gsc = GSCClient(site_url=cfg.get("property_url", ""),
                        credentials_path=cfg.get("credentials_path"))
        data = gsc.get_page_data(days=90) or {}
        return [{"url": u, "clicks": d.get("clicks", 0),
                 "impressions": d.get("impressions", 0),
                 "position": d.get("position", 0)} for u, d in data.items()]
    except Exception:
        return []


def _audit_fetch_sitemaps(base):
    """Return {url: asset_type|None} from the sitemap(s) named in robots.txt
    (or /sitemap.xml), following sitemap-index files."""
    import httpx
    import xml.etree.ElementTree as ET
    ns = lambda t: t.split("}")[-1]  # noqa: E731
    def _type(u):
        l = u.lower()
        return ("product" if "product" in l else "category" if "categor" in l
                else "blog" if "blog" in l else "page" if ("page" in l or "cms" in l)
                else None)
    seeds = []
    try:
        r = httpx.get(base + "/robots.txt", timeout=15, follow_redirects=True,
                      headers={"User-Agent": _AUDIT_UA})
        seeds = [ln.split(":", 1)[1].strip() for ln in r.text.splitlines()
                 if ln.lower().startswith("sitemap:")]
    except Exception:
        pass
    if not seeds:
        seeds = [base + "/sitemap.xml"]
    out = {}
    def _walk(u, depth=0):
        if depth > 3:
            return
        try:
            r = httpx.get(u, timeout=20, follow_redirects=True,
                          headers={"User-Agent": _AUDIT_UA})
            if r.status_code != 200:
                return
            root = ET.fromstring(r.content)
        except Exception:
            return
        if ns(root.tag) == "sitemapindex":
            for sm in root:
                for ch in sm:
                    if ns(ch.tag) == "loc" and ch.text:
                        _walk(ch.text.strip(), depth + 1)
        else:
            typ = _type(u)
            for url_el in root:
                for ch in url_el:
                    if ns(ch.tag) == "loc" and ch.text:
                        out[ch.text.strip()] = typ
                        break
    for s in seeds:
        _walk(s)
    return out


def _audit_type(url, sitemap_types):
    from src.analysis import plumbing_audit as pa
    t = sitemap_types.get(url)
    if t:
        return t
    low = url.lower()
    if "/blog/" in low:
        return "blog"
    if pa.is_system_url(url) or pa.is_parameter_url(url):
        return "system"
    if low.rstrip("/").endswith(".html"):
        return "product"
    return "other"


def _plumbing_audit_job():
    from src.crawlers.simple_crawler import SimpleCrawler
    from src.analysis import plumbing_audit as pa
    from urllib.parse import urlparse
    try:
        base = _audit_site_base()
        base_host = urlparse(base).netloc.replace("www.", "")
        _audit_job["phase"] = "reading GSC + sitemap + robots"
        gsc_pages = _audit_gsc_pages()
        sitemap = _audit_fetch_sitemaps(base)
        sm_norm = {pa._norm(u) for u in sitemap}
        robots = _robots_disallow_rules()

        crawler = SimpleCrawler(request_delay=1.0, max_concurrent=2, timeout=15,
                                user_agent=_AUDIT_UA)
        seen, depth, rows = set(), {pa._norm(base + "/"): 0}, []

        def _row(res, d):
            u = res.url
            return {"url": u, "status": res.status_code,
                    "canonical": res.canonical_url or "",
                    "robots": "" if getattr(res, "indexable", True) else "noindex",
                    "depth": d, "title": res.title or "",
                    "asset_type": _audit_type(u, sitemap),
                    "in_sitemap": pa._norm(u) in sm_norm,
                    "final_url": getattr(res, "final_url", None) or "",
                    "out_of_stock": getattr(res, "out_of_stock", None),
                    "outlinks": [ol.get("target_url", "") for ol in (res.internal_outlinks or [])]}

        frontier, d = [base + "/"], 0
        while frontier and len(seen) < AUDIT_MAX_URLS and d <= AUDIT_MAX_DEPTH:
            batch = [u for u in frontier if pa._norm(u) not in seen][:AUDIT_MAX_URLS - len(seen)]
            for u in batch:
                seen.add(pa._norm(u))
            _audit_job["phase"] = f"crawling depth {d} ({len(seen)} URLs)"
            nextf = []
            for res in crawler.crawl_urls(batch, show_progress=False):
                nd = depth.get(pa._norm(res.url), d)
                rows.append(_row(res, nd))
                for ol in (res.internal_outlinks or []):
                    t = ol.get("target_url", "") or ""
                    if not t.startswith("http"):
                        continue
                    if urlparse(t).netloc.replace("www.", "") != base_host:
                        continue
                    if any(a in t for a in pa.ACTION_PATTERNS):
                        continue
                    n = pa._norm(t)
                    if n in seen:
                        continue
                    depth.setdefault(n, nd + 1)
                    nextf.append(t)
            frontier, d = nextf, d + 1

        # Also crawl sitemap URLs not reached by the BFS (for sitemap/canonical checks).
        extra = [u for u in sitemap if pa._norm(u) not in seen][:AUDIT_MAX_URLS - len(seen)]
        if extra:
            _audit_job["phase"] = f"crawling {len(extra)} sitemap URLs"
            for res in crawler.crawl_urls(extra, show_progress=False):
                seen.add(pa._norm(res.url))
                rows.append(_row(res, None))

        # Dec 26 2026: judge URLs by their own tags, so fetch the ones the depth crawl skipped: parameter URLs
        # (the crawl dedups ignoring '?...') and pages with impressions that are not in the sitemap.
        have = {pa._nq(r["url"]) for r in rows}
        linked = [t for r in rows for t in r.get("outlinks", [])]
        param_todo = [u for u in dict.fromkeys(linked + [g["url"] for g in gsc_pages])
                      if u.startswith("http") and pa.is_parameter_url(u) and pa._nq(u) not in have
                      and not any(a in u for a in pa.ACTION_PATTERNS)
                      and not pa.robots_blocked(u, robots)][:AUDIT_EXTRA_URLS]
        gap_todo = [g["url"] for g in sorted(gsc_pages, key=lambda g: -(g.get("impressions") or 0))
                    if (g.get("impressions") or 0) > 0 and pa._norm(g["url"]) not in sm_norm
                    and not pa.is_parameter_url(g["url"]) and not pa.is_system_url(g["url"])
                    and pa._nq(g["url"]) not in have][:AUDIT_EXTRA_URLS]
        for label, todo in (("filter/parameter URLs", param_todo), ("pages missing from the sitemap", gap_todo)):
            if todo:
                _audit_job["phase"] = f"checking {len(todo)} {label}"
                for res in crawler.crawl_urls(todo, show_progress=False):
                    rows.append(_row(res, None))
                    have.add(pa._nq(res.url))

        # Inlink counts from crawled outlinks.
        from collections import defaultdict
        inl = defaultdict(set)
        for r in rows:
            for t in r.get("outlinks", []):
                if t:
                    inl[pa._norm(t)].add(pa._norm(r["url"]))
        for r in rows:
            r["inlinks"] = len(inl.get(pa._norm(r["url"]), ()))

        # Blog posts with no product/category outlink.
        blog_nolink = [r["url"] for r in rows if r.get("asset_type") == "blog"
                       and not any(x in r["url"].lower() for x in ("/blog/author/", "/blog/tag/", "/blog/category/"))
                       and r["url"].rstrip("/").lower().split("/")[-1] != "blog"
                       and not any(_audit_type(t, sitemap) in ("product", "category")
                                   for t in r.get("outlinks", []))]

        _audit_job["phase"] = "GSC URL inspection sample"
        inspections = _audit_inspect_sample(gsc_pages, rows)

        result = pa.run_audit(crawl_rows=rows, gsc_pages=gsc_pages,
                              sitemap_urls=set(sitemap), robots_disallow=robots,
                              inspections=inspections, blog_no_commercial=blog_nolink[:50])
        result.update({"crawled": len(rows), "gsc_pages": len(gsc_pages),
                       "sitemap_urls": len(sitemap), "inspected": len(inspections),
                       "generated_at": datetime.now().isoformat(timespec="seconds")})
        _audit_save(result, rows, gsc_pages, inspections)
        _audit_job["note"] = (f"Done: {result['counts']['findings']} findings; "
                              f"{result['junk']['open']} of {result['junk']['total']} URLs open to indexing "
                              f"that probably should not be.")
    except Exception as e:
        import traceback
        traceback.print_exc()
        _audit_job["note"] = f"Audit failed: {e}"
    finally:
        _audit_job["running"] = False
        _audit_job["phase"] = ""


def _audit_inspect_sample(gsc_pages, rows, limit=40):
    """Inspect a prioritized sample via GSC URL Inspection: top-impression pages
    plus a few suspicious parameter URLs. Pulls google-vs-user canonical from
    the raw result."""
    from src.analysis import plumbing_audit as pa
    try:
        from src.data_sources.gsc_client import GSCClient
        cfg = load_config().get("data_sources", {}).get("gsc", {})
        gsc = GSCClient(site_url=cfg.get("property_url", ""),
                        credentials_path=cfg.get("credentials_path"))
    except Exception:
        return {}
    cand = [g["url"] for g in sorted(gsc_pages, key=lambda g: -(g.get("impressions") or 0))[:28]]
    cand += [r["url"] for r in rows if pa.is_parameter_url(r["url"])][:12]
    out, seen = {}, set()
    for u in cand:
        if u in seen or len(out) >= limit:
            continue
        seen.add(u)
        try:
            ins = gsc.inspect_url(u)
        except Exception:
            continue
        if ins.get("error"):
            continue
        idx = ((ins.get("raw") or {}).get("inspectionResult") or {}).get("indexStatusResult") or {}
        out[u] = {"coverage": ins.get("coverage_state"),
                  "google_canonical": idx.get("googleCanonical"),
                  "user_canonical": idx.get("userCanonical"),
                  "robots_state": ins.get("robotstxt_state")}
        time.sleep(0.2)
    return out


def _audit_save(result, rows, gsc_pages, inspections):
    import csv as _csv
    (DATA_PATH / "plumbing_audit.json").write_text(json.dumps(result, indent=2))
    with open(DATA_PATH / "plumbing_crawl.csv", "w", newline="") as f:
        w = _csv.writer(f)
        w.writerow(["url", "status", "final_url", "canonical", "robots", "out_of_stock", "depth", "inlinks",
                    "asset_type", "in_sitemap", "title"])
        for r in rows:
            w.writerow([r["url"], r.get("status"), r.get("final_url"), r.get("canonical"), r.get("robots"),
                        r.get("out_of_stock"), r.get("depth"), r.get("inlinks"), r.get("asset_type"),
                        r.get("in_sitemap"), r.get("title")])
    with open(DATA_PATH / "plumbing_gsc.csv", "w", newline="") as f:
        w = _csv.writer(f)
        w.writerow(["url", "clicks", "impressions", "position"])
        for g in gsc_pages:
            w.writerow([g["url"], g["clicks"], g["impressions"], g["position"]])
    with open(DATA_PATH / "plumbing_inspections.csv", "w", newline="") as f:
        w = _csv.writer(f)
        w.writerow(["url", "coverage", "google_canonical", "user_canonical", "robots_state"])
        for u, i in inspections.items():
            w.writerow([u, i.get("coverage"), i.get("google_canonical"),
                        i.get("user_canonical"), i.get("robots_state")])


@app.route("/plumbing-audit")
def plumbing_audit_page():
    return render_template("plumbing_audit.html")


@app.route("/api/plumbing-audit")
def api_plumbing_audit():
    try:
        result = json.loads((DATA_PATH / "plumbing_audit.json").read_text())
    except Exception:
        result = None
    return jsonify({"result": result, "job": _audit_job})


@app.route("/api/plumbing-audit/run", methods=["POST"])
def api_plumbing_audit_run():
    if _audit_job["running"]:
        return jsonify({"error": "An audit is already running."}), 400
    _audit_job.update({"running": True, "phase": "starting…", "note": ""})
    threading.Thread(target=_plumbing_audit_job, daemon=True).start()
    return jsonify({"success": True})


@app.route("/api/plumbing-audit/csv/<which>")
def api_plumbing_audit_csv(which):
    fname = {"crawl": "plumbing_crawl.csv", "gsc": "plumbing_gsc.csv",
             "inspections": "plumbing_inspections.csv"}.get(which)
    if not fname or not (DATA_PATH / fname).exists():
        return jsonify({"error": "not found"}), 404
    from flask import send_file
    return send_file(DATA_PATH / fname, as_attachment=True, download_name=fname)


# ============================================================
# DUPLICATION — near-duplicate / thin-variation page detector
# ============================================================
# Uses n-gram passage shingling (the correct near-dup method), on FULL live
# page content (nav/header/footer stripped) — not a stored preview. Finds
# clusters of templated pages and recommends which to keep vs consolidate.

_dup_job = SharedJob("duplicates", lambda: DATA_PATH / "jobs")
DUP_MAX_PAGES = int(os.environ.get("DUP_MAX_PAGES", "400"))
DUP_MIN_IMPRESSIONS = int(os.environ.get("DUP_MIN_IMPRESSIONS", "0"))


def _dup_scan_job():
    from src.analysis import duplication as dup
    from src.analysis.institutional_crawl import fetch as polite_fetch
    from src.analysis.growth_playbook import _is_system_page
    try:
        with open(DATA_PATH / "latest_evaluation.json") as f:
            results = json.load(f).get("results", [])
        # Content pages only (product/category/blog), crawled, over the demand
        # floor, worst-ranking-demand first, capped — keeps the fetch bounded.
        cand = [r for r in results
                if (r.get("asset_type") or "") in ("product", "category", "blog")
                and (r.get("page_metadata", {}) or {}).get("has_crawl_data")
                and not _is_system_page(r.get("url", ""))
                and (r.get("gsc_impressions", 0) or 0) >= DUP_MIN_IMPRESSIONS]
        cand.sort(key=lambda r: -(r.get("gsc_impressions", 0) or 0))
        cand = cand[:DUP_MAX_PAGES]
        pages, fetched, skipped_redirects = [], 0, []
        for i, r in enumerate(cand):
            _dup_job["phase"] = f"fetching {i+1}/{len(cand)}: {r['url'].rsplit('/',1)[-1][:36]}"
            html = polite_fetch(r["url"], timeout=25)
            if not html:
                continue
            canon = dup.canonical_path(html)
            if canon and canon != dup._path(r["url"]):
                skipped_redirects.append({"url": r["url"], "is": canon})
                continue           # redirects/canonicalises to another page: it IS that page, not a copy
            words = dup.page_words(html)
            if len(words) < dup.MIN_WORDS:
                continue
            sh = dup.shingles(words)
            if not sh:
                continue
            pages.append({
                "url": r["url"], "shingles": sh, "asset_type": r.get("asset_type") or "",
                "impressions": r.get("gsc_impressions", 0) or 0,
                "title": (r.get("page_metadata", {}) or {}).get("title", ""),
            })
            fetched += 1
        _dup_job["phase"] = "finding duplicate clusters…"
        store = dup.load_store()
        thr = float(store.get("settings", {}).get("threshold", dup.DUP_THRESHOLD))
        clusters = dup.find_clusters(pages, threshold=thr)
        store["clusters"] = clusters
        store["redirected"] = skipped_redirects[:200]
        dup.run_report(store, len(cand), fetched, len(clusters))
        dup.save_store(store)
        _dup_job["note"] = (f"Scanned {fetched} pages → {len(clusters)} "
                            "duplicate cluster(s) found.")
        if clusters:
            _save_notification({
                "type": "duplication", "severity": "info",
                "message": f"Duplication scan: {len(clusters)} cluster(s) of "
                           "templated pages found — see the Duplication page."})
    except Exception as e:
        _dup_job["note"] = f"Scan failed: {e}"
    finally:
        _dup_job["running"] = False
        _dup_job["phase"] = ""


@app.route("/duplication")
def duplication_page():
    return render_template("duplication.html")


@app.route("/api/duplication")
def api_duplication():
    from src.analysis import duplication as dup
    store = dup.load_store()
    return jsonify({
        "clusters": store.get("clusters", []),
        "last_scan": store.get("last_scan"),
        "threshold": store.get("settings", {}).get("threshold", dup.DUP_THRESHOLD),
        "shingle_n": dup.SHINGLE_N,
        "job": _dup_job,
    })


@app.route("/api/duplication/scan", methods=["POST"])
def api_duplication_scan():
    if _dup_job["running"]:
        return jsonify({"error": "A scan is already running."}), 400
    _dup_job.update({"running": True, "phase": "starting…", "note": ""})
    threading.Thread(target=_dup_scan_job, daemon=True).start()
    return jsonify({"success": True})


@app.route("/api/duplication/threshold", methods=["POST"])
def api_duplication_threshold():
    from src.analysis import duplication as dup
    store = dup.load_store()
    try:
        thr = float((request.json or {}).get("threshold"))
    except (TypeError, ValueError):
        return jsonify({"error": "Bad threshold."}), 400
    store.setdefault("settings", {})["threshold"] = max(3.0, min(90.0, thr))
    dup.save_store(store)
    return jsonify({"success": True, "threshold": store["settings"]["threshold"]})


# ============================================================
# AUTOPILOT (Dec 23 2026, Frank): SEO / AI-search work done by Governor itself, no approval.
# Never prices, stock, product status, ads or customer email. See src/analysis/autopilot.py.
# ============================================================

def _ap_internal(method, url, payload=None):
    with app.test_client() as c:
        r = c.open(url, method=method, json=payload, headers={"X-Internal-Token": _INTERNAL_TOKEN})
        try:
            return r.get_json() or {}
        except Exception:
            return {"error": f"HTTP {r.status_code}"}


def _ap_script(name, timeout=3600):
    import subprocess
    import sys as _sys
    root = Path(__file__).parent.parent
    r = subprocess.run([_sys.executable, str(root / "scripts" / name)], cwd=str(root),
                       capture_output=True, text=True, timeout=timeout)
    tail = (r.stdout or r.stderr or "").strip().splitlines()[-1:] or [""]
    return r.returncode == 0, tail[0][:200]


def _ap_mark_change(page, auto_undo):
    """Tag the newest governor_changes entry for `page` as an autopilot change with its undo."""
    log = json.loads(_GOV_CHANGES.read_text()) if _GOV_CHANGES.exists() else []
    for e in reversed(log):
        if page in (e.get("pages") or []) and not e.get("auto"):
            e.update(auto=True, undo=auto_undo)
            break
    _GOV_CHANGES.write_text(json.dumps(log, indent=1))


_AP_LOCK = DATA_PATH / "autopilot.lock"


def _run_autopilot(today=None):
    """One autopilot pass, one at a time across all app workers (lock file). Dec 23 2026: three clicks on Run now
    had started three parallel runs, and nothing showed until the end."""
    import fcntl
    from src.analysis import autopilot as ap
    DATA_PATH.mkdir(parents=True, exist_ok=True)
    with open(_AP_LOCK, "w") as lf:
        try:
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return "busy"
        try:
            _ap_status("running", "starting")
            return _run_autopilot_locked(today)
        except Exception as e:
            st = ap.load_state()
            ap.log(st, "autopilot", f"Run stopped by an error: {e}", False)
            ap.save_state(st)
        finally:
            _ap_status("idle", "")


def _ap_running():
    """True only while a run really holds the lock (a status file left by a restart doesn't count)."""
    import fcntl
    try:
        with open(_AP_LOCK, "a") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(lf, fcntl.LOCK_UN)
            return False
    except OSError:
        return True


def _ap_status(state, phase):
    try:
        (DATA_PATH / "autopilot_status.json").write_text(json.dumps(
            {"state": state, "phase": phase, "at": datetime.now().isoformat(timespec="seconds")}))
    except Exception:
        pass


def _run_autopilot_locked(today=None):
    """One daily autopilot pass. Safe to call any time: every worker has its own cap and due date."""
    from src.analysis import autopilot as ap
    from src.analysis import seo_loop as sl
    from src.analysis.learning import factors as _factors
    from datetime import timedelta
    if os.environ.get("GOVERNOR_AUTOPILOT", "on").lower() in ("off", "0", "false", "no"):
        return
    st = ap.load_state()
    if not st.get("enabled", True):
        return
    today = today or datetime.now().date()
    W = st.setdefault("workers", {"titles": True, "content": True, "links": True})
    done = []

    # 1) REFRESH the data every decision rests on (runs as the web app's user, so no root-owned files).
    for key, script in (("scheduled_checks", "scheduled_checks.py"), ("money_report", "money_report.py"),
                        ("profit_view", "profit_view.py"), ("ads_tracking", "ads_tracking_check.py"),
                        ("merchant_qa", "merchant_qa_feed.py"), ("merchant_status", "merchant_status.py"),
                        ("bing", "bing_check.py"), ("ads_marginal", "ads_marginal.py"),
                        ("dashboard_positions", "dashboard_positions.py")):
        if ap.is_due(st, key, ap.REFRESH_EVERY[key], today):
            _ap_status("running", f"refreshing {script}")
            try:
                ok, tail = _ap_script(script, timeout=1800)
                ap.log(st, "refresh", f"{script}: {'ok' if ok else 'FAILED'} {tail}", ok)
            except Exception as e:
                ap.log(st, "refresh", f"{script} failed: {e}", False)
            st.setdefault("last_run", {})[key] = today.isoformat()
            ap.save_state(st)
    if ap.is_due(st, "product_demand", ap.REFRESH_EVERY["product_demand"], today):
        # The demand plan takes up to an hour: run it as its own process and let today's work use the current plan.
        import subprocess
        import sys as _sys
        root = Path(__file__).parent.parent
        with open(DATA_PATH / "product_demand_run.log", "w") as out:
            subprocess.Popen([_sys.executable, str(root / "scripts" / "product_demand.py")], cwd=str(root),
                             stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        st.setdefault("last_run", {})["product_demand"] = today.isoformat()
        ap.log(st, "refresh", "Demand plan rebuild started in the background (log: data/product_demand_run.log)")
        ap.save_state(st)
    if ap.is_due(st, "click_yield", ap.REFRESH_EVERY["click_yield"], today) and not _cy_job["running"]:
        _cy_job.update({"running": True, "phase": "autopilot", "note": ""})
        threading.Thread(target=_cy_refresh_job, args=(90,), daemon=True).start()
        st.setdefault("last_run", {})["click_yield"] = today.isoformat()
        ap.log(st, "refresh", "Click Yield refresh started")

    from src.analysis import institutional as _inst
    _old = any(x.get("status") == "drafted" and (x.get("draft") or {}).get("version") != ap.INST_DRAFT_VERSION
               for x in _inst.load_store()["prospects"])
    if _old or ap.is_due(st, "outreach", ap.REFRESH_EVERY["outreach"], today):
        _ap_status("running", "outreach drafts")
        try:
            _ap_outreach(st, today)
        except Exception as e:
            ap.log(st, "outreach", f"Outreach drafting failed: {e}", False)
        st.setdefault("last_run", {})["outreach"] = today.isoformat()
        ap.save_state(st)

    if ap.is_due(st, "report", ap.REFRESH_EVERY["report"], today):
        try:
            _ap_weekly_report(st, today)
        except Exception as e:
            ap.log(st, "report", f"Weekly report failed: {e}", False)
        st.setdefault("last_run", {})["report"] = today.isoformat()
        ap.save_state(st)

    if ap.is_due(st, "ai_visibility", ap.REFRESH_EVERY["ai_visibility"], today):
        # Weekly: ask the AI engines we have keys for the buyer questions; record whether we are named.
        _ap_status("running", "asking AI engines")
        try:
            vis = ai_visibility._load_data()
            have = {(p.get("text") or "").strip().lower() for p in vis.get("prompts", [])}
            for q in ap.AI_PROMPTS:
                if q.lower() not in have:
                    ai_visibility.add_prompt(q, engines=ai_visibility.get_available_engines() or None)
            ids = [p["id"] for p in ai_visibility._load_data().get("prompts", [])
                   if (p.get("text") or "").strip().lower() in {q.lower() for q in ap.AI_PROMPTS}]
            res = ai_visibility.run_visibility_check(ids)
            named = sum(1 for r in res if r.get("mentioned"))
            ap.log(st, "ai-search", f"Asked {len(ids)} buyer questions on {len({r.get('engine') for r in res})} AI engine(s): "
                   f"named in {named} of {len(res)} answers (details: Growth page, AI visibility)", True)
        except Exception as e:
            ap.log(st, "ai-search", f"AI visibility check failed: {e}", False)
        st.setdefault("last_run", {})["ai_visibility"] = today.isoformat()
        ap.save_state(st)

    changes = json.loads(_GOV_CHANGES.read_text()) if _GOV_CHANGES.exists() else []
    try:
        grades = json.loads((DATA_PATH / "seo_grades.json").read_text())
    except Exception:
        grades = {}

    # 2) LEARN: undo what the grades say did not work; pause kinds of change that keep failing.
    for c in ap.due_undos(changes, grades):
        res = _ap_internal("POST", c["undo"]["endpoint"], c["undo"].get("payload"))
        ok = bool(res.get("success"))
        c["undone"] = today.isoformat() if ok else None
        ap.log(st, "learn", f"Undid {c.get('change', '')[:80]} on {', '.join(c.get('pages') or [])}: graded DID NOT WORK"
               + ("" if ok else f" (undo failed: {res.get('error')})"), ok)
    _GOV_CHANGES.write_text(json.dumps(changes, indent=1))
    paused = ap.paused_kinds(_factors(), grades)
    if paused:
        ap.log(st, "learn", "Paused (evidence says they hurt here): " + ", ".join(sorted(paused)))

    loop = sl.load_state()
    recent = ap.recently_changed(changes, loop.get("experiments"), today)

    # 2b) SELF-FEEDING (Dec 25 2026): pages that failed twice are avoided; a worker failing 3 runs in a row alarms.
    from src.analysis import ap_report as rp
    avoided = rp.avoid_pages(changes, grades)
    new_avoid = sorted(set(avoided) - set(st.get("avoided") or {}))
    if new_avoid:
        ap.log(st, "learn", "Now avoiding (two changes graded DID NOT WORK): " + ", ".join(new_avoid))
    st["avoided"] = avoided
    recent |= set(avoided)
    alerted = st.setdefault("streak_alerted", {})
    for w in rp.fail_streaks(st.get("log")):
        last_fail = [e["at"] for e in st.get("log") or [] if e.get("worker") == w][-1]
        if alerted.get(w) != last_fail:
            alerted[w] = last_fail
            _save_notification({"type": "autopilot", "severity": "warning",
                                "message": f"Autopilot's '{w}' step failed {rp.FAIL_STREAK} runs in a row. Latest: "
                                           + [e["message"] for e in st["log"] if e.get("worker") == w][-1][:200]})

    # 3) TITLES: hand the title/meta work to the SEO Loop in auto mode (its own caps, verify and revert).
    lset = loop.setdefault("settings", {})
    want = bool(W.get("titles")) and "retitle" not in paused
    if lset.get("enabled") != want or (want and lset.get("mode") != "auto"):
        lset.update(enabled=want, mode="auto" if want else lset.get("mode", "shadow"))
        sl.save_state(loop)
        ap.log(st, "titles", f"SEO Loop {'on (auto)' if want else 'off'}")

    ap.save_state(st)
    _ap_status("running", "content")
    # 4) CONTENT: one category intro + FAQ a week, published only if it passed every check untouched.
    if W.get("content") and "intro_faq" not in paused and ap.is_due(st, "content", ap.CONTENT_EVERY_DAYS, today):
        st.setdefault("last_run", {})["content"] = today.isoformat()
        drafts = []
        for _try in range(4):   # a page that can't take content (CMS block) must not use up the week
            try:
                got = page_content_generate_next(limit=1)
            except Exception as e:
                got = [{"error": str(e)}]
            drafts += got
            if any(not d.get("error") for d in got) or not got:
                break
            for d in got:      # remember it so the next try (and next week) moves on
                if d.get("key"):
                    st.setdefault("content_skip", []).append(d["key"])
        for d in drafts:
            ok, why = ap.content_ok(d)
            if ok and ap._path(d.get("page")) in recent:
                ok, why = False, "page changed in the last 3 weeks"
            if not ok:
                ap.log(st, "content", f"Skipped {d.get('page') or d.get('key') or 'a page'}: {why}", False)
                continue
            res = _ap_internal("POST", "/api/page-content/approve", {"id": d["id"]})
            if res.get("success"):
                undo = {"endpoint": "/api/page-content/undo", "payload": {"id": d["id"]}}
                _ap_mark_change(d["page"], undo)
                ap.log(st, "content", f"Published intro + FAQ on {d['page']} ({d.get('search')})", True, undo)
                done.append(f"intro + FAQ on {d['page']}")
                recent.add(ap._path(d["page"]))
            else:
                ap.log(st, "content", f"Publishing {d['page']} failed: {res.get('error')}", False)

    ap.save_state(st)
    _ap_status("running", "links")
    # 5) LINKS: one category page a day gets links to its articles / sub-categories.
    if W.get("links") and "links" not in paused and ap.is_due(st, "links", 1, today):
        st.setdefault("last_run", {})["links"] = today.isoformat()
        try:
            plan = _ta_interlink_plan()
            plan = _subtract_applied_interlinks(plan) if plan.get("groups") else plan
        except Exception as e:
            plan = {"groups": []}
            ap.log(st, "links", f"Link plan failed: {e}", False)
        try:                         # ADR 0013: money pages first; a ranking failure keeps the normal order
            from src.analysis import money_links as _ml
            plan["groups"] = _ml.prioritize(plan.get("groups") or [], _weak_money_pages(), recent)
        except Exception as e:
            ap.log(st, "links", f"Money-page ordering skipped today: {e}", False)
        for _ in range(ap.LINK_PAGES_PER_DAY):
            job = ap.pick_link_job(plan.get("groups"), recent)
            if not job:
                break
            links = [{"url": l["target_url"], "target_url": l["target_url"], "anchor": l["anchor"]} for l in job["links"]]
            res = _ap_internal("POST", "/api/interlink/apply",
                               {"source_url": job["source_url"], "family": job.get("family", ""), "links": links})
            src = ap._path(job["source_url"])
            recent.add(src)
            if res.get("success") and not res.get("no_change"):
                undo = {"endpoint": "/api/interlink/revert", "payload": {"source_url": job["source_url"]}}
                log_ = json.loads(_GOV_CHANGES.read_text()) if _GOV_CHANGES.exists() else []
                log_.append({"id": f"G{len(log_) + 1}", "date": today.isoformat(),
                             "check": (today + timedelta(days=42)).isoformat(),
                             "pages": [ap._path(l["target_url"]) for l in job["links"]], "source_page": src,
                             "queries": [], "type": "links", "auto": True, "undo": undo,
                             "change": f"links from {src} -> " + ", ".join(ap._path(l["target_url"]) for l in job["links"])})
                _GOV_CHANGES.write_text(json.dumps(log_, indent=1))
                ap.log(st, "links", f"Added {res.get('added_count', len(links))} link(s) on {src}", True, undo)
                done.append(f"links on {src}")
            else:
                ap.log(st, "links", f"No links written on {src}: {res.get('error') or 'nothing new'}", False)
            plan["groups"] = [g for g in plan.get("groups", []) if ap._path(g.get("source_url")) != src]

    # 5b) HOT PRODUCTS (ADR 0012): 'Popular right now' line on their categories + blog paste jobs, weekly.
    if W.get("links") and "links" not in paused and ap.is_due(st, "popular_now", ap.REFRESH_EVERY["popular_now"], today):
        st.setdefault("last_run", {})["popular_now"] = today.isoformat()
        _ap_status("running", "popular right now")
        try:
            for msg in _ap_popular_now(st, today, recent):
                done.append(msg)
        except Exception as e:
            ap.log(st, "links", f"Popular-right-now step failed: {e}", False)
        ap.save_state(st)

    if W.get("links") and "links" not in paused and ap.is_due(st, "money_links", ap.REFRESH_EVERY["money_links"], today):
        st.setdefault("last_run", {})["money_links"] = today.isoformat()
        try:
            _ap_money_blog_jobs(st, today)
        except Exception as e:
            ap.log(st, "links", f"Money-page blog links step failed: {e}", False)
        ap.save_state(st)

    if W.get("titles") and "retitle" not in paused:
        _ap_status("running", "titles (SEO Loop)")
        before = {e.get("id"): e.get("status") for e in sl.load_state().get("experiments", [])}
        try:
            _process_seo_loop()
        except Exception as e:
            ap.log(st, "titles", f"SEO Loop failed: {e}", False)
        for e in sl.load_state().get("experiments", []):
            if e.get("status") != before.get(e.get("id")) and e.get("status") in ("applied", "proposed", "reverted", "kept"):
                ap.log(st, "titles", f"{e.get('status')}: {e.get('url')}", True)
                if e.get("status") == "applied":
                    done.append(f"new title on {e.get('url')}")

    st.setdefault("last_run", {})["autopilot"] = datetime.now().isoformat(timespec="minutes")
    ap.save_state(st)
    if done:
        _save_notification({"type": "autopilot", "severity": "info",
                            "message": "Governor autopilot today: " + "; ".join(done) + ". Undo any of it on the Autopilot page."})


@app.route("/autopilot")
def autopilot_page():
    return render_template("autopilot.html")


@app.route("/api/autopilot")
def api_autopilot():
    from src.analysis import autopilot as ap
    from src.analysis import seo_loop as sl
    st = ap.load_state()
    loop = sl.load_state()
    try:
        status = json.loads((DATA_PATH / "autopilot_status.json").read_text())
    except Exception:
        status = {"state": "idle"}
    if status.get("state") == "running" and not _ap_running():
        started = status.get("at") or ""
        try:
            fresh = (datetime.now() - datetime.fromisoformat(started)).total_seconds() < 120
        except ValueError:
            fresh = False
        if not fresh:              # left behind by a restart: nothing is running
            status = {"state": "idle"}
    return jsonify({"state": st, "status": status, "env_off": os.environ.get("GOVERNOR_AUTOPILOT", "on").lower() in ("off", "0", "false", "no"),
                    "loop": {"settings": loop.get("settings"),
                             "experiments": [{k: e.get(k) for k in ("id", "url", "status", "check_at", "applied_at")}
                                             for e in (loop.get("experiments") or [])[-20:]]}})


@app.route("/api/autopilot/settings", methods=["POST"])
def api_autopilot_settings():
    from src.analysis import autopilot as ap
    b = request.get_json(silent=True) or {}
    st = ap.load_state()
    if "enabled" in b:
        st["enabled"] = bool(b["enabled"])
    for k in ("titles", "content", "links"):
        if k in (b.get("workers") or {}):
            st.setdefault("workers", {})[k] = bool(b["workers"][k])
    ap.save_state(st)
    return jsonify({"success": True, "state": st})


@app.route("/api/autopilot/undo", methods=["POST"])
def api_autopilot_undo():
    b = request.get_json(silent=True) or {}
    u = b.get("undo") or {}
    if u.get("endpoint") not in ("/api/page-content/undo", "/api/interlink/revert", "/api/popular/undo"):
        return jsonify({"error": "Not an autopilot undo."}), 400
    res = _ap_internal("POST", u["endpoint"], u.get("payload"))
    if not res.get("success") and "nothing to revert" in (res.get("error") or "").lower():
        # Already gone from the live page (Dec 23 2026: the links were removed but the record stayed): record it.
        res = {"success": True, "note": "Already removed from the live page; recorded as undone."}
    if res.get("success"):
        log = json.loads(_GOV_CHANGES.read_text()) if _GOV_CHANGES.exists() else []
        for c in log:
            if c.get("undo") == u and not c.get("undone"):
                c["undone"] = datetime.now().date().isoformat()
        _GOV_CHANGES.write_text(json.dumps(log, indent=1))
    return jsonify(res)


@app.route("/api/autopilot/run", methods=["POST"])
def api_autopilot_run():
    if _ap_running():
        return jsonify({"error": "A run is already going. Watch the log; no need to click again."}), 400
    _ap_status("running", "starting")
    threading.Thread(target=_run_autopilot, daemon=True).start()
    return jsonify({"success": True})


def _data_health():
    from src.analysis import data_health as dh

    def _j(name):
        try:
            return json.loads((DATA_PATH / name).read_text())
        except (OSError, json.JSONDecodeError):
            return None
    facts = dh.facts_from_files(DATA_PATH)
    return dh.checks(facts, datetime.now().date()), facts


@app.route("/business")
def business_page():
    """Dashboard: one-page view of how the business is doing (Magento profit and orders, ad spend, positions,
    data health). Distinct from the older SEO posture page at /dashboard."""
    return render_template("business.html")


@app.route("/api/business")
def api_business():
    from src.analysis import dashboard as dash
    from src.analysis import watchdog as wd
    today = datetime.now().date()

    def _j(name, default):
        try:
            return json.loads((DATA_PATH / name).read_text())
        except (OSError, ValueError):
            return default
    am = _j("ads_marginal.json", {})
    weekly = am.get("weekly") or []
    out = {"built": am.get("built"), "has_weekly": bool(weekly),
           "tiles": dash.tiles(weekly, today) if weekly else None,
           "yoy": dash.yoy_weeks(weekly, today, 52) if weekly else [],
           "monthly": [{k: r.get(k) for k in ("month", "spend", "contribution", "profit_after_ads", "orders")}
                       for r in am.get("monthly") or []],
           "monthly_by_line": am.get("monthly_by_line") or {}, "errors": am.get("errors") or []}
    pos = _j("dashboard_positions.json", {})
    changes = _j("governor_changes.json", [])
    out["positions"] = {"built": pos.get("built"), "errors": pos.get("errors") or [],
                        "queries": [{**q, "changes": dash.changes_for(changes, q["query"], q.get("page"))}
                                    for q in pos.get("queries") or []]}
    tests = [t for t in _j("spend_tests.json", []) if (t.get("weekly") or {}).get("weeks")]
    out["spend_test"] = tests[-1] if tests else None
    health, _facts = _data_health()
    jobs = _watchdog_results()
    out["status"] = {"health_fail": [h["name"] for h in health if h.get("level") == "fail"],
                     "health_warn": [h["name"] for h in health if h.get("level") == "warn"],
                     "jobs_bad": [f"{p['job']} ({p['status']})" for p in wd.problems(jobs)],
                     "unread": sum(1 for n in _load_notifications() if not n.get("read"))}
    return jsonify(out)


@app.route("/api/data-health")
def api_data_health():
    health, facts = _data_health()
    return jsonify({"checks": health, "ads_tracking": facts.get("ads_tracking")})


@app.route("/api/profit-view")
def api_profit_view():
    from src.analysis import data_health as dh
    try:
        d = json.loads((DATA_PATH / "profit_view.json").read_text())
    except Exception:
        d = {"missing": True}
    health, facts = _data_health()
    d["health"] = health
    d["ads_tracking"] = facts.get("ads_tracking")
    try:
        am = json.loads((DATA_PATH / "ads_marginal.json").read_text())
        d["monthly"] = [{k: r.get(k) for k in ("month", "spend", "contribution", "profit_after_ads", "orders")}
                        for r in am.get("monthly") or []]
        d["monthly_built"] = am.get("built")
    except (OSError, ValueError):
        d["monthly"] = []
    if d.get("budget"):
        d["budget"] = dh.gate_budget(d["budget"], health)
    return jsonify(d)


@app.route("/api/decisions")
def api_decisions():
    """Step 4: ONE ranked list of what needs Frank, from every checked source. Dollars at stake first."""
    from src.analysis import cross_checks as cc
    pv_ = api_profit_view().get_json()
    items = []
    for c in (pv_.get("budget") or {}).get("campaigns") or []:
        a = c.get("action") or ""
        if a in ("hold",):
            continue
        items.append({"kind": "ads", "title": f"{c.get('campaign')}: {a}", "detail": c.get("why"), "page": "/money",
                      "dollars": round(0.2 * (c.get("cost") or 0)) if a.startswith(("raise", "cut")) else None,
                      "confidence": c.get("confidence"), "dollar_note": "monthly ad spend that would change"})
    for h in pv_.get("health") or []:
        if h["level"] == "fail":
            items.append({"kind": "data", "title": f"Data problem: {h['name']}", "detail": h["text"], "page": "/money"})
    try:
        mr_ = json.loads((DATA_PATH / "money_report.json").read_text())
        for x in mr_.get("awin") or []:
            if x.get("action") in ("APPROVE", "DECLINE"):
                items.append({"kind": "awin", "title": f"Awin: {x['action'].lower()} order {x.get('order')}",
                              "detail": f"{x.get('publisher', '')}, commission ${x.get('commission')}",
                              "dollars": float(x.get("commission") or 0) or None, "page": "/money",
                              "dollar_note": "commission"})
    except (OSError, ValueError, TypeError):
        pass
    for t in pv_.get("spend_tests") or []:
        if t.get("note") and t.get("status") == "planned":
            items.append({"kind": "test", "title": f"Spend test {t['campaign']}: budget not changed", "detail": t["note"],
                          "page": "/money"})
    try:
        from src.analysis import autopilot as ap
        from src.analysis import institutional as inst
        from src.analysis.link_prospects import load_link_prospects, load_statuses
        n = len(ap.outreach_ready(inst.load_store()["prospects"], (load_link_prospects() or {}).get("prospects", []),
                                  load_statuses()))
        if n:
            items.append({"kind": "outreach", "title": f"{n} outreach email(s) ready to send", "page": "/autopilot",
                          "detail": "Read, edit if you like, send from your email, then click Sent."})
    except Exception as e:
        items.append({"kind": "data", "title": "Outreach list unreadable", "detail": str(e)[:200], "page": "/autopilot"})
    try:
        flags = json.loads((DATA_PATH / "merchant_qa_stats.json").read_text()).get("maker_flags") or []
        if flags:
            items.append({"kind": "vendor", "title": f"{len(flags)} rug size(s) disagree with the maker's page",
                          "detail": "; ".join(flags[:3]), "page": "/autopilot"})
    except (OSError, ValueError):
        pass
    try:
        ms = json.loads((DATA_PATH / "merchant_status.json").read_text())
        if ms.get("disapproved"):
            items.append({"kind": "merchant", "title": f"Google refuses {len(ms['disapproved'])} product(s) in Merchant Center",
                          "detail": "; ".join(f"{p['title']}: {(p['issues'] or [''])[0]}" for p in ms["disapproved"][:3]),
                          "page": "/money"})
    except (OSError, ValueError):
        pass
    return jsonify({"decisions": cc.rank_decisions(items)})


@app.route("/api/spend-test/plan", methods=["POST"])
def api_spend_test_plan():
    """Step 6: plan a budget test. Governor never changes budgets: Frank sets the test budget in Google Ads on the
    start date and the weekly run confirms it from the Ads API."""
    from src.analysis import spend_test as stt
    b = request.get_json(silent=True) or {}
    pv_ = api_profit_view().get_json()
    row = next((c for c in (pv_.get("budget") or {}).get("campaigns") or [] if c.get("campaign") == b.get("campaign")), None)
    if not row or not row.get("budget"):
        return jsonify({"error": "Campaign or its daily budget not found in the latest profit view."}), 400
    from src.analysis import profit_view as _pv
    if not _pv.PARETO_LINE.get(row.get("line") or ""):
        return jsonify({"error": "This campaign sells several product lines, so Governor cannot measure its orders "
                                 "and profit separately; a test here would only measure the ad spend. Not offered."}), 400
    try:
        pct = float(b.get("change_pct", 30))
    except (TypeError, ValueError):
        return jsonify({"error": "change_pct must be a number"}), 400
    if not -50 <= pct <= 100 or pct == 0:
        return jsonify({"error": "Choose a change between -50% and +100%."}), 400
    path = DATA_PATH / "spend_tests.json"
    try:
        tests = json.loads(path.read_text())
    except (OSError, ValueError):
        tests = []
    if any(t["campaign"] == row["campaign"] and t.get("status") in ("planned", "running") for t in tests):
        return jsonify({"error": "This campaign already has a planned or running test."}), 400
    t = stt.plan(row["campaign"], row.get("line"), row["budget"], pct, datetime.now().date())
    tests.append(t)
    path.write_text(json.dumps(tests, indent=1))
    return jsonify({"success": True, "test": t})


@app.route("/api/spend-test/cancel", methods=["POST"])
def api_spend_test_cancel():
    b = request.get_json(silent=True) or {}
    path = DATA_PATH / "spend_tests.json"
    try:
        tests = json.loads(path.read_text())
    except (OSError, ValueError):
        tests = []
    hit = False
    for t in tests:
        if t["campaign"] == b.get("campaign") and t.get("status") in ("planned", "running"):
            t["status"], hit = "cancelled", True
    path.write_text(json.dumps(tests, indent=1))
    return jsonify({"success": hit} if hit else {"error": "No open test for that campaign."})


@app.route("/api/profit-view/build", methods=["POST"])
def api_profit_view_build():
    def _job():
        try:
            _ap_script("profit_view.py", timeout=3600)
        except Exception as e:
            print(f"[ProfitView] {e}")
    threading.Thread(target=_job, daemon=True).start()
    return jsonify({"success": True})


@app.route("/feeds/merchant_qa.tsv")
def feed_merchant_qa():
    """Merchant Center supplemental feed (question_and_answer, popularity_rank). Public product facts only; Merchant
    Center fetches it on its schedule."""
    from flask import Response
    f = DATA_PATH / "feeds" / "merchant_qa.tsv"
    if not f.exists():
        return Response("id\tquestion_and_answer\tpopularity_rank\n", mimetype="text/tab-separated-values")
    return Response(f.read_text(), mimetype="text/tab-separated-values")


@app.route("/api/merchant-qa")
def api_merchant_qa():
    try:
        stats = json.loads((DATA_PATH / "merchant_qa_stats.json").read_text())
    except Exception:
        stats = {"missing": True}
    sample = []
    try:
        cache = json.loads((DATA_PATH / "merchant_qa.json").read_text())
        for sku, c in list(cache.items())[:400]:
            if c.get("pairs") and len(sample) < 3:
                from src.analysis.merchant_qa import safety_ok
                safe = [x for x in c["pairs"] if safety_ok(x) and not
                        re.search(r"\b(compatible|works with)\b", x.get("a") or "", re.I)]   # same rules as the feed
                if safe:
                    sample.append({"sku": sku, "name": c.get("name"), "pairs": safe[:3], "maker_url": c.get("maker_url")})
        stats["too_little"] = [{"sku": k, "name": v.get("name")} for k, v in cache.items()
                               if v.get("status") == "too little information"][:60]
    except Exception:
        pass
    stats["sample"] = sample
    stats["feed_url"] = request.host_url.rstrip("/") + "/feeds/merchant_qa.tsv"
    return jsonify(stats)


@app.route("/api/shopper-input", methods=["POST"])
def api_shopper_input():
    """Frank pastes reviews or customer questions (e.g. from Amazon) for a product type; Governor keeps only the
    questions they raise (no reviewer names, no review text) to choose the Q&A it writes. Answers still come only
    from product facts."""
    from src.analysis import merchant_qa as mq
    b = request.get_json(silent=True) or {}
    ptype = " ".join(re.findall(r"[a-z][a-z\-]+", (b.get("type") or "").lower()))
    text = (b.get("text") or "").strip()
    if not ptype or len(text) < 40:
        return jsonify({"error": "Give the product type (e.g. name train) and paste the reviews or questions."}), 400
    sys_m, user = mq.extract_prompt(text, ptype)
    out, err = _llm_complete(sys_m, user, max_tokens=800, temperature=0.2)
    if err:
        return jsonify({"error": f"AI failed: {err}"}), 502
    m = re.search(r"\{.*\}", out or "", re.S)
    try:
        qs = [q.strip() for q in (json.loads(m.group(0)).get("questions") or []) if isinstance(q, str) and q.strip()][:12]
    except Exception:
        qs = []
    if not qs:
        return jsonify({"error": "No questions found in the pasted text."}), 400
    path = DATA_PATH / "shopper_questions_manual.json"
    try:
        store = json.loads(path.read_text())
    except Exception:
        store = {}
    store[ptype] = list(dict.fromkeys((store.get(ptype) or []) + qs))[:30]
    path.write_text(json.dumps(store, indent=1))
    return jsonify({"success": True, "type": ptype, "questions": store[ptype],
                    "note": "Products of this type get new Q&A on the next feed build."})


_POPULAR = DATA_PATH / "popular_now.json"


def _popular_load():
    try:
        return json.loads(_POPULAR.read_text())
    except (OSError, ValueError):
        return {"applied": {}, "undone": {}, "blog_jobs": {}}


def _popular_write(mc, cid, block):
    """Set (or remove) the marked line on one category; read back to confirm. Returns (ok, error)."""
    from src.analysis import popular_now as pn
    sc = mc.scoped_description("category", int(cid))
    if sc is None:
        return False, "could not read the category description"
    new = pn.set_block(sc["store"], block)
    if new == sc["store"]:
        return True, None
    mc.update_category_description(int(cid), new)
    after = mc.scoped_description("category", int(cid)) or {}
    want = pn.current_paths(new)
    return (pn.current_paths(after.get("store") or "") == want), None


def _weak_money_pages(strict=False):
    """ADR 0013: category pages at #6.5-15 with 500+ impressions and few internal links. strict=True raises when
    the evaluation is missing or older than 35 days (so callers alarm instead of acting on nothing)."""
    from src.analysis import money_links as ml
    p = DATA_PATH / "latest_evaluation.json"
    try:
        results = json.loads(p.read_text()).get("results", [])
    except (OSError, ValueError):
        if strict:
            raise RuntimeError("no Search Console evaluation found (run one on Setup)")
        return []
    if strict and (datetime.now() - datetime.fromtimestamp(p.stat().st_mtime)).days > 35:
        raise RuntimeError("the Search Console evaluation is over 35 days old (run a new one on Setup)")
    return ml.weak_money_pages(results)


def _ap_money_blog_jobs(st, today):
    """ADR 0013: Topic Map links from blog posts to weak money pages become paste jobs for Frank (weekly)."""
    from src.analysis import autopilot as ap
    from src.analysis import money_links as ml
    try:
        weak = _weak_money_pages(strict=True)
    except RuntimeError as e:        # stale/missing data: alarm and change nothing (never looks healthy)
        ap.log(st, "links", f"Money-page links not refreshed: {e}", False)
        return
    plan = _ta_interlink_plan()
    jobs_new = ml.blog_paste_jobs(plan.get("groups") or [], weak)
    state = _popular_load()
    jobs = state.setdefault("blog_jobs", {})
    targets = {w["path"] for w in weak}
    new = 0
    for j in jobs_new:
        key = f"money|{j['post_url']}|{j['target']}"
        if key not in jobs:
            jobs[key] = {"kind": "money", "sku": "", "product": j["target"], "post": j["post"],
                         "post_url": j["post_url"], "paste": j["paste"], "found": today.isoformat(), "status": "open"}
            new += 1
    for j in jobs.values():          # page no longer weak (moved up or got its links): stop asking
        if j.get("kind") == "money" and j.get("status") == "open" and j.get("product") not in targets:
            j.update(status="expired", at=today.isoformat())
    _POPULAR.write_text(json.dumps(state, indent=1))
    ap.log(st, "links", f"Money pages getting links first: {len(weak)} "
                        f"({', '.join(w['path'] for w in weak[:4])}{'...' if len(weak) > 4 else ''}); "
                        f"{new} new blog link(s) to paste")
    if new:
        _save_notification({"type": "autopilot", "severity": "info",
                            "message": f"{new} blog link(s) to weak money pages are ready to paste (Autopilot page)."})


def _ap_popular_now(st, today, recent):
    """ADR 0012 part 2. Weekly: put a 'Popular right now' line on the top categories of qualifying hot products
    (max 3 per page, 3 pages per run, Undo per page), take it off when they stop qualifying, and list blog posts
    about those products where Frank can paste a link. Returns short 'done' messages."""
    from datetime import timedelta
    from src.analysis import autopilot as ap
    from src.analysis import popular_now as pn
    from src.data_sources.magento_client import MagentoClient
    from scripts.hot_products import SKIP_CATEGORIES, TRENDING_KEY
    try:
        results = json.loads((DATA_PATH / "latest_evaluation.json").read_text()).get("results", [])
    except (OSError, ValueError):
        results = []
    prio = _hot_seo_priority(results).get("priority") or []
    state = _popular_load()
    applied = {str(k): v for k, v in (state.get("applied") or {}).items()}
    undone = {str(k): v for k, v in (state.get("undone") or {}).items()
              if v >= (today - timedelta(days=42)).isoformat()}
    if not prio and not any(applied.values()):
        ap.log(st, "links", "Popular right now: no hot product qualifies yet (see Stock Update, SEO priority)")
        return []
    mc = MagentoClient()
    trending = (mc.category_by_url_key(TRENDING_KEY) or {}).get("id")
    impr = {}
    for r in results:
        if (r.get("asset_type") or "") == "category":
            impr[pn.path_of(r.get("url")).lower()] = int(r.get("gsc_impressions") or 0)
    product_cats, cat_info, live = {}, {}, {}

    def _cat(c):
        if c in cat_info:
            return
        try:
            raw = mc.category_raw(int(c))
            sc = mc.scoped_description("category", int(c))
        except Exception as e:
            ap.log(st, "links", f"Popular right now: category {c} unreadable, skipped: {e}", False)
            return
        path = "/" + (mc._attr(raw, "url_path") or mc._attr(raw, "url_key") or "") + ".html"
        cat_info[c] = {"name": raw.get("name", ""), "path": path, "impressions": impr.get(path.lower(), 0),
                       "active": bool(raw.get("is_active")) and int(raw.get("level") or 0) >= 2 and sc is not None}
        if sc is not None:
            live[c] = pn.current_paths(sc["store"])
    for r in prio:
        try:
            links, _set, _type = mc.product_category_links(r["sku"])
        except Exception as e:
            ap.log(st, "links", f"Popular right now: categories of {r['sku']} unreadable: {e}", False)
            continue
        cids = [str(l["category_id"]) for l in links
                if l["category_id"] not in SKIP_CATEGORIES and l["category_id"] != trending]
        product_cats[r["sku"]] = [c for c in cids if c not in undone]
        for c in cids:
            _cat(c)
    for c in applied:            # pages Governor put a line on before: read what is really there now
        _cat(c)
    # Plan from the LIVE pages, not Governor's record (a revert or a half-finished write can make them differ).
    p = pn.plan(prio, product_cats, cat_info, {c: v for c, v in live.items() if v}, recent)
    for why in p["skipped"]:
        ap.log(st, "links", f"Popular right now skipped {why}")
    done = []
    changes = json.loads(_GOV_CHANGES.read_text()) if _GOV_CHANGES.exists() else []

    def _supersede(c):          # earlier entries for this page no longer describe it: stop grading / undoing them
        for e in changes:
            if (e.get("undo") or {}).get("endpoint") == "/api/popular/undo" and \
                    str((e.get("undo") or {}).get("payload", {}).get("cid")) == str(c) and not e.get("undone"):
                e.update(undone=today.isoformat(), superseded=True)
    for w in p["writes"]:
        info = cat_info[w["cid"]]
        try:
            ok, err = _popular_write(mc, w["cid"], pn.build_block(w["items"]))
        except Exception as e:
            ok, err = False, str(e)[:200]
        if not ok:
            ap.log(st, "links", f"Popular right now on {info['path']} not confirmed: {err or 'read-back differs'}"
                                " (next run reads the live page again)", False)
            continue
        _supersede(w["cid"])
        live[w["cid"]] = [x[0] for x in w["items"]]
        undo = {"endpoint": "/api/popular/undo", "payload": {"cid": w["cid"]}}
        changes.append({"id": f"G{len(changes) + 1}", "date": today.isoformat(),
                        "check": (today + timedelta(days=42)).isoformat(), "pages": [x[0] for x in w["items"]],
                        "source_page": info["path"], "queries": [], "type": "links", "auto": True, "undo": undo,
                        "change": f"popular right now on {info['path']} -> " + ", ".join(x[0] for x in w["items"])})
        ap.log(st, "links", f"Popular right now on {info['path']}: " + ", ".join(x[1] for x in w["items"]), True, undo)
        done.append(f"popular-right-now links on {info['path']}")
        recent.add(info["path"])
    for c in p["removals"]:
        try:
            ok, err = _popular_write(mc, c, "")
        except Exception as e:
            ok, err = False, str(e)[:200]
        if ok:
            _supersede(c)
            live[c] = []
            ap.log(st, "links", f"Popular right now removed from {cat_info.get(c, {}).get('path', c)}: "
                                "its products no longer qualify", True)
        else:
            ap.log(st, "links", f"Removing popular right now from category {c} failed: {err}", False)
    _GOV_CHANGES.write_text(json.dumps(changes, indent=1))
    state["applied"] = {c: v for c, v in live.items() if v}
    # Blog posts ABOUT each product (find_link_sources rules: product named for real, post about it); Frank pastes.
    try:
        from scripts.link_sources import list_posts
        from scripts import product_demand as pd
        posts = [x for x in list_posts(mc) if x.get("kind", "post") == "post"]
        jobs = state.setdefault("blog_jobs", {})
        new = 0
        for r in prio:
            if not r.get("query") or not pd.head_kind(r["query"]):
                ap.log(st, "links", f"No blog links for {r.get('name') or r['sku']}: its search "
                                    f"\"{r.get('query') or ''}\" names no product type, so matches would be loose")
                continue
            for s_ in pd.find_link_sources(posts, pn.path_of(r["url"]), r["query"], n=2):
                key = f"{r['sku']}|{s_['url']}"
                if key not in jobs:
                    jobs[key] = {"sku": r["sku"], "product": r.get("name"), "post": s_["post"], "post_url": s_["url"],
                                 "paste": pd.end_of_post_line(s_["paste"]), "found": today.isoformat(), "status": "open"}
                    new += 1
        qualifying = {r["sku"] for r in prio}
        for j in jobs.values():       # product no longer qualifies: don't ask Frank to paste for it
            if j.get("kind") != "money" and j.get("status") == "open" and j.get("sku") not in qualifying:
                j.update(status="expired", at=today.isoformat())
        if new:
            _save_notification({"type": "autopilot", "severity": "info",
                                "message": f"{new} blog link(s) for hot products are ready to paste (Stock Update, SEO priority)."})
    except Exception as e:
        ap.log(st, "links", f"Blog link jobs for hot products failed: {e}", False)
    latest = _popular_load()          # an Undo or Pasted/Skip clicked during this run must not be lost
    for k, j in (latest.get("blog_jobs") or {}).items():
        if j.get("status") in ("pasted", "skipped") and k in state.get("blog_jobs", {}):
            state["blog_jobs"][k].update(status=j["status"], at=j.get("at"))
    for c, d_ in (latest.get("undone") or {}).items():
        state.setdefault("undone", {})[c] = max(d_, (state.get("undone") or {}).get(c, ""))
    for c in latest.get("undone") or {}:
        if (state["undone"][c]) >= (today - timedelta(days=1)).isoformat():
            state["applied"].pop(c, None)
    _POPULAR.write_text(json.dumps(state, indent=1))
    return done


@app.route("/api/money-links")
def api_money_links():
    st = _popular_load()
    p = DATA_PATH / "latest_evaluation.json"
    evaluated = datetime.fromtimestamp(p.stat().st_mtime).date().isoformat() if p.exists() else None
    return jsonify({"weak": _weak_money_pages(), "evaluated": evaluated,
                    "blog_jobs": [dict(v, key=k) for k, v in (st.get("blog_jobs") or {}).items()
                                  if v.get("status") == "open" and v.get("kind") == "money"]})


@app.route("/api/popular/undo", methods=["POST"])
def api_popular_undo():
    """Take the 'Popular right now' line off one category and keep it off for 6 weeks."""
    from src.data_sources.magento_client import MagentoClient
    cid = str((request.get_json(silent=True) or {}).get("cid") or "")
    if not re.fullmatch(r"\d{1,6}", cid):
        return jsonify({"error": "bad category id"}), 400
    try:
        ok, err = _popular_write(MagentoClient(), cid, "")
    except Exception as e:
        return jsonify({"error": f"Magento write failed: {str(e)[:200]}"}), 502
    if not ok:
        return jsonify({"error": err or "the line is still there after the write"}), 502
    state = _popular_load()
    state.setdefault("applied", {})[cid] = []
    state.setdefault("undone", {})[cid] = datetime.now().date().isoformat()
    _POPULAR.write_text(json.dumps(state, indent=1))
    return jsonify({"success": True})


@app.route("/api/popular/blog-job", methods=["POST"])
def api_popular_blog_job():
    """Mark a hot-product blog link as pasted or skipped."""
    b = request.get_json(silent=True) or {}
    key, status = str(b.get("key") or ""), b.get("status")
    if status not in ("pasted", "skipped"):
        return jsonify({"error": "status must be pasted or skipped"}), 400
    state = _popular_load()
    if key not in (state.get("blog_jobs") or {}):
        return jsonify({"error": "unknown job"}), 404
    state["blog_jobs"][key].update(status=status, at=datetime.now().date().isoformat())
    _POPULAR.write_text(json.dumps(state, indent=1))
    return jsonify({"success": True})


def _ap_outreach(st, today):
    """Weekly: up to autopilot.OUTREACH_PER_WEEK outreach drafts (schools/childcare buyers and link prospects), using
    the existing draft builders; bell when drafts are ready; Frank sends each from his own email (ADR 0004/0005)."""
    from src.analysis import autopilot as ap
    from src.analysis import institutional as inst
    from src.analysis.link_prospects import load_link_prospects, load_statuses
    made, notes = 0, []
    config = load_config()
    # 1) institutional buyers: research what is there, then draft for verified contacts
    store = inst.load_store()
    redo = 0
    for x in store["prospects"]:
        if x.get("status") == "drafted" and (x.get("draft") or {}).get("version") != ap.INST_DRAFT_VERSION:
            x.update(status="researched", draft=None)      # unsent old-version draft: redraft below
            redo += 1
    if redo:
        notes.append(f"redrafting {redo} older draft(s)")
    if not store["prospects"]:
        notes.append("no school or childcare prospects yet: run a crawl once on the B2B page (choose the states)")
    else:
        try:
            _inst_research(store, limit=20)
            inst.save_store(store)
        except Exception as e:
            notes.append(f"research failed: {str(e)[:120]}")
        for p in [x for x in sorted(store["prospects"], key=inst.rank_key)
                  if x.get("status") == "researched" and not x.get("draft")
                  and x.get("contact_confidence") == "verified"]:
            if made >= ap.OUTREACH_PER_WEEK:
                break
            draft, err = _inst_generate_draft(p, store.get("settings"), config)
            if err:
                notes.append(f"{p.get('school', '')[:40]}: {err}")
                if "mailing address" in err:
                    break            # BLOCKED for every draft until Frank sets it
                continue
            p.update(draft=draft, status="drafted", updated_at=datetime.now().isoformat(timespec="seconds"))
            made += 1
        inst.save_store(store)
    # 2) link prospects: refresh discovery when stale, then draft tier 1-2
    lp = load_link_prospects() or {}
    try:
        stale = (datetime.now() - datetime.fromisoformat((lp.get("generated_at") or "2000-01-01")[:19])).days >= 14
    except ValueError:
        stale = True
    if stale and not job_state["running"]:
        _ap_internal("POST", "/api/link-prospects/refresh")
        for _ in range(60):                      # up to 10 minutes
            time.sleep(10)
            if not job_state["running"]:
                break
        lp = load_link_prospects() or {}
    status = load_statuses()
    from src.analysis import money_links as _ml
    try:
        _weak = _weak_money_pages()
    except Exception as e:
        _weak = []
        notes.append(f"money-page order unavailable: {e}")
    for p in [x for x in _ml.outreach_order(lp.get("prospects", []), _weak) if x.get("tier", 0) in (1, 2) and not x.get("draft")
              and not (status.get((x.get("domain") or "").lower()) or {}).get("status")]:
        if made >= ap.OUTREACH_PER_WEEK:
            break
        try:
            result, err = _generate_outreach_draft(p, config)
        except Exception as e:
            result, err = None, str(e)
        if err or not (result or {}).get("emails"):
            notes.append(f"{p.get('domain')}: {err or 'no public email address found'}")
            continue
        _store_prospect_draft(p.get("domain"), p.get("target_url"), result)
        made += 1
    ready = ap.outreach_ready(inst.load_store()["prospects"], (load_link_prospects() or {}).get("prospects", []),
                              load_statuses())
    due = ap.followups_due(inst.load_store()["prospects"], load_statuses(), today)
    ap.log(st, "outreach", f"{made} new outreach draft(s); {len(ready)} ready to send; {len(due)} follow-up(s) due"
           + (("; notes: " + "; ".join(notes[:4])) if notes else ""), not (made == 0 and notes))
    if ready:
        _save_notification({"type": "outreach_ready", "severity": "info",
                            "message": f"{len(ready)} outreach email(s) ready to send: open the Autopilot page, read "
                                       "each one, click Open in email, edit if you like and send. Nothing is sent "
                                       "without you."})
    if due:
        _save_notification({"type": "outreach_followup", "severity": "info",
                            "message": f"Follow-up due ({ap.FOLLOWUP_DAYS}+ days, no reply logged): "
                                       + ", ".join(due[:8])})


def _ap_report_data(period, today=None):
    from src.analysis import ap_report as rp
    from src.analysis import autopilot as ap
    from src.analysis import seo_loop as sl
    from src.analysis.learning import factors as _factors
    today = today or datetime.now().date()
    st = ap.load_state()
    changes = json.loads(_GOV_CHANGES.read_text()) if _GOV_CHANGES.exists() else []
    try:
        grades = json.loads((DATA_PATH / "seo_grades.json").read_text())
    except (OSError, ValueError):
        grades = {}
    rep = rp.build(st.get("log"), changes, grades, sl.load_state().get("experiments"), _watchdog_results(), period, today)
    health, _ = _data_health()
    rep["improvements"] = rp.improvements(st.get("log"), ap.paused_kinds(_factors(), grades),
                                          rp.avoid_pages(changes, grades), health, today)
    rep["avoided_pages"] = rp.avoid_pages(changes, grades)
    return rep


def _ap_weekly_report(st, today):
    """Monday-style summary on the bell, once a week; the full report is on the Autopilot page."""
    from src.analysis import autopilot as ap
    r = _ap_report_data("7d", today)
    o = r["outcomes"]
    msg = (f"Autopilot week to {today:%b %d}: {sum(r['actions'].values())} actions, {sum(r['failures'].values())} "
           f"failures, {r['changes_made']} store changes; graded: {o.get('WORKED', 0)} worked, "
           f"{o.get('DID NOT WORK', 0)} did not, {o.get('undone', 0)} undone. "
           + (f"Top thing to improve: {r['improvements'][0]['what'][:160]}." if r["improvements"] else "Nothing to fix."))
    (DATA_PATH / "ap_report_week.json").write_text(json.dumps(r, indent=1, default=str))
    _save_notification({"type": "autopilot", "severity": "info", "message": msg})
    ap.log(st, "report", msg)


@app.route("/api/autopilot/report")
def api_autopilot_report():
    period = request.args.get("period", "7d")
    if period not in ("today", "7d", "30d", "all"):
        return jsonify({"error": "period must be today, 7d, 30d or all"}), 400
    return jsonify(_ap_report_data(period))


@app.route("/api/outreach")
def api_outreach():
    from src.analysis import autopilot as ap
    from src.analysis import institutional as inst
    from src.analysis.link_prospects import load_link_prospects, load_statuses
    return jsonify({"ready": ap.outreach_ready(inst.load_store()["prospects"],
                                               (load_link_prospects() or {}).get("prospects", []), load_statuses())})


@app.route("/api/outreach/mark", methods=["POST"])
def api_outreach_mark():
    """Frank marks a draft sent or skipped (or replied later). Updates the source's own status store."""
    from src.analysis import institutional as inst
    from src.analysis.link_prospects import load_statuses, save_statuses
    b = request.get_json(silent=True) or {}
    src, pid, status = b.get("source"), str(b.get("id") or ""), b.get("status")
    now = datetime.now().isoformat(timespec="seconds")
    if status not in ("sent", "skipped", "replied"):
        return jsonify({"error": "status must be sent, skipped or replied"}), 400
    if src == "school":
        store = inst.load_store()
        p = next((x for x in store["prospects"] if str(x.get("id")) == pid), None)
        if not p:
            return jsonify({"error": "Prospect not found."}), 404
        p["status"] = {"sent": "contacted", "skipped": "suppressed", "replied": "replied"}[status]
        if status == "sent":
            p["contacted_at"] = now
        p["updated_at"] = now
        inst.save_store(store)
    elif src == "link":
        st_ = load_statuses()
        st_[pid.lower()] = {"status": {"sent": "contacted", "skipped": "skipped", "replied": "won"}[status], "at": now}
        save_statuses(st_)
    else:
        return jsonify({"error": "unknown source"}), 400
    return jsonify({"success": True})


# ============================================================
# RUN SERVER
# ============================================================

@app.before_request
def _ensure_scheduler():
    global _scheduler_started
    if not _scheduler_started:
        _scheduler_started = True
        _start_scheduler()


if __name__ == "__main__":
    app.run(debug=True, port=8080, host="127.0.0.1")
