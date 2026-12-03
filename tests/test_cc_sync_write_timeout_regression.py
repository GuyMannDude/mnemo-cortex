"""#7545 regression: mnemo-cc-sync.py's POST /writeback gave up at 15 s while
the server waited (up to LOCK_DEADLINE_S = 30 s) for a record lock.

The probe ran the real cc-sync against a real server with every stripe lock
held 20 s: tick 1 timed out at 15 s and kept its offset, the server still
stored the write when the lock freed, and tick 2 re-sent the batch and stored
a second copy (the "(auto-sync from JSONL" summary is a routine log, so the
near-duplicate hold is skipped; no timestamp is sent, so the ids differ).

The replay below runs cc-sync's real main() twice against a real HTTP server
with the values scaled down by DEADLINE_S / LOCK_DEADLINE_S: the lock deadline
is injected (3 s), the lock is held 2.25 s, and every urlopen timeout cc-sync
passes is scaled by the same factor (15 s -> 1.5 s, 40 s -> 4 s), so a write
timeout at or under the deadline fails here, constant or literal. POSIX only
(flock); the Windows lock path is not covered.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from agentb import fsutil
from tests.test_bridge_write_timeout_regression import (  # noqa: F401 (fixture)
    DEADLINE_S, REAL_DEADLINE_S, server,
)

fcntl = pytest.importorskip("fcntl")

SYNC = Path(__file__).resolve().parents[1] / "integrations" / "claude-code" / "mnemo-cc-sync.py"
HOLD_S = 2.25   # above the old 15 s scaled (1.5 s), under the injected 3 s deadline
AGENT = "ccsyncregress"


def test_write_timeout_is_above_the_lock_deadline():
    src = SYNC.read_text(encoding="utf-8")
    m = re.search(r"^WRITE_TIMEOUT_S = ([\d.]+)$", src, re.M)
    assert m, "WRITE_TIMEOUT_S not found in mnemo-cc-sync.py"
    assert float(m.group(1)) > REAL_DEADLINE_S, (
        f"cc-sync's /writeback wait ({m.group(1)} s) must be above the server's "
        f"LOCK_DEADLINE_S ({REAL_DEADLINE_S} s)")
    post = re.search(r"def post_to_mnemo\(.*?\n(?=def )", src, re.S).group(0)
    assert "timeout=WRITE_TIMEOUT_S" in post, "post_to_mnemo does not use WRITE_TIMEOUT_S"


def _load_sync(monkeypatch, url: str, home: Path):
    """Import cc-sync with every path it reads or writes under tmp."""
    for k in [k for k in os.environ if k.startswith("MNEMO_")]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("MNEMO_URL", url)
    monkeypatch.setenv("MNEMO_AGENT_ID", AGENT)
    monkeypatch.setenv("MNEMO_CC_SESSIONS_DIR", str(home / "projects"))
    monkeypatch.setenv("MNEMO_CC_OFFSET_FILE", str(home / "offset.json"))
    spec = importlib.util.spec_from_file_location("mnemo_cc_sync_7545", SYNC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _stored(data: Path) -> list[str]:
    mem = data / "agents" / AGENT / "memory"
    return sorted(r["id"] for r in (json.loads(p.read_text()) for p in mem.glob("*.json"))
                  if "auto-sync from JSONL" in r.get("summary", ""))


def test_a_held_record_lock_does_not_land_a_batch_twice(server, monkeypatch):
    url, data = server
    home = data / "home"
    sess = home / "projects" / "-regress"
    sess.mkdir(parents=True)
    (sess / "regress-session-1.jsonl").write_text("".join(
        json.dumps({"type": role, "timestamp": f"2026-12-03T10:00:{i:02d}Z",
                    "message": {"role": role, "content": f"{role} turn {i}"}}) + "\n"
        for i, role in enumerate(["user", "assistant"] * 4)))
    (home / "offset.json").write_text(json.dumps({"files": {}, "seeded": True}))
    sync = _load_sync(monkeypatch, url, home)

    factor = DEADLINE_S / REAL_DEADLINE_S
    real_urlopen = urllib.request.urlopen
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout: real_urlopen(req, timeout=timeout * factor))

    # Hold every stripe lock from separate opens (another holder, as flock sees it).
    lockdir = data / "agents" / AGENT / fsutil.LOCK_DIRNAME
    lockdir.mkdir(parents=True, exist_ok=True)
    fds = []
    for n in range(64):
        fd = os.open(lockdir / f"{n:02d}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        fds.append(fd)
    closed = threading.Lock()

    def close_all():    # once only: a closed fd number may be reused by the server
        if closed.acquire(blocking=False):
            for fd in fds:
                os.close(fd)

    release = threading.Timer(HOLD_S, close_all)
    release.start()
    try:
        rc1 = sync.main()           # the tick that meets the held lock
        release.join()
        end = time.monotonic() + DEADLINE_S + 2   # let an abandoned write finish
        while time.monotonic() < end and not _stored(data):
            time.sleep(0.05)
        rc2 = sync.main()           # the next tick
    finally:
        release.cancel()
        release.join()
        close_all()

    time.sleep(0.3)
    ids = _stored(data)
    assert len(ids) == 1, (f"cc-sync gave up while the lock was held {HOLD_S} s (deadline "
                           f"{DEADLINE_S} s); ticks rc {rc1}, {rc2}; stored {ids}")
    assert (rc1, rc2) == (0, 0)
