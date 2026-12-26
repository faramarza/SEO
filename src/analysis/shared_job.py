"""Background-job status that every gunicorn worker sees (Dec 26 2026).

Before: each job kept {"running", "phase", "note"} in ONE worker's memory. Governor runs several workers, so the
page's status checks landed on workers that knew nothing: the button flipped back to "Run" while the job was still
going, and a second click reached the busy worker ("already running"). Frank could not tell running from dead.

SharedJob is a drop-in dict: reads come from data/jobs/<name>.json (written atomically by the worker doing the job),
so every worker reports the same state. A run whose process died (restart, deploy, worker recycled) is reported as
stopped instead of running forever, and a running job's phase carries the elapsed time.
"""
from __future__ import annotations

import json
import os
import socket
from datetime import datetime
from pathlib import Path

STALE_HOURS = 6


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


class SharedJob(dict):
    def __init__(self, name: str, dir_fn, **defaults):
        base = {"running": False, "phase": "", "note": "", **defaults}
        self._name, self._dir_fn, self._defaults = name, dir_fn, dict(base)
        super().__init__(base)

    # ---- storage
    def _path(self) -> Path:
        return Path(self._dir_fn()) / f"{self._name}.json"

    def _write(self):
        p = self._path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(dict(super().items()), default=str))
        os.replace(tmp, p)

    def _load(self):
        try:
            data = json.loads(self._path().read_text())
        except (OSError, ValueError):
            return
        super().clear()
        super().update({**self._defaults, **data})
        if super().get("running"):
            same_host = super().get("host") == socket.gethostname()
            dead = same_host and not _alive(super().get("pid"))
            try:
                age_h = (datetime.now() - datetime.fromisoformat(super().get("updated") or "")).total_seconds() / 3600
            except ValueError:
                age_h = 0
            if dead or age_h > STALE_HOURS:
                super().update(running=False, phase="",
                               note="Stopped before finishing: Governor restarted (or the run hung) while it was "
                                    "working. Nothing was saved from that run; click the button to run it again.")
                self._write()

    # ---- writes (stamp who/when so dead runs can be told apart)
    def _stamp(self, changes: dict):
        if changes.get("running") is True and not super().get("running"):
            changes.setdefault("started", datetime.now().isoformat(timespec="seconds"))
        changes.update(pid=os.getpid(), host=socket.gethostname(), updated=datetime.now().isoformat(timespec="seconds"))
        return changes

    def __setitem__(self, k, v):
        self._load()
        super().update(self._stamp({k: v}))
        self._write()

    def update(self, *a, **kw):
        self._load()
        super().update(self._stamp(dict(*a, **kw)))
        self._write()

    # ---- reads
    def _view(self) -> dict:
        self._load()
        d = dict(super().items())
        if d.get("running") and d.get("started"):
            try:
                mins = int((datetime.now() - datetime.fromisoformat(d["started"])).total_seconds() // 60)
                d["phase"] = f"{d.get('phase') or 'working'} ({mins} min so far)"
            except ValueError:
                pass
        return d

    def __getitem__(self, k):
        return self._view()[k]

    def get(self, k, default=None):
        return self._view().get(k, default)

    def __contains__(self, k):
        return k in self._view()

    def items(self):
        return self._view().items()

    def keys(self):
        return self._view().keys()

    def values(self):
        return self._view().values()

    def __iter__(self):
        return iter(self._view())

    def __len__(self):
        return len(self._view())

    def copy(self):
        return self._view()
