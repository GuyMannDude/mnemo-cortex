"""A reasoning model's reply cut at max_tokens is a MISS, never an answer (#7256).

gemini-3.x models spend max_tokens on thinking before they write. At the old
caps the classify call (8 tokens) got "current" / "" and the expansion call
(160) got half a phrasing ('intent:**'), and both were used as answers: the
classify miss fell to the regex suggester (64,239 misses on the live host),
the cut phrasing was cached and searched on. RECORDED_CUT is a real 3.7-flash
expansion reply, cut with finish_reason "length".
"""
from __future__ import annotations

import asyncio
import logging
from unittest.mock import patch

import pytest

from agentb.classify import CLASSIFY_MAX_TOKENS, classify_category, classify_reasoner
from agentb.config import ClassificationConfig, ExpansionConfig, ProviderConfig, ResilientProviderConfig
from agentb.providers import (
    AnthropicReasoning, GoogleReasoning, OllamaReasoning, OpenAIReasoning,
    OpenRouterReasoning, ResilientReasoning, Reply,
)
from agentb.server import _EXPAND_CACHE, expand_query


class _Resp:
    def __init__(self, body):
        self._b = body

    def raise_for_status(self):
        pass

    def json(self):
        return self._b


class _Client:
    """httpx.AsyncClient stand-in: `answer(json_body)` builds the reply body."""
    def __init__(self, answer):
        self._answer = answer
        self.sent = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, *a, json=None, **k):
        self.sent.append(json)
        return _Resp(self._answer(json))


def _chat(content, finish):
    return {"choices": [{"message": {"content": content}, "finish_reason": finish}]}


def _thinks_first(spend=150, answer="current_state"):
    """An OpenAI-shaped reasoning model: thinks `spend` tokens, then answers.
    Under that cap the visible text is the front of the answer, cut."""
    def answer_for(body):
        room = body["max_tokens"] - spend
        if room >= len(answer):
            return _chat(answer, "stop")
        return _chat(answer[:max(room, 0)], "length")
    return answer_for


# ── expansion ──────────────────────────────────────────────────────────────

# 3.7-flash, finish=length, 152 of 156 completion tokens were reasoning.
RECORDED_CUT = "intent:**\n    "


def test_cut_expansion_reply_is_a_miss_and_not_cached():
    _EXPAND_CACHE.clear()
    with patch("agentb.server.httpx.AsyncClient", lambda *a, **k: _Client(lambda b: _chat(RECORDED_CUT, "length"))):
        out = asyncio.run(expand_query("plug-in test steps sync output watch notify",
                                       ExpansionConfig(), "key", "base"))
    assert out == []
    assert len(_EXPAND_CACHE) == 0


def test_empty_expansion_reply_is_a_miss():
    _EXPAND_CACHE.clear()
    with patch("agentb.server.httpx.AsyncClient", lambda *a, **k: _Client(lambda b: _chat("", "stop"))):
        out = asyncio.run(expand_query("a long enough query", ExpansionConfig(), "key", "base"))
    assert out == [] and len(_EXPAND_CACHE) == 0


def test_whole_expansion_reply_still_expands_and_caches():
    _EXPAND_CACHE.clear()
    with patch("agentb.server.httpx.AsyncClient",
               lambda *a, **k: _Client(lambda b: _chat("one phrasing\nanother phrasing", "stop"))):
        out = asyncio.run(expand_query("a long enough query", ExpansionConfig(), "key", "base"))
    assert out == ["one phrasing", "another phrasing"]
    assert len(_EXPAND_CACHE) == 1
    _EXPAND_CACHE.clear()


def test_expansion_default_is_the_small_model():
    assert ExpansionConfig().model == "google/gemini-3.5-flash-lite"


# ── classify ───────────────────────────────────────────────────────────────

def _openrouter():
    # The chain the server hands classify: ResilientReasoning over the provider.
    return ResilientReasoning(ResilientProviderConfig(
        primary=ProviderConfig(provider="openrouter", model="m", api_key="k")))


@pytest.mark.asyncio
async def test_a_model_that_thinks_first_still_classifies():
    """Fails at max_tokens=8: the cut 'curr...' falls to the regex suggester."""
    reasoner = _openrouter()
    with patch("httpx.AsyncClient", lambda *a, **k: _Client(_thinks_first())):
        cat, method = await classify_category(reasoner, "the server host now answers on port 50001", None)
    assert (cat, method) == ("current_state", "llm")


