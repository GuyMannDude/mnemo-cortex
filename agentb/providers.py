"""
AgentB Provider Abstraction Layer v0.3.0
Pluggable backends with circuit-breaker fallback chains.
"""

import asyncio
import functools
import os
import ssl
import time
import logging
from abc import ABC, abstractmethod
from typing import Optional

import httpx

from agentb.config import ProviderConfig, ResilientProviderConfig

log = logging.getLogger("agentb.providers")


@functools.cache
def shared_ssl_context() -> ssl.SSLContext:
    """The one TLS context every httpx client agentb constructs passes as
    verify= (providers, server, Jev). One-shot httpx.get/post in the CLI,
    doctor, health, watcher and refresher still build their own.

    httpx builds a fresh context for every client it constructs, loading the
    whole CA bundle synchronously ON the event loop: ~4 ms on Linux, ~200 ms
    on the Windows host (#7667), on every provider call. This is the exact
    call httpx makes for verify=True, so SSL_CERT_FILE / SSL_CERT_DIR /
    certifi still decide the CA source, read once per process instead.
    Built on first use; the server builds it at startup, before serving.
    """
    return httpx.create_ssl_context()


class EmbeddingRefused(RuntimeError):
    """No embedder produced a valid index-dim vector, so the embed is REFUSED.

    Foundation-audit 4.5 (refuse-and-alert): on embedder outage or a wrong-dim
    fallback we refuse rather than write a mismatched/missing vector — never
    silently lose context, never corrupt the index. Subclasses RuntimeError so
    existing `except RuntimeError`/`except Exception` callers still catch it.
    """


def _same_model(a: str, b: str) -> bool:
    """Same embedding model ⇒ same vector space. Ollama treats "m" and
    "m:latest" as the same model, so strip only that implicit tag — two
    different explicit tags may be different weights and stay distinct."""
    def norm(m: str) -> str:
        return m[:-len(":latest")] if m.endswith(":latest") else m
    return norm(a) == norm(b)


def _require_vector(vec: list[float], label: str) -> list[float]:
    """An empty embedding is an ERROR, not a value. Providers used to return
    [] on a missing/empty response field; one such 200 then locked the
    resilient wrapper's dim to 0 and every later valid vector was rejected
    until restart (H4). Raise so the failure enters the normal retry/fallback
    path instead."""
    if not vec:
        raise RuntimeError(f"{label} returned an empty embedding")
    return vec


class _EmbedAlerter:
    """Rate-limited Discord 'scream' for embedder refusal. Fail-safe: a missing
    webhook or a failed post is logged, never raised — alerting must not add a
    second failure on top of the embedder being down."""

    _COOLDOWN = 300.0  # one alert per 5 min, so a sustained outage doesn't spam

    def __init__(self):
        self._last = 0.0

    async def scream(self, msg: str):
        now = time.time()
        if now - self._last < self._COOLDOWN:
            return
        self._last = now
        url = (os.environ.get("MNEMO_ALERT_DISCORD_WEBHOOK")
               or os.environ.get("MNEMO_DREAM_DISCORD_WEBHOOK")
               or os.environ.get("DISCORD_WEBHOOK_URL"))
        if not url:
            log.error(f"[ALERT no-webhook] {msg}")
            return
        try:
            async with httpx.AsyncClient(timeout=5.0, verify=shared_ssl_context()) as c:
                await c.post(url, json={"content": f"🚨 Mnemo embedder: {msg}"})
        except Exception as e:
            log.error(f"Discord embedder-alert post failed: {e}")


_alerter = _EmbedAlerter()


# ─────────────────────────────────────────────
#  Base Classes
# ─────────────────────────────────────────────

class Reply(str):
    """A reply's text that also says whether the provider cut it at max_tokens.

    It is a str, so every caller that wants the text alone is unchanged. A
    reasoning model can spend the whole max_tokens budget thinking and hand
    back empty or cut text (OpenRouter: finish_reason "length"); a caller that
    needs a whole answer checks `truncated` (#7256)."""

    truncated: bool = False

    def __new__(cls, text, truncated: bool = False):
        obj = super().__new__(cls, text or "")
        obj.truncated = bool(truncated)
        return obj


