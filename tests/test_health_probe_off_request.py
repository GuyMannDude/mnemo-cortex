"""/health never waits on a provider probe.

Snag: the provider health probes (OpenRouter GET /key, Ollama /api/tags) ran
inside the /health handler behind a 30 s cache. Every 30 s the request that
found the cache expired paid for a real network call (0.3-0.8 s on the live host,
up to 10 s if the provider is slow), and a watchdog polling /health sat in it.
The probes now run on a timer; /health serves the last result.

The wrappers are the real ones; only their primaries are fakes, so nothing
here touches the network.
"""
from __future__ import annotations

import asyncio
import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from agentb.config import (
    AgentBConfig, ResilientProviderConfig, ProviderConfig,
    CacheConfig, ServerConfig, ClassificationConfig, DEFAULT_PERSONAS,
)
from agentb.providers import create_resilient_embedding, create_resilient_reasoning

VEC = [0.0] * 768
VEC[0] = 1.0


class FakePrimary:
    """Stands in for a provider: counts probes; `healthy` True/False, or an
    exception to raise, or "slow" to answer healthy only after 5 s (far past
    the patched probe timeout, but a regression fails instead of hanging)."""

    def __init__(self, provider):
        self.config = ProviderConfig(provider=provider, model="fake")
        self.label = f"{provider}/fake"
        self.healthy = True
        self.probes = 0

    async def health_check(self):
        self.probes += 1
        if self.healthy == "slow":
            await asyncio.sleep(5)
            return True
        if isinstance(self.healthy, Exception):
            raise self.healthy
        return self.healthy

    async def embed(self, text, task_type="document"):
        return list(VEC)

    async def generate(self, prompt, system="", max_tokens=2048):
        return "x"


def _config(tmp_path):
    return AgentBConfig(
        reasoning=ResilientProviderConfig(primary=ProviderConfig(provider="ollama", model="x")),
        embedding=ResilientProviderConfig(primary=ProviderConfig(provider="ollama", model="nomic-embed-text")),
        cache=CacheConfig(), server=ServerConfig(host="127.0.0.1", port=50099),
        data_dir=str(tmp_path),
        classification=ClassificationConfig(enabled=False),
        personas=dict(DEFAULT_PERSONAS),
    )


def _wrappers(cfg):
    reasoner = create_resilient_reasoning(cfg.reasoning)
    embedder = create_resilient_embedding(cfg.embedding)
    reasoner.primary = FakePrimary("reasoning")
    embedder.primary = FakePrimary("embedding")
    return reasoner, embedder


def _client(cfg, reasoner, embedder):
    from agentb.server import create_app
    with patch("agentb.server.create_resilient_reasoning", return_value=reasoner), \
         patch("agentb.server.create_resilient_embedding", return_value=embedder):
        app = create_app(cfg)
    return TestClient(app)


def _wait_for(client, want, deadline_s=10.0):
    """Poll /health until want(body) holds; return the last body. The refresh
    period is patched short, so this ends after a few refreshes."""
    end = time.monotonic() + deadline_s
    body = client.get("/health").json()
    while not want(body) and time.monotonic() < end:
        time.sleep(0.02)
        body = client.get("/health").json()
    return body


def test_health_request_makes_no_provider_probe(tmp_path, monkeypatch):
    """Cache cold, no refresh due: requests to /health probe nothing."""
    monkeypatch.setattr("agentb.server.HEALTH_PROVIDERS_REFRESH_S", 3600, raising=False)
    cfg = _config(tmp_path)
    reasoner, embedder = _wrappers(cfg)
    with _client(cfg, reasoner, embedder) as client:
        before = (reasoner.primary.probes, embedder.primary.probes)
        for _ in range(3):
            assert client.get("/health").status_code == 200
        after = (reasoner.primary.probes, embedder.primary.probes)
    assert after == before, f"/health requests ran provider probes: {before} -> {after}"


def test_first_health_carries_the_startup_probe(tmp_path, monkeypatch):
    """The first probe runs before serving: the first /health already tells a
    dead primary from a live one, with no refresh in between."""
    monkeypatch.setattr("agentb.server.HEALTH_PROVIDERS_REFRESH_S", 3600, raising=False)
    cfg = _config(tmp_path)
    reasoner, embedder = _wrappers(cfg)
    reasoner.primary.healthy = False
    with _client(cfg, reasoner, embedder) as client:
        assert (reasoner.primary.probes, embedder.primary.probes) == (1, 1)
        body = client.get("/health").json()
    assert body["reasoning"]["healthy"] is False
    assert body["embedding"]["healthy"] is True
    assert body["status"] == "degraded"


@pytest.mark.timeout(30)
def test_slow_first_probe_reports_unhealthy_and_does_not_hold_startup(tmp_path, monkeypatch):
    monkeypatch.setattr("agentb.server.HEALTH_PROVIDERS_REFRESH_S", 3600, raising=False)
    monkeypatch.setattr("agentb.server.PROBE_TIMEOUT_S", 0.05)
    cfg = _config(tmp_path)
    reasoner, embedder = _wrappers(cfg)
    reasoner.primary.healthy = "slow"
    with _client(cfg, reasoner, embedder) as client:
        body = client.get("/health").json()
    assert body["reasoning"]["healthy"] is False
    assert body["embedding"]["healthy"] is True


def test_primary_that_turns_unhealthy_shows_after_a_refresh(tmp_path, monkeypatch):
    monkeypatch.setattr("agentb.server.HEALTH_PROVIDERS_REFRESH_S", 0.01, raising=False)
    cfg = _config(tmp_path)
    reasoner, embedder = _wrappers(cfg)
    with _client(cfg, reasoner, embedder) as client:
        assert client.get("/health").json()["status"] == "ok"
        embedder.primary.healthy = False
        body = _wait_for(client, lambda b: b["embedding"]["healthy"] is False)
    assert body["embedding"]["healthy"] is False
    assert body["status"] == "degraded"


def test_probe_that_raises_reports_unhealthy_and_the_loop_lives_on(tmp_path, monkeypatch):
    monkeypatch.setattr("agentb.server.HEALTH_PROVIDERS_REFRESH_S", 0.01, raising=False)
    cfg = _config(tmp_path)
    reasoner, embedder = _wrappers(cfg)
    with _client(cfg, reasoner, embedder) as client:
        reasoner.primary.healthy = RuntimeError("probe blew up")
        body = _wait_for(client, lambda b: b["reasoning"]["healthy"] is False)
        assert body["reasoning"]["healthy"] is False, "a probe that raised was reported healthy"
        # Still refreshing after the raise: recovery shows up too.
        reasoner.primary.healthy = True
        body = _wait_for(client, lambda b: b["reasoning"]["healthy"] is True)
    assert body["reasoning"]["healthy"] is True, "the refresh loop died on a raise"
    assert body["status"] == "ok"
