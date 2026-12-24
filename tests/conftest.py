"""Test isolation (Dec 24 2026, after the first deploy.sh run on Governor):
- the login gate is off in tests, so endpoint tests really run instead of skipping on 'login wall';
- the background schedulers (autopilot, hourly checkout alarm, SERP collector...) never start inside a test process,
  so a test run can never touch live services or data."""
import os

import pytest

os.environ["GOVERNOR_PASSWORD"] = ""


@pytest.fixture(autouse=True)
def _isolate_app():
    try:
        import web.app as app_mod
    except Exception:
        yield
        return
    app_mod.AUTH_PASSWORD = ""
    app_mod._scheduler_started = True
    yield