class ReasoningProvider(ABC):
    def __init__(self, config: ProviderConfig):
        self.config = config

    @abstractmethod
    async def generate(self, prompt: str, system: str = "", max_tokens: int = 2048) -> str:
        pass

    @abstractmethod
    async def health_check(self) -> bool:
        pass

    @property
    def label(self) -> str:
        return f"{self.config.provider}/{self.config.model}"


def _dimensions_field(config) -> dict:
    """The OpenAI-style `dimensions` field for an /embeddings request.

    Mnemo's index holds EMBED_DIM numbers per memory. OpenAI's
    text-embedding-3 models answer 1536 / 3072 unless asked, so they are asked
    for EMBED_DIM by default. Other models get the field only when the config
    sets extra.dimensions: OpenAI-compatible servers (vLLM and others) reject
    it for models that cannot shorten their vectors. extra.dimensions: 0
    sends nothing."""
    extra = config.extra or {}  # `extra:` left empty in YAML loads as None
    if "dimensions" in extra:
        n = int(extra["dimensions"])
        return {"dimensions": n} if n > 0 else {}
    if config.model.rsplit("/", 1)[-1].startswith("text-embedding-3"):
        from agentb.vec import EMBED_DIM
        return {"dimensions": EMBED_DIM}
    return {}


# The startup check holds /health closed while it waits, and robot-install.sh
# gives the new server 15 s to answer /health. 8 s leaves 7 s for import and
# app start (about 1-2.5 s measured). A check that times out is skipped, which
# is the safe side. tests/test_embed_dimensions.py pins the pair.
PROBE_TIMEOUT_S = 8.0


async def probe_embedding_dim(embedder, timeout: float = PROBE_TIMEOUT_S) -> Optional[str]:
    """Embed one short string with the primary embedder at startup.

    Returns a plain-words refusal when the model's vector size is not the
    index's (every save would fail later with a 500), else None. An embedder
    that cannot be reached or errors is NOT a refusal: outages are the
    resilient layer's job and the server should still start."""
    from agentb.vec import EMBED_DIM
    primary = getattr(embedder, "primary", embedder)
    label = getattr(primary, "label", "the embedder")
    try:
        vec = await asyncio.wait_for(primary.embed("Mnemo startup check", task_type="query"), timeout)
        n = len(vec)
    except Exception as e:
        log.warning(f"Startup embedding check skipped: {label} did not answer ({e!r})")
        return None
    if n == EMBED_DIM:
        return None
    # Only the setting this provider's embedder actually reads.
    provider = getattr(getattr(primary, "config", None), "provider", "")
    shorten = {
        "google": f" Or set embedding extra.output_dimensionality: {EMBED_DIM}.",
        "openai": f" Or, if this model can shorten its vectors, set embedding extra.dimensions: {EMBED_DIM}.",
        "openrouter": f" Or, if this model can shorten its vectors, set embedding extra.dimensions: {EMBED_DIM}.",
    }.get(provider, "")
    return (f"{label} returns {n} numbers per memory; Mnemo's index holds {EMBED_DIM}. "
            f"Use Ollama nomic-embed-text, or OpenAI text-embedding-3-small / -large "
            f"(Mnemo asks them for {EMBED_DIM}).{shorten}")


class EmbeddingProvider(ABC):
    def __init__(self, config: ProviderConfig):
        self.config = config

    @abstractmethod
    async def embed(self, text: str, *, task_type: str = "document") -> list[float]:
        # task_type: "query" for retrieval queries, "document" for stored
        # content. Default "document" — a call site that forgets to thread it
        # degrades to the (already-correct) document case, never mis-prefixes
        # a query. Providers that don't distinguish task types ignore it.
        pass

    @abstractmethod
    async def health_check(self) -> bool:
        pass

    @property
    def label(self) -> str:
        return f"{self.config.provider}/{self.config.model}"


# ─────────────────────────────────────────────
#  Circuit Breaker
# ─────────────────────────────────────────────

class CircuitBreaker:
    """Tracks failures and skips unhealthy providers."""

    def __init__(self, threshold: int = 3, cooldown: float = 60.0):
        self.threshold = threshold
        self.cooldown = cooldown
        self.failure_count = 0
        self.last_failure_time = 0.0
        self.is_open = False

    def record_success(self):
        self.failure_count = 0
        self.is_open = False

    def record_failure(self):
        self.failure_count += 1
        self.last_failure_time = time.time()
        if self.failure_count >= self.threshold:
            self.is_open = True

    def should_skip(self) -> bool:
        if not self.is_open:
            return False
        elapsed = time.time() - self.last_failure_time
        if elapsed >= self.cooldown:
            self.is_open = False
            self.failure_count = 0
            return False
        return True

    @property
    def retry_in(self) -> float:
        if not self.is_open:
            return 0.0
        elapsed = time.time() - self.last_failure_time
        return max(0.0, self.cooldown - elapsed)


