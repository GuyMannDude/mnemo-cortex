"""#7525 regression: a bridge /writeback that gives up while the server waits
for a record lock lands the same capture twice.

The probe (#7529) ran the real bridge against a real server with every stripe
lock file held 15 s: the bridge aborted at 10 s, the server still stored the
write when the lock freed, and the capture buffer's retry stored a second
copy (session_log/tool writes skip the near-duplicate hold, and the server
stamps each request's own time, so the ids differ).

This replays that on a real HTTP server with the values scaled down: the lock
deadline is injected (LOCK_DEADLINE_S = 3 s), the lock is held 1.5 s, and the
client waits the bridge's /writeback timeout scaled by the same factor
(read from integrations/mcp-bridge/server.js, so a bridge that drops the write
timeout below the deadline fails here). The client mimics the bridge: on a
timeout it sends the batch again with a fresh client_now. Runs on POSIX
(flock) and Windows (msvcrt.locking): the holder takes each stripe lock the
way fsutil does on that platform.
"""
from __future__ import annotations

import json
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable
from unittest.mock import patch

import pytest

from agentb import fsutil

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "integrations" / "mcp-bridge" / "server.js"
REAL_DEADLINE_S = float(re.search(
    r"^LOCK_DEADLINE_S = ([\d.]+)$", (ROOT / "agentb" / "fsutil.py").read_text(), re.M).group(1))
DEADLINE_S = 3.0        # injected
HOLD_S = 1.5            # under the deadline, like the probe's 15 s under 30 s
AGENT = "regress"


def bridge_writeback_timeout_ms() -> int:
    """The shortest timeout any bridge /writeback call uses (a call that names
    none takes mnemoRequest's default, FETCH_TIMEOUT_MS)."""
    src = BRIDGE.read_text(encoding="utf-8")
    calls = re.findall(r'mnemoRequest\("POST", "/writeback",[^\n]*', src)
    assert calls, "no /writeback call found in the bridge"
    out = []
    for call in calls:
        m = re.search(r"(\w+_TIMEOUT_MS)\)", call)
        name = m.group(1) if m else "FETCH_TIMEOUT_MS"
        val = re.search(rf"^const {name} = ([\d_]+);$", src, re.M)
        assert val, f"{name} not found in the bridge"
        out.append(int(val.group(1).replace("_", "")))
    return min(out)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(tmp_path, monkeypatch):
    import uvicorn
    from tests.test_writeback_timestamp_age import FakeEmbedding, FakeReasoning
    from agentb.config import (
        AgentBConfig, ResilientProviderConfig, ProviderConfig,
        CacheConfig, ServerConfig, ClassificationConfig, DEFAULT_PERSONAS,
    )
    monkeypatch.setattr(fsutil, "LOCK_DEADLINE_S", DEADLINE_S)
    port = _free_port()
    cfg = AgentBConfig(
        reasoning=ResilientProviderConfig(primary=ProviderConfig(provider="ollama", model="x")),
        embedding=ResilientProviderConfig(primary=ProviderConfig(provider="ollama", model="nomic-embed-text")),
        cache=CacheConfig(), server=ServerConfig(host="127.0.0.1", port=port),
        data_dir=str(tmp_path), classification=ClassificationConfig(enabled=False),
        personas=dict(DEFAULT_PERSONAS),
    )
    with patch("agentb.server.create_resilient_embedding", return_value=FakeEmbedding()), \
         patch("agentb.server.create_resilient_reasoning", return_value=FakeReasoning()):
        from agentb.server import create_app
        srv = uvicorn.Server(uvicorn.Config(create_app(cfg), host="127.0.0.1", port=port,
                                            log_level="warning"))
        th = threading.Thread(target=srv.run, daemon=True)
        th.start()
        end = time.monotonic() + 20
        while not srv.started:
            assert time.monotonic() < end, "server never started"
            time.sleep(0.05)
        yield f"http://127.0.0.1:{port}", tmp_path
        srv.should_exit = True
        th.join(timeout=20)


