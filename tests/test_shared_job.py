"""Job status shared across gunicorn workers (Dec 26 2026: Plumbing Audit button flipped back while running)."""
import json
import os
import subprocess
import sys

from src.analysis.shared_job import SharedJob


def test_second_worker_sees_running_job_and_elapsed(tmp_path):
    a = SharedJob("audit", lambda: tmp_path)          # worker A runs the job
    b = SharedJob("audit", lambda: tmp_path)          # worker B answers the page's status check
    a.update(running=True, phase="crawling depth 2 (300 URLs)", note="")
    assert b["running"] is True and b.get("phase").startswith("crawling depth 2")
    assert "min so far" in b["phase"]
    assert json.loads(json.dumps({"job": b}))["job"]["running"] is True    # what jsonify sends
    a["note"] = "Done: 12 findings"
    a["running"] = False
    assert b["running"] is False and b["note"] == "Done: 12 findings"


def test_dead_run_is_reported_stopped_not_running(tmp_path):
    # a process that sets running and exits = a worker killed by a restart mid-run
    code = ("import sys; sys.path.insert(0, %r); from src.analysis.shared_job import SharedJob; "
            "SharedJob('audit', lambda: %r).update(running=True, phase='crawling')") % (os.getcwd(), str(tmp_path))
    subprocess.run([sys.executable, "-c", code], check=True)
    j = SharedJob("audit", lambda: tmp_path)
    assert j["running"] is False and "Stopped before finishing" in j["note"]


def test_defaults_without_file(tmp_path):
    j = SharedJob("x", lambda: tmp_path / "nope", url="", progress=0)
    assert j["running"] is False and j.get("progress") == 0 and dict(j.items())["url"] == ""