# ─────────────────────────────────────────────
#  Resilient Wrappers (fallback chains)
# ─────────────────────────────────────────────

class ResilientReasoning:
    """Reasoning provider with circuit-breaker fallback chain."""

    def __init__(self, config: ResilientProviderConfig):
        self.config = config
        self.primary = _create_reasoning(config.primary)
        self.fallbacks = [_create_reasoning(fb) for fb in config.fallbacks]
        self.breaker = CircuitBreaker(config.circuit_breaker_threshold, config.circuit_breaker_cooldown)
        self.active_label = self.primary.label
        self.failed_over = False

    async def generate(self, prompt: str, system: str = "", max_tokens: int = 2048,
                       *, use_breaker: bool = True) -> str:
        # Batch callers (the nightly dreamer reclassification pass, batch
        # writebacks) pass use_breaker=False: they hit the same reasoning backend
        # as the live preflight/classify path but must NOT share its circuit-breaker
        # state. A large batch must not be able to trip the breaker (degrading live
        # preflight) or be blocked by it, and must not perturb live /health
        # reporting. (batch-vs-live breaker isolation doctrine.)
        if use_breaker and self.breaker.should_skip():
            log.info(f"Primary reasoning skipped (circuit open, retry in {self.breaker.retry_in:.0f}s)")
        else:
            try:
                result = await self.primary.generate(prompt, system, max_tokens)
                if use_breaker:
                    self.breaker.record_success()
                    self.active_label = self.primary.label
                    self.failed_over = False
                return result
            except Exception as e:
                if use_breaker:
                    self.breaker.record_failure()
                log.warning(f"Primary reasoning failed ({self.primary.label}): {e}")

        # Try fallbacks in order
        for i, fb in enumerate(self.fallbacks):
            try:
                result = await fb.generate(prompt, system, max_tokens)
                if use_breaker:
                    self.active_label = fb.label
                    self.failed_over = True
                log.info(f"Reasoning served by fallback [{i}]: {fb.label}")
                return result
            except Exception as e:
                log.warning(f"Fallback [{i}] reasoning failed ({fb.label}): {e}")

        raise RuntimeError("All reasoning providers failed (primary + all fallbacks)")

    async def health_check(self) -> bool:
        # Reports PRIMARY health (truthfully — the probe is real now), so a dead
        # or 401'ing primary surfaces as degraded instead of hiding behind the
        # fallback. A real network call: the server runs it on a timer, never
        # inside a /health request.
        return await self.primary.health_check()

    @property
    def status(self) -> dict:
        return {
            "primary": self.primary.label,
            "active": self.active_label,
            "failed_over": self.failed_over,
            "circuit_open": self.breaker.is_open,
            "primary_retry_in": f"{self.breaker.retry_in:.0f}s" if self.breaker.is_open else None,
            "fallback_count": len(self.fallbacks),
        }


