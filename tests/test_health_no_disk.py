"""/health answers without touching disk on the event loop thread.

Snag: a big transcript upload redacts in a worker thread that holds the GIL.
Every glob/stat the /health handler made on the loop thread dropped the GIL
and then waited for it back, so /health took seconds and the IGOR-2 watchdog
killed a busy, healthy host (2026-12-03). Session counts now come from a value
refreshed off the loop.
"""
from __future__ import annotations

import os
import pathlib
import threading
import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from agentb.config import (
    AgentBConfig, ResilientProviderConfig, ProviderConfig,
    CacheConfig, ServerConfig, ClassificationConfig, DEFAULT_PERSONAS,
)

VEC = [0.0] * 768
VEC[0] = 1.0
_STATUS = {"primary": "fake", "active": "fake", "failed_over": False,
           "circuit_open": False, "primary_retry_in": None, "fallback_count": 0}

# Set by FakeReasoning.status: the thread running the /health handler. (Not
# health_check: the provider probes run on a timer, outside any request.)
_handler_thread: list[int] = []


class FakeEmbedding:
    active_label = "fake/embed"
    @property
    def status(self): return _STATUS
    async def embed(self, text, *, use_breaker=True, task_type="document"): return list(VEC)
    async def health_check(self): return True


class FakeReasoning:
    active_label = "fake/reason"
    @property
    def status(self):
        _handler_thread.append(threading.get_ident())
        return _STATUS
    async def generate(self, prompt, system="", max_tokens=2048, *, use_breaker=True): return "x"
    async def health_check(self): return True


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    # Refresh fast so a test sees new files within a fraction of a second.
    # raising=False: on a server without the setting the tests still run and
    # fail on what they check, not on the patch.
    monkeypatch.setattr("agentb.server.HEALTH_SESSIONS_REFRESH_S", 0.05, raising=False)
    cfg = AgentBConfig(
        reasoning=ResilientProviderConfig(primary=ProviderConfig(provider="ollama", model="x")),
        embedding=ResilientProviderConfig(primary=ProviderConfig(provider="ollama", model="nomic-embed-text")),
        cache=CacheConfig(), server=ServerConfig(host="127.0.0.1", port=50099),
        data_dir=str(tmp_path),
        classification=ClassificationConfig(enabled=False),
        personas=dict(DEFAULT_PERSONAS),
    )
    with patch("agentb.server.create_resilient_embedding", return_value=FakeEmbedding()), \
         patch("agentb.server.create_resilient_reasoning", return_value=FakeReasoning()):
        from agentb.server import create_app
        app = create_app(cfg)
        with TestClient(app) as c:
            yield app, c


def _fill(sessions, hot=0, warm=0, cold=0):
    for i in range(hot):
        (sessions.hot_dir / f"h{i}.jsonl").write_text("{}\n")
    for i in range(warm):
        (sessions.warm_dir / f"w{i}.json").write_text("{}")
    for i in range(cold):
        (sessions.cold_dir / f"c{i}.jsonl.gz").write_bytes(b"")


def test_health_does_no_filesystem_work_on_the_event_loop(app_client, monkeypatch):
    app, client = app_client
    _fill(app.state.tenants.get()["sessions"], hot=5, warm=3, cold=2)
    # Warm-up: on an endpoint's first request FastAPI reads its source file
    # once (routing._extract_endpoint_context, cached per endpoint). That is
    # routing, not the handler, and once per process.
    client.get("/health")

    calls: list[tuple[int, str]] = []

    def spy(name, real):
        def wrapper(*a, **k):
            calls.append((threading.get_ident(), name))
            return real(*a, **k)
        return wrapper

    for name in ("scandir", "listdir", "stat", "lstat"):
        monkeypatch.setattr(os, name, spy(f"os.{name}", getattr(os, name)))
    monkeypatch.setattr(pathlib.Path, "glob", spy("Path.glob", pathlib.Path.glob))

    _handler_thread.clear()
    r = client.get("/health")
    assert r.status_code == 200
    assert len(_handler_thread) == 1
    on_loop = [name for tid, name in calls if tid == _handler_thread[0]]
    assert on_loop == [], f"/health touched disk on the event loop: {on_loop}"


def test_health_shape_and_counts_follow_new_files(app_client):
    import agentb.server as server
    app, client = app_client

    body = client.get("/health").json()
    for field in server.HealthResponse.model_fields:
        assert field in body, field
    assert set(body["sessions"]) == {"hot", "warm", "cold"}
    assert all(type(v) is int for v in body["sessions"].values())

    # Poll with a generous deadline: the bound under test is "one refresh
    # interval plus one count", not a timing.
    _fill(app.state.tenants.get()["sessions"], hot=4, warm=2, cold=3)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        sessions = client.get("/health").json()["sessions"]
        if sessions == {"hot": 4, "warm": 2, "cold": 3}:
            break
        time.sleep(0.05)
    assert sessions == {"hot": 4, "warm": 2, "cold": 3}


def test_session_count_refresh_does_no_disk_work_on_the_event_loop(app_client, monkeypatch):
    """The refresh runs every interval, outside any request: a refresh that
    globs on the loop brings the stall back every 30 s with /health green."""
    app, client = app_client
    _fill(app.state.tenants.get()["sessions"], hot=5, warm=3, cold=2)
    _handler_thread.clear()
    client.get("/health")  # learn the loop thread (and warm up routing)
    loop_thread = _handler_thread[0]

    calls: list[tuple[int, str]] = []

    def spy(name, real):
        def wrapper(*a, **k):
            calls.append((threading.get_ident(), name))
            return real(*a, **k)
        return wrapper

    for name in ("scandir", "listdir", "stat", "lstat"):
        monkeypatch.setattr(os, name, spy(f"os.{name}", getattr(os, name)))
    monkeypatch.setattr(pathlib.Path, "glob", spy("Path.glob", pathlib.Path.glob))
    # Armed across many 0.05 s refresh intervals, no request in flight.
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and sum(n == "Path.glob" for _, n in calls) < 30:
        time.sleep(0.05)
    monkeypatch.undo()

    assert sum(n == "Path.glob" for _, n in calls) >= 30, "no refresh ran in the window"
    on_loop = [name for tid, name in calls if tid == loop_thread]
    assert on_loop == [], f"session count refresh touched disk on the event loop: {on_loop}"


def test_first_health_after_start_carries_the_counts(tmp_path, monkeypatch):
    """Files on disk before the app serves: the first /health already counts
    them, without waiting a refresh interval."""
    monkeypatch.setattr("agentb.server.HEALTH_SESSIONS_REFRESH_S", 3600, raising=False)
    cfg = AgentBConfig(
        reasoning=ResilientProviderConfig(primary=ProviderConfig(provider="ollama", model="x")),
        embedding=ResilientProviderConfig(primary=ProviderConfig(provider="ollama", model="nomic-embed-text")),
        cache=CacheConfig(), server=ServerConfig(host="127.0.0.1", port=50099),
        data_dir=str(tmp_path),
        classification=ClassificationConfig(enabled=False),
        personas=dict(DEFAULT_PERSONAS),
    )
    with patch("agentb.server.create_resilient_embedding", return_value=FakeEmbedding()), \
         patch("agentb.server.create_resilient_reasoning", return_value=FakeReasoning()):
        from agentb.server import create_app
        app = create_app(cfg)
        _fill(app.state.tenants.get()["sessions"], hot=2, warm=1, cold=3)
        with TestClient(app) as client:
            assert client.get("/health").json()["sessions"] == {"hot": 2, "warm": 1, "cold": 3}
