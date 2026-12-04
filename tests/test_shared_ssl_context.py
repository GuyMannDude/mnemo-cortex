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


# A transport builds its own SSL context and a client handed one ignores its
# own verify=, so a transport is held to the same rule as a client.
CLIENT_NAMES = {"AsyncClient", "Client", "HTTPTransport", "AsyncHTTPTransport"}
EXCLUDED = {"mem0_bridge.py.retired-20260523"}  # retired, never imported
# httpx.get / post / ... build a throwaway client per call, and with it a fresh
# SSL context unless verify= hands them the shared one (#7703).
ONE_SHOT = {"get", "post", "put", "patch", "delete", "head", "options", "request", "stream"}
ONE_SHOT_FILES = {"cli.py", "doctor.py", "health.py", "refresher.py", "watcher.py"}


def _httpx_names(tree):
    """Every name the module httpx is bound to in this file: `import httpx`
    and `import httpx as hx`, at any depth (the CLI imports it inside
    functions)."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.asname or a.name for a in node.names if a.name == "httpx"}
    return names


def _httpx_calls(tree):
    """(kind, call) for every httpx.<Client|AsyncClient|get|post|...>(...)
    made through any name httpx is bound to."""
    names = _httpx_names(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in names:
            if f.attr in CLIENT_NAMES:
                yield "client", node
            elif f.attr in ONE_SHOT:
                yield "one_shot", node


def _uses_shared(call):
    for kw in call.keywords:
        if kw.arg == "verify":
            v = kw.value
            return isinstance(v, ast.Call) and isinstance(v.func, ast.Name) \
                and v.func.id == "shared_ssl_context" and not v.args and not v.keywords
    return False


def _scan(sources):
    """sources: {file name: source text}. Returns the census and every breach."""
    sites = {"client": [], "one_shot": []}
    bare, imported = [], []
    for name, text in sorted(sources.items()):
        tree = ast.parse(text, filename=name)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "httpx" \
                    and any(a.name in CLIENT_NAMES | ONE_SHOT for a in node.names):
                imported.append(f"{name}:{node.lineno}")
        for kind, call in _httpx_calls(tree):
            sites[kind].append(f"{name}:{call.lineno}")
            if not _uses_shared(call):
                bare.append(f"{name}:{call.lineno}")
    return sites, bare, imported


def _agentb_sources():
    out = {}
    # rglob: sub-packages (agentb/recall today) are held to the same rule.
    for path in sorted(AGENTB.rglob("*.py")):
        assert path.name not in EXCLUDED
        out[path.relative_to(AGENTB).as_posix()] = path.read_text(encoding="utf-8")
    return out


def test_every_httpx_client_in_agentb_uses_the_shared_context():
    """A 23rd client or a 25th one-shot call cannot slip in without
    verify=shared_ssl_context(), under httpx's own name or an alias. Scans
    every .py under agentb/, sub-packages included; the retired mem0 bridge is not a .py file and stays out."""
    sources = _agentb_sources()
    # Presence: the scan reaches below the top folder.
    assert any("/" in name for name in sources), "scan saw no file in a sub-package of agentb"
    sites, bare, imported = _scan(sources)
    # Presence: the scan sees the known sites in every file that has them.
    files = {s.split(":")[0] for s in sites["client"]}
    assert {"providers.py", "server.py", "jev_live.py"} <= files, f"client sites only in {files}"
    assert len(sites["client"]) >= 22, f"scan found {len(sites['client'])} client sites, expected at least 22"
    files = {s.split(":")[0] for s in sites["one_shot"]}
    assert ONE_SHOT_FILES <= files, f"one-shot sites only in {files}"
    assert len(sites["one_shot"]) >= 24, f"scan found {len(sites['one_shot'])} one-shot sites, expected at least 24"
    assert not imported, f"httpx client or call imported by name (the scan cannot see its calls): {imported}"
    assert not bare, f"httpx clients or one-shot calls without verify=shared_ssl_context(): {bare}"


@pytest.mark.parametrize("src", [
    "import httpx as hx\nhx.AsyncClient(timeout=1)\n",
    "import httpx as hx\nhx.get('http://x')\n",
    "def f():\n    import httpx as h2\n    return h2.post('http://x', verify=True)\n",
    "import httpx\nhttpx.stream('GET', 'http://x')\n",
    "from httpx import post\npost('http://x')\n",
    "from httpx import Client as C\nC()\n",
    "import httpx\nhttpx.AsyncClient(verify=shared_ssl_context(), transport=httpx.AsyncHTTPTransport(retries=2))\n",
])
def test_guard_catches_a_bare_site(src):
    """Control: the guard can fail. Each snippet is one breach; the same
    scan the real test runs must report it."""
    _, bare, imported = _scan({"snippet.py": src})
    assert bare or imported, f"guard missed: {src!r}"


def test_guard_passes_a_shared_site():
    """Control: the guard can pass, aliased or not."""
    src = ("import httpx as hx\nimport httpx\n"
           "hx.get('http://x', verify=shared_ssl_context())\n"
           "httpx.AsyncClient(verify=shared_ssl_context())\n")
    sites, bare, imported = _scan({"snippet.py": src})
    assert len(sites["one_shot"]) == 1 and len(sites["client"]) == 1
    assert not bare and not imported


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
        "import agentb.cli, agentb.doctor, agentb.health, agentb.watcher, agentb.refresher\n"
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


def test_cli_command_making_four_requests_builds_one_context():
    """`mnemo-cortex test` makes four one-shot requests (health, ingest,
    context, sessions). A fresh interpreter, real CLI, real httpx clients;
    only the transport is faked, so nothing leaves the process."""
    code = (
        "import ssl, httpx\n"
        "n = []\n"
        "real = ssl.create_default_context\n"
        "ssl.create_default_context = lambda *a, **k: (n.append(1), real(*a, **k))[1]\n"
        "sent = []\n"
        "def fake(self, request):\n"
        "    sent.append(str(request.url))\n"
        "    return httpx.Response(200, json={'status': 'ok', 'total_found': 0, 'hot': []})\n"
        "httpx.HTTPTransport.handle_request = fake\n"
        "import agentb.cli\n"
        "agentb.cli.main(['test'], standalone_mode=False)\n"
        "print('sent', len(sent), 'built', len(n), agentb.cli.__file__)\n"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=AGENTB.parent,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    last = r.stdout.strip().splitlines()[-1].split()
    assert last[4].startswith(str(AGENTB)), r.stdout[-500:]
    assert int(last[1]) == 4, f"the CLI sent {last[1]} requests, want 4: {r.stdout[-1500:]}"
    assert int(last[3]) == 1, f"4 CLI requests built {last[3]} SSL contexts, want 1"


def test_watcher_ingest_posts_build_at_most_one_context(builds, monkeypatch):
    """The session watcher posts every exchange to /ingest, for as long as it
    runs: the posts share one context."""
    import agentb.watcher as watcher
    sent = []

    def fake(self, request):
        sent.append(str(request.url))
        return httpx.Response(200, json={"status": "ok"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", fake)
    for i in range(3):
        assert watcher.ingest_exchange(f"p{i}", f"r{i}")
    assert watcher.check_mnemo_health()
    assert len(sent) == 4, f"only {len(sent)} requests reached the fake"
    assert len(builds) == 1, f"4 watcher requests built {len(builds)} SSL contexts, want 1"


@pytest.mark.parametrize("script", ["watcher.py", "refresher.py"])
def test_scripts_find_the_helper_without_the_package(script):
    """cli.py launches watcher.py and refresher.py by path, and the systemd
    example runs watcher.py under /usr/bin/python3, where agentb may not be
    installed. With the package unimportable, the script still loads and
    still shares one context. The script's own folder is sys.path[0], as it
    is when Python runs a file."""
    code = (
        "import sys, ssl\n"
        f"sys.path.insert(0, {str(AGENTB)!r})\n"
        "sys.modules['agentb'] = None\n"  # import agentb.* now raises ImportError
        "n = []\n"
        "real = ssl.create_default_context\n"
        "ssl.create_default_context = lambda *a, **k: (n.append(1), real(*a, **k))[1]\n"
        f"import {script[:-3]} as m\n"
        "a = m.shared_ssl_context(); b = m.shared_ssl_context()\n"
        "assert a is b and len(n) == 1, len(n)\n"
        "print('ok', m.__file__)\n"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=AGENTB.parent,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout.startswith("ok " + str(AGENTB / script)), r.stdout