class ResilientEmbedding:
    """Embedding provider with circuit-breaker fallback chain."""

    # Floor for adaptive halving on input-too-long. Mirrors vec.embed_with_adaptive_truncation.
    ADAPTIVE_MIN_CHARS = 500

    def __init__(self, config: ResilientProviderConfig):
        self.config = config
        self.primary = _create_embedding(config.primary)
        self.fallbacks = [_create_embedding(fb) for fb in config.fallbacks]
        self.breaker = CircuitBreaker(config.circuit_breaker_threshold, config.circuit_breaker_cooldown)
        self.active_label = self.primary.label
        self.failed_over = False
        # Index dimension lock (4.5): self-calibrated from the first successful
        # PRIMARY embed (the source of truth). Any later vector — primary or
        # fallback — must match it, else it's rejected so a wrong-dim fallback
        # can never reach the index. vec.EMBED_DIM is the deeper backstop.
        self._locked_dim: Optional[int] = None

    def _check_dim(self, vec: list[float], label: str, *, is_primary: bool) -> Optional[list[float]]:
        """Return `vec` if its dimension is safe for the index, else None.

        The lock self-calibrates from the first successful PRIMARY embed. Until
        then — cold start, where the primary has never succeeded (e.g. a restart
        during a primary outage) — a fallback is validated against vec's hard
        EMBED_DIM, so a wrong-dim fallback can never reach the index even before
        the lock is set."""
        n = len(vec)
        if n == 0:
            # Belt-and-suspenders under _require_vector: an empty vector must
            # never lock the dim to 0 (which bricked all embeds until restart).
            log.error(f"{label} returned an empty vector; rejecting")
            return None
        if self._locked_dim is None:
            if is_primary:
                self._locked_dim = n
                return vec
            from agentb.vec import EMBED_DIM
            if n == EMBED_DIM:
                return vec
            log.error(
                f"{label} cold-start fallback dim {n} != index dim {EMBED_DIM}; "
                f"rejecting to protect the index (4.5)"
            )
            return None
        if n == self._locked_dim:
            return vec
        log.error(
            f"{label} returned dim {n} != locked index dim {self._locked_dim}; "
            f"rejecting this vector to protect the index (4.5)"
        )
        return None

    async def _try_embed_adaptive(self, provider, text: str, *, task_type: str = "document") -> list[float]:
        """Embed via one provider, halving input on HTTP 400 (context-length).

        An input-too-long 400 is a property of the input, not the provider —
        retrying on a different provider with the same text will fail the same
        way (and pollute the circuit breaker). Halve and retry the same
        provider until success or we hit the min_chars floor, then re-raise.
        """
        current = text
        while True:
            try:
                return await provider.embed(current, task_type=task_type)
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 400 and len(current) > self.ADAPTIVE_MIN_CHARS:
                    new_len = max(self.ADAPTIVE_MIN_CHARS, len(current) // 2)
                    log.warning(
                        f"Embed 400 at {len(current)} chars on {provider.label}; "
                        f"halving to {new_len} (input too long, not a provider failure)"
                    )
                    current = current[:new_len]
                    continue
                raise

    async def embed(self, text: str, *, use_breaker: bool = True, task_type: str = "document") -> list[float]:
        # Batch callers (e.g. the nightly dreamer) pass use_breaker=False: they
        # hit the same embedding backend as the live /context path but must NOT
        # share its circuit-breaker failure state. A large batch must not be
        # able to trip the breaker (poisoning live reads) or be blocked by it,
        # and its provider-health flags must not perturb live /health reporting.
        # (batch-vs-live breaker isolation doctrine.)
        if use_breaker and self.breaker.should_skip():
            log.info(f"Primary embedding skipped (circuit open, retry in {self.breaker.retry_in:.0f}s)")
        else:
            try:
                result = await self._try_embed_adaptive(self.primary, text, task_type=task_type)
                checked = self._check_dim(result, self.primary.label, is_primary=True)
                if checked is not None:
                    if use_breaker:
                        self.breaker.record_success()
                        self.active_label = self.primary.label
                        self.failed_over = False
                    return checked
                # Wrong-dim primary = misconfig, not an outage — don't trip the
                # breaker; fall through to fallbacks, then refuse.
            except Exception as e:
                if use_breaker:
                    self.breaker.record_failure()
                log.warning(f"Primary embedding failed ({self.primary.label}): {e}")

        for i, fb in enumerate(self.fallbacks):
            # H5: task_type="document" vectors get WRITTEN into the index. A
            # different-model fallback embeds in a different vector SPACE —
            # matching dimension or not, cosine against it is meaningless, so
            # storing it corrupts recall (migrate.py calls this "the exact
            # corruption this reindex exists to remove"). Store path: only a
            # same-model fallback (a mirror of the primary) may serve. Query
            # path: any dim-safe fallback may serve — degraded recall for the
            # outage window, nothing durable written.
            if task_type == "document" and not _same_model(fb.config.model, self.primary.config.model):
                log.warning(
                    f"Fallback [{i}] ({fb.label}) skipped for store-path embed: "
                    f"different model than primary ({self.primary.label}) would "
                    f"write foreign-space vectors into the index"
                )
                continue
            try:
                result = await self._try_embed_adaptive(fb, text, task_type=task_type)
                checked = self._check_dim(result, fb.label, is_primary=False)
                if checked is None:
                    continue  # wrong-dim fallback rejected — would corrupt the index
                if use_breaker:
                    self.active_label = fb.label
                    self.failed_over = True
                log.info(f"Embedding served by fallback [{i}]: {fb.label}")
                return checked
            except Exception as e:
                log.warning(f"Fallback [{i}] embedding failed ({fb.label}): {e}")

        # 4.5 refuse-and-alert: nothing produced a valid index-dim vector. Scream
        # on Discord and refuse — never write a missing/wrong-dim vector.
        await _alerter.scream(
            f"no embedder produced a valid {self._locked_dim or '?'}-dim vector — REFUSING new "
            f"saves to protect the index (primary={self.primary.label}, {len(self.fallbacks)} fallback(s)). "
            "Recall + writes will error until the embedder is back."
        )
        raise EmbeddingRefused(
            f"No embedder produced a valid index-dim vector "
            f"(primary={self.primary.label} + {len(self.fallbacks)} fallback(s)); save refused."
        )

    async def health_check(self) -> bool:
        # Reports PRIMARY health truthfully (real probe); see ResilientReasoning.
        return await self.primary.health_check()

    @property
    def status(self) -> dict:
        return {
            "primary": self.primary.label,
            "active": self.active_label,
            "failed_over": self.failed_over,
            "circuit_open": self.breaker.is_open,
            "primary_retry_in": f"{self.breaker.retry_in:.0f}s" if self.breaker.is_open else None,
            "fallback_count": len(self.fallbacks),
        }


# ─────────────────────────────────────────────
#  Provider Implementations
# ─────────────────────────────────────────────

class OllamaReasoning(ReasoningProvider):
    async def generate(self, prompt: str, system: str = "", max_tokens: int = 2048) -> str:
        import httpx
        payload = {"model": self.config.model, "prompt": prompt, "stream": False,
                   # Qwen3 spends num_predict on hidden reasoning unless this is
                   # disabled. Small structured callers (classification uses 8
                   # tokens) then receive an empty response during failover.
                   "think": False,
                   "options": {"temperature": 0.3, "num_predict": max_tokens}}
        if system:
            payload["system"] = system
        async with httpx.AsyncClient(timeout=self.config.timeout, verify=shared_ssl_context()) as client:
            resp = await client.post(f"{self.config.api_base}/api/generate", json=payload)
            resp.raise_for_status()
            data = resp.json()
            return Reply(data.get("response"), data.get("done_reason") == "length")

    async def health_check(self) -> bool:
        import httpx
        try:
            async with httpx.AsyncClient(timeout=5.0, verify=shared_ssl_context()) as client:
                return (await client.get(f"{self.config.api_base}/api/tags")).status_code == 200
        except Exception:
            return False


# nomic-embed-text requires task-instruction prefixes and ollama does NOT add
# them automatically — un-prefixed embeds compress the similarity band (~0.49–
# 0.62 measured live) so on-topic and noise overlap. The prefix rides only the
# API payload, never the caller's text, so stored snippets stay un-prefixed.
# Strict dict access: an unknown task_type is a caller bug — fail loud.
_NOMIC_PREFIX = {"query": "search_query: ", "document": "search_document: "}


class OllamaEmbedding(EmbeddingProvider):
    async def embed(self, text: str, *, task_type: str = "document") -> list[float]:
        import httpx
        payload_text = f"{_NOMIC_PREFIX[task_type]}{text}"
        async with httpx.AsyncClient(timeout=15.0, verify=shared_ssl_context()) as client:
            resp = await client.post(f"{self.config.api_base}/api/embed",
                                     json={"model": self.config.model, "input": payload_text})
            resp.raise_for_status()
            embeddings = resp.json().get("embeddings") or [[]]
            return _require_vector(embeddings[0], self.label)

    async def health_check(self) -> bool:
        import httpx
        try:
            async with httpx.AsyncClient(timeout=5.0, verify=shared_ssl_context()) as client:
                return (await client.get(f"{self.config.api_base}/api/tags")).status_code == 200
        except Exception:
            return False


class OpenAIReasoning(ReasoningProvider):
    def _url(self):
        return self.config.api_base or "https://api.openai.com/v1"

    async def generate(self, prompt: str, system: str = "", max_tokens: int = 2048) -> str:
        import httpx
        headers = {"Authorization": f"Bearer {self.config.api_key}", "Content-Type": "application/json"}
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        async with httpx.AsyncClient(timeout=self.config.timeout, verify=shared_ssl_context()) as client:
            resp = await client.post(f"{self._url()}/chat/completions", headers=headers,
                                     json={"model": self.config.model, "messages": messages,
                                           "max_tokens": max_tokens, "temperature": 0.3})
            resp.raise_for_status()
            choice = resp.json()["choices"][0]
            return Reply(choice["message"].get("content"), choice.get("finish_reason") == "length")

    async def health_check(self) -> bool:
        import httpx
        try:
            async with httpx.AsyncClient(timeout=5.0, verify=shared_ssl_context()) as client:
                return (await client.get(f"{self._url()}/models",
                                         headers={"Authorization": f"Bearer {self.config.api_key}"})).status_code == 200
        except Exception:
            return False


class OpenAIEmbedding(EmbeddingProvider):
    def _url(self):
        return self.config.api_base or "https://api.openai.com/v1"

    async def embed(self, text: str, *, task_type: str = "document") -> list[float]:
        import httpx
        headers = {"Authorization": f"Bearer {self.config.api_key}", "Content-Type": "application/json"}
        async with httpx.AsyncClient(timeout=15.0, verify=shared_ssl_context()) as client:
            resp = await client.post(f"{self._url()}/embeddings", headers=headers,
                                     json={"model": self.config.model, "input": text,
                                           **_dimensions_field(self.config)})
            resp.raise_for_status()
            return _require_vector(resp.json()["data"][0]["embedding"], self.label)

    async def health_check(self) -> bool:
        import httpx
        try:
            async with httpx.AsyncClient(timeout=5.0, verify=shared_ssl_context()) as client:
                return (await client.get(f"{self._url()}/models",
                                         headers={"Authorization": f"Bearer {self.config.api_key}"})).status_code == 200
        except Exception:
            return False


class AnthropicReasoning(ReasoningProvider):
    async def generate(self, prompt: str, system: str = "", max_tokens: int = 2048) -> str:
        import httpx
        headers = {"x-api-key": self.config.api_key, "anthropic-version": "2023-06-01",
                   "Content-Type": "application/json"}
        payload = {"model": self.config.model, "max_tokens": max_tokens,
                   "messages": [{"role": "user", "content": prompt}]}
        if system:
            payload["system"] = system
        base = self.config.api_base or "https://api.anthropic.com/v1"
        async with httpx.AsyncClient(timeout=self.config.timeout, verify=shared_ssl_context()) as client:
            resp = await client.post(f"{base}/messages", json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
            # Newer Claude models think by default, so a thinking block can come
            # before the answer. Only text blocks carry it (same as mnemo-dream).
            blocks = data.get("content")
            cut = data.get("stop_reason") == "max_tokens"
            if not isinstance(blocks, list):
                return Reply("", cut)
            return Reply("".join(
                b.get("text", "") for b in blocks
                if isinstance(b, dict) and b.get("type") == "text"
            ), cut)

    async def health_check(self) -> bool:
        # Real auth probe (v4.1) — GET /models is free and 401s on a bad key.
        # bool(api_key) was the Session-73 trap: a key STRING is not a working
        # key. Fail closed on any error so a dead primary screams as degraded
        # instead of hiding behind the fallback.
        if not self.config.api_key:
            return False
        base = self.config.api_base or "https://api.anthropic.com/v1"
        try:
            async with httpx.AsyncClient(timeout=10.0, verify=shared_ssl_context()) as client:
                resp = await client.get(
                    f"{base}/models",
                    headers={"x-api-key": self.config.api_key,
                             "anthropic-version": "2023-06-01"})
            return resp.status_code == 200
        except Exception as e:
            log.warning(f"Anthropic auth probe failed: {e}")
            return False


async def _google_auth_ok(config: ProviderConfig) -> bool:
    """Real auth probe for a Google AI key: GET /models is free and rejects a
    bad key. Fail closed (see _openrouter_auth_ok for the rationale)."""
    if not config.api_key:
        return False
    base = config.api_base or "https://generativelanguage.googleapis.com/v1beta"
    try:
        async with httpx.AsyncClient(timeout=10.0, verify=shared_ssl_context()) as client:
            resp = await client.get(f"{base}/models", params={"pageSize": 1},
                                    headers={"x-goog-api-key": config.api_key})
        return resp.status_code == 200
    except Exception as e:
        log.warning(f"Google auth probe failed: {e}")
        return False


async def _openrouter_auth_ok(config: ProviderConfig) -> bool:
    """Real auth probe for an OpenRouter key: GET /key → 200 iff the key
    authenticates. A non-empty key STRING is not proof it works — that was the
    Session-73 trap: health_check returned bool(api_key), so /health reported
    `reasoning healthy/openrouter` while every real call 401'd and silently failed
    over to ollama, and a transient 401 looked like a dead key for hours. The /key
    endpoint is credit-free, so probing it is cheap. Any non-200 or network error
    → unhealthy (fail closed, so the problem screams instead of hiding)."""
    if not config.api_key:
        return False
    base = config.api_base or "https://openrouter.ai/api/v1"
    try:
        async with httpx.AsyncClient(timeout=10.0, verify=shared_ssl_context()) as client:
            resp = await client.get(f"{base}/key",
                                    headers={"Authorization": f"Bearer {config.api_key}"})
        return resp.status_code == 200
    except Exception as e:
        log.warning(f"OpenRouter auth probe failed: {e}")
        return False


class OpenRouterReasoning(ReasoningProvider):
    async def generate(self, prompt: str, system: str = "", max_tokens: int = 2048) -> str:
        import httpx
        headers = {"Authorization": f"Bearer {self.config.api_key}", "Content-Type": "application/json",
                   "HTTP-Referer": "https://github.com/GuyMannDude/mnemo-cortex", "X-Title": "Mnemo Cortex"}
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        base = self.config.api_base or "https://openrouter.ai/api/v1"
        async with httpx.AsyncClient(timeout=self.config.timeout, verify=shared_ssl_context()) as client:
            resp = await client.post(f"{base}/chat/completions", headers=headers,
                                     json={"model": self.config.model, "messages": messages,
                                           "max_tokens": max_tokens, "temperature": 0.3})
            resp.raise_for_status()
            choice = resp.json()["choices"][0]
            return Reply(choice["message"].get("content"), choice.get("finish_reason") == "length")

    async def health_check(self) -> bool:
        return await _openrouter_auth_ok(self.config)


class OpenRouterEmbedding(EmbeddingProvider):
    async def embed(self, text: str, *, task_type: str = "document") -> list[float]:
        import httpx
        headers = {"Authorization": f"Bearer {self.config.api_key}", "Content-Type": "application/json"}
        base = self.config.api_base or "https://openrouter.ai/api/v1"
        async with httpx.AsyncClient(timeout=15.0, verify=shared_ssl_context()) as client:
            resp = await client.post(f"{base}/embeddings", headers=headers,
                                     json={"model": self.config.model, "input": text,
                                           **_dimensions_field(self.config)})
            resp.raise_for_status()
            return _require_vector(resp.json()["data"][0]["embedding"], self.label)

    async def health_check(self) -> bool:
        return await _openrouter_auth_ok(self.config)


class GoogleReasoning(ReasoningProvider):
    async def generate(self, prompt: str, system: str = "", max_tokens: int = 2048) -> str:
        import httpx
        base = self.config.api_base or "https://generativelanguage.googleapis.com/v1beta"
        # v4.25.3 (inspection #3): the key rides in a header, never the URL --
        # httpx logs every request URL at INFO and puts it in error text.
        url = f"{base}/models/{self.config.model}:generateContent"
        payload = {"contents": [{"parts": [{"text": prompt}]}]}
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        async with httpx.AsyncClient(timeout=self.config.timeout, verify=shared_ssl_context()) as client:
            resp = await client.post(url, json=payload,
                                     headers={"x-goog-api-key": self.config.api_key})
            resp.raise_for_status()
            candidates = resp.json().get("candidates", [])
            if candidates:
                cut = candidates[0].get("finishReason") == "MAX_TOKENS"
                parts = candidates[0].get("content", {}).get("parts", [])
                return Reply(parts[0].get("text", "") if parts else "", cut)
            return Reply("")

    async def health_check(self) -> bool:
        return await _google_auth_ok(self.config)


class GoogleEmbedding(EmbeddingProvider):
    async def embed(self, text: str, *, task_type: str = "document") -> list[float]:
        import httpx
        base = self.config.api_base or "https://generativelanguage.googleapis.com/v1beta"
        url = f"{base}/models/{self.config.model}:embedContent"  # key in header (inspection #3)
        # No text prefix (nomic-specific) — map to Gemini's native taskType
        # param instead so fallback embeds are task-correct too.
        payload: dict = {
            "content": {"parts": [{"text": text}]},
            "taskType": "RETRIEVAL_QUERY" if task_type == "query" else "RETRIEVAL_DOCUMENT",
        }
        # Matryoshka truncation: gemini-embedding-* models output 3072 dims natively
        # but support outputDimensionality to truncate. Set extra.output_dimensionality
        # in config to match the consumer's vec store width (e.g. 768 for nomic compat).
        if (od := self.config.extra.get("output_dimensionality")):
            payload["outputDimensionality"] = int(od)
        async with httpx.AsyncClient(timeout=15.0, verify=shared_ssl_context()) as client:
            resp = await client.post(url, json=payload,
                                     headers={"x-goog-api-key": self.config.api_key})
            resp.raise_for_status()
            return _require_vector(
                resp.json().get("embedding", {}).get("values", []), self.label)

    async def health_check(self) -> bool:
        return await _google_auth_ok(self.config)


class HuggingFaceEmbedding(EmbeddingProvider):
    async def embed(self, text: str, *, task_type: str = "document") -> list[float]:
        import httpx
        if self.config.api_base:
            async with httpx.AsyncClient(timeout=15.0, verify=shared_ssl_context()) as client:
                resp = await client.post(f"{self.config.api_base}/embed", json={"inputs": text})
                resp.raise_for_status()
                return _require_vector(resp.json()[0], self.label)
        else:
            headers = {"Authorization": f"Bearer {self.config.api_key}"}
            url = f"https://api-inference.huggingface.co/pipeline/feature-extraction/{self.config.model}"
            async with httpx.AsyncClient(timeout=15.0, verify=shared_ssl_context()) as client:
                resp = await client.post(url, json={"inputs": text}, headers=headers)
                resp.raise_for_status()
                data = resp.json()
                return _require_vector(data[0] if isinstance(data[0], list) else data, self.label)

    async def health_check(self) -> bool:
        # Self-hosted TEI endpoint: probe /health (free). Hosted HF inference:
        # whoami-v2 validates the token without running a model. Fail closed.
        try:
            async with httpx.AsyncClient(timeout=10.0, verify=shared_ssl_context()) as client:
                if self.config.api_base:
                    resp = await client.get(f"{self.config.api_base}/health")
                    return resp.status_code == 200
                if not self.config.api_key:
                    return False
                resp = await client.get(
                    "https://huggingface.co/api/whoami-v2",
                    headers={"Authorization": f"Bearer {self.config.api_key}"})
                return resp.status_code == 200
        except Exception as e:
            log.warning(f"HuggingFace auth probe failed: {e}")
            return False


# ─────────────────────────────────────────────
#  Factories
# ─────────────────────────────────────────────

REASONING_MAP = {
    "ollama": OllamaReasoning, "openai": OpenAIReasoning,
    "anthropic": AnthropicReasoning, "openrouter": OpenRouterReasoning,
    "google": GoogleReasoning,
}

EMBEDDING_MAP = {
    "ollama": OllamaEmbedding, "openai": OpenAIEmbedding,
    "huggingface": HuggingFaceEmbedding, "google": GoogleEmbedding,
    "openrouter": OpenRouterEmbedding,
}


def _create_reasoning(config: ProviderConfig) -> ReasoningProvider:
    cls = REASONING_MAP.get(config.provider)
    if not cls:
        raise ValueError(f"Unknown reasoning provider: {config.provider}")
    return cls(config)


def _create_embedding(config: ProviderConfig) -> EmbeddingProvider:
    cls = EMBEDDING_MAP.get(config.provider)
    if not cls:
        raise ValueError(f"Unknown embedding provider: {config.provider}")
    return cls(config)


def create_resilient_reasoning(config: ResilientProviderConfig) -> ResilientReasoning:
    return ResilientReasoning(config)


def create_resilient_embedding(config: ResilientProviderConfig) -> ResilientEmbedding:
    return ResilientEmbedding(config)
