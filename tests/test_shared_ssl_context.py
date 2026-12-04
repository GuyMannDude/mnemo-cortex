"""Every httpx client in agentb shares ONE TLS context, built once per process.

Snag (#7670): httpx builds a fresh SSL context for every client it constructs,
loading the whole CA bundle synchronously on the event loop. Measured on the
Windows host (#7667): ~200 ms per client, and agentb built a client per
generate / embed / health probe, so every provider call stalled the loop
(the ~0.3 s /health pause every 30 s after #7655). Linux pays ~4 ms.

A "build" here is one call to ssl.create_default_context, which is what
httpx.create_ssl_context runs for verify=True. No real network: requests go to
a patched AsyncClient.send.
"""
from __future__ import annotations

import ast
import ssl
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from agentb import providers
from agentb.config import (
    AgentBConfig, ResilientProviderConfig, ProviderConfig,
    CacheConfig, ServerConfig, ClassificationConfig, DEFAULT_PERSONAS,
)

AGENTB = Path(providers.__file__).parent
VEC = [0.0] * 768
VEC[0] = 1.0


def _clear_cache():
    # getattr: on the pre-fix source the function does not exist, and the
    # tests below must fail on their counts there, not on an import.
    clear = getattr(getattr(providers, "shared_ssl_context", None), "cache_clear", None)
    if clear is not None:
        clear()


@pytest.fixture
def builds(monkeypatch):
    """Counts SSL context builds; starts and ends with an empty cache."""
    _clear_cache()
    calls = []
    real = ssl.create_default_context

    def counting(*a, **k):
        calls.append(1)
        return real(*a, **k)

    monkeypatch.setattr(ssl, "create_default_context", counting)
    yield calls
    _clear_cache()