@pytest.mark.asyncio
async def test_a_cut_reply_that_parses_is_still_a_miss(caplog):
    """'idea' cut at the cap could be the front of anything: never an answer."""
    reasoner = _openrouter()
    with patch("httpx.AsyncClient", lambda *a, **k: _Client(lambda b: _chat("idea", "length"))), \
            caplog.at_level(logging.WARNING, logger="agentb.classify"):
        _cat, method = await classify_category(reasoner, "what if the stick synced over the bus", None)
    assert method == "regex"
    misses = [r.getMessage() for r in caplog.records if "no valid category" in r.getMessage()]
    assert len(misses) == 1 and "(cut)" in misses[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("content,reason", [("", "empty"), ("I think this is about", "not a category")])
async def test_each_miss_logs_one_line_naming_its_reason(caplog, content, reason):
    reasoner = _openrouter()
    with patch("httpx.AsyncClient", lambda *a, **k: _Client(lambda b: _chat(content, "stop"))), \
            caplog.at_level(logging.WARNING, logger="agentb.classify"):
        await classify_category(reasoner, "the port moved to 50002 on the host", None)
    misses = [r.getMessage() for r in caplog.records if "no valid category" in r.getMessage()]
    assert len(misses) == 1 and f"({reason})" in misses[0]


def test_classify_cap_leaves_room_to_think():
    assert CLASSIFY_MAX_TOKENS >= 1024


# ── every provider says when it cut a reply ────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("cls,body_for", [
    (OpenRouterReasoning, lambda cut: _chat("curr", "length" if cut else "stop")),
    (OpenAIReasoning, lambda cut: _chat("curr", "length" if cut else "stop")),
    (AnthropicReasoning, lambda cut: {"content": [{"type": "text", "text": "curr"}],
                                      "stop_reason": "max_tokens" if cut else "end_turn"}),
    (OllamaReasoning, lambda cut: {"response": "curr", "done_reason": "length" if cut else "stop"}),
    (GoogleReasoning, lambda cut: {"candidates": [{"content": {"parts": [{"text": "curr"}]},
                                                   "finishReason": "MAX_TOKENS" if cut else "STOP"}]}),
])
@pytest.mark.parametrize("cut", [True, False])
async def test_provider_reply_carries_truncated(cls, body_for, cut):
    p = cls(ProviderConfig(provider="x", model="m", api_key="k", api_base="http://h"))
    with patch("httpx.AsyncClient", lambda *a, **k: _Client(lambda b: body_for(cut))):
        out = await p.generate("q", max_tokens=8)
    assert out == "curr" and isinstance(out, str)
    assert out.truncated is cut


def test_null_content_is_empty_text():
    assert Reply(None) == "" and Reply(None).truncated is False


# ── classify's own model ───────────────────────────────────────────────────

def _chain(*providers):
    return ResilientProviderConfig(primary=providers[0], fallbacks=list(providers[1:]))


def test_classify_default_model_is_the_small_one():
    assert ClassificationConfig().model == "google/gemini-3.5-flash-lite"


def test_classify_uses_its_model_with_the_chain_behind_it():
    chain = _chain(ProviderConfig(provider="openrouter", model="google/gemini-3.8-flash", api_key="ork"),
                   ProviderConfig(provider="ollama", model="qwen"))
    main = ResilientReasoning(chain)
    r = classify_reasoner(ClassificationConfig(), chain, main)
    assert r is not main
    assert r.primary.label == "openrouter/google/gemini-3.5-flash-lite"
    assert r.primary.config.api_key == "ork"
    assert [fb.label for fb in r.fallbacks] == ["openrouter/google/gemini-3.8-flash", "ollama/qwen"]


def test_local_first_config_never_sends_saves_to_its_openrouter_fallback():
    """Ollama primary, OpenRouter only as a backup: classify stays local."""
    chain = _chain(ProviderConfig(provider="ollama", model="qwen"),
                   ProviderConfig(provider="openrouter", model="google/gemini-3.8-flash", api_key="ork"))
    main = ResilientReasoning(chain)
    assert classify_reasoner(ClassificationConfig(), chain, main) is main


@pytest.mark.parametrize("cls_cfg,chain", [
    (ClassificationConfig(), _chain(ProviderConfig(provider="anthropic", model="claude-haiku-5-5", api_key="a"))),
    (ClassificationConfig(model=""), _chain(ProviderConfig(provider="openrouter", model="x", api_key="k"))),
])
def test_no_openrouter_key_or_empty_setting_keeps_the_main_chain(cls_cfg, chain):
    main = ResilientReasoning(chain)
    assert classify_reasoner(cls_cfg, chain, main) is main


def test_classify_own_key_wins():
    chain = _chain(ProviderConfig(provider="anthropic", model="c", api_key="a"))
    r = classify_reasoner(ClassificationConfig(api_key="own", api_base="http://b"), chain, ResilientReasoning(chain))
    assert r.primary.config.api_key == "own" and r.primary.config.api_base == "http://b"