def hold_every_stripe(lockdir: Path) -> Callable[[], None]:
    """Lock every stripe file from separate opens in this process (another
    holder, as the server's lock sees it) and return a release function that
    is safe to call more than once. The record id hashes the server's clock,
    so its stripe cannot be known in advance."""
    lockdir.mkdir(parents=True, exist_ok=True)
    fds = []
    for n in range(64):
        fd = os.open(lockdir / f"{n:02d}.lock",
                     os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
        if sys.platform == "win32":
            os.lseek(fd, 0, os.SEEK_SET)        # fsutil locks byte 0
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX)
        fds.append(fd)
    closed = threading.Lock()

    def release() -> None:  # once only: a closed fd number may be reused by the server
        if closed.acquire(blocking=False):
            for fd in fds:
                try:
                    if sys.platform == "win32":
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                finally:
                    os.close(fd)
    return release


def test_the_holder_blocks_the_server_lock_and_releases(tmp_path):
    """The control for both replays: a holder that blocks nothing would let
    them pass on a broken client. fsutil.file_lock must time out while the
    stripes are held and succeed once they are released."""
    lockdir = tmp_path / "agents" / AGENT / fsutil.LOCK_DIRNAME
    release = hold_every_stripe(lockdir)
    try:
        with pytest.raises(fsutil.RecordLockTimeout):
            with fsutil.file_lock(lockdir / "00.lock", deadline_s=0.3):
                pass
    finally:
        release()
    with fsutil.file_lock(lockdir / "00.lock", deadline_s=0.3):
        pass


def _post(url: str, body: dict, timeout: float) -> int:
    req = urllib.request.Request(f"{url}/writeback", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status


def _captures(data: Path) -> list[str]:
    mem = data / "agents" / AGENT / "memory"
    return sorted(json.loads(p.read_text())["id"] for p in mem.glob("*.json")
                  if json.loads(p.read_text()).get("summary", "").startswith("[AUTO-CAPTURE]"))


def test_a_held_record_lock_does_not_land_a_capture_twice(server):
    url, data = server
    timeout_s = bridge_writeback_timeout_ms() / 1000 * (DEADLINE_S / REAL_DEADLINE_S)

    close_all = hold_every_stripe(data / "agents" / AGENT / fsutil.LOCK_DIRNAME)
    release = threading.Timer(HOLD_S, close_all)
    release.start()

    body = {
        "session_id": f"{AGENT}-auto-1", "agent_id": AGENT, "seat": "regress",
        "summary": "[AUTO-CAPTURE] 8 tool calls:\n" + "\n".join(
            f"- [read_brain_file] note.md #{i}" for i in range(8)),
        "key_facts": ["auto_capture_flush"], "projects_referenced": [],
        "decisions_made": [], "source": "tool", "category": "session_log",
    }
    sends = 0
    try:
        for _ in range(2):      # the buffer's first try, then its retry
            sends += 1
            body["client_now"] = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
            try:
                assert _post(url, body, timeout_s) == 200
                break
            except (TimeoutError, urllib.error.URLError) as e:
                if not isinstance(getattr(e, "reason", e), TimeoutError):
                    raise
                release.join()   # the bridge's retry comes later (idle timer, drain)
    finally:
        release.cancel()
        release.join()
        close_all()

    # Let an abandoned first write finish before counting.
    end = time.monotonic() + DEADLINE_S + 2
    while time.monotonic() < end and len(_captures(data)) < sends:
        time.sleep(0.05)
    time.sleep(0.3)
    ids = _captures(data)
    assert len(ids) == 1, (f"the client gave up at {timeout_s:.2f} s while the lock was held "
                           f"{HOLD_S} s (deadline {DEADLINE_S} s), sent {sends}x, stored {ids}")
    assert sends == 1, f"the client re-sent though only one copy landed: {ids}"