@pytest.fixture
def sends(monkeypatch):
    """Every request answers 200 with a body any provider can parse far
    enough; records the URL. Nothing leaves the process."""
    urls = []

    async def fake_send(self, request, **kwargs):
        urls.append(str(request.url))
        return httpx.Response(200, json={"embeddings": [VEC]}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", fake_send)
    return urls


async def _call_every_provider():
    """One generate / embed / health_check per provider class, both
    HuggingFace paths, and the embedder alert: every client site in
    providers.py. Parse errors are expected and swallowed; only client
    construction matters here."""
    calls = []
    for cls in providers.REASONING_MAP.values():
        p = cls(ProviderConfig(provider="x", model="m", api_key="k", api_base="http://127.0.0.1:9"))
        calls += [p.generate("hi"), p.health_check()]
    for cls in providers.EMBEDDING_MAP.values():
        p = cls(ProviderConfig(provider="x", model="m", api_key="k", api_base="http://127.0.0.1:9"))
        calls += [p.embed("hi"), p.health_check()]
    hosted_hf = providers.HuggingFaceEmbedding(ProviderConfig(provider="huggingface", model="m", api_key="k"))
    calls += [hosted_hf.embed("hi"), hosted_hf.health_check()]
    calls.append(providers._EmbedAlerter().scream("test"))
    for c in calls:
        try:
            await c
        except Exception:
            pass


@pytest.mark.asyncio
async def test_many_provider_calls_build_at_most_one_context(builds, sends, monkeypatch):
    monkeypatch.setenv("MNEMO_ALERT_DISCORD_WEBHOOK", "http://127.0.0.1:9/hook")
    await _call_every_provider()
    await _call_every_provider()
    # Presence: the clients really were built and really sent.
    assert len(sends) >= 30, f"only {len(sends)} requests reached the fake: the calls did not run"
    assert len(builds) <= 1, f"{len(sends)} provider requests built {len(builds)} SSL contexts"


def _config(tmp_path):
    return AgentBConfig(
        reasoning=ResilientProviderConfig(primary=ProviderConfig(
            provider="ollama", model="x", api_base="http://127.0.0.1:9")),
        embedding=ResilientProviderConfig(primary=ProviderConfig(
            provider="ollama", model="nomic-embed-text", api_base="http://127.0.0.1:9")),
        cache=CacheConfig(), server=ServerConfig(host="127.0.0.1", port=50099),
        data_dir=str(tmp_path),
        classification=ClassificationConfig(enabled=False),
        personas=dict(DEFAULT_PERSONAS),
    )


class _NoNetPrimary:
    """A provider that makes no httpx client at all."""

    def __init__(self, provider):
        self.config = ProviderConfig(provider=provider, model="fake")
        self.label = f"{provider}/fake"

    async def health_check(self):
        return True

    async def embed(self, text, task_type="document"):
        return list(VEC)

    async def generate(self, prompt, system="", max_tokens=2048):
        return "x"


def _app(cfg, reasoner=None, embedder=None):
    from agentb.server import create_app
    from agentb.providers import create_resilient_embedding, create_resilient_reasoning
    reasoner = reasoner or create_resilient_reasoning(cfg.reasoning)
    embedder = embedder or create_resilient_embedding(cfg.embedding)
    with patch("agentb.server.create_resilient_reasoning", return_value=reasoner), \
         patch("agentb.server.create_resilient_embedding", return_value=embedder):
        return create_app(cfg)


def test_startup_builds_the_context_before_serving(tmp_path, builds, monkeypatch):
    """Even when no provider call needs it, startup builds the context, so
    its first build never lands on a request or a refresh."""
    monkeypatch.setattr("agentb.server.HEALTH_PROVIDERS_REFRESH_S", 3600, raising=False)
    from agentb.providers import create_resilient_embedding, create_resilient_reasoning
    cfg = _config(tmp_path)
    reasoner = create_resilient_reasoning(cfg.reasoning)
    embedder = create_resilient_embedding(cfg.embedding)
    reasoner.primary = _NoNetPrimary("reasoning")
    embedder.primary = _NoNetPrimary("embedding")
    with TestClient(_app(cfg, reasoner, embedder)) as client:
        assert len(builds) == 1, f"startup built {len(builds)} SSL contexts, want 1"
        assert client.get("/health").status_code == 200
    assert len(builds) == 1


def test_health_refresh_after_startup_builds_none(tmp_path, builds, sends, monkeypatch):
    """Real Ollama providers, real wrappers: the startup probe and every
    timed refresh after it construct real clients and build no context."""
    monkeypatch.setattr("agentb.server.HEALTH_PROVIDERS_REFRESH_S", 0.01, raising=False)
    cfg = _config(tmp_path)
    with TestClient(_app(cfg)):
        after_startup = len(builds)
        probes_at_start = sum("/api/tags" in u for u in sends)
        end = time.monotonic() + 10
        while sum("/api/tags" in u for u in sends) < probes_at_start + 4 and time.monotonic() < end:
            time.sleep(0.02)
        refresh_probes = sum("/api/tags" in u for u in sends) - probes_at_start
        refresh_builds = len(builds) - after_startup
    assert probes_at_start >= 2, "the startup probe never reached the fake"
    assert refresh_probes >= 4, f"only {refresh_probes} refresh probes ran: the timer did not fire"
    assert after_startup == 1, f"startup built {after_startup} SSL contexts, want 1"
    assert refresh_builds == 0, f"{refresh_probes} refresh probes built {refresh_builds} SSL contexts"


CLIENT_NAMES = {"AsyncClient", "Client"}
EXCLUDED = {"mem0_bridge.py.retired-20260523"}  # retired, never imported
# httpx.get / post / ... build a throwaway client (and context) per call. The
# CLI, doctor, health, watcher and refresher still use them, off the server;
# the files the server and the providers run must not.
ONE_SHOT = {"get", "post", "put", "patch", "delete", "head", "options", "request", "stream"}
SERVER_PATH = {"providers.py", "server.py", "jev_live.py"}


def _client_calls(tree):
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr in CLIENT_NAMES \
                and isinstance(f.value, ast.Name) and f.value.id == "httpx":
            yield node


def _uses_shared(call):
    for kw in call.keywords:
        if kw.arg == "verify":
            v = kw.value
            return isinstance(v, ast.Call) and isinstance(v.func, ast.Name) \
                and v.func.id == "shared_ssl_context" and not v.args and not v.keywords
    return False


def test_every_httpx_client_in_agentb_uses_the_shared_context():
    """A 23rd client cannot slip in without verify=shared_ssl_context(), and
    no one-shot httpx.get/post lands in a server-path file. Scans agentb/*.py;
    the retired mem0 bridge is not a .py file and stays out."""
    sites, bare, imported, one_shot = [], [], [], []
    for path in sorted(AGENTB.glob("*.py")):
        assert path.name not in EXCLUDED
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "httpx" \
                    and any(a.name in CLIENT_NAMES for a in node.names):
                imported.append(f"{path.name}:{node.lineno}")
        if path.name in SERVER_PATH:
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                        and node.func.attr in ONE_SHOT and isinstance(node.func.value, ast.Name) \
                        and node.func.value.id == "httpx":
                    one_shot.append(f"{path.name}:{node.lineno}")
        for call in _client_calls(tree):
            sites.append(f"{path.name}:{call.lineno}")
            if not _uses_shared(call):
                bare.append(f"{path.name}:{call.lineno}")
    # Presence: the scan sees the known sites in all three files.
    files = {s.split(":")[0] for s in sites}
    assert {"providers.py", "server.py", "jev_live.py"} <= files, f"scan found sites only in {files}"
    assert len(sites) >= 22, f"scan found {len(sites)} client sites, expected at least 22"
    assert not imported, f"httpx client imported by name (the scan cannot see its calls): {imported}"
    assert not bare, f"httpx clients without verify=shared_ssl_context(): {bare}"
    assert not one_shot, f"one-shot httpx calls (a fresh SSL context each) on the server path: {one_shot}"


@pytest.mark.parametrize("env", [None, "SSL_CERT_FILE", "SSL_CERT_DIR"])
def test_ca_source_is_httpx_default_order(env, monkeypatch, tmp_path):
    """Same CA source as httpx's own verify=True: SSL_CERT_FILE, then
    SSL_CERT_DIR, then certifi. Never the OS store, never unverified."""
    import certifi
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    want = {None: {"cafile": certifi.where()},
            "SSL_CERT_FILE": {"cafile": certifi.where()},
            "SSL_CERT_DIR": {"capath": str(tmp_path)}}[env]
    if env:
        monkeypatch.setenv(env, next(iter(want.values())))
    seen = []
    real = ssl.create_default_context
    monkeypatch.setattr(ssl, "create_default_context",
                        lambda *a, **k: (seen.append((a, k)), real(*a, **k))[1])
    _clear_cache()
    try:
        ctx = providers.shared_ssl_context()
    finally:
        _clear_cache()
    assert seen == [((), want)], f"CA source {seen}, want {want}"
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


def test_import_builds_nothing_and_first_use_builds_once():
    """A CLI or migrate run that never starts the server still gets a context,
    on first use; importing the module builds none. A fresh interpreter, so
    no earlier test has imported or built anything."""
    code = (
        "import ssl\n"
        "n = []\n"
        "real = ssl.create_default_context\n"
        "ssl.create_default_context = lambda *a, **k: (n.append(1), real(*a, **k))[1]\n"
        "import agentb.providers as p, agentb.server, agentb.jev_live\n"
        "assert not n, f'import built {len(n)}'\n"
        "a = p.shared_ssl_context(); b = p.shared_ssl_context()\n"
        "assert a is b and len(n) == 1, len(n)\n"
        "assert a.verify_mode == ssl.CERT_REQUIRED and a.check_hostname\n"
        "print('ok', p.__file__)\n"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=AGENTB.parent,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout.startswith("ok " + str(AGENTB)), r.stdout
