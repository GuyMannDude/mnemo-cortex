"""
Mnemo Cortex v3.0.0 — Drop-in Memory Superhero for AI Agents
=============================================================
Every AI agent has amnesia. Mnemo Cortex is the cure.
Five endpoints. Any LLM. Total recall.

  /health      → System status + provider failover state + session stats
  /context     → Persona-aware L1/L2/L3 + hot session search
  /preflight   → Persona-aware PASS / ENRICH / WARN / BLOCK
                 (UNAVAILABLE when validation itself failed — caller decides)
  /ingest      → Live wire: capture every prompt/response as it happens
  /writeback   → Curated session archiving (still works, complementary)

https://github.com/GuyMannDude/mnemo-cortex
"""

import os
import re
import math
import sqlite3
import json
import time
import hashlib
import hmac
import ipaddress
import socket
import logging
import asyncio
from functools import partial
import statistics
import shutil
import tempfile
import uuid
import zlib
import httpx
from collections import OrderedDict
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from datetime import datetime, timezone
from typing import Callable, Literal, Optional, Union
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator

from agentb import __version__
from agentb.config import (
    load_config, AgentBConfig, get_agent_data_dir, get_persona, persona_recall_mode, PersonaConfig,
    validate_agent_id, validate_session_id,
    ExpansionConfig,
)
from agentb.providers import (PROBE_TIMEOUT_S, create_resilient_reasoning, create_resilient_embedding,
                              probe_embedding_dim, shared_ssl_context)
from agentb.cache import l3_scan, ContextChunk
from agentb.fsutil import RecordLockTimeout, release_lock_files, update_record
from agentb.ledger import forget_ledger, get_ledger, LedgerBroken
from agentb.sessions import SessionManager, SessionConfig
from agentb.transcripts import (
    TranscriptArchive, TranscriptConflict, TranscriptCorrupt, validate_transcript_id,
    pointer_text, pointer_text_free, pointer_time,
    UUID_RE as TRANSCRIPT_UUID_RE,
)
from agentb.provenance import (
    VALID_SOURCES, VALID_CATEGORIES, DEFAULT_HIDDEN_CATEGORIES,
    suggest_category, compute_stale_warning,
)
from agentb.classify import classify_category, classify_reasoner, reclassify_memory_dir, is_routine_log
from agentb.dedup import find_near_duplicates
from agentb.redact import redact_text, redact_obj
from agentb.capture_gate import (
    CaptureGate, GUARD_SECONDS, WRITEBACK_LAG_S, clock_trusted, to_epoch,
    validate_seat, window_overlapping,
)
from agentb.ranking import composite_score, pool_similarities, explore_score, order_revisions, exact_first
from agentb.analyst import analyze_tenant, muse_tenant
from agentb.vec import (
    VecStore, VecHit, detect_mode as vec_detect_mode, backfill as vec_backfill,
    PendingIndex, drain_pending, is_superseded, record_file, count_orphans,
    write_unless_superseded,
    OrphanPruneRefused, prune_orphans as vec_prune_orphans,
    VecDimMismatch, EMBED_DIM, LEX_EXACT_MAX_DF, lexical_terms, media_classes, unit_vector,
)
from agentb.trajectory import TrajectoryStore, embedding_text as traj_embedding_text
from agentb.facts_store import (
    FactsStore, CONFIDENCE_LEVELS, MEMORY_KINDS, PROPOSAL_KINDS, parse_memory_target_ref,
)
from agentb.jev_live import JevShadow, day_verdict, utc_day

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
# httpx/httpcore log every request URL at INFO. The embedder alert posts to a
# Discord webhook whose URL IS the credential; it leaked into server.log
# (IGOR-2, found 2026-11-05, CC #6034/#6036). Keep them at WARNING.
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)
log = logging.getLogger("agentb")


# ─────────────────────────────────────────────
#  Request/Response Models
# ─────────────────────────────────────────────

class HealthResponse(BaseModel):
    status: str
    version: str
    timestamp: str
    reasoning: dict
    embedding: dict
    agents_configured: list[str]
    default_persona: str
    sessions: dict
    # v4.1 — capture pause gate state ({"paused": false} when capturing)
    capture: dict = Field(default_factory=dict)


class IngestRequest(BaseModel):
    prompt: str = Field(..., description="The user's prompt")
    response: str = Field(..., description="The agent's response")
    agent_id: Optional[str] = Field(None, description="Agent ID for tenant isolation")
    metadata: Optional[dict] = Field(None, description="Optional metadata (images, tool calls, etc)")


class IngestResponse(BaseModel):
    status: str
    session_id: str
    entry_number: int
    agent_id: Optional[str]
    # v4.1 — how many secrets were redacted before storage (0 = clean)
    redactions: int = 0


class ContextRequest(BaseModel):
    prompt: str = Field(..., min_length=1, description="The prompt to search context for")
    agent_id: Optional[str] = Field(None, description="Agent ID for tenant isolation")
    persona: Optional[str] = Field(None, description="Persona mode: default, strict, creative")
    max_results: int = Field(5, ge=1, le=20)
    mode: Optional[str] = Field(
        None,
        pattern="^(focus|explore|recent)$",
        description=(
            "Recall lens. 'focus': best match wins — similarity + recency + "
            "importance + access. 'explore' (the serendipity lens): what does "
            "this remind the store of — prefers the adjacent similarity band, "
            "ignores recency, favors rarely-recalled memories. 'recent' (the "
            "boot lens): similarity only gates — every on-topic memory is served "
            "newest first. Omitted: the persona decides (context_bias "
            "associative -> explore, else focus; the response's `mode` names "
            "which lens served). Use explore for brainstorming and idea recall; "
            "use recent for 'what was I doing' — a persona's default lens never "
            "answers that question."
        ),
    )
    # v3 provenance + decay filters (all optional)
    source: Optional[str] = Field(
        None,
        description=(
            "Filter to chunks whose provenance source matches: "
            "user|tool|inferred|brain|migrated. Strict — pre-v3 chunks "
            "(no source on record) are dropped when this is set."
        ),
    )
    category: Optional[str] = Field(
        None,
        description=(
            "Filter to chunks whose category matches: topology|current_state|"
            "doctrine|incident|identity|relationship|decision|idea|session_log|unknown."
        ),
    )
    exclude_categories: Optional[list[str]] = Field(
        None,
        description=(
            "Categories to hide. Defaults to DEFAULT_HIDDEN_CATEGORIES "
            "(session_log). Pass an empty list to disable hiding entirely."
        ),
    )
    expand: Optional[bool] = Field(
        None,
        description=(
            "Thesaurus Loop query expansion. None = server default; True = force; "
            "False = never. Expansion only ever fires on a weak/empty first pass "
            "(escalation), so it never slows a good search."
        ),
    )
    batch: bool = Field(
        False,
        description=(
            "Mark a bulk/offline recall (backfill, scripted sweeps). Batch calls "
            "never trigger query expansion — the Thesaurus Loop is live-path only."
        ),
    )
    exclude_stale: bool = Field(
        False,
        description="If True, drop chunks whose stale_warning.severity == 'stale'.",
    )
    max_age_days: Optional[int] = Field(
        None, description="Drop chunks older than N days. None = no age cap."
    )


    # v4.17.1: an empty or whitespace-only prompt embedded fine and came back
    # with a "memory" (explore mode served one chunk for ""). There is nothing
    # to recall against; refuse at the door like every other request model.
    @field_validator("prompt")
    @classmethod
    def _prompt_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("prompt must not be empty or whitespace-only")
        return v

class ContextChunkResponse(BaseModel):
    content: str
    source: str
    relevance: float
    cache_tier: str
    # v4.1 — lets callers/tools reference the exact memory (dedup sweeps,
    # access tooling) without parsing it out of `source`
    memory_id: Optional[str] = None
    # v3 fields — surfaced when the chunk carries them
    provenance_source: Optional[str] = None
    category: Optional[str] = None
    additional_tags: list[str] = []
    age_days: Optional[float] = None
    stale_warning: Optional[dict] = None


class ContextResponse(BaseModel):
    chunks: list[ContextChunkResponse]
    total_found: int
    latency_ms: float
    cache_hits: dict
    # v4.17 — which lens served: the request's mode, or the persona's when omitted
    mode: str = "focus"
    agent_id: Optional[str]
    persona: str
    provider_used: str


class ChatTurn(BaseModel):
    role: str = Field(..., pattern="^(user|assistant)$")
    content: str = Field(..., max_length=8000)


class ChatRequest(BaseModel):
    """One Pocket Mnemo turn: recall -> reason -> save, inside one tenant."""
    message: str = Field(..., min_length=1, max_length=8000,
                         description="What the person said")
    agent_id: Optional[str] = Field(
        None, description="Memory tenant. A scoped token may omit it — the pin decides.")
    session_id: Optional[str] = Field(
        None, description="The phone's session (a new one per lid-open). Server-minted if omitted.")
    persona: Optional[str] = Field(None, description="Persona override: default, strict, creative")
    history: list[ChatTurn] = Field(
        default_factory=list, max_length=20,
        description="Recent turns of this conversation (the phone keeps the transcript)")
    save: bool = Field(True, description="Save this turn as a memory (source=user, tag pocket)")
    max_memories: int = Field(6, ge=0, le=20, description="How many memories to recall; 0 = none")

    @field_validator("message")
    @classmethod
    def _message_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("message must not be empty or whitespace-only")
        return v


class ChatMemory(BaseModel):
    memory_id: Optional[str] = None
    content: str
    category: Optional[str] = None
    age_days: Optional[float] = None
    relevance: float


class ChatResponse(BaseModel):
    reply: str
    session_id: str
    agent_id: Optional[str]
    persona: str
    # the "what I remember about you" pane — exactly what the reply was given
    memories: list[ChatMemory]
    # archived | held (near-duplicate) | paused (capture gate) | skipped | failed
    save_status: str
    memory_id: str = ""
    latency_ms: float
    provider_used: str


class PreflightRequest(BaseModel):
    prompt: str = Field(..., description="The user's original prompt")
    draft_response: str = Field(..., description="The agent's draft response")
    agent_id: Optional[str] = Field(None)
    persona: Optional[str] = Field(None, description="Persona mode override")


class PreflightResponse(BaseModel):
    verdict: str
    confidence: float
    reason: str
    enrichment: Optional[str] = None
    latency_ms: float
    persona: str
    provider_used: str


class WritebackRequest(BaseModel):
    session_id: str
    summary: str
    key_facts: list[str] = []
    projects_referenced: list[str] = []
    decisions_made: list[str] = []
    agent_id: Optional[str] = None
    timestamp: Optional[str] = None
    # v3 provenance + decay (all optional; safe defaults applied server-side)
    source: Optional[str] = Field(
        None,
        description=(
            "Where this fact came from: user|tool|inferred|brain|migrated. "
            "Defaults to 'inferred' if omitted or invalid."
        ),
    )
    category: Optional[str] = Field(
        None,
        description=(
            "Category that drives decay: topology|current_state|doctrine|incident|"
            "identity|relationship|decision|idea|session_log|unknown. If omitted, "
            "the regex auto-suggester runs against summary + key_facts."
        ),
    )
    additional_tags: list[str] = Field(
        default_factory=list, description="Free-form human-readable tags."
    )
    batch: bool = Field(
        False,
        description=(
            "Set True for bulk/offline writers (e.g. the nightly dreamer) so "
            "embedding bypasses the live circuit breaker — a large batch must "
            "not trip or be blocked by the breaker that guards live /context."
        ),
    )
    force: bool = Field(False, description="Save despite confirmed near-duplicates.")
    supersedes: list[str] = Field(
        default_factory=list,
        description="Save and demote these existing memory ids.")
    # item 18b' — capture-pause windows on event time
    seat: Optional[str] = Field(
        None, description="Which seat of the tenant wrote this (e.g. cc-cc3). "
        "Omitted: every pause window on the tenant applies.")
    event_span: Optional[list[Union[str, float]]] = Field(
        None, min_length=2, max_length=2,
        description="[first, last] event time of what this write carries "
        "(ISO-8601 or epoch seconds). Used only with a trusted client_now.")
    client_now: Optional[Union[str, float]] = Field(
        None, description="The client's clock when it posted. Further than "
        "60 s from the server's, the write is treated as having no event time.")

    @field_validator("event_span")
    @classmethod
    def _span_is_epoch_seconds(cls, v):
        # New in 18b': no old client sends it, so a value we cannot read (e.g.
        # epoch MILLISECONDS) is a client bug, refused loudly. Read as "no
        # event time" it would fall to the 10-minute lookback and land late.
        if v is not None and any(to_epoch(x) is None for x in v):
            raise ValueError("event_span values must be ISO-8601 or epoch SECONDS "
                             "(2020-01-01 up to 1e11)")
        return v


class WritebackResponse(BaseModel):
    status: str
    memory_id: str
    agent_id: Optional[str]
    l1_bundles_updated: int
    message: str
    # v3 — what the server actually stored + what the regex suggested
    category_used: Optional[str] = None
    category_suggested: Optional[str] = None
    category_match_keywords: Optional[list[str]] = None
    source_used: Optional[str] = None
    # v4.1 — how many secrets were redacted before storage (0 = clean)
    redactions: int = 0
    near_duplicates: list[dict] = Field(default_factory=list)
    # item 16: set when status is "superseded" (what demoted this id)
    superseded_by: Optional[str] = None


# ── v4.5 Trajectory Learning ──

class TrajectoryStep(BaseModel):
    action: str = Field(..., description="What the agent did at this step")
    tool_used: Optional[str] = Field(None, description="Tool/command used, if any")
    args: Optional[dict] = Field(None, description="Arguments passed, if any")
    result_summary: str = Field("", description="What the step produced")


class TrajectorySaveRequest(BaseModel):
    agent_id: Optional[str] = Field(None, description="Who completed the task")
    task_type: str = Field(..., min_length=1, max_length=128,
                           description="Category tag, e.g. shopify_fix, bus_debug")
    task_description: str = Field(..., min_length=1, max_length=10000,
                                 description="The goal of the task")
    steps: list[TrajectoryStep] = Field(..., description="Ordered steps taken")
    outcome: str = Field(..., min_length=1, max_length=10000,
                        description="Final result of the task")
    rating: int = Field(..., ge=1, le=5, description="Agent self-assessment 1–5")
    token_cost: Optional[int] = Field(None, ge=0)
    model: Optional[str] = None
    duration_seconds: Optional[int] = Field(None, ge=0)
    # v4.7 provenance (Dreamer Stage 0.7 distillation). Hand-saved Phase-1
    # recipes omit all three: source defaults to "agent", derived_from stays
    # None (a hand-saved recipe is implicitly a success).
    derived_from: Optional[Literal["success", "failure"]] = Field(
        None, description="For distilled strategies: lesson from a success or a failure")
    source: Literal["agent", "dreamer"] = Field(
        "agent", description="agent = hand-saved recipe; dreamer = Stage 0.7 distilled")
    evidence_source: Optional[str] = Field(
        None, max_length=500, description="Where the lesson was observed, e.g. session id + date")


class TrajectorySaveResponse(BaseModel):
    status: str
    trajectory_id: str
    agent_id: Optional[str]
    task_type: str
    total_for_agent: int
    message: str


class TrajectoryRecallRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=10000,
                      description="NL description of what's about to be done")
    agent_id: Optional[str] = Field(None, description="Whose trajectories to search")
    task_type: Optional[str] = Field(None, description="Filter by category tag")
    min_rating: int = Field(3, ge=1, le=5, description="Quality threshold")
    max_results: int = Field(3, ge=1, le=20)


class TrajectoryRecallResponse(BaseModel):
    trajectories: list[dict]
    total_found: int
    agent_id: Optional[str]


# ─────────────────────────────────────────────
#  Tenant Manager — isolated cache/memory per agent
# ─────────────────────────────────────────────

class TenantManager:
    """Manages isolated L1/L2 caches, memory dirs, and session managers per agent_id."""

    def __init__(self, config: AgentBConfig):
        self.config = config
        self._tenants: dict[str, dict] = {}

    def get(self, agent_id: Optional[str] = None) -> dict:
        """Get or create isolated cache/memory/sessions for an agent."""
        if agent_id is not None:
            try:
                validate_agent_id(agent_id)
            except ValueError as e:
                raise HTTPException(400, str(e))
        key = agent_id or "default"
        if key in self._tenants:
            return self._tenants[key]

        tenant = self._build(key, get_agent_data_dir(self.config, agent_id))
        self._tenants[key] = tenant
        log.info(f"Tenant '{key}' initialized at {tenant['data_dir']}")
        return tenant

    def is_known(self, agent_id: Optional[str]) -> bool:
        """Cached, configured, or its data dir already exists on disk."""
        if (agent_id or "default") in self._tenants:
            return True
        if agent_id and agent_id in self.config.agents:
            return True
        return get_agent_data_dir(self.config, agent_id).is_dir()

    def peek(self, agent_id: Optional[str] = None) -> tuple[dict, Optional[Callable[[], None]]]:
        """(tenant, close) for a READ. A known tenant is the real one and
        close is None. An unknown one is a throwaway, built by the same code
        as a real tenant but in a fresh temp dir outside the data dir: nothing
        under agents/, no registry entry, never shared between requests. The
        caller MUST call close() when the request ends (snag
        mnemo-read-creates-tenant: a read used to create the tenant)."""
        if agent_id is not None:
            try:
                validate_agent_id(agent_id)
            except ValueError as e:
                raise HTTPException(400, str(e))
        if self.is_known(agent_id):
            return self.get(agent_id), None
        key = agent_id or "default"
        tmp = Path(tempfile.mkdtemp(prefix="mnemo-peek-"))
        try:
            tenant = self._build(key, tmp / key, quiet=True)
            tenant["would_be_dir"] = get_agent_data_dir(self.config, agent_id)
        except BaseException:
            # a half-built tenant may hold an open sqlite handle; Windows then
            # refuses the delete, so a leftover is said out loud, never silent
            shutil.rmtree(tmp, ignore_errors=True)
            if tmp.exists():
                log.error(f"Throwaway tenant '{key}' build failed; temp dir left: {tmp}")
            raise

        def close() -> None:
            tenant["trajectories"].close()
            tenant["vec"].close()
            forget_ledger(tenant["memory_dir"])
            release_lock_files(tmp)
            try:
                shutil.rmtree(tmp)
            except OSError as e:
                log.error(f"Throwaway tenant '{key}' temp dir not removed: {tmp} ({e!r})")
        return tenant, close

    def _build(self, key: str, data_dir: Path, quiet: bool = False) -> dict:
        memory_dir = data_dir / "memory"
        memory_dir.mkdir(parents=True, exist_ok=True)

        # Session config: defaults (AgentConfig has no session settings yet)
        session_cfg = SessionConfig()

        vec_mode = vec_detect_mode(memory_dir)
        vec_store = VecStore(data_dir / "vec_index.sqlite")
        traj_store = None
        try:
            if not quiet:
                log.info(f"Tenant '{key}' vec index ({vec_mode} mode, {vec_store.count()} embedded)")

            # v4.5: trajectory learning — proven task recipes, isolated under the
            # tenant's own trajectories/ dir (JSONL truth + its own vec index).
            traj_store = TrajectoryStore(data_dir / "trajectories")

            return {
                "data_dir": data_dir,
                "memory_dir": memory_dir,
                "sessions": SessionManager(data_dir, session_cfg),
                "vec": vec_store,
                "vec_mode": vec_mode,
                # saves the embedder missed, re-indexed later (drain_pending)
                "pending": PendingIndex(data_dir / "vec_pending.txt"),
                "trajectories": traj_store,
                # v4.25: full client transcripts (never embedded; see transcripts.py)
                "transcripts": TranscriptArchive(data_dir, key),
            }
        except BaseException:
            # a half-built tenant is never returned, so nobody else can close
            # its sqlite handles; left open, Windows refuses peek's temp-dir
            # delete (CI 46099077451) and get() leaks them
            if traj_store is not None:
                traj_store.close()
            vec_store.close()
            raise

    def has_named_tenants(self) -> bool:
        """Whether this installation contains any non-default tenant.

        A missing ``agent_id`` retains the historical default-tenant behavior
        for genuinely single-tenant installs.  Once named tenants exist,
        however, silently querying the empty ``default`` tenant is ambiguous
        and dangerous: callers can mistake a green zero-result response for an
        empty shared store (#1941).
        """
        if self.config.agents:
            return True
        agents_dir = Path(self.config.data_dir) / "agents"
        try:
            return any(p.is_dir() and p.name != "default" for p in agents_dir.iterdir())
        except FileNotFoundError:
            return False

    @property
    def active_tenants(self) -> list[str]:
        return list(self._tenants.keys())

    def close(self) -> None:
        """Release the persistent SQLite and record-lock handles owned by
        initialized tenants (Windows refuses to move a folder with any file
        in it open). A lock handle in use right now closes when its user is
        done; so does one a late worker opens after this."""
        for tenant in self._tenants.values():
            try:
                tenant["trajectories"].close()
                tenant["vec"].close()
            finally:
                release_lock_files(tenant["data_dir"], for_good=True)


# ─────────────────────────────────────────────
#  Body-size guard (DoS)
# ─────────────────────────────────────────────

class _BodyTooLarge(HTTPException):
    """Raised mid-stream by BodySizeLimitMiddleware once the byte count
    crosses the cap. An HTTPException subclass on purpose: FastAPI's body
    reader wraps any other exception into a generic 400, but re-raises
    HTTPExceptions untouched — this way the client sees the real 413."""

    def __init__(self, max_bytes: int):
        super().__init__(413, f"Request body too large (limit {max_bytes} bytes)")


class BodySizeLimitMiddleware:
    """Enforce the request-body cap even when Content-Length is absent.

    The old header-only check was bypassable with chunked transfer encoding:
    no Content-Length header → no check → an arbitrarily large body reached
    the JSON parser, the embedder, and disk. Pure ASGI so the count happens
    as the body streams: the honest-header fast path still rejects before
    reading anything, and a chunked body is cut off at the first chunk that
    crosses the cap.
    """

    def __init__(self, app, max_bytes: int, path_limits: Optional[dict] = None):
        self.app = app
        self.default_max = max_bytes
        # v4.25: exact-path overrides (POST /transcripts takes a whole
        # session file). A path listed here with 0 falls back to the default.
        self.path_limits = {k: v for k, v in (path_limits or {}).items() if v > 0}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        max_bytes = self.path_limits.get(scope.get("path", ""), self.default_max)
        if max_bytes <= 0:
            await self.app(scope, receive, send)
            return

        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    await self._reject(send, 400, b"Invalid Content-Length")
                    return
                if declared > max_bytes:
                    await self._reject(send, 413, self._limit_msg(max_bytes))
                    return

        received = 0
        response_started = False

        async def counting_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > max_bytes:
                    raise _BodyTooLarge(max_bytes)
            return message

        async def tracking_send(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except _BodyTooLarge:
            # If the app already started responding there is nothing safe to
            # send; either way the body stops being read here.
            if not response_started:
                await self._reject(send, 413, self._limit_msg(max_bytes))

    @staticmethod
    def _limit_msg(max_bytes: int) -> bytes:
        return f"Request body too large (limit {max_bytes} bytes)".encode()

    @staticmethod
    async def _reject(send, status: int, body: bytes):
        await send({
            "type": "http.response.start", "status": status,
            "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                        (b"content-length", str(len(body)).encode())],
        })
        await send({"type": "http.response.body", "body": body})


# How often /health's session counts are refreshed (off the event loop).
HEALTH_SESSIONS_REFRESH_S = 30
# How often /health's provider results are re-probed (off the request path).
HEALTH_PROVIDERS_REFRESH_S = 30


def _log_maintenance_exit(task: "asyncio.Task") -> None:
    """Done-callback for the maintenance task: a silent death here used to
    stop archival/dreamer/Analyst/Muse until the next restart with no trace."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        log.error(f"Maintenance loop DIED: {exc!r} — background archival, "
                  f"dreamer, Analyst and Muse passes are stopped until restart")


# ─────────────────────────────────────────────
#  Preflight System Prompts
# ─────────────────────────────────────────────

BASE_PREFLIGHT_PROMPT = """You are AgentB, a memory coprocessor for AI agents.
Review the agent's draft response against the user's prompt and any memory context.

Respond with EXACTLY this JSON format (no markdown, no backticks):
{{
    "verdict": "PASS|ENRICH|WARN|BLOCK",
    "confidence": 0.0-1.0,
    "reason": "brief explanation",
    "enrichment": "additional context if ENRICH, otherwise null"
}}

Verdicts:
- PASS: Accurate and complete.
- ENRICH: Correct but could be improved with context you have.
- WARN: May contain inaccuracies. Flag for review.
- BLOCK: Contains a clear factual error."""


def build_preflight_system_prompt(persona: PersonaConfig) -> str:
    prompt = BASE_PREFLIGHT_PROMPT
    if persona.custom_system_prompt:
        prompt += f"\n\nADDITIONAL INSTRUCTIONS ({persona.name.upper()} MODE):\n{persona.custom_system_prompt}"
    if persona.preflight == "aggressive":
        prompt += "\n\nYou are in AGGRESSIVE validation mode. Set a HIGH bar for PASS."
    elif persona.preflight == "permissive":
        prompt += "\n\nYou are in PERMISSIVE mode. Only flag clear errors, not speculation."
    return prompt


# ─────────────────────────────────────────────
#  App Factory
# ─────────────────────────────────────────────

# ── Thesaurus Loop: query expansion (v4.2) ──────────────────────────────────
# Fired only on a weak/empty first recall (escalation). One isolated Flash call
# generates alternative phrasings; each is searched and the passes are fused by
# max-relevance. Kept entirely off the shared reasoner breaker — a Flash hiccup
# here must never poison preflight/classification — with its own tight timeout
# and a small LRU so repeat recalls (agent_startup, etc.) cost nothing.

_EXPAND_CACHE: "OrderedDict[str, list[str]]" = OrderedDict()
_EXPAND_CACHE_MAX = 256

_EXPAND_SYSTEM = (
    "You rewrite a search query into alternative phrasings to improve memory "
    "retrieval. Given one query, output up to {n} alternative phrasings that mean "
    "the same thing using DIFFERENT words and synonyms. One phrasing per line. "
    "No numbering, no quotes, no preamble, no commentary — only the phrasings."
)


def _resolve_openrouter_creds(reasoning_cfg) -> tuple[str, str]:
    """Find an already-configured OpenRouter key/base in the reasoning provider
    chain, so expansion reuses existing credentials with zero new config."""
    providers = [reasoning_cfg.primary, *reasoning_cfg.fallbacks]
    for p in providers:
        if getattr(p, "provider", "") == "openrouter" and getattr(p, "api_key", ""):
            return p.api_key, (p.api_base or "https://openrouter.ai/api/v1")
    return "", "https://openrouter.ai/api/v1"


def merge_passes(passes) -> list:
    """Fuse one or more retrieval passes into a single candidate pool.

    THE CRUX of the Thesaurus Loop: when the same memory_id surfaces from more
    than one phrasing, keep the instance with the HIGHEST relevance (RAG-Fusion
    max-relevance), not the first one seen. A plain dict update keeps the
    original insertion position, so a single pass — already tier-deduped inside
    _retrieve_for_embedding — returns byte-identical order to the pre-expansion
    handler. Chunks without a memory_id dedup by (source, content) — /context
    no longer produces any (the HOT tier was retired in E3), the fallback
    stays for callers that do.
    """
    merged: dict = {}
    for pass_chunks in passes:
        for c in pass_chunks:
            key = c.memory_id or ("__hot__", c.source, c.content)
            prev = merged.get(key)
            if prev is None or c.relevance > prev.relevance:
                merged[key] = c
    return list(merged.values())


def chunk_age_days(c, now: float) -> float:
    """Age of a pooled chunk in days; unknown age sorts as oldest."""
    if c.age_days is not None:
        return float(c.age_days)
    if c.created_at:
        return (now - float(c.created_at)) / 86400.0
    return float("inf")


def top_relevance(chunks) -> float:
    """Highest raw relevance in a candidate pool (0.0 if empty). Raw, not the
    composite score — the escalation check runs before the re-rank."""
    return max((c.relevance for c in chunks), default=0.0)


def median_relevance(chunks) -> float:
    """Median raw relevance in a candidate pool (0.0 if empty). Paired with
    top_relevance to measure how far the best hit rises above the pack — the
    embedder-agnostic 'shape' signal the escalation uses."""
    rels = [c.relevance for c in chunks]
    return statistics.median(rels) if rels else 0.0


def should_expand(prompt: str, chunks, cfg: ExpansionConfig) -> bool:
    """Escalate to expansion only when the first pass whiffed.

    Too-short queries (likely single-entity lookups) never expand. Otherwise
    expand when the pass is EMPTY, or when its distribution is FLAT — the top hit
    barely rises above the median (top - median < gap_threshold), meaning nothing
    stood out and a rephrase is worth one Flash call.

    The trigger is the relative top-vs-pack gap, NOT an absolute relevance floor:
    this embedder compresses scores into a narrow band where good recalls and
    noise overlap (the v4.3.0 absolute floor sat inside that band and never
    fired), but a strong recall still PEAKS above its own pack regardless of where
    the band sits. A uniform pool (incl. a single result, where top == median)
    expands — the accepted, near-free false-positive per the locked design."""
    if len(prompt.split()) < cfg.min_query_words:
        return False
    if not chunks:
        return True
    return top_relevance(chunks) - median_relevance(chunks) < cfg.gap_threshold


async def expand_query(prompt: str, cfg: ExpansionConfig, api_key: str, api_base: str) -> list[str]:
    """Return up to cfg.max_variants alternative phrasings, or [] on any failure.
    Isolated: own httpx client + hard timeout, no breaker. Non-empty results are
    LRU-cached by normalized query; failures are never cached (could be transient)."""
    if not api_key or cfg.max_variants < 1:
        return []
    key = prompt.strip().lower()
    cached = _EXPAND_CACHE.get(key)
    if cached is not None:
        _EXPAND_CACHE.move_to_end(key)
        return list(cached)

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://github.com/GuyMannDude/mnemo-cortex",
        "X-Title": "Mnemo Cortex",
    }
    body = {
        "model": cfg.model,
        "messages": [
            {"role": "system", "content": _EXPAND_SYSTEM.format(n=cfg.max_variants)},
            {"role": "user", "content": prompt},
        ],
        "max_tokens": 160,
        "temperature": 0.7,
    }
    base = api_base or "https://openrouter.ai/api/v1"
    try:
        async with httpx.AsyncClient(timeout=cfg.timeout_ms / 1000.0, verify=shared_ssl_context()) as client:
            resp = await client.post(f"{base}/chat/completions", headers=headers, json=body)
            resp.raise_for_status()
            # `content` can be null on a refused/tool-only completion — coerce to
            # "" INSIDE the guard so the parse loop never sees None (a None here
            # would AttributeError past this try and 500 the live recall path).
            choice = resp.json()["choices"][0]
            text = choice["message"].get("content") or ""
            finish = choice.get("finish_reason")
    except Exception as e:
        # type name matters: a bare timeout str()s to empty, hiding the cause.
        log.warning(f"query expansion call failed (no expansion this query): "
                    f"{type(e).__name__}: {e}")
        return []
    # A reply cut at max_tokens (a reasoning model thinks first: 3.7-flash cut
    # 5 of 5 at 160, leaving 'intent:**') or an empty one is a MISS: no
    # variants, nothing cached, the search runs on the original query (#7256).
    if finish == "length" or not text.strip():
        log.warning(f"query expansion reply {'cut at max_tokens' if finish == 'length' else 'empty'} "
                    f"(no expansion this query): {text!r:.80}")
        return []

    original = prompt.strip().lower()
    variants: list[str] = []
    for line in text.splitlines():
        # Strip a leading list marker only — a bullet (-, •, *) or an ordered
        # marker (digits + . or )). NOT a char-set lstrip: that would eat the
        # leading digits of a real phrasing ("3D printing" → "D printing").
        v = re.sub(r"^\s*(?:[-•*]|\d+[.)])\s+", "", line).strip().strip('"')
        if v and v.lower() != original and v.lower() not in (x.lower() for x in variants):
            variants.append(v)
        if len(variants) >= cfg.max_variants:
            break

    if variants:
        _EXPAND_CACHE[key] = list(variants)
        _EXPAND_CACHE.move_to_end(key)
        while len(_EXPAND_CACHE) > _EXPAND_CACHE_MAX:
            _EXPAND_CACHE.popitem(last=False)
    return variants


def _is_loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_local_origin(origin: str, local_names: set) -> bool:
    """A page served by this machine: loopback, or one of the names the Host
    check already vouches for (a Pocket tab opened at http://<hostname>:50001
    posts with that hostname as its Origin)."""
    try:
        name = (urlsplit(origin).hostname or "").rstrip(".")
    except ValueError:  # malformed, e.g. "http://[x"
        return False
    return _is_loopback_host(name) or name in local_names


def _local_host_names(config: AgentBConfig) -> set:
    """Host header names an unauthenticated loopback server answers to: the
    configured bind host and this machine's own name (Debian maps the
    hostname to 127.0.1.1). Loopback IPs and "localhost" are always fine.
    No getfqdn(): it is a blocking reverse lookup that can stall startup for
    seconds on macOS or with broken DNS, and gethostname() covers the case."""
    names = {config.server.host.lower()}
    with suppress(OSError):
        names.add(socket.gethostname().lower())
    return {n for n in names if n}


def _is_local_host_header(host_header: str, local_names: set) -> bool:
    try:
        name = (urlsplit("//" + host_header).hostname or "").rstrip(".")
    except ValueError:  # malformed, e.g. "[x"
        return False
    return _is_loopback_host(name) or name in local_names


def auth_posture_is_open(config: AgentBConfig) -> bool:
    """True if this config would expose endpoints on a non-loopback interface
    with no auth configured and no explicit opt-in. The dangerous case."""
    has_auth = bool(config.server.auth_token or config.server.scoped_tokens)
    if has_auth or config.server.allow_unauthenticated:
        return False
    return not _is_loopback_host(config.server.host)


def assert_safe_auth_posture(config: AgentBConfig) -> None:
    """Fail closed at the bind path: refuse to serve a non-loopback interface
    with no auth. Raises RuntimeError with remediation steps."""
    if auth_posture_is_open(config):
        raise RuntimeError(
            f"Refusing to start: host={config.server.host!r} exposes every "
            f"endpoint (including /writeback and /capture/pause) with NO auth "
            f"configured. Fix one of:\n"
            f"  • set server.auth_token (or server.scoped_tokens)\n"
            f"  • set server.host: 127.0.0.1  (loopback only)\n"
            f"  • set server.allow_unauthenticated: true  (deliberate open deploy "
            f"behind an external gatekeeper)"
        )


def _epoch_from_iso(value: str) -> Optional[float]:
    """ISO-8601 → epoch seconds; naive stamps are read as UTC. Returns None
    when the value is not ISO-8601 — the caller decides the fallback and
    makes it visible. Never raises: a bad clock must never block a write."""
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError, AttributeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


# ── Pocket Mnemo (v4.19) — the phone is the door, this server is the engine ──
POCKET_APP_DIR = Path(__file__).parent / "app"
# Closed allowlist: the only files /app/ will ever serve. No directory walk.
POCKET_APP_ASSETS = {
    "manifest.webmanifest": "application/manifest+json",
    "sw.js": "text/javascript",
    "icon.svg": "image/svg+xml",
}
POCKET_MAX_TOKENS = 700          # a phone screen, not an essay
POCKET_MEMORY_CHARS = 600        # per recalled memory, in the prompt
POCKET_REPLY_IN_MEMORY = 300     # how much of the reply rides into the saved turn
POCKET_SYSTEM = (
    "You are Pocket Mnemo: a small assistant living in someone's pocket whose one "
    "superpower is memory. The memories below are things this person told you "
    "before; a line marked 'Pocket replied' is what YOU said back at the time — "
    "trust the person's words, not your old replies. Use memories when they "
    "matter. If you don't remember something, say so plainly — never invent a "
    "memory. When they tell you something new, say you'll remember it. Talk like "
    "a sharp friend: plain words, short answers that fit a phone screen, no "
    "corporate voice, no lectures."
)


def _is_pocket_app_path(path: str) -> bool:
    return path == "/app" or path.startswith("/app/")


def _pocket_prompt(memories: list, history: list, message: str) -> str:
    lines = []
    if memories:
        lines.append("What you remember about this person (most relevant first):")
        for m in memories:
            if m.age_days is None:
                age = "unknown age"
            else:
                age = "today" if m.age_days < 1 else f"{int(m.age_days)}d ago"
            lines.append(f"- ({age}) {m.content}")
    else:
        lines.append("You have no memories of this person yet.")
    if history:
        lines.append("")
        lines.append("Conversation so far:")
        for t in history:
            lines.append(("User: " if t.role == "user" else "You: ") + t.content)
    lines.append("")
    lines.append(f"User: {message}")
    lines.append("You:")
    return "\n".join(lines)


# v4.23 review #5: a memory id becomes a filename (`memory_dir / f"{id}.json"`)
# on /memories/demote and on the writeback `supersedes` join. Every id we mint
# is hex, or `<word>-<word>-<digits/hex>` (pocket-…, cc-jsonl-…, dave-auto-…).
# No dot, no slash: `../x` can never leave the tenant's directory.
_MEMORY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


def _bad_memory_ids(ids) -> list[str]:
    return [i for i in ids if not isinstance(i, str) or not _MEMORY_ID_RE.match(i)]


def create_app(config: Optional[AgentBConfig] = None) -> FastAPI:
    if config is None:
        config = load_config()

    log.setLevel(getattr(logging, config.log_level.upper(), logging.INFO))

    if auth_posture_is_open(config):
        log.warning(
            "SECURITY: serving host=%s with no auth configured — every endpoint "
            "is world-writable. Set server.auth_token, bind 127.0.0.1, or set "
            "server.allow_unauthenticated: true to silence this.",
            config.server.host,
        )

    reasoner = create_resilient_reasoning(config.reasoning)
    # Save-time classify and the dreamer's reclassify: their own small model
    # (classification.model), the main chain behind it (#7256).
    classifier = classify_reasoner(config.classification, config.reasoning, reasoner)
    embedder = create_resilient_embedding(config.embedding)
    tenants = TenantManager(config)

    async def _tenant_reader():
        """A read endpoint's tenant lookup: tenants.peek, so a read naming an
        unknown agent creates nothing. Any throwaway it handed out is closed
        when the request ends. Write endpoints keep tenants.get."""
        closers: list[Callable[[], None]] = []

        def read_tenant(agent_id: Optional[str]) -> dict:
            tenant, close = tenants.peek(agent_id)
            if close is not None:
                closers.append(close)
            return tenant
        try:
            yield read_tenant
        finally:
            for close in closers:
                close()

    ReadTenant = Depends(_tenant_reader)

    def _reported_path(tenant: dict, path: Path) -> Path:
        """The path a reply names. A throwaway tenant (peek) names the path
        its REAL tenant would have, so an unknown agent gets today's answer
        and the temp dir never leaves the server. Used by /vec/status db_path
        and /ledger/verify ledger only."""
        would_be = tenant.get("would_be_dir")
        if would_be is None:
            return path
        tmp = Path(tenant["data_dir"])
        for base, target in ((tmp, Path(would_be)), (tmp.resolve(), Path(would_be).resolve())):
            try:
                return target / Path(path).relative_to(base)
            except ValueError:
                continue
        raise ValueError(f"{path} is not inside the throwaway tenant dir {tmp}")

    # Thesaurus Loop credentials: reuse whatever OpenRouter key the reasoning
    # chain already carries (zero new config), unless expansion overrides it.
    expand_or_key, expand_or_base = _resolve_openrouter_creds(config.reasoning)
    if config.expansion.api_key:
        expand_or_key = config.expansion.api_key
    if config.expansion.api_base:
        expand_or_base = config.expansion.api_base

    # Phase 3: shared global facts store (one file, all agents share)
    data_root = Path(config.data_dir or os.path.expanduser("~/.agentb"))
    facts_path = data_root / "facts.sqlite"
    facts = FactsStore(facts_path)
    # 4.26.0: the Jev live-path shadow — None (off) unless MNEMO_JEV_KEY_FILE
    # names a readable key. The key never leaves this object.
    jev = JevShadow.from_env(facts)
    # a key file that is named but did not load is a failure, not "off"
    jev_key_failed = jev is None and bool((os.environ.get("MNEMO_JEV_KEY_FILE") or "").strip())

    # v4.1: capture pause gate — server-wide, file-backed, auto-resuming.
    gate = CaptureGate(data_root)

    # Pre-initialize configured agents
    for agent_name in config.agents:
        tenants.get(agent_name)

    def _tenant_data_dirs() -> list[tuple[str, Path]]:
        """Every tenant data dir on disk: configured agents (which may set
        their own data_dir) plus <data_dir>/agents/*."""
        dirs: dict[str, tuple[str, Path]] = {}
        for name in config.agents:
            d = get_agent_data_dir(config, name)
            dirs[str(Path(d).resolve())] = (name, Path(d))
        agents_root = Path(config.data_dir) / "agents"
        if agents_root.is_dir():
            for d in agents_root.iterdir():
                if d.is_dir():
                    dirs.setdefault(str(d.resolve()), (d.name, d))
        return list(dirs.values())

    def _startup_transcript_reprocess() -> list[dict]:
        """Every tenant data dir that holds a transcript archive."""
        reports = []
        for name, d in _tenant_data_dirs():
            if not (d / "sessions" / "archive").is_dir():
                continue
            if name in config.agents and config.agents[name].read_only:
                log.info(f"Transcript reprocess skipped for read-only agent '{name}'")
                continue
            rep = TranscriptArchive(d, name).reprocess_all()
            reports.append(rep)
            if rep["reprocessed"] or rep["corrupt"] or rep["failed"]:
                log.warning(
                    f"Transcript reprocess '{name}': {rep['reprocessed']} reprocessed, "
                    f"{rep['new_redactions']} new redaction(s), {rep['corrupt']} corrupt, "
                    f"{rep['failed']} failed, {rep['current']} current")
        return reports

    def _log_reprocess_exit(task: "asyncio.Task") -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            log.error(f"Startup transcript reprocess DIED: {exc!r} -- archived "
                      f"sessions may still carry the older redaction; "
                      f"POST /transcripts/reprocess per tenant")

    # Item 9b: a save the embedder missed (writeback keeps it raw) goes on the
    # tenant's pending list and is indexed once the embedder answers again:
    # on that tenant's next good save, and at startup. PRIMARY embedder only,
    # like /vec/backfill: a fallback would mix vector spaces in one index or
    # send memory text off the box. One drain per tenant at a time.
    drain_tasks: set = set()
    draining: set[str] = set()

    # 9d: a demoted memory never surfaces, whatever put its vector back.
    # Recall and preflight drop a hit whose record carries superseded_by,
    # and say so once per id: such a vector means the index is damaged.
    warned_superseded: set[str] = set()

    def _drop_superseded(memory_id: str) -> None:
        if memory_id not in warned_superseded:
            warned_superseded.add(memory_id)
            log.warning(f"Demoted memory {memory_id} is still in the vec index; dropped from "
                        f"recall. POST /vec/backfill removes it.")

    # 14 A: a vec row whose record is gone (deleted by hand or by a stick sync,
    # or a memory folder that is not there right now) is not served either.
    # Per id for the first few, then one summary line per request with the
    # count: an unmounted folder must not log one line per row of the index.
    warned_orphans: set[str] = set()
    ORPHAN_WARN_IDS = 5

    def _report_orphans(memory_ids: list[str]) -> None:
        new = [m for m in dict.fromkeys(memory_ids) if m not in warned_orphans]
        quiet = 0
        for memory_id in new:
            if len(warned_orphans) < ORPHAN_WARN_IDS:
                log.warning(f"Vec row {memory_id} has no record on disk; dropped from "
                            f"recall. POST /vec/backfill?prune_orphans=true removes it.")
            else:
                quiet += 1
            warned_orphans.add(memory_id)
        if quiet:
            log.warning(f"{quiet} more vec rows with no record on disk dropped from recall "
                        f"({len(warned_orphans)} since start; not logged one by one). "
                        f"Is the memory folder there? If it is, "
                        f"POST /vec/backfill?prune_orphans=true removes them.")

    async def _drain_tenant(key: str, tenant: dict) -> None:
        if key in draining:
            return
        draining.add(key)
        try:
            stats = await drain_pending(
                tenant["vec"], tenant["memory_dir"], tenant["pending"],
                lambda t: embedder.primary.embed(t, task_type="document"))
            log.info(f"Pending re-index '{key}': {stats['embedded']} indexed, "
                     f"{stats['dropped']} dropped, {stats['left']} still owed")
        except Exception as e:
            log.error(f"Pending re-index '{key}' failed: {e!r}")
        finally:
            draining.discard(key)

    def _schedule_drain(key: str, tenant: dict) -> None:
        task = asyncio.create_task(_drain_tenant(key, tenant))
        drain_tasks.add(task)  # a bare create_task can be garbage-collected
        task.add_done_callback(drain_tasks.discard)

    async def _startup_drain() -> None:
        for name, d in _tenant_data_dirs():
            if not (d / "vec_pending.txt").exists():
                continue
            if name in config.agents and config.agents[name].read_only:
                continue
            try:
                tenant = tenants.get(name)
            except Exception as e:  # one bad tenant must not end the sweep
                log.error(f"Pending re-index at startup skipped '{name}': {e!r}")
                continue
            await _drain_tenant(name, tenant)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Fail closed on EVERY serving path — this runs under uvicorn/gunicorn
        # (e.g. `uvicorn agentb.server:create_app --factory`) as well as
        # `python -m agentb.server`. Refuses to serve a non-loopback bind with
        # no auth unless server.allow_unauthenticated is set.
        assert_safe_auth_posture(config)
        # The one TLS context every provider client shares: built here, before
        # serving and before the first probe, so its CA-bundle load (~200 ms
        # on Windows) never lands on a request or blocks a refresh.
        shared_ssl_context()
        # A model whose vectors are not the index's size cannot save anything;
        # say so now in one line instead of a 500 on every save. The first
        # provider health probe runs alongside it under the same timeout, so
        # start stays within the PROBE_TIMEOUT_S budget.
        problem, _ = await asyncio.gather(probe_embedding_dim(embedder),
                                          refresh_provider_health())
        if problem:
            raise RuntimeError(f"Refusing to start: {problem}")
        # First /health counts before serving; before any task needs cleanup.
        await refresh_session_counts()
        log.info(f"⚡ Mnemo Cortex v{__version__} — I remember everything so your agent doesn't have to.")
        log.info(f"  Reasoning: {reasoner.status}")
        log.info(f"  Embedding: {embedder.status}")
        log.info(f"  Data dir:  {config.data_dir}")
        log.info(f"  Agents:    {list(config.agents.keys()) or ['default']}")
        log.info(f"  Personas:  {list(config.personas.keys())}")
        log.info(f"  Live Wire: /ingest endpoint active — every exchange captured")
        # Keep a reference (a bare create_task can be garbage-collected) and
        # log loudly if the loop ever exits — background archival, the
        # dreamer-reclassify, Analyst, and Muse passes all die with it.
        maintenance_task = asyncio.create_task(maintenance_loop())
        maintenance_task.add_done_callback(_log_maintenance_exit)
        # v4.25.1: bring every tenant's transcript archive up to the current
        # REDACTION_VERSION once per start, off the event loop.
        reprocess_task = asyncio.create_task(asyncio.to_thread(_startup_transcript_reprocess))
        reprocess_task.add_done_callback(_log_reprocess_exit)
        startup_drain = asyncio.create_task(_startup_drain())
        drain_tasks.add(startup_drain)
        startup_drain.add_done_callback(drain_tasks.discard)
        counts_task = asyncio.create_task(session_counts_loop())
        provider_health_task = asyncio.create_task(provider_health_loop())
        try:
            yield
        finally:
            counts_task.cancel()
            provider_health_task.cancel()
            maintenance_task.cancel()
            # a drain writes the vec index: stop it before the stores close
            for task in list(drain_tasks):
                task.cancel()
            await asyncio.gather(*drain_tasks, return_exceptions=True)
            try:
                with suppress(asyncio.CancelledError):
                    await maintenance_task
                with suppress(asyncio.CancelledError):
                    await counts_task
                with suppress(asyncio.CancelledError):
                    await provider_health_task
                # 4.25.2: a thread cannot be cancelled; give a running sweep
                # a short grace, then say so rather than hang silently.
                if not reprocess_task.done():
                    await asyncio.wait({reprocess_task}, timeout=5)
                    if not reprocess_task.done():
                        log.warning("Shutdown: transcript reprocess sweep still running; "
                                    "sessions it had not reached are redone at next start")
            finally:
                if jev is not None:
                    await jev.aclose()
                tenants.close()

    app = FastAPI(
        title="Mnemo Cortex",
        description="Drop-in memory superhero for AI agents",
        version=__version__,
        lifespan=lifespan,
    )
    if config.server.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=config.server.cors_origins,
                           allow_methods=["*"], allow_headers=["*"])

    # The startup guard above checks the configured bind address, but ASGI
    # launchers can override it (for example: a loopback config launched with
    # ``uvicorn agentb.server:create_app --factory --host 0.0.0.0``). Preserve the fail-closed
    # guarantee at request time too: an unauthenticated deployment that has
    # not explicitly opted open may serve loopback clients only, regardless
    # of how the process was actually bound.
    #
    # The Origin check below applies whenever no token is configured, the
    # ``allow_unauthenticated`` opt-in included: opting open was meant to
    # trust LAN peers, not every web page a LAN user visits (review finding
    # on the GHSA-682p-grrx-wrwg fix, 2026-10-18). The peer and Host checks
    # stay loopback-mode only; an opted-open LAN server is reached by name
    # or IP from other machines, so a Host allow-list would break it. Such a
    # deployment stays exposed to DNS-rebinding READS until it sets a token.
    if not (config.server.auth_token or config.server.scoped_tokens):
        local_names = _local_host_names(config)
        loopback_only = not config.server.allow_unauthenticated

        @app.middleware("http")
        async def enforce_unauthenticated_loopback(request: Request, call_next):
            if loopback_only:
                client_host = request.client.host if request.client else ""
                if not _is_loopback_host(client_host):
                    return Response(
                        "Forbidden: unauthenticated access is loopback-only",
                        status_code=403,
                    )
                # DNS rebinding: a page on attacker.example re-points its name
                # at 127.0.0.1 and then reads the API "same-origin". Browsers
                # send no Origin on same-origin GETs, but the Host header still
                # names the attacker's domain, so only answer to local names.
                host_header = request.headers.get("host")
                if host_header is not None and \
                        not _is_local_host_header(host_header, local_names):
                    return Response(
                        "Forbidden: unauthenticated access needs a local Host name",
                        status_code=403,
                    )
            # A browser on this machine is a loopback peer too, so a web page
            # could drive the API (CORS "simple" requests skip preflight).
            # Without a token, only Origin-less clients (CLI, MCP, scripts),
            # local pages, or explicitly listed origins get through. A "*"
            # in cors_origins does not count here (GHSA-682p-grrx-wrwg).
            origin = request.headers.get("origin")
            if origin is not None and origin not in config.server.cors_origins \
                    and not _is_local_origin(origin, local_names):
                return Response(
                    "Forbidden: cross-origin access needs auth or a listed origin",
                    status_code=403,
                )
            return await call_next(request)

    # ── Body-size guard (DoS) ──
    # Reject oversized payloads before they get embedded, indexed, or written
    # to disk. Enforced while the body streams — a header-only check was
    # bypassable by omitting Content-Length (chunked transfer encoding).
    if config.server.max_body_bytes > 0 or config.server.max_transcript_bytes > 0:
        app.add_middleware(BodySizeLimitMiddleware,
                           max_bytes=config.server.max_body_bytes,
                           path_limits={"/transcripts": config.server.max_transcript_bytes})

    # ── Auth ──
    # Two tiers (v4.9): the master auth_token keeps full access; scoped tokens
    # (server.scoped_tokens) are pinned to one agent tenant + an endpoint
    # allowlist. The middleware decides WHO the token is; the scoped endpoints
    # enforce the tenant pin on the request body via _enforce_scope() — the
    # config loader guarantees only pin-enforcing endpoints can be allowlisted.
    def _token_eq(a: str, b: str) -> bool:
        return hmac.compare_digest(a.encode(), b.encode())

    if config.server.auth_token or config.server.scoped_tokens:
        @app.middleware("http")
        async def check_auth(request: Request, call_next):
            # /app/* is the Pocket Mnemo shell: static, secret-free — the
            # token lives on the phone and rides every /chat call.
            if request.url.path == "/health" or _is_pocket_app_path(request.url.path):
                return await call_next(request)
            token = (request.headers.get("X-API-KEY") or
                     request.headers.get("Authorization", "").replace("Bearer ", ""))
            if config.server.auth_token and _token_eq(token, config.server.auth_token):
                return await call_next(request)
            for st in config.server.scoped_tokens:
                if _token_eq(token, st.token):
                    if request.url.path not in st.endpoints:
                        return Response(
                            f"Forbidden: token for agent '{st.agent_id}' is not "
                            f"scoped to {request.url.path}", status_code=403)
                    request.state.scoped_agent_id = st.agent_id
                    return await call_next(request)
            return Response("Unauthorized", status_code=401)

    def _enforce_scope(request: Request, agent_id: Optional[str]) -> None:
        """403 unless the request's agent_id matches the token's pin. A missing
        agent_id also fails — it would otherwise land in the 'default' tenant."""
        pinned = getattr(request.state, "scoped_agent_id", None)
        if pinned is not None and agent_id != pinned:
            raise HTTPException(
                403, f"Token is scoped to agent '{pinned}'")

    # ── Health ──
    # /health touches no disk on the event loop. While a big upload redacts in
    # a worker thread holding the GIL, every glob/stat here waited for the GIL
    # back, and /health took seconds (the 2026-12-03 watchdog kill). The
    # session counts are refreshed off the loop; /health serves the last one.
    session_counts = {"hot": 0, "warm": 0, "cold": 0}

    def _count_sessions(sessions_list) -> dict:
        total = {"hot": 0, "warm": 0, "cold": 0}
        for sessions in sessions_list:
            for tier, n in sessions.counts().items():
                total[tier] += n
        return total

    async def refresh_session_counts():
        # Snapshot on the loop: a request can add a tenant mid-count.
        snapshot = [t["sessions"] for t in tenants._tenants.values()]
        try:
            session_counts.update(await asyncio.to_thread(_count_sessions, snapshot))
        except Exception as e:  # keep the last counts; next refresh retries
            log.warning(f"/health session count refresh failed: {e!r}")

    async def session_counts_loop():
        while True:
            await asyncio.sleep(HEALTH_SESSIONS_REFRESH_S)
            await refresh_session_counts()

    # The provider probes are network calls (OpenRouter GET /key, up to 10 s).
    # Run inside /health, the caller that found the cache expired waited for
    # one (0.3-0.8 s on the live host, every 30 s). They run on a timer instead;
    # /health serves the last result. Unhealthy until the first probe says
    # otherwise.
    provider_health = {"reasoning": False, "embedding": False}

    async def _probe(name, provider) -> bool:
        try:
            return bool(await asyncio.wait_for(provider.health_check(), PROBE_TIMEOUT_S))
        except Exception as e:  # a raise or a timeout is unhealthy (fail closed)
            log.warning(f"/health {name} probe failed: {e!r}")
            return False

    async def refresh_provider_health():
        r_ok, e_ok = await asyncio.gather(_probe("reasoning", reasoner),
                                          _probe("embedding", embedder))
        provider_health.update(reasoning=r_ok, embedding=e_ok)

    async def provider_health_loop():
        # Sleep, then probe: a slow probe delays the next one, never stacks.
        while True:
            await asyncio.sleep(HEALTH_PROVIDERS_REFRESH_S)
            await refresh_provider_health()

    @app.get("/health", response_model=HealthResponse)
    async def health():
        r_ok = provider_health["reasoning"]
        e_ok = provider_health["embedding"]
        total_sessions = dict(session_counts)
        # The pause file is fresh on every call (it gates capture), so read it
        # in a worker thread rather than cache it.
        capture = await asyncio.to_thread(gate.status)

        return HealthResponse(
            status="ok" if (r_ok and e_ok) else ("degraded" if (r_ok or e_ok) else "down"),
            version=__version__,
            timestamp=datetime.now(timezone.utc).isoformat(),
            reasoning={**reasoner.status, "healthy": r_ok},
            embedding={**embedder.status, "healthy": e_ok},
            agents_configured=list(config.agents.keys()) + tenants.active_tenants,
            default_persona=config.default_persona,
            sessions=total_sessions,
            capture=capture,
        )

    # ── Context ──
    @app.post("/context", response_model=ContextResponse)
    async def context(req: ContextRequest, request: Request, read_tenant=ReadTenant):
        """Recall one tenant's context.

        ``agent_id`` may be omitted only on a legacy/default-only install.  On
        a multi-tenant installation omission is an explicit 400: the server
        will neither invent a tenant nor return a misleading empty 200.  A
        future cross-tenant search must be a separate, deliberate contract.
        """
        _enforce_scope(request, req.agent_id)
        if req.agent_id is None and tenants.has_named_tenants():
            raise HTTPException(
                400,
                "agent_id is required on a multi-tenant installation; "
                "unscoped /context search is not supported",
            )
        start = time.time()
        persona = get_persona(config, req.persona, req.agent_id)
        # v4.17: the lens is the caller's if named, else the persona's
        # (strict/default -> focus, creative -> explore). Reported back as `mode`.
        mode = req.mode or persona_recall_mode(persona)
        tenant = read_tenant(req.agent_id)
        memory_dir = tenant["memory_dir"]
        vec_store: VecStore = tenant["vec"]
        orphans: list[str] = []     # 14 A: rows with no record, reported once below

        # v3 filter setup. exclude_categories defaults to DEFAULT_HIDDEN_CATEGORIES
        # (session_log). Caller can opt back in by passing an explicit list — even
        # an empty one — to disable hiding.
        # v4.18.4: the `recent` lens exists for "what was I doing", which
        # lives in session_log — hiding it by default would make the lens
        # answer everything except its own question (review, 2026-09-05).
        # recent hides nothing unless the caller says so.
        if req.exclude_categories is None:
            effective_exclude = set() if mode == "recent" else set(DEFAULT_HIDDEN_CATEGORIES)
        else:
            effective_exclude = set(req.exclude_categories)
        # If caller asked for a specific category, never hide it.
        if req.category:
            effective_exclude.discard(req.category)

        # Single source of truth for the metadata filter. Every check is
        # metadata-only (no embedding needed), so the same predicate gates both
        # post-recall chunks (keep_chunk) and the L3 disk-walk *before* it
        # embeds (l3_scan prefilter) — that pushdown is the v3.3.1 perf fix.
        def passes_metadata(source=None, category=None, age_days=None, stale_warning=None) -> bool:
            if req.source:
                # Strict: pre-v3 records have no source, can't satisfy a source filter.
                if not source or source != req.source:
                    return False
            if req.category and category != req.category:
                return False
            if category and category in effective_exclude:
                return False
            if req.max_age_days is not None and age_days is not None and age_days > req.max_age_days:
                return False
            if req.exclude_stale and stale_warning and stale_warning.get("severity") == "stale":
                return False
            return True

        def keep_chunk(c: ContextChunk) -> bool:
            return passes_metadata(
                source=c.provenance_source,
                category=c.category,
                age_days=c.age_days,
                stale_warning=c.stale_warning,
            )

        # Over-fetch so post-filter trims don't leave us short. Explore mode
        # fetches wider: its candidates live below the top hit, so a narrow
        # pool would leave the adjacent band empty.
        pool_factor = 5 if mode == "explore" else 3
        overfetch = max(req.max_results * pool_factor, req.max_results + 5)

        cache_hits = {"HOT": 0, "L1": 0, "VEC": 0, "LEX": 0, "L2": 0, "L3": 0, "MEM0": 0}
        # v4.21: the lexical lane's MATCH expression, built once from the
        # caller's prompt (expansion variants are paraphrases; the exact
        # identifiers the lane exists for live in the original wording).
        lex_terms = lexical_terms(req.prompt) if config.ranking.lexical_enabled else []
        # 4.24.0: the media classes the prompt's file names belong to
        lex_media = media_classes(req.prompt) if config.ranking.lexical_enabled else []

        # v4.1: tiers no longer fill a sequential budget. Each tier contributes
        # its filtered candidates to a pool; the pool is re-ranked by the
        # composite score (similarity + recency + category importance + access
        # frequency) and trimmed once at the end. Under the old budget fill,
        # whichever tier ran first owned the result slots regardless of how
        # weak its matches were.
        #
        # v4.2 (Thesaurus Loop): a single retrieval pass is factored out here so
        # the same pass can run once for the original query or once per expanded
        # phrasing. With expansion off the handler calls this exactly once and
        # merge_passes is an identity over that one pass → behaviour is
        # byte-identical to the v4.1 pooled re-rank handler.
        async def _retrieve_for_embedding(query_embedding) -> list[ContextChunk]:
            pass_chunks: list[ContextChunk] = []

            # E3 (2026-09): the HOT, L1 and L2 tiers no longer feed this pool.
            # Measured before the cut (read-only probes, 2026-09-01/02, all
            # four tenants, 366 queries / 3,665 served chunks — served, i.e.
            # post-trim, so a lower bound on what the tiers pooled): VEC
            # 99.8 %, L1 0.2 % (one tenant), HOT and L2 zero everywhere. HOT
            # could only ever serve session_log rows (hidden by default) and
            # the one tenant with hot sessions held heartbeat polls; L2 stopped
            # taking writes in v4.1. Each removed tier also carried its own
            # relevance scale (HOT a 0.75 sentinel, L1 cosine ≥0.75) into a
            # pool whose VEC hits top out near 0.58; the mixing is now down to
            # VEC and L3 (L3 emits raw cosine — both modes normalise the pool
            # via pool_similarities since E4). The cache_hits keys stay for
            # wire compatibility; they report zero.

            # Intra-pass cross-tier dedup: a memory written via /writeback is
            # in the vec index AND on disk where the L3 walk finds it. Without
            # this, the same chunk appears once per tier within this pass. (Cross-PASS
            # dedup — fusing the original query with expanded phrasings — happens
            # in merge_passes, by max-relevance, not first-wins.)
            seen_memory_ids: set[str] = set()

            # VEC: indexed sqlite-vec lookup over written memories.
            # #468: push the category filter INTO the kNN. A session_log-dominated
            # store (cc) otherwise hands back an all-hidden top-k → every category
            # filter falls through to the slow L3 disk-walk. With the category
            # column, search over-fetches and filters in-index so VEC fills the
            # budget. keep_chunk below still disk-truths every hit (final authority).
            # Note the over-fetch compounds: top_k here is already `overfetch`
            # (3×max_results, for the post-filter trim), and search multiplies THAT
            # by the multiplier — so the kNN fetches ~15×max_results candidates when
            # a category filter is active. Intentional headroom for thin categories;
            # the kNN cost of a larger k is negligible and the handler trims to
            # max_results regardless.
            vec_filter_active = bool(req.category) or bool(effective_exclude)

            def _chunk_from_vec_hit(hit) -> Optional[ContextChunk]:
                record = record_file(hit.source_file, memory_dir)
                if hit.source_file and record is None:
                    orphans.append(hit.memory_id)
                    return None
                # vec0 distance is L2 by default; convert to similarity-ish (0..1)
                relevance = 1.0 / (1.0 + hit.distance)
                # v4.0.1: load category/source from the memory's JSON so the
                # metadata filter (session_log exclusion, stale, source) applies
                # to VEC hits too. Without this the VEC tier silently bypassed
                # every category filter — session_log noise crowded recall.
                category = provenance_source = None
                age_days = stale = None
                revises: list = []
                if record is not None:
                    try:
                        mj = json.loads(record.read_text(encoding="utf-8"))
                        if mj.get("superseded_by"):
                            _drop_superseded(hit.memory_id)
                            return None
                        category = mj.get("category")
                        provenance_source = mj.get("source")
                        # v4.18.4: the near-duplicates this write was FORCED past
                        # (ranking.order_revisions). `supersedes` targets leave the
                        # index at write time, so they are never in a pool.
                        if mj.get("near_dup_forced"):
                            revises = list(mj.get("near_dup_of") or [])
                    except Exception:
                        pass
                if hit.created_at:
                    age_days = (time.time() - hit.created_at) / 86400.0
                    if category:
                        stale = compute_stale_warning(category, hit.created_at)
                return ContextChunk(
                    content=hit.text,
                    source=f"memory:{hit.memory_id}",
                    relevance=relevance,
                    cache_tier="VEC",
                    memory_id=hit.memory_id,
                    provenance_source=provenance_source,
                    category=category,
                    age_days=age_days,
                    stale_warning=stale,
                    revises=revises,
                )

            if vec_store.count() > 0:
                def _vec_pass(multiplier: int) -> bool:
                    """Run one filtered kNN and ingest survivors. Returns False
                    only on a search error, so the escalation retry can skip a
                    kNN that would just fail (and log) identically again."""
                    try:
                        vec_hits = vec_store.search(
                            query_embedding,
                            top_k=overfetch,
                            include_category=req.category,
                            exclude_categories=effective_exclude,
                            overfetch_multiplier=multiplier,
                        )
                    except VecDimMismatch as e:
                        log.error(f"vec query dim mismatch: {e}")
                        return False
                    for hit in vec_hits:
                        if hit.memory_id in seen_memory_ids:
                            continue
                        c = _chunk_from_vec_hit(hit)
                        if c is not None and keep_chunk(c):
                            pass_chunks.append(c)
                            seen_memory_ids.add(hit.memory_id)
                    return True

                vec_ok = _vec_pass(config.cache.vec_category_overfetch_multiplier)
                # v4.9.2 escalation: a filtered kNN comes back short when the
                # query's semantic neighborhood is dominated by a hidden
                # category — session-flavored prompts on a session_log-heavy
                # store land ~all their neighbors in the hidden 65%, so even a
                # 15× over-fetch filters down to less than max_results. One
                # wider retry costs milliseconds; the L3 disk-walk it prevents
                # costs tens of seconds on a large store (S120: 23s observed,
                # 6.2k files). Escalate once, then accept what we have.
                if vec_ok and vec_filter_active and len(pass_chunks) < req.max_results:
                    _vec_pass(config.cache.vec_category_overfetch_multiplier * 5)
                # v4.18.4 — the recent lens RETRIEVES by recency too: the kNN
                # pool holds the nearest neighbours, and on a store of
                # thousands of near-identical session logs the newest one is
                # routinely outside it (review, 2026-09-05). Union the newest
                # rows into the pool; the band gate below decides on-topic.
                if mode == "recent":
                    try:
                        newest_hits = vec_store.newest(query_embedding, n=overfetch,
                                                       include_category=req.category or None,
                                                       exclude_categories=effective_exclude)
                    except VecDimMismatch as e:
                        # same failure the kNN leg screams on; never feed
                        # fabricated distances into the pool (that would also
                        # mark VEC as served and skip the L3 escape hatch)
                        log.error(f"vec newest dim mismatch: {e}")
                        newest_hits = []
                    for hit in newest_hits:
                        if hit.memory_id in seen_memory_ids:
                            continue
                        c = _chunk_from_vec_hit(hit)
                        if c is not None and keep_chunk(c):
                            pass_chunks.append(c)
                            seen_memory_ids.add(hit.memory_id)

            # LEX (v4.21): the lexical lane. BM25 over the same stored text
            # finds the memory that holds the prompt's exact identifier —
            # an advisory id, an error string, a file name, a hash — when
            # the kNN neighbourhood missed it. Two effects on the pool:
            #   1. a hit already pooled by VEC gets its lexical evidence
            #      attached (composite_score's lexical term);
            #   2. a hit VEC did not pool joins as a LEX chunk, scored on
            #      the SAME cosine scale as everything else — its stored
            #      vector against the query, mapped to VEC's wire
            #      relevance 1/(1+d) — so it earns its rank on meaning
            #      plus words, never on words alone.
            # Evidence is normalised to the lane's best hit (1.0), so a
            # prompt of common words yields weak, evenly spread credit.
            # Gated on the query's dimension like the kNN is: on a mismatch
            # the vector lane screams and serves nothing so L3 can rescue
            # the recall; a LEX cosine over a truncating zip would serve
            # fabricated relevance AND fill the pool past the L3 gate
            # (review, 2026-09-10).
            if (lex_terms or lex_media) and vec_store.count() > 0 and len(query_embedding) == EMBED_DIM:
                query_unit = unit_vector(query_embedding)
                try:
                    lex_hits = vec_store.lexical_search(
                        lex_terms,
                        top_k=overfetch,
                        include_category=req.category,
                        exclude_categories=effective_exclude,
                        overfetch_multiplier=config.cache.vec_category_overfetch_multiplier,
                        phonetic=config.ranking.phonetic_enabled,
                        media=lex_media,
                    )
                except sqlite3.Error as e:
                    # the vector lane already served; a broken lexical lane
                    # degrades to 4.20 behaviour out loud, never silently
                    log.error(f"lexical lane failed (agent={req.agent_id}): {e}")
                    lex_hits = []
                # 4.21.1: the rare identifiers the prompt named, and the
                # memories that hold them — pinned to the front of the served
                # window (ranking.exact_first, capped there). One bounded
                # single-term seek per exact term; the hits are pooled even
                # when the OR-query's top_k would have cut them (the live
                # case: rank 19 of 15).
                exact_ids: set[str] = set()
                try:
                    for term in vec_store.exact_terms(lex_terms):
                        for eh in vec_store.lexical_search(
                                [term], top_k=LEX_EXACT_MAX_DF,
                                include_category=req.category,
                                exclude_categories=effective_exclude,
                                prune=False, phonetic=False):
                            exact_ids.add(eh.memory_id)
                            if eh.memory_id not in {h.memory_id for h in lex_hits}:
                                lex_hits.append(eh)
                except sqlite3.Error as e:
                    log.error(f"lexical exact pass failed (agent={req.agent_id}): {e}")
                if lex_hits:
                    top_lex = lex_hits[0].score or 1.0
                    pooled = {c.memory_id: c for c in pass_chunks if c.memory_id}
                    for lh in lex_hits:
                        evidence = max(0.0, lh.score / top_lex)
                        already = pooled.get(lh.memory_id)
                        if already is not None:
                            already.lexical = max(already.lexical, evidence)
                            already.exact = already.exact or lh.memory_id in exact_ids
                            continue
                        if lh.memory_id in seen_memory_ids:
                            continue
                        stored = vec_store.get_embedding(lh.memory_id)
                        if stored is None or len(stored) != EMBED_DIM:
                            continue  # text row without a (usable) vector: not a served memory
                        cos = sum(a * b for a, b in zip(stored, query_unit))
                        distance = math.sqrt(max(0.0, 2.0 - 2.0 * cos))
                        c = _chunk_from_vec_hit(VecHit(
                            memory_id=lh.memory_id, text=lh.text, distance=distance,
                            source_file=lh.source_file, created_at=lh.created_at,
                            category=lh.category,
                        ))
                        if c is None:
                            continue
                        c.cache_tier = "LEX"
                        c.lexical = evidence
                        c.exact = lh.memory_id in exact_ids
                        if keep_chunk(c):
                            pass_chunks.append(c)
                            seen_memory_ids.add(lh.memory_id)

            # L3: the expensive disk-walk (embeds candidates) stays an escape
            # hatch — only runs when VEC couldn't fill the request AND served
            # nothing at all.
            # #468 / v4.9.2 established the short-circuit for the filtered
            # path: when a category filter was pushed into the kNN and VEC
            # served survivors, VEC (plus its escalation retry) already did
            # the over-fetch L3 would duplicate; a partial result beats the
            # multi-second disk-walk (which on a large store exceeds the bridge
            # timeout — the vec search contract says the caller must NOT fall
            # through). E3 made it uniform: with the HOT/L1/L2 tiers gone,
            # nothing pads the pool between VEC and L3 any more, so on the
            # UN-filtered path (exclude_categories=[] and no category) a VEC
            # pass that under-filled by one would have walked the disk —
            # measured in review at 0 → 80 document embeds on a thin store.
            # Gate on a real VEC contribution, NOT just "index non-empty":
            # in the un-backfilled deploy window the category columns are NULL,
            # so include filters match nothing, exclusion filters drop nothing
            # in-index and keep_chunk then drops everything on disk-truth —
            # both leave zero VEC survivors, and there L3 is still the escape
            # hatch that finds the memories. Every VEC chunk that reached
            # pass_chunks already passed keep_chunk, so a survivor here is by
            # definition on-filter.
            vec_served = any(c.cache_tier == "VEC" for c in pass_chunks)
            if len(pass_chunks) < req.max_results and not vec_served:
                l3_results = [
                    c for c in await l3_scan(memory_dir, query_embedding,
                                              # L3 embeds candidate DOCUMENTS, not the query
                                              embed_fn=lambda t: embedder.embed(t, task_type="document"),
                                              threshold=config.cache.l3_similarity_threshold,
                                              top_k=overfetch,
                                              prefilter=passes_metadata,
                                              max_candidates=config.cache.l3_max_candidates)
                    if keep_chunk(c) and (not c.memory_id or c.memory_id not in seen_memory_ids)
                ]
                pass_chunks.extend(l3_results)

            return pass_chunks

        try:
            query_embedding = await embedder.embed(req.prompt, task_type="query")
        except Exception as e:
            raise HTTPException(503, f"Embedding unavailable: {e}")

        # Standard pass — always runs, identical to v4.1.
        standard = await _retrieve_for_embedding(query_embedding)
        all_chunks = merge_passes([standard])

        # Thesaurus Loop (v4.2): escalate ONLY when the first pass whiffed. A
        # zero/weak result fans the query into a few alternative phrasings (one
        # isolated Flash call), searches each, and fuses by max-relevance. Good
        # searches never reach this branch, so there's no hot-path cost.
        exp = config.expansion
        expansion_allowed = req.expand is True or (req.expand is None and exp.enabled)
        if expansion_allowed and not req.batch \
                and should_expand(req.prompt, all_chunks, exp):
            variants = await expand_query(req.prompt, exp, expand_or_key, expand_or_base)
            extra_passes = []
            for v in variants:
                try:
                    v_emb = await embedder.embed(v, task_type="query")
                except Exception as e:
                    # A failed variant embed must not sink the recall — skip it.
                    log.warning(f"expansion variant embed failed (skipped): {e}")
                    continue
                extra_passes.append(await _retrieve_for_embedding(v_emb))
            if extra_passes:
                before = top_relevance(all_chunks)
                all_chunks = merge_passes([standard, *extra_passes])
                log.info(
                    "query expansion fired (agent=%s): %d variant(s), "
                    "top relevance %.3f -> %.3f, pool %d",
                    req.agent_id, len(extra_passes), before,
                    top_relevance(all_chunks), len(all_chunks),
                )

        # Re-rank the pooled candidates, then a single trim. Explore mode uses
        # its own self-contained scoring (module constants, no RankingConfig)
        # and therefore works even with composite ranking disabled — a recall
        # mode that silently no-ops would be a silent degradation.
        if mode == "explore":
            # Serendipity lens: adjacency to the pool's top hit, no recency,
            # novelty over familiarity. Zero-scored chunks are the noise band
            # and must not pad the results.
            # v4.21: LEX chunks are in this pool as candidates; the lens
            # deliberately ignores chunk.lexical (so does `recent` below) —
            # adjacency and date are their criteria, not word overlap. A LEX
            # chunk can never raise the pool's top (it was outside the kNN's
            # returned set), so the band constants are undisturbed.
            access = vec_store.access_counts([c.memory_id for c in all_chunks if c.memory_id])
            # E4: the lens reads the same pool-normalised similarity focus
            # mode scores on (cosine, every tier on one scale, anchored on
            # the pool's best hit — ranking.py), so the band constants are
            # span fractions and an L3 hit's raw cosine can no longer set a
            # top the VEC band cannot reach. Wire `relevance` unchanged.
            sims = pool_similarities([(c.relevance, c.cache_tier) for c in all_chunks])
            top_sim = max(sims, default=0.0)
            scored = [
                (explore_score(
                    similarity=sim,
                    top_similarity=top_sim,
                    category=c.category,
                    access_count=access.get(c.memory_id, 0) if c.memory_id else 0,
                ), c)
                for sim, c in zip(sims, all_chunks)
            ]
            all_chunks = [c for s, c in sorted(
                scored, key=lambda sc: sc[0], reverse=True) if s > 0.0]
        elif mode == "recent":
            # v4.18.4 — the boot lens (E1, proving ground S03). "What was I
            # working on" is a RECENCY question asked over near-identical
            # session memories: on the focus lens a 0.06-cosine wording gap
            # (topic nouns) outweighed 13 days of age and the latest session
            # ranked 12th of 13. No weight fixes that without breaking the
            # focus contract (an old exact doctrine beats a fresh marginal
            # state), so it is a different lens: similarity only GATES —
            # anything inside the pool's band (pool_similarities > 0) is
            # on-topic — and the date ORDERS. Newest first, the noise band
            # excluded, unknown age last.
            now = time.time()
            sims = pool_similarities([(c.relevance, c.cache_tier) for c in all_chunks])
            # 4.21.1: a pinned chunk (rare identifier the prompt named) passes
            # the band gate — the prompt picked it, its cosine is beside the point
            in_band = [c for sim, c in zip(sims, all_chunks) if sim > 0.0 or c.exact]
            all_chunks = exact_first(sorted(in_band, key=lambda c: chunk_age_days(c, now)),
                                     limit=max(1, req.max_results // 2))
        elif config.ranking.enabled:
            now = time.time()

            def _age(c: ContextChunk) -> Optional[float]:
                if c.age_days is not None:
                    return c.age_days
                if c.created_at:
                    return (now - float(c.created_at)) / 86400.0
                return None

            access = vec_store.access_counts([c.memory_id for c in all_chunks if c.memory_id])
            # Experiment One: similarity enters the composite normalised over
            # the pool (cosine, anchored on the best hit — ranking.py); raw
            # tier relevance left the term inert. Wire `relevance` unchanged.
            sims = pool_similarities([(c.relevance, c.cache_tier) for c in all_chunks])
            scored = [
                (composite_score(
                    similarity=sim,
                    age_days=_age(c),
                    category=c.category,
                    access_count=access.get(c.memory_id, 0) if c.memory_id else 0,
                    cfg=config.ranking,
                    lexical=c.lexical,
                ), c)
                for sim, c in zip(sims, all_chunks)
            ]
            scored.sort(key=lambda sc: sc[0], reverse=True)
            # 4.21.1: a memory holding a rare identifier the prompt named is
            # served first — the prompt picked it; the score orders the rest.
            # At most half the window: pins re-order it, never own it.
            all_chunks = exact_first([c for _, c in scored], limit=max(1, req.max_results // 2))

        # v4.18.4: inside the served window a memory that revises another
        # served memory (forced past the dedup gate, `near_dup_of`) comes
        # first — the stale truth still serves, after the new one. Membership
        # is the score's decision; this only orders (ranking.order_revisions).
        selected = order_revisions(all_chunks[: req.max_results])

        # v4.23 authority tiers: a locked fact (probe/declared) about an
        # entity the prompt names speaks first. Same contract as exact_first —
        # the pin leads the window, it never owns it: at most half the slots,
        # the rest stay the score's decision. Soft memories are not filtered
        # or reclassified by this; the hard fact simply goes first.
        # Two edges (review 2026-09-15): a SCOPED token gets no pin — the facts
        # store is global and the tenant is not, so a partner token would read
        # Guy's declared facts; under-share is the only allowed failure (see
        # SCOPABLE_ENDPOINTS in config.py). A ONE-slot window gets the fact:
        # max(1, n // 2) is the same floor exact_first uses two blocks up, and
        # a hard fact about the named entity is the best single answer.
        fact_chunks: list[ContextChunk] = []
        scoped_caller = getattr(request.state, "scoped_agent_id", None) is not None
        try:
            for f in ([] if scoped_caller else
                      facts.locked_for_prompt(req.prompt, limit=min(3, max(1, req.max_results // 2)))):
                fact_chunks.append(ContextChunk(
                    f"[FACT:{f.authority}] {f.entity}.{f.attribute} = {f.value}",
                    f"fact:{f.entity}.{f.attribute}", 1.0, "FACT",
                    provenance_source="tool" if f.authority == "probe" else "user",
                    additional_tags=[f"authority:{f.authority}", f"confidence:{f.confidence}"],
                    age_days=round((time.time() - float(f.last_updated)) / 86400.0, 1),
                ))
        except Exception as e:
            log.error(f"locked-fact pin failed (agent={req.agent_id}): {e}")
        if fact_chunks:
            selected = fact_chunks + selected[: max(0, req.max_results - len(fact_chunks))]
        for c in selected:
            cache_hits[c.cache_tier] = cache_hits.get(c.cache_tier, 0) + 1

        # Served memories earn access credit — feeds the next recall's ranking.
        try:
            vec_store.bump_access([c.memory_id for c in selected if c.memory_id])
        except Exception as e:
            log.warning(f"recall_stats bump failed (non-fatal): {e}")

        _report_orphans(orphans)
        latency = (time.time() - start) * 1000
        return ContextResponse(
            chunks=[ContextChunkResponse(**c.to_dict()) for c in selected],
            total_found=len(selected),
            latency_ms=round(latency, 1),
            cache_hits=cache_hits,
            mode=mode,
            agent_id=req.agent_id,
            persona=persona.name,
            provider_used=embedder.active_label,
        )

    # ── Preflight ──
    @app.post("/preflight", response_model=PreflightResponse)
    async def preflight(req: PreflightRequest, request: Request, read_tenant=ReadTenant):
        _enforce_scope(request, req.agent_id)
        start = time.time()
        persona = get_persona(config, req.persona, req.agent_id)
        tenant = read_tenant(req.agent_id)
        vec_store: VecStore = tenant["vec"]

        # Same redaction choke point as /writeback + /ingest: the prompt and
        # draft go verbatim to the (possibly remote) reasoner, and this was
        # the one tenant payload that skipped redact_text.
        prompt, p_counts = redact_text(req.prompt)
        draft, d_counts = redact_text(req.draft_response)
        total_red = sum(p_counts.values()) + sum(d_counts.values())
        if total_red:
            log.warning(f"🔒 Redacted {total_red} secret(s) in preflight payload "
                        f"before reasoning ({ {**p_counts, **d_counts} })")

        system_prompt = build_preflight_system_prompt(persona)

        user_prompt = f"USER'S PROMPT:\n{prompt}\n\nAGENT'S DRAFT RESPONSE:\n{draft}\n\nReview and provide your preflight verdict as JSON."

        # Cross-reference memory. Until the E3 follow-up this read the L1
        # precache bundles and the L2 index (top 2 each, cosine >= the
        # persona's L1 threshold, default 0.75 — a bar the embedder's
        # on-topic cosines (~0.6-0.74) essentially never cleared, so the
        # block was empty in practice). Both tiers are retired from recall
        # (E3); the reasoner now sees the two nearest memories from the same
        # VEC index /context serves.
        try:
            query_embedding = await embedder.embed(prompt, task_type="query")
            # Same default hiding as /context: session_log rows (raw
            # auto-capture, archived-session summaries) never feed a verdict.
            # Over-fetch: a demoted hit dropped below must not cost the
            # reasoner one of its two live memories.
            hits = vec_store.search(query_embedding, top_k=4,
                                    exclude_categories=DEFAULT_HIDDEN_CATEGORIES)
            live, orphans = [], []
            for h in hits:
                if len(live) == 2:
                    break
                record = record_file(h.source_file, tenant["memory_dir"])
                if h.source_file and record is None:
                    orphans.append(h.memory_id)
                elif is_superseded(record):
                    _drop_superseded(h.memory_id)
                else:
                    live.append(h)
            _report_orphans(orphans)
            hits = live
            if hits:
                context_text = "\n\n".join(f"[VEC] {h.text}" for h in hits)
                user_prompt = f"MEMORY CONTEXT:\n{context_text}\n\n{user_prompt}"
        except Exception as e:
            log.warning(f"Preflight context retrieval failed: {e}")

        try:
            raw = await reasoner.generate(user_prompt, system=system_prompt)
            cleaned = raw.strip().strip("`").strip()
            if cleaned.startswith("json"):
                cleaned = cleaned[4:].strip()
            result = json.loads(cleaned)
            latency = (time.time() - start) * 1000

            return PreflightResponse(
                # A well-formed reasoner reply always carries a verdict; one
                # without it is malformed, and malformed must not rubber-stamp.
                verdict=result.get("verdict", "UNAVAILABLE").upper(),
                confidence=float(result.get("confidence", 0.5)),
                reason=result.get("reason", ""),
                enrichment=result.get("enrichment"),
                latency_ms=round(latency, 1),
                persona=persona.name,
                provider_used=reasoner.active_label,
            )
        except Exception as e:
            latency = (time.time() - start) * 1000
            log.warning(f"Preflight error: {e}")
            # Fail CLOSED-ish: a reasoner outage or garbage JSON used to
            # return PASS — a validation gate that rubber-stamps exactly when
            # it can't validate. UNAVAILABLE tells the caller no validation
            # happened; the caller decides whether to proceed.
            return PreflightResponse(
                verdict="UNAVAILABLE", confidence=0.0,
                reason=f"AgentB couldn't validate — no verdict available ({str(e)[:80]})",
                latency_ms=round(latency, 1),
                persona=persona.name,
                provider_used=reasoner.active_label,
            )

    # ── Writeback ──
    @app.post("/writeback", response_model=WritebackResponse)
    async def writeback(req: WritebackRequest, request: Request):
        return await _writeback(req, request)

    async def _writeback(req: WritebackRequest, request: Request, *,
                         window_exempt: bool = False) -> WritebackResponse:
        """The save core. `window_exempt` is for the server's own transcript
        pointer only (item 18b' F1): it is built from the FILTERED archive
        under a trusted clock, or carries no transcript text at all (#7142),
        so it holds no in-window text. A private argument, never a request field
        or query parameter: no client can claim it."""
        _enforce_scope(request, req.agent_id)
        if bad := _bad_memory_ids(req.supersedes):
            raise HTTPException(400, f"invalid memory id in supersedes: {bad[0]!r}")
        # Check read-only
        if req.agent_id and req.agent_id in config.agents:
            if config.agents[req.agent_id].read_only:
                raise HTTPException(403, f"Agent '{req.agent_id}' is read-only")

        # v4.1 capture gate: while paused, ambient/auto-capture-shaped writes
        # are DISCARDED — the sensitive window must not be persisted anywhere.
        # Deliberate manual saves (user/inferred, real summary) still land:
        # saving the *why* of a sensitive operation while ambient capture is
        # off is the intended workflow.
        #
        # item 18b': judged on EVENT time, not only on post time. A pause
        # leaves a window (capture_gate.py); an ambient write is discarded
        # when what it carries overlaps a window for its (agent, seat), or
        # when it is posted inside one. Event times count only with a client
        # clock we trust (change B); otherwise the write could hold anything
        # from the last WRITEBACK_LAG_S, and is judged on that.
        if not window_exempt and (req.category == "session_log" or req.source == "tool"
                                  or is_routine_log(req.summary, req.key_facts)):
            try:
                validate_seat(req.seat)
            except ValueError as e:
                raise HTTPException(400, str(e))
            now = time.time()
            windows = gate.windows_for(req.agent_id, req.seat)
            span = None
            ts = to_epoch(req.timestamp)
            if windows and clock_trusted(req.client_now, now):
                if req.event_span:
                    times = [to_epoch(v) for v in req.event_span]
                    if all(t is not None for t in times):
                        span = (min(times), max(times))
                elif ts is not None:
                    # A timestamp alone says when the write STARTED, not what
                    # it carries since: judge everything up to the post.
                    span = (ts, now)
            if span is not None:
                wid = (window_overlapping(windows, *span)
                       or window_overlapping(windows, now, now))
            else:
                # No trusted event time: the last LAG seconds, reaching back
                # to an (untrusted) timestamp when one is given.
                lo = now - WRITEBACK_LAG_S
                if ts is not None:
                    lo = min(lo, ts - GUARD_SECONDS)
                wid = window_overlapping(windows, lo, now)
            if wid:
                log.warning(f"Writeback discarded (capture pause window {wid} for "
                            f"{req.agent_id or 'default'}"
                            f"{' seat ' + req.seat if req.seat else ''}): {req.session_id}")
                return WritebackResponse(
                    status="paused", memory_id="", agent_id=req.agent_id,
                    l1_bundles_updated=0,
                    message=f"Capture is paused — ambient writeback discarded "
                            f"(window {wid}).",
                )

        # v4.1 secret redaction — the single choke point for everything that
        # enters the store. Runs BEFORE classification so a leaked key never
        # rides a classify call out to a remote LLM either.
        red_counts: dict[str, int] = {}

        def _r(text: str) -> str:
            clean, counts = redact_text(text or "")
            for k, v in counts.items():
                red_counts[k] = red_counts.get(k, 0) + v
            return clean

        summary = _r(req.summary)
        key_facts = [_r(f) for f in (req.key_facts or [])]
        decisions_made = [_r(d) for d in (req.decisions_made or [])]
        additional_tags = [_r(t) for t in (req.additional_tags or [])]
        if red_counts:
            log.warning(
                f"🔒 Redacted {sum(red_counts.values())} secret(s) in writeback "
                f"{req.session_id}: " + ", ".join(f"{k}×{v}" for k, v in red_counts.items())
            )

        tenant = tenants.get(req.agent_id)
        memory_dir = tenant["memory_dir"]
        vec_store: VecStore = tenant["vec"]

        ts = req.timestamp or datetime.now(timezone.utc).isoformat()
        # v4.18.2: a caller-supplied timestamp is the memory's birth, not the
        # moment it reached this server. Imports, stick carries and backfills
        # were landing with created_at=now — every recency term (ranker,
        # age_days, stale warnings, dedup age) then saw a 30-day-old memory
        # as newborn.
        # v4.18.3: the fallback is OBSERVABLE (record flag + warning), and a
        # future-dated stamp is clamped to now — an unclamped one pins recency
        # at 1.0 forever, suppresses stale warnings and escapes max_age_days.
        now = time.time()
        created_at, created_at_fallback = now, False
        if req.timestamp:
            parsed = _epoch_from_iso(req.timestamp)
            if parsed is None:
                created_at_fallback = True
                log.warning(f"Writeback {req.session_id}: unparseable timestamp "
                            f"{req.timestamp!r} — created_at falls back to now")
            else:
                created_at = min(parsed, now)

        # Embed once, then use the existing same-tenant index for a bounded
        # top-k candidate check before anything is persisted. SQLite work runs
        # through an isolated worker connection in dedup.py.
        full_text = summary + "\n" + "\n".join(key_facts)
        # v4.18.3: the id mixes in the CONTENT. It used to be session_id:ts
        # alone, so two writes sharing a stamp (every import, carry and
        # backfill that reuses one timestamp) silently overwrote each other —
        # 200 OK, one file on disk. Identical re-sends still map to the same
        # id, so idempotent retries stay idempotent.
        memory_id = hashlib.sha256(
            f"{req.session_id}:{ts}:{full_text}".encode()).hexdigest()[:16]
        embedding = None
        dedup_unchecked = None
        try:
            embedding = await embedder.embed(
                full_text, use_breaker=not req.batch, task_type="document")
        except Exception as exc:
            # Degrade to raw: an embedder outage must never turn dedup into
            # silent write loss, especially for non-interactive capture.
            dedup_unchecked = f"embedding unavailable: {type(exc).__name__}"
            log.error(f"Writeback dedup unavailable for {req.session_id}: {exc}")
        near_duplicates: list[dict] = []
        if config.dedup.enabled and embedding is not None:
            near_duplicates = await find_near_duplicates(
                vec_store=vec_store,
                embedding=embedding,
                text=full_text,
                candidate_id=req.session_id,
                allow_path=memory_dir.parent / "dedup-allow.txt",
                top_k=config.dedup.top_k,
                cosine_threshold=config.dedup.cosine_threshold,
                overlap_threshold=config.dedup.overlap_threshold,
                min_tokens=config.dedup.min_tokens,
                memory_dir=memory_dir,
            )
        non_interactive = bool(
            req.batch or req.category == "session_log"
            or is_routine_log(summary, key_facts))
        if near_duplicates and not non_interactive and not req.force and not req.supersedes:
            return WritebackResponse(
                status="held", memory_id="", agent_id=req.agent_id,
                l1_bundles_updated=0,
                message=("Near-duplicate held. Repeat with force=true, "
                         "supersedes=[id], or abandon the save."),
                near_duplicates=near_duplicates,
                redactions=sum(red_counts.values()),
            )

        # v3: provenance + decay tagging
        source_used = req.source if req.source in VALID_SOURCES else "inferred"
        # v4 Smart Ingestion: categorize so real memories (Tier 1) never land in
        # the same bucket as raw session logs (Tier 2). Resolution order:
        #   1. explicit caller category always wins
        #   2. LLM classification (cheap noise pre-filter demotes logs for free)
        #   3. legacy regex suggester (when classification disabled or LLM down)
        classified_by = None
        needs_reclassification = False
        if req.category and req.category in VALID_CATEGORIES:
            category_used = req.category
            category_suggested_field = None
            category_match_keywords_field = None
        elif config.classification.enabled:
            category_used, classified_by = await classify_category(
                classifier, summary, key_facts,
                use_breaker=not req.batch,
                max_input_chars=config.classification.max_input_chars,
            )
            needs_reclassification = classified_by == "regex"
            category_suggested_field = category_used
            category_match_keywords_field = None
        else:
            suggestion_text = summary + "\n" + "\n".join(key_facts)
            category_used, suggestion_keywords = suggest_category(suggestion_text)
            classified_by = "regex"
            category_suggested_field = category_used
            category_match_keywords_field = suggestion_keywords

        memory_entry = {
            "id": memory_id, "session_id": req.session_id,
            "agent_id": req.agent_id, "summary": summary,
            "key_facts": key_facts,
            "projects_referenced": req.projects_referenced,
            "decisions_made": decisions_made,
            "timestamp": ts, "created_at": created_at,
            "ingested_at": now,          # v4.18.3: when it reached THIS server (rulekeeper window)
            # v3 fields
            "source": source_used,
            "category": category_used,
            "additional_tags": additional_tags,
            "schema_version": 3,
        }
        if created_at_fallback:
            memory_entry["created_at_fallback"] = True
        near_dup_ids = [match["id"] for match in near_duplicates]
        if near_dup_ids:
            memory_entry["near_dup_of"] = near_dup_ids
            # v4.18.4: only a write the CALLER forced past the hold is a
            # revision of what it was held against; a batch import or a
            # routine-log-shaped write skipped the hold and chose nothing.
            if req.force:
                memory_entry["near_dup_forced"] = True
        if req.supersedes:
            memory_entry["supersedes"] = list(dict.fromkeys(req.supersedes))
        if dedup_unchecked:
            memory_entry["dedup_unchecked"] = dedup_unchecked
        # v4 provenance: how the category was decided, and whether the dreamer
        # should revisit it (regex fallback fired because the LLM was unavailable).
        if classified_by:
            memory_entry["classified_by"] = classified_by
        if needs_reclassification:
            memory_entry["needs_reclassification"] = True
        # Item 16: an identical re-send maps to the same id (see above). If
        # that id was demoted or superseded, the re-send used to overwrite the
        # record with a fresh one, seal it again and put its vector back: a
        # memory the user demoted came back live. Now nothing is written,
        # sealed or indexed. 200, not an error: a retry of an old import or
        # the dreamer's re-send counts it as landed and stops retrying.
        # A live record is overwritten as before.
        # Item 17 (b): the check and the write are ONE step under the
        # record's lock (off-loop + atomic), so a demote cannot land between
        # them. The dump/write used to run on the event loop; a plain
        # write_text left a torn-read window for on-loop readers.
        prior = await asyncio.to_thread(
            write_unless_superseded, memory_dir / f"{memory_id}.json", memory_entry)
        if prior:
            log.info(f"Writeback: {req.session_id} → {memory_id} is superseded by "
                     f"{prior}; nothing written (agent: {req.agent_id or 'default'})")
            return WritebackResponse(
                status="superseded", memory_id=memory_id, agent_id=req.agent_id,
                l1_bundles_updated=0,
                message=(f"Memory {memory_id} was superseded ({prior}); "
                         "this re-send was not stored."),
                superseded_by=prior,
                redactions=sum(red_counts.values()),
            )

        # v4.20: seal the testimony in the tenant's ledger (append + fsync,
        # off-loop). The record is on disk first: a crash between the two
        # leaves an unsealed record, which verify() names — never a sealed
        # entry with no record behind it.
        await asyncio.to_thread(get_ledger(memory_dir).seal, memory_entry)

        # Demotion keeps the old JSON as audit history while removing it from
        # active vector recall. No memory evidence is deleted.
        for old_id in dict.fromkeys(req.supersedes):
            old_path = memory_dir / f"{old_id}.json"
            if not old_path.exists():
                continue

            # Item 17 (R2): a record already superseded or demoted keeps its
            # first stamp (demote refuses a superseded record the same way).
            # Its vector is out already; the delete below is idempotent.
            def _mark_superseded(old, new_id=memory_id, at=time.time()):
                if old is None or old.get("superseded_by"):
                    return None
                old["superseded_by"] = new_id
                old["superseded_at"] = at
                return old

            await asyncio.to_thread(update_record, old_path, _mark_superseded)
            vec_store.delete(old_id)
        log.info(f"Writeback: {req.session_id} → {memory_id} (agent: {req.agent_id or 'default'}, source={source_used}, category={category_used})")

        try:
            if embedding is None:
                raise RuntimeError("embedding unavailable; raw memory retained unindexed")
            # v4.1: new memories index into VEC only. The legacy L2 tier kept a
            # full copy of every embedding in one index.json rewritten on every
            # save (cc's had grown to 43 MB → ~43 MB of disk writes per minute
            # under the 60s auto-sync) and resurrected deleted memories. L2
            # remains read-only for pre-v4.1 entries until a backfill retires it.

            # Item 17 (b): re-check right before the upsert, with no await
            # between: a demote that stamped this record since the write
            # deletes its vector after its stamp lands, so skipping here (or
            # upserting before the stamp) ends with no vector either way.
            if is_superseded(memory_dir / f"{memory_id}.json"):
                log.info(f"Writeback: {memory_id} was superseded after its write; not indexed")
            else:
                try:
                    vec_store.upsert(
                        memory_id,
                        full_text,
                        embedding,
                        source_file=(memory_dir / f"{memory_id}.json").as_posix(),
                        created_at=created_at,
                        category=category_used,  # #468: mirror category into the search pre-filter column
                    )
                except VecDimMismatch as e:
                    # Dim mismatch is a configuration/contract bug, not a runtime
                    # blip. Surface to the caller — silent vector loss is the
                    # exact failure mode the dim guard was added to prevent.
                    log.error(f"vec_index dim mismatch on writeback {memory_id}: {e}")
                    raise HTTPException(500, f"vec index dim mismatch: {e}")
                # The embedder answers again: catch up on saves it missed.
                if tenant["pending"].path.exists():
                    _schedule_drain(req.agent_id or "default", tenant)

            # E3 follow-up: the per-project L1 bundles this used to write
            # (one embed per referenced project) fed a tier /context no
            # longer reads — dead writes. `l1_bundles_updated` stays on the
            # wire and reports 0.
        except HTTPException:
            raise
        except Exception as e:
            tenant["pending"].add(memory_id)
            log.error(f"Writeback indexing failed: {e} (queued for re-index)")

        # 4.26.0: the save is committed (file + seal). The shadow runs as a
        # background task; submit() never awaits and never raises into here.
        if jev is not None:
            try:
                jev.submit(req.agent_id or "default", memory_dir, memory_entry)
            except Exception as exc:  # degrade to raw: the save already landed
                log.error(f"Jev shadow submit failed: {type(exc).__name__}")

        return WritebackResponse(
            status="archived", memory_id=memory_id, agent_id=req.agent_id,
            l1_bundles_updated=0,  # wire compatibility: the L1 tier is gone
            message=f"Session {req.session_id} archived for agent '{req.agent_id or 'default'}'.",
            category_used=category_used,
            category_suggested=category_suggested_field,
            category_match_keywords=category_match_keywords_field,
            source_used=source_used,
            redactions=sum(red_counts.values()),
            near_duplicates=near_duplicates,
        )

    # ── Pocket Mnemo: one chat turn (v4.19) ──
    # recall → reason → save, all inside the caller's tenant, reusing the
    # /context and /writeback handlers so every rule they enforce (scope pin,
    # read-only, capture gate, redaction, dedup hold) applies to the phone too.
    @app.post("/chat", response_model=ChatResponse)
    async def chat(req: ChatRequest, request: Request):
        # A scoped token pinned to one tenant may omit agent_id: the pin IS the
        # identity (the phone only ever holds a token). Master-token callers
        # still name their tenant, as everywhere else.
        agent_id = req.agent_id or getattr(request.state, "scoped_agent_id", None)
        _enforce_scope(request, agent_id)
        if agent_id is None and tenants.has_named_tenants():
            raise HTTPException(
                400, "agent_id is required on a multi-tenant installation")
        if req.save and agent_id and agent_id in config.agents \
                and config.agents[agent_id].read_only:
            raise HTTPException(403, f"Agent '{agent_id}' is read-only")
        try:
            if agent_id is not None:
                validate_agent_id(agent_id)
            session_id = (validate_session_id(req.session_id) if req.session_id
                          else f"pocket-{datetime.now(timezone.utc):%Y%m%d}-{uuid.uuid4().hex[:8]}")
        except ValueError as e:
            raise HTTPException(400, str(e))
        start = time.time()
        persona = get_persona(config, req.persona, agent_id)

        # Same redaction choke point as /writeback, /ingest and /preflight: the
        # message and history go verbatim to a (possibly remote) reasoner, so
        # a pasted key must be scrubbed BEFORE it leaves the machine — the
        # save's own redaction would be too late (review, 2026-09-05).
        red_counts: dict[str, int] = {}

        def _r(text: str) -> str:
            clean, counts = redact_text(text or "")
            for k, v in counts.items():
                red_counts[k] = red_counts.get(k, 0) + v
            return clean

        message = _r(req.message)
        history = [ChatTurn(role=t.role, content=_r(t.content)) for t in req.history]
        if red_counts:
            log.warning(f"🔒 Redacted {sum(red_counts.values())} secret(s) in /chat "
                        f"{session_id} before reasoning: "
                        + ", ".join(f"{k}×{v}" for k, v in red_counts.items()))

        memories: list[ChatMemory] = []
        if req.max_memories:
            # Hide nothing: every memory in a pocket tenant came through this
            # door, and the classifier may file a chat-shaped turn as
            # session_log — which /context hides by default. A door that
            # forgets what it was told is the one failure this product cannot
            # have (review, 2026-09-05).
            ctx = await context(ContextRequest(
                prompt=message, agent_id=agent_id, persona=req.persona,
                max_results=req.max_memories, exclude_categories=[]), request,
                read_tenant=tenants.get)  # /chat saves: it keeps get-or-create
            memories = [
                ChatMemory(memory_id=c.memory_id, content=c.content[:POCKET_MEMORY_CHARS],
                           category=c.category, age_days=c.age_days, relevance=c.relevance)
                for c in ctx.chunks]

        prompt = _pocket_prompt(memories, history, message)
        try:
            reply = (await reasoner.generate(
                prompt, system=POCKET_SYSTEM, max_tokens=POCKET_MAX_TOKENS)).strip()
        except Exception as e:
            log.error(f"/chat reasoning failed: {e}")
            raise HTTPException(503, "reasoning unavailable: every provider failed")
        if not reply:
            raise HTTPException(503, "reasoning returned an empty reply")

        # The person's own words ARE the memory (source=user); the reply rides
        # along as a labelled key_fact so the turn reads whole on recall but
        # the model's words are never attributed to the person. Every refusal
        # is reported in save_status — never a silent drop.
        save_status, memory_id = "skipped", ""
        if req.save and gate.is_paused(agent_id):
            # The capture-pause switch means "nothing lands during this
            # window" — the phone honours it like every other writer.
            log.warning(f"/chat save discarded (capture paused): {session_id}")
            save_status = "paused"
        elif req.save:
            reply_cut = reply
            if len(reply_cut) > POCKET_REPLY_IN_MEMORY:
                reply_cut = reply_cut[:POCKET_REPLY_IN_MEMORY].rsplit(" ", 1)[0] + "…"
            wb = WritebackRequest(
                session_id=session_id, agent_id=agent_id,
                summary=message, key_facts=[f"Pocket replied: {reply_cut}"],
                source="user", additional_tags=["pocket"])
            try:
                saved = await writeback(wb, request)
                save_status, memory_id = saved.status, saved.memory_id
            except HTTPException as e:
                log.error(f"/chat save refused ({e.status_code}): {e.detail}")
                save_status = "failed"
            except Exception as e:
                log.error(f"/chat save failed: {e}")
                save_status = "failed"

        return ChatResponse(
            reply=reply, session_id=session_id, agent_id=agent_id,
            persona=persona.name, memories=memories,
            save_status=save_status, memory_id=memory_id,
            latency_ms=round((time.time() - start) * 1000, 1),
            provider_used=reasoner.active_label,
        )

    # ── Pocket Mnemo app (the phone door) ──
    # Served by the memory server itself: one origin, no CORS, nothing new
    # listens. The shell holds no secrets (see check_auth), and only the
    # allowlisted files exist — no traversal, no listing.
    @app.get("/app", include_in_schema=False)
    async def pocket_app_redirect():
        return RedirectResponse("/app/", status_code=307)

    @app.get("/app/", include_in_schema=False)
    async def pocket_app_index():
        return FileResponse(POCKET_APP_DIR / "index.html", media_type="text/html",
                            headers={"Cache-Control": "no-cache"})

    @app.get("/app/{asset}", include_in_schema=False)
    async def pocket_app_asset(asset: str):
        media = POCKET_APP_ASSETS.get(asset)
        if media is None:
            raise HTTPException(404, "not found")
        return FileResponse(POCKET_APP_DIR / asset, media_type=media,
                            headers={"Cache-Control": "no-cache"})

    # ── Trajectory Learning (v4.5) ──
    @app.post("/trajectory/save", response_model=TrajectorySaveResponse)
    async def trajectory_save(req: TrajectorySaveRequest, request: Request):
        """Capture a proven task recipe AFTER the agent judges it succeeded."""
        _enforce_scope(request, req.agent_id)
        if req.agent_id and req.agent_id in config.agents:
            if config.agents[req.agent_id].read_only:
                raise HTTPException(403, f"Agent '{req.agent_id}' is read-only")

        tenant = tenants.get(req.agent_id)
        traj: TrajectoryStore = tenant["trajectories"]
        steps = [s.model_dump() for s in req.steps]

        # v4.25.3 (inspection #4): same redaction choke point as every other
        # write door, BEFORE the embed -- the embedder may be remote.
        (task_description, steps, outcome, evidence_source), red_counts = redact_obj(
            [req.task_description, steps, req.outcome, req.evidence_source])
        if red_counts:
            log.warning(f"🔒 Redacted {sum(red_counts.values())} secret(s) in /trajectory/save "
                        f"(agent={req.agent_id}): {', '.join(sorted(red_counts))}")

        # Embed the recipe so it's recallable by NL description. Any embedder
        # failure must surface — a saved-but-unindexed trajectory would never be
        # recalled (silent loss is the failure mode Vapor Truth forbids).
        text = traj_embedding_text(task_description, outcome, steps)
        try:
            embedding = await embedder.embed(text, task_type="document")
        except Exception as e:
            log.error(f"Trajectory embed failed (agent={req.agent_id}): {e}")
            raise HTTPException(503, f"Embedder unavailable, trajectory not saved: {e}")

        try:
            record = await traj.save_off_loop(
                agent_id=req.agent_id,
                task_type=req.task_type,
                task_description=task_description,
                steps=steps,
                outcome=outcome,
                rating=req.rating,
                embedding=embedding,
                token_cost=req.token_cost,
                model=req.model,
                duration_seconds=req.duration_seconds,
                derived_from=req.derived_from,
                source=req.source,
                evidence_source=evidence_source,
            )
        except VecDimMismatch as e:
            log.error(f"Trajectory vec dim mismatch (agent={req.agent_id}): {e}")
            raise HTTPException(500, f"vec index dim mismatch: {e}")
        except RecordLockTimeout as e:
            log.error(f"Trajectory not saved (agent={req.agent_id}): {e}")
            raise HTTPException(503, f"trajectory file locked by another process "
                                     f"(a Cortex Stick sync?), not saved: {e}")

        return TrajectorySaveResponse(
            status="saved",
            trajectory_id=record["id"],
            agent_id=req.agent_id,
            task_type=req.task_type,
            total_for_agent=traj.count(),
            message=(
                f"Trajectory '{req.task_type}' saved for agent "
                f"'{req.agent_id or 'default'}' (rating {req.rating})."
            ),
        )

    @app.post("/trajectory/recall", response_model=TrajectoryRecallResponse)
    async def trajectory_recall(req: TrajectoryRecallRequest, request: Request,
                                read_tenant=ReadTenant):
        """Recall proven task recipes BEFORE a similar task."""
        _enforce_scope(request, req.agent_id)
        tenant = read_tenant(req.agent_id)
        traj: TrajectoryStore = tenant["trajectories"]

        try:
            query_embedding = await embedder.embed(req.query, task_type="query")
        except Exception as e:
            log.error(f"Trajectory recall embed failed (agent={req.agent_id}): {e}")
            raise HTTPException(503, f"Embedder unavailable: {e}")

        results = traj.recall(
            query_embedding,
            task_type=req.task_type,
            min_rating=req.min_rating,
            max_results=req.max_results,
        )
        return TrajectoryRecallResponse(
            trajectories=results,
            total_found=len(results),
            agent_id=req.agent_id,
        )

    # ── Ingest (The Live Wire) ──
    @app.post("/ingest", response_model=IngestResponse)
    async def ingest(req: IngestRequest):
        """
        The Live Wire — capture every prompt/response as it happens.
        Call this after every exchange. Fast (<5ms), append-only, crash-safe.
        If the plug gets pulled, everything up to the last ingest is on disk.
        """
        # Check read-only
        if req.agent_id and req.agent_id in config.agents:
            if config.agents[req.agent_id].read_only:
                raise HTTPException(403, f"Agent '{req.agent_id}' is read-only")

        # v4.1 capture gate: /ingest is pure ambient capture — while paused,
        # every exchange in the window is discarded by design.
        if gate.is_paused(req.agent_id):
            return IngestResponse(
                status="paused", session_id="", entry_number=0,
                agent_id=req.agent_id,
            )

        # v4.1 secret redaction at the live-wire choke point.
        prompt, p_counts = redact_text(req.prompt)
        response, r_counts = redact_text(req.response)
        metadata, m_counts = redact_obj(req.metadata) if req.metadata else (None, {})
        total_redactions = sum(p_counts.values()) + sum(r_counts.values()) + sum(m_counts.values())
        if total_redactions:
            log.warning(f"🔒 Redacted {total_redactions} secret(s) in /ingest "
                        f"(agent: {req.agent_id or 'default'})")

        tenant = tenants.get(req.agent_id)
        sessions = tenant["sessions"]

        result = sessions.ingest(
            prompt=prompt,
            response=response,
            metadata=metadata,
        )

        # "duplicate" = retry of an already-captured exchange; still a 200 so
        # clients treat it as delivered and advance their offsets.
        return IngestResponse(
            status=result.get("status", "captured"),
            session_id=result["session_id"],
            entry_number=result["entry_number"],
            agent_id=req.agent_id,
            redactions=total_redactions,
        )

    # ── Capture pause gate (v4.1; per-agent scope v4.28) ──
    class CapturePauseRequest(BaseModel):
        minutes: Optional[int] = Field(
            None, ge=1, description="Pause duration; default 15, hard cap 240."
        )
        reason: str = Field("", description="Why capture is paused (shown in status).")
        agent_id: Optional[str] = Field(
            None, description="Pause only this agent's ambient capture. "
            "Omit for the FLEET-WIDE pause (every agent's capture discarded)."
        )
        seat: Optional[str] = Field(
            None, description="Pause only this seat of the agent (e.g. cc-cc3). "
            "Omit to pause every seat of the agent."
        )

    class CaptureResumeRequest(BaseModel):
        agent_id: Optional[str] = Field(
            None, description="Resume this agent's pause (also lifts a fleet-wide one). "
            "Omit to lift only a fleet-wide pause; all=true clears every agent's pause."
        )
        all: bool = Field(False, description="Clear EVERY pause, every agent's.")
        seat: Optional[str] = Field(None, description="Also clear this seat's own pause.")

    @app.post("/capture/pause")
    async def capture_pause(req: CapturePauseRequest):
        # One agent's hygiene pause used to be every agent's silent data loss
        # (Opie #5185, 2026-10-23). Scoped is the default from the bridge; the
        # fleet-wide form stays available but says what it is.
        if req.agent_id is not None:
            try:
                validate_agent_id(req.agent_id)  # rejects "" and "*" — both would mis-scope
            except ValueError as e:
                raise HTTPException(400, str(e))
        try:
            st = gate.pause(req.minutes, req.reason, agent_id=req.agent_id, seat=req.seat)
        except ValueError as e:
            raise HTTPException(400, str(e))
        # What the window does and does not cover, said once, by the server,
        # so every client can print it the same way (item 18b').
        st["withheld"] = [
            "ambient writes from this seat with event times in the window "
            "(bridge auto-capture, jsonl sync, mnemo_save source=tool / session_log): "
            "whenever posted by a client that sends its seat and clock; from an older "
            "client, only if posted within 10 minutes of the window",
            "transcript lines with times in the window (archived as stubs)",
            "/ingest and pocket /chat saves while the pause is live",
        ]
        st["not_withheld"] = [
            "deliberate saves (source user or inferred)",
            "other seats of this agent that send their seat (a client sending no seat "
            "is withheld too)" if req.seat else "other agents",
            "anything already uploaded before the pause stays uploaded",
            "the raw session file on the client's own disk",
        ]
        st["guard_seconds"] = GUARD_SECONDS
        if req.agent_id is None:
            st["warning"] = ("FLEET-WIDE pause: every agent's ambient capture, "
                             "checkpoints and transcript uploads are discarded "
                             "until it lifts. Pass agent_id to scope it.")
        return st

    @app.post("/capture/resume")
    async def capture_resume(req: Optional[CaptureResumeRequest] = None):
        if req and req.agent_id is not None:
            try:
                validate_agent_id(req.agent_id)
            except ValueError as e:
                raise HTTPException(400, str(e))
        try:
            return gate.resume(agent_id=req.agent_id if req else None,
                               all=bool(req and req.all), seat=req.seat if req else None)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.get("/capture/status")
    async def capture_status():
        return gate.status()

    @app.get("/capture/windows")
    async def capture_windows(agent_id: Optional[str] = None, seat: Optional[str] = None,
                              since: Optional[float] = None):
        """The pause windows that apply to a writer (its seat's, its tenant's
        whole-tenant ones, fleet-wide ones; no seat = every window on the
        tenant), open ones and any ending at or after `since` (epoch s).
        Clients filter their own lines with these; the server enforces anyway."""
        try:
            validate_seat(seat)
        except ValueError as e:
            raise HTTPException(400, str(e))
        ws = gate.windows_for(agent_id, seat)
        if since is not None:
            ws = [w for w in ws if w.get("end") is None or w["end"] >= since]
        return {"server_now": time.time(), "guard_seconds": GUARD_SECONDS,
                "windows": [{k: w.get(k) for k in ("id", "agent", "seat", "start", "end", "reason")}
                            for w in ws]}

    # ── Dream brief (v4.9.3) ──
    @app.get("/dream/latest")
    async def dream_latest():
        """Serve the newest dream brief markdown.

        The dreamer writes <data_dir>/dreams/YYYY-MM-DD.md on THIS host.
        Bridges used to read that directory from their own local disk, which
        broke silently the day the dreamer moved to a different machine than
        the agents. Serving it over HTTP makes the Cortex the single source
        of dreams; the bridge keeps its local read as an offline fallback.
        """
        dream_dir = Path(config.data_dir) / "dreams"

        def _read_latest():
            # Directory walk + file read off the event loop — a slow or large
            # dreams dir must not stall unrelated requests.
            try:
                candidates = sorted(
                    (p for p in dream_dir.glob("*.md") if not p.stem.endswith("-boot")),
                    key=lambda p: p.name, reverse=True
                )
            except OSError:
                candidates = []
            if not candidates:
                return None
            p = candidates[0]
            boot_path = p.with_name(f"{p.stem}-boot.md")
            boot_content = boot_path.read_text(encoding="utf-8") if boot_path.exists() else None
            return p.stem, p.read_text(encoding="utf-8"), boot_content, p.stat().st_mtime

        try:
            found = await asyncio.to_thread(_read_latest)
        except OSError as e:
            raise HTTPException(500, f"Dream brief unreadable: {e}")
        if found is None:
            raise HTTPException(404, "No dream briefs on disk")
        stem, content, boot_content, mtime = found
        return {
            "date": stem,
            "age_hours": round((time.time() - mtime) / 3600, 1),
            "content": content,
            "boot_content": boot_content,
        }

    # ── Session Info ──
    @app.get("/sessions")
    async def list_sessions(agent_id: Optional[str] = None, read_tenant=ReadTenant):
        """List all sessions across tiers for an agent."""
        tenant = read_tenant(agent_id)
        sessions = tenant["sessions"]
        return {
            "agent_id": agent_id or "default",
            "hot": sessions.get_hot_sessions(),
            "warm": sessions.get_warm_sessions(),
            "stats": sessions.stats,
        }

    @app.get("/sessions/{session_id}/transcript")
    async def get_transcript(session_id: str, agent_id: Optional[str] = None,
                             read_tenant=ReadTenant):
        """Get full transcript of a specific session."""
        tenant = read_tenant(agent_id)
        sessions = tenant["sessions"]
        try:
            entries = sessions.get_session_transcript(session_id)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if not entries:
            raise HTTPException(404, "Session not found")
        exchanges = [e for e in entries if e.get("_type") == "exchange"]
        return {
            "session_id": session_id,
            "agent_id": agent_id or "default",
            "exchanges": len(exchanges),
            "transcript": entries,
        }

    @app.get("/sessions/recent")
    async def recent_context(agent_id: Optional[str] = None, n: int = 20,
                             read_tenant=ReadTenant):
        """Get most recent exchanges as plain text (for bootstrap injection)."""
        tenant = read_tenant(agent_id)
        sessions = tenant["sessions"]
        return {
            "agent_id": agent_id or "default",
            "context": sessions.get_recent_context(n),
        }

    # ── Transcript archive tier (v4.25) ──
    # Full client session transcripts (Claude Code JSONL: Cowork, CC, CC2),
    # redacted, stored beside hot/warm/cold, searchable by FTS5, NEVER
    # embedded. The one thing recall learns is a pointer memory written on a
    # session's first upload.

    def _transcript_tenant(request: Request, agent_id: Optional[str],
                           lookup: Callable[[Optional[str]], dict] = tenants.get) -> dict:
        _enforce_scope(request, agent_id)
        if agent_id is None and tenants.has_named_tenants():
            raise HTTPException(
                400, "agent_id is required on a multi-tenant installation")
        return lookup(agent_id)

    def _check_transcript_id(session_id: str) -> None:
        try:
            validate_transcript_id(session_id)
        except ValueError as e:
            raise HTTPException(400, str(e))

    async def _read_transcript_body(request: Request) -> bytes:
        body = await request.body()
        encoding = request.headers.get("content-encoding", "").strip().lower()
        if encoding in ("", "identity"):
            return body
        if encoding != "gzip":
            raise HTTPException(415, f"Unsupported Content-Encoding {encoding!r} (gzip only)")
        cap = config.server.max_transcript_decompressed_bytes

        def _gunzip() -> bytes:
            d = zlib.decompressobj(16 + zlib.MAX_WBITS)
            out = bytearray()
            chunk = body
            while chunk:
                room = (cap - len(out) + 1) if cap > 0 else 0
                out += d.decompress(chunk, room)
                if cap > 0 and len(out) > cap:
                    raise HTTPException(
                        413, f"Decompressed transcript exceeds {cap} bytes")
                chunk = d.unconsumed_tail
            out += d.flush()
            if cap > 0 and len(out) > cap:
                raise HTTPException(413, f"Decompressed transcript exceeds {cap} bytes")
            if not d.eof:
                raise HTTPException(400, "Truncated gzip body")
            return bytes(out)

        try:
            return await asyncio.to_thread(_gunzip)
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(400, f"Bad gzip body: {e}")

    @app.post("/transcripts")
    async def upload_transcript(request: Request,
                                agent_id: Optional[str] = None,
                                host: Optional[str] = None,
                                session_id: Optional[str] = None,
                                seat: Optional[str] = None,
                                client_now: Optional[str] = None):
        """Archive one client session transcript (raw JSONL body, optionally
        Content-Encoding: gzip). Idempotent: same bytes = unchanged, a longer
        file whose prefix matches = replaced, anything else = 409.

        Capture-pause windows (item 18b'): lines whose event time falls in a
        window for (agent_id, seat) are archived as stubs, whatever the
        client; no seat = every window on the tenant. client_now (epoch or
        ISO) off by more than 60 s = line times are not trusted: no new line
        is archived while a window touches the time since the last upload.
        An upload with no client_now (a pre-18c' shipper) is judged on its
        line times as written, padded by GUARD on both sides."""
        tenant = _transcript_tenant(request, agent_id)
        if agent_id and agent_id in config.agents and config.agents[agent_id].read_only:
            raise HTTPException(403, f"Agent '{agent_id}' is read-only")
        if host is not None and not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", host):
            raise HTTPException(400, "host must match [A-Za-z0-9_.-] (1-64 chars)")
        try:
            validate_seat(seat)
        except ValueError as e:
            raise HTTPException(400, str(e))
        # Capture gate (item 18b'): no longer "refuse while paused" — the
        # server withholds the window's lines itself (stubs) and archives the
        # rest, so a bystander's lines land and a late upload cannot leak.
        windows = gate.windows_for(agent_id, seat)
        window_meta = {w["id"]: {"id": w["id"], "start": w["start"], "end": w.get("end"),
                                 "reason": w.get("reason", "")} for w in windows}

        def covers(lo: float, hi: Optional[float] = None) -> Optional[str]:
            return window_overlapping(windows, lo, lo if hi is None else hi)

        clock_ok = client_now is None or clock_trusted(
            float(client_now) if re.fullmatch(r"-?\d+(\.\d+)?", client_now) else client_now)

        raw = await _read_transcript_body(request)
        if not raw.strip():
            raise HTTPException(400, "Empty transcript body")
        if session_id is None:
            # Derive from content: the most common sessionId on the lines.
            counts: dict[str, int] = {}
            for m in re.finditer(rb'"sessionId"\s*:\s*"([^"]{1,128})"', raw):
                sid = m.group(1).decode("ascii", "replace")
                counts[sid] = counts.get(sid, 0) + 1
            session_id = max(counts, key=counts.get) if counts else ""
            if not TRANSCRIPT_UUID_RE.fullmatch(session_id):
                raise HTTPException(
                    400, "session_id not given and no UUID sessionId found in the body")
        _check_transcript_id(session_id)

        archive: TranscriptArchive = tenant["transcripts"]
        try:
            status, manifest = await asyncio.to_thread(
                partial(archive.upload, covers=covers, clock_ok=clock_ok,
                        clock_trusted=client_now is not None and clock_ok,
                        window_meta=window_meta),
                session_id, raw, agent_id, host)
        except TranscriptConflict as e:
            log.warning(f"Transcript conflict {session_id}: {e.reason}")
            raise HTTPException(409, e.detail())
        except ValueError as e:
            raise HTTPException(400, str(e))

        pointer_status = None
        # The pointer: ONE memory per top-level session. Keyed on the manifest
        # having none, whatever the upload status (4.25.1): a first writeback
        # that failed (embedder down, exception, crash before set_pointer) is
        # retried by the next upload, even an unchanged one. A subagent
        # transcript never writes one (its parent's pointer is the door).
        if (status != "held" and manifest.get("parent_session_id") is None
                and not manifest.get("pointer_memory_id")):
            # Every archived line filtered under a trusted clock (F2: the
            # sticky manifest marker, set by the archive, never by the wire):
            # the text pointer is built from an archive filtered on trusted
            # line times. Otherwise a line from a pre-18c' shipper (no
            # client_now) may carry a skewed time the filter missed, and the
            # window gate cannot see that skew either (it judges the same
            # untrusted line times), so the pointer carries NO transcript
            # text (#7142): ids from validated upload parameters, re-rendered
            # times, counts. Both are exempt from the window gate (F1):
            # judged on first_ts, a pointer would be discarded for good by
            # any window in the session's life (before #7142 an untrusted
            # session never got one, and every upload retried it). Whichever
            # lands is final: once pointer_memory_id is set, no upload writes
            # another.
            trusted = manifest.get("lines_clock_trusted") is True
            wb = WritebackRequest(
                session_id=f"transcript-{session_id}",
                agent_id=agent_id,
                summary=(pointer_text(manifest) if trusted
                         else pointer_text_free(manifest, session_id, seat)),
                key_facts=[f"Transcript session_id {session_id}: read it with "
                           f"mnemo_transcript get, or GET /transcripts/{session_id}"],
                source="tool", category="session_log",
                additional_tags=["transcript-archive", f"session:{session_id}"],
                timestamp=(manifest.get("first_ts") if trusted
                           else pointer_time(manifest.get("first_ts"))),
                seat=seat,
            )
            try:
                saved = await _writeback(wb, request, window_exempt=True)
                pointer_status = saved.status
                if saved.memory_id:
                    manifest = await asyncio.to_thread(
                        archive.set_pointer, session_id, saved.memory_id)
                else:
                    manifest = await asyncio.to_thread(
                        archive.set_pointer, session_id, None,
                        f"writeback status {saved.status}")
            except Exception as e:
                detail = getattr(e, "detail", None) or repr(e)
                log.error(f"Transcript pointer memory failed for {session_id}: {detail}")
                pointer_status = "failed"
                manifest = await asyncio.to_thread(
                    archive.set_pointer, session_id, None, str(detail)[:300])

        if status == "held":
            # Nothing new could be archived yet (an unfinished line, a trailing
            # untimed run a window may still reach, an untrusted clock). On the
            # wire that is "unchanged": the archive is as it was, and today's
            # shipper re-sends when the file grows. `held` says why.
            return {"status": "unchanged", "held": True, "pointer": None, "manifest": manifest}
        return {"status": status, "pointer": pointer_status, "manifest": manifest}

    @app.post("/transcripts/reprocess")
    async def reprocess_transcripts(request: Request, agent_id: Optional[str] = None):
        """Re-run the current redaction over this tenant's archived sessions
        whose manifest predates it (redaction_version). Idempotent: current
        sessions are skipped. Master token or a token pinned to this tenant."""
        tenant = _transcript_tenant(request, agent_id)
        if agent_id and agent_id in config.agents and config.agents[agent_id].read_only:
            raise HTTPException(403, f"Agent '{agent_id}' is read-only")
        archive: TranscriptArchive = tenant["transcripts"]
        return await asyncio.to_thread(archive.reprocess_all)

    @app.get("/transcripts")
    async def search_transcripts(request: Request, agent_id: Optional[str] = None,
                                 q: Optional[str] = None,
                                 limit: int = Query(20, ge=1, le=200),
                                 read_tenant=ReadTenant):
        """FTS search over archived turns (q given), else the newest sessions."""
        tenant = _transcript_tenant(request, agent_id, read_tenant)
        archive: TranscriptArchive = tenant["transcripts"]
        if q is None or not q.strip():
            sessions = await asyncio.to_thread(archive.list_sessions, limit)
            return {"agent_id": agent_id or "default", "sessions": sessions}
        try:
            hits = await asyncio.to_thread(archive.search, q, limit)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"agent_id": agent_id or "default", "q": q, "results": hits}

    @app.get("/transcripts/{session_id}")
    async def get_transcript_archive(request: Request, session_id: str,
                                     agent_id: Optional[str] = None,
                                     format: Literal["manifest", "turns", "raw"] = "manifest",
                                     read_tenant=ReadTenant):
        tenant = _transcript_tenant(request, agent_id, read_tenant)
        _check_transcript_id(session_id)
        archive: TranscriptArchive = tenant["transcripts"]
        if format == "raw":
            try:
                raw = await asyncio.to_thread(archive.raw, session_id)
            except TranscriptCorrupt as e:
                raise HTTPException(500, {
                    "error": "archived transcript unreadable",
                    "session_id": session_id, "reason": e.reason,
                    "repair": "the next upload of this session rewrites it"})
            if raw is None:
                raise HTTPException(404, "Transcript not archived")
            return Response(raw, media_type="application/x-ndjson")
        manifest = await asyncio.to_thread(archive.manifest, session_id)
        if manifest is None:
            raise HTTPException(404, "Transcript not archived")
        if format == "manifest":
            return manifest
        turns = await asyncio.to_thread(archive.turns, session_id, 0, None, 1_000_000)
        return {"session_id": session_id, "manifest": manifest, "turns": turns or []}

    @app.get("/transcripts/{session_id}/turns")
    async def get_transcript_turns(request: Request, session_id: str,
                                   agent_id: Optional[str] = None,
                                   from_seq: int = Query(0, alias="from", ge=0),
                                   to_seq: Optional[int] = Query(None, alias="to", ge=0),
                                   limit: int = Query(200, ge=1, le=2000),
                                   read_tenant=ReadTenant):
        tenant = _transcript_tenant(request, agent_id, read_tenant)
        _check_transcript_id(session_id)
        archive: TranscriptArchive = tenant["transcripts"]
        turns = await asyncio.to_thread(archive.turns, session_id, from_seq, to_seq, limit)
        if turns is None:
            raise HTTPException(404, "Transcript not archived")
        next_from = turns[-1]["seq"] + 1 if len(turns) == limit else None
        return {"session_id": session_id, "from": from_seq, "to": to_seq,
                "turns": turns, "next_from": next_from}

    # ── Vec index management ──
    @app.get("/vec/status")
    async def vec_status(agent_id: Optional[str] = None, read_tenant=ReadTenant):
        tenant = read_tenant(agent_id)
        vec_store: VecStore = tenant["vec"]
        memory_dir = tenant["memory_dir"]
        on_disk = sum(1 for _ in memory_dir.glob("*.json"))
        # Item 14 B: rows recall drops because their record is gone, and rows
        # with no source_file (recall serves those as they are). Both reads
        # run here, on the loop (the store has one shared connection), before
        # the await, so a save landing meanwhile cannot skew one against the other.
        indexed, rows = vec_store.count(), vec_store.source_files()
        orphans, unknown = await asyncio.to_thread(count_orphans, rows, memory_dir)
        return {
            "agent_id": agent_id or "default",
            "mode": tenant["vec_mode"],
            "indexed": indexed,
            "memory_entries_on_disk": on_disk,
            "orphans": len(orphans),
            "source_unknown": len(unknown),
            "db_path": _reported_path(tenant, vec_store.db_path).as_posix(),
        }

    @app.post("/vec/backfill")
    async def vec_backfill_endpoint(agent_id: Optional[str] = None, skip_existing: bool = True,
                                    dry_run: bool = False, prune_orphans: bool = False,
                                    force: bool = False):
        tenant = tenants.get(agent_id)
        vec_store: VecStore = tenant["vec"]
        memory_dir = tenant["memory_dir"]
        # Item 14 C: prune_orphans removes the rows whose record is gone,
        # archived first to <data_dir>/vec-orphans/. Off unless asked: a
        # destructive pass stays an explicit ask. Runs before the walk, so a
        # refusal (409) leaves the index exactly as it was.
        pruned: dict = {}
        if prune_orphans:
            rows = vec_store.source_files()
            orphan_ids, _ = await asyncio.to_thread(count_orphans, rows, memory_dir)
            try:
                pruned = vec_prune_orphans(
                    vec_store, memory_dir, orphan_ids, tenant["data_dir"] / "vec-orphans",
                    agent_id or "default", force=force, dry_run=dry_run)
            except OrphanPruneRefused as exc:
                raise HTTPException(409, str(exc))
        # Bypass the resilient wrapper's circuit breaker — backfill is a long
        # batch over heterogeneous content that historically trips the breaker
        # after a few oversize entries, which would then poison live /context
        # queries with "circuit open" until the cooldown elapses. Calling the
        # primary embedder directly isolates per-entry failures.
        stats = await vec_backfill(
            vec_store,
            memory_dir,
            lambda t: embedder.primary.embed(t, task_type="document"),
            skip_existing=skip_existing,
            dry_run=dry_run,
        )
        return {"agent_id": agent_id or "default", **stats, **pruned}

    # ── Ledger (v4.20): tamper-evident chain over the testimony ──
    class LedgerSealRequest(BaseModel):
        agent_id: Optional[str] = Field(
            None, description="Memory tenant. A scoped token may omit it — the pin decides.")

    def _ledger_tenant(request: Request, agent_id: Optional[str],
                       lookup: Callable[[Optional[str]], dict] = tenants.get,
                       ) -> tuple[Optional[str], dict]:
        """(resolved agent_id, tenant). A scoped token may omit agent_id —
        the pin fills it — and the report names the resolved tenant."""
        pinned = getattr(request.state, "scoped_agent_id", None)
        if agent_id is None and pinned is not None:
            agent_id = pinned
        _enforce_scope(request, agent_id)
        if agent_id is None and tenants.has_named_tenants():
            raise HTTPException(
                400, "agent_id is required on a multi-tenant installation")
        return agent_id, lookup(agent_id)

    @app.get("/ledger/verify")
    async def ledger_verify(request: Request, agent_id: Optional[str] = None,
                            read_tenant=ReadTenant):
        """Walk the tenant's ledger chain and check every sealed record
        against disk. Read-only; safe at any time."""
        agent_id, tenant = _ledger_tenant(request, agent_id, read_tenant)
        memory_dir = tenant["memory_dir"]
        report = await asyncio.to_thread(get_ledger(memory_dir).verify, memory_dir)
        return {"agent_id": agent_id,
                "ledger": _reported_path(tenant, get_ledger(memory_dir).path).as_posix(),
                **report.to_dict()}

    @app.post("/ledger/seal")
    async def ledger_seal(request: Request, req: LedgerSealRequest):
        """Adopt every unsealed record in the tenant (pre-ledger stores,
        stick carries). Altered records are never re-sealed here, and a
        broken chain is refused with 409 + the report."""
        agent_id, tenant = _ledger_tenant(request, req.agent_id)
        memory_dir = tenant["memory_dir"]
        ledger = get_ledger(memory_dir)
        try:
            sealed = await asyncio.to_thread(ledger.seal_unsealed, memory_dir)
        except LedgerBroken as exc:
            # A broken chain cannot adopt: the "unsealed" records may be
            # forgeries whose seals were deleted. 409 carries the report.
            raise HTTPException(409, {"error": str(exc), "agent_id": agent_id,
                                      **exc.report.to_dict()})
        report = await asyncio.to_thread(ledger.verify, memory_dir)
        return {"agent_id": agent_id, "sealed_now": len(sealed),
                "sealed_ids": sealed, **report.to_dict()}

    # ── Phase 3: Facts ──
    class FactSaveRequest(BaseModel):
        entity: str
        attribute: str
        value: str
        confidence: str
        evidence_source: str
        source_memory_id: Optional[str] = None
        source_agent: Optional[str] = None

    class FactDemoteRequest(BaseModel):
        entity: str
        attribute: str
        reason: str
        changed_by: Optional[str] = None
        # v4.23: a demote on a locked slot needs the slot's own kind of
        # evidence (probe:/tool: or statement:guy); otherwise it is a proposal.
        evidence_source: Optional[str] = None

    # v4.23 authority tiers
    class FactAuthorityRequest(BaseModel):
        entity: str
        attribute: str
        authority: str
        evidence_source: str
        changed_by: Optional[str] = None
        probe_cmd: Optional[str] = None
        probe_host: Optional[str] = None

    class ProposalResolveRequest(BaseModel):
        action: str
        by: str
        reason: str = ""

    class MemoryDemoteRequest(BaseModel):
        memory_id: str
        reason: str
        by: Optional[str] = None
        agent_id: Optional[str] = None

    @app.get("/facts/{entity}/{attribute}")
    async def facts_get(entity: str, attribute: str, include_false: bool = False):
        fact = facts.get(entity, attribute, include_false=include_false)
        if fact is None:
            return {"found": False}
        return {"found": True, **fact.to_dict()}

    @app.get("/facts")
    async def facts_query(
        entity: Optional[str] = None,
        attribute: Optional[str] = None,
        value_contains: Optional[str] = None,
        confidence: Optional[str] = None,
        changed_since: Optional[float] = None,
        limit: int = 20,
    ):
        if confidence is not None and confidence not in CONFIDENCE_LEVELS:
            raise HTTPException(400, f"confidence must be one of {CONFIDENCE_LEVELS}")
        results = facts.query(
            entity=entity, attribute=attribute, value_contains=value_contains,
            confidence=confidence, changed_since=changed_since, limit=limit,
        )
        return {"facts": [f.to_dict() for f in results], "count": len(results)}

    @app.post("/facts")
    async def facts_save(req: FactSaveRequest):
        try:
            result = facts.save(
                entity=req.entity, attribute=req.attribute, value=req.value,
                confidence=req.confidence, evidence_source=req.evidence_source,
                source_memory_id=req.source_memory_id, source_agent=req.source_agent,
            )
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {
            "written": result.written,
            "was_contradiction": result.was_contradiction,
            "previous_value": result.previous_value,
            "previous_confidence": result.previous_confidence,
            "reason": result.reason,
            # v4.23 authority tiers
            "authority": result.authority,
            "proposal_id": result.proposal_id,
        }

    @app.post("/facts/demote")
    async def facts_demote(req: FactDemoteRequest):
        try:
            result = facts.demote(req.entity, req.attribute, req.reason, changed_by=req.changed_by,
                                  evidence_source=req.evidence_source)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {
            "written": result.written,
            "was_contradiction": result.was_contradiction,
            "previous_value": result.previous_value,
            "previous_confidence": result.previous_confidence,
            "reason": result.reason,
            "authority": result.authority,
            "proposal_id": result.proposal_id,
        }

    @app.get("/facts/history/{entity}/{attribute}")
    async def facts_history(entity: str, attribute: str, limit: int = 50):
        return {"history": facts.history(entity, attribute, limit=limit)}

    @app.get("/facts/contradictions")
    async def facts_contradictions(since: Optional[float] = None, limit: int = 100):
        return {"contradictions": facts.contradictions(since=since, limit=limit)}

    # ── v4.23 authority tiers: lock a slot, list + resolve proposals ──
    @app.post("/facts/authority")
    async def facts_authority(req: FactAuthorityRequest):
        try:
            result = facts.set_authority(
                req.entity, req.attribute, req.authority, req.evidence_source,
                changed_by=req.changed_by, probe_cmd=req.probe_cmd, probe_host=req.probe_host,
            )
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {
            "written": result.written,
            "authority": result.authority,
            "previous_value": result.previous_value,
            "previous_confidence": result.previous_confidence,
            "reason": result.reason,
        }

    def _proposal_status(status: Optional[str]) -> Optional[str]:
        if status in ("", "all"):
            return None
        if status is not None and status not in ("pending", "accepted", "rejected"):
            raise HTTPException(400, "status must be pending, accepted, rejected or all")
        return status

    # 4.26.0: GET /facts/proposals is GET /proposals?kind=fact
    @app.get("/facts/proposals")
    async def facts_proposals(status: Optional[str] = "pending", limit: int = 50):
        status = _proposal_status(status)
        rows = facts.proposals(status=status, limit=limit, kind="fact")
        return {"proposals": rows, "count": len(rows), "status": status or "all"}

    def _tenant_for(name: str) -> dict:
        return tenants.get(None if name == "default" else name)

    _ABSENT = object()
    _APPLIER_FIELDS = ("category", "classified_by", "category_original", "needs_reclassification")

    def _memory_category_applier(tenant_name: str, memory_dir: Path):
        """The accept of a memory_category proposal, as an append-only
        amendment of the memory FILE. category_original is written the first
        time only; category moves through the atomic writer; the reclassify
        pass is told this is Guy's word, not a regex guess. Category is
        FILING (outside SEALED_FIELDS): no re-seal. Runs in a worker thread
        inside the facts transaction, so it touches only the file — the
        tenant and the vec index stay on the loop (one VecStore connection)."""
        def apply(tenant: str, memory_id: str, new_cat: str, pid: int):
            if tenant != tenant_name:
                raise ValueError(f"proposal #{pid} changed tenant under the resolve")
            if _bad_memory_ids([memory_id]):
                raise ValueError(f"invalid memory id {memory_id!r}")
            path = memory_dir / f"{memory_id}.json"
            if not path.is_file():
                raise ValueError(f"no memory {memory_id} for tenant {tenant}")
            before: dict = {}

            # Item 17 (b): under the record's lock. Pure: this runs inside the
            # facts transaction, and nothing holding a record lock may ask for
            # the facts DB.
            def _apply(mem):
                if mem is None:
                    raise ValueError(f"no memory {memory_id} for tenant {tenant}")
                before.update({k: mem.get(k, _ABSENT) for k in _APPLIER_FIELDS})
                if "category_original" not in mem:
                    mem["category_original"] = mem.get("category")
                mem["category"] = new_cat
                mem["classified_by"] = f"proposal:#{pid}"
                mem.pop("needs_reclassification", None)
                return mem

            prev, _ = update_record(path, _apply)
            old = prev.get("category")

            def undo():
                # Item 17 (R3): restore only the four fields apply() set
                # (absent ones removed again); a demote or any other write
                # that landed since stays. Was: the whole old file back.
                def _restore(mem):
                    if mem is None:
                        return None
                    for k, v in before.items():
                        if v is _ABSENT:
                            mem.pop(k, None)
                        else:
                            mem[k] = v
                    return mem
                update_record(path, _restore)
                log.error(f"Proposal #{pid}: its close failed after the memory file "
                          f"moved; {memory_id} restored to category {old!r}")
            return old, undo
        return apply

    async def _resolve(proposal_id: int, req: "ProposalResolveRequest") -> dict:
        p = await asyncio.to_thread(facts.proposal, proposal_id)
        apply, tenant = None, None
        if p is not None and p.get("target_kind") == "memory_category" and req.action == "accept":
            try:
                tenant_name, _ = parse_memory_target_ref(p["target_ref"] or "")
            except ValueError as e:
                raise HTTPException(400, str(e))
            tenant = _tenant_for(tenant_name)
            apply = _memory_category_applier(tenant_name, tenant["memory_dir"])
        try:
            result = await asyncio.to_thread(
                facts.resolve_proposal, proposal_id, req.action, req.by, req.reason, apply)
        except ValueError as e:
            raise HTTPException(400, str(e))
        out = {
            "written": result.written,
            "was_contradiction": result.was_contradiction,
            "previous_value": result.previous_value,
            "previous_confidence": result.previous_confidence,
            "reason": result.reason,
            "authority": result.authority,
            "proposal_id": result.proposal_id,
        }
        if result.written and tenant is not None:
            # the recall pre-filter column follows disk truth (#468). Derived
            # index: a failure here is loud, never a reason to undo Guy's word.
            _, memory_id = parse_memory_target_ref(p["target_ref"])
            try:
                tenant["vec"].update_category(memory_id, p["proposed_value"])
            except Exception as exc:
                log.error(f"Proposal #{proposal_id}: vec category not updated for "
                          f"{memory_id} ({type(exc).__name__}) — category recall may miss it")
                out["warning"] = "vec index category not updated; see server log"
        return out

    @app.post("/facts/proposals/{proposal_id}/resolve")
    async def facts_proposal_resolve(proposal_id: int, req: ProposalResolveRequest):
        return await _resolve(proposal_id, req)

    # ── 4.26.0 proposal envelope: every machine proposal, every kind ──
    # Master token only: facts.sqlite is global like /facts, so no /proposals
    # route is in SCOPABLE_ENDPOINTS (a GET would show Guy's locked facts).
    class ProposalRequest(BaseModel):
        target_kind: str
        agent_id: Optional[str] = None
        memory_id: str
        proposed_value: str
        evidence_quotes: list[str]
        confidence_score: float
        source_run: str
        source_agent: Optional[str] = None

    @app.post("/proposals")
    async def proposals_create(req: ProposalRequest):
        if req.target_kind not in MEMORY_KINDS:
            raise HTTPException(400, f"target_kind must be one of {tuple(MEMORY_KINDS)} "
                                     "(a fact proposal comes from POST /facts on a locked slot)")
        if _bad_memory_ids([req.memory_id]):
            raise HTTPException(400, f"invalid memory_id {req.memory_id!r}")
        tenant_name = req.agent_id or "default"
        memory_dir = _tenant_for(tenant_name)["memory_dir"]
        current = None
        if req.target_kind == "memory_category":
            path = memory_dir / f"{req.memory_id}.json"
            if path.is_file():
                current = json.loads(path.read_text(encoding="utf-8")).get("category")
        try:
            pid, seen = await asyncio.to_thread(
                facts.propose_memory, req.target_kind, tenant_name, req.memory_id, memory_dir,
                req.proposed_value, req.evidence_quotes, req.confidence_score, req.source_run,
                req.source_agent, current)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"proposal_id": pid, "seen_count": seen,
                "status": "held_by_rejection" if seen == 0 else ("new" if seen == 1 else "repeat"),
                "held_by_rejection": seen == 0}

    @app.get("/proposals")
    async def proposals_list(kind: Optional[str] = None, status: Optional[str] = "pending",
                             limit: int = 50):
        status = _proposal_status(status)
        if kind in ("", "all"):
            kind = None
        if kind is not None and kind not in PROPOSAL_KINDS:
            raise HTTPException(400, f"kind must be one of {PROPOSAL_KINDS} or all")
        rows = facts.proposals(status=status, limit=limit, kind=kind)
        return {"proposals": rows, "count": len(rows), "status": status or "all",
                "kind": kind or "all", "pending_by_kind": facts.pending_counts()}

    @app.get("/proposals/jev-stats")
    async def proposals_jev_stats(days: int = 7):
        days = max(1, min(int(days), 90))
        unflushed = 0
        if jev is not None:
            try:
                await jev.flush()
            except Exception as exc:  # held drops are kept and retried next time
                log.error(f"Jev shadow: drop counts not written ({type(exc).__name__})")
                unflushed = jev.pending_drops
        since = utc_day(time.time() - (days - 1) * 86400)
        cells = await asyncio.to_thread(facts.jev_stats, since)
        by_day: dict[str, dict] = {}
        for c in cells:
            t = by_day.setdefault(c["day"], {k: 0 for k in FactsStore.JEV_COUNTERS})
            for k in FactsStore.JEV_COUNTERS:
                t[k] += int(c[k])
        out = []
        for day in sorted(by_day):
            red, reasons = day_verdict(by_day[day])
            out.append({"day": day, **by_day[day], "red": red, "reasons": reasons})
        return {"enabled": jev is not None,
                "error": ("MNEMO_JEV_KEY_FILE is set but the key did not load (see server log)"
                          if jev_key_failed else None),
                "unflushed_drops": unflushed,
                "tenants": sorted(jev.tenants) if jev is not None else [],
                "in_flight": jev.in_flight if jev is not None else 0,
                "days": out, "cells": cells}

    @app.post("/proposals/{proposal_id}/resolve")
    async def proposals_resolve(proposal_id: int, req: ProposalResolveRequest):
        return await _resolve(proposal_id, req)

    # ── v4.23: demote a memory by id (the route #3533 had to fake with a
    # supersedes-save). Filing change, not testimony: the JSON stays, the
    # ledger hash is untouched, only the vector leaves the index. ──
    @app.post("/memories/demote")
    async def memories_demote(req: MemoryDemoteRequest, request: Request):
        _enforce_scope(request, req.agent_id)
        if not req.reason.strip():
            raise HTTPException(400, "reason is required")
        if _bad_memory_ids([req.memory_id]):
            raise HTTPException(400, f"invalid memory_id {req.memory_id!r}")
        tenant = tenants.get(req.agent_id)
        memory_dir = tenant["memory_dir"]
        vec_store: VecStore = tenant["vec"]
        path = memory_dir / f"{req.memory_id}.json"
        if not path.exists():
            raise HTTPException(404, f"no memory {req.memory_id} for agent {req.agent_id or 'default'}")
        stamp = f"demoted:{req.by or 'unknown'}:{int(time.time())}"
        at, reason = time.time(), req.reason.strip()

        # Item 17 (b): check and stamp as one step under the record's lock.
        def _demote(mem):
            if mem is None or mem.get("superseded_by"):
                return None
            mem["superseded_by"] = stamp
            mem["superseded_at"] = at
            mem["demote_reason"] = reason
            return mem

        old, new = await asyncio.to_thread(update_record, path, _demote)
        if old is None:
            raise HTTPException(404, f"no memory {req.memory_id} for agent {req.agent_id or 'default'}")
        if new is None:
            return {"demoted": False, "memory_id": req.memory_id,
                    "reason": f"already superseded by {old['superseded_by']}"}
        # After the stamp landed: a writer re-checks the stamp right before
        # its upsert, so this delete is the last word on the vector.
        vec_store.delete(req.memory_id)
        log.info(f"Memory demoted: {req.memory_id} (agent: {req.agent_id or 'default'}, by={req.by}, reason={req.reason.strip()[:80]})")
        return {"demoted": True, "memory_id": req.memory_id, "superseded_by": stamp}

    # ── Background: precache + session archival ──
    async def maintenance_cycle(cycle: int):
        # v4 dreamer: reclassify stragglers ~hourly (every 12th 5-min cycle),
        # not every cycle — this is a safety net behind Track 1 + the migration.
        do_reclassify = config.classification.enabled and cycle % 12 == 0
        # v4.1 Analyst: distill Tier-2 session logs into Tier-1 notes.
        # Offset half a period from the reclassify pass so the two LLM
        # batch jobs never land on the same cycle.
        do_analyze = (
            config.analysis.enabled
            and cycle % config.analysis.interval_cycles
            == config.analysis.interval_cycles // 2
        )
        # v4.8 Muse: the Analyst's creative sibling lens. Offset by one
        # extra cycle so it never lands on a reclassify (multiples of 12)
        # or Analyst (6 + 12k) cycle — three LLM batch jobs, three lanes.
        do_muse = (
            config.muse.enabled
            and cycle % config.muse.interval_cycles
            == config.muse.interval_cycles // 2 + 1
        )

        # Snapshot: a tenant created by a live request mid-cycle (this loop
        # awaits constantly) would otherwise raise "dict changed size during
        # iteration" — and that RuntimeError used to kill the whole loop.
        # A brand-new tenant is picked up on the next cycle.
        for tenant_key, tenant in list(tenants._tenants.items()):
            sessions = tenant["sessions"]
            memory_dir = tenant["memory_dir"]

            # E3 follow-up: the L1 precache step that ran here (embed the 10
            # most recent memories into bundles every cycle) is gone — the
            # tier it filled is no longer read by /context or /preflight.

            # Archive expired hot sessions → warm, summarizing each with
            # the reasoner so warm sessions carry a real summary instead of
            # the empty string the unwired hook used to leave behind.
            # use_breaker=False: background batch work.
            async def _summarize_session(transcript: str) -> str:
                return await reasoner.generate(
                    transcript[-8000:],
                    system=("Summarize this agent session in 2-4 dense sentences: "
                            "what was worked on, decided, and shipped. No fluff."),
                    max_tokens=300, use_breaker=False,
                )
            try:
                archived = await sessions.archive_hot_sessions(_summarize_session)
                if archived:
                    log.info(f"Archived {len(archived)} hot sessions for '{tenant_key}'")
                # Each archived summary becomes a Tier-2 session_log memory
                # in VEC — this is a hot session's FIRST appearance in
                # /context recall: since E3 retired the HOT keyword tier, the
                # raw exchanges of a live session (≤ hot_days old) are reachable
                # only through /sessions/{id} and /sessions/recent, never by
                # search, until this summary lands. Without it the session
                # would vanish from recall entirely (its old home was the
                # retired L2 write path). The Analyst distills these like
                # any other session log on its next pass.
                for arch in archived:
                    if not arch.get("summary"):
                        continue
                    try:
                        # v4.1 (review fix): the reasoner-generated warm summary is the
                        # one LLM-derived write that didn't pass the redaction
                        # choke point /writeback + /ingest use. Run it through
                        # the same module so a summary can't reintroduce a
                        # secret (defense-in-depth: the source already came
                        # through redacted ingest, but the LLM output is new).
                        summary, _sum_red = redact_text(arch["summary"])
                        if sum(_sum_red.values()):
                            log.warning(
                                f"🔒 Redacted {sum(_sum_red.values())} secret(s) in "
                                f"warm summary for '{tenant_key}': {dict(_sum_red)}")
                        mid = hashlib.sha256(
                            f"archived:{arch['session_id']}".encode()
                        ).hexdigest()[:16]
                        if not arch.get("last_exchange"):
                            log.warning(
                                f"Archived session {arch['session_id']} for '{tenant_key}' "
                                "has no exchange timestamp; memory falls back to archival time")
                        entry = {
                            "id": mid,
                            "session_id": arch["session_id"],
                            "agent_id": tenant_key,
                            "summary": summary,
                            "key_facts": arch.get("key_facts", []),
                            "projects_referenced": [],
                            "decisions_made": [],
                            # The session's own time, not the archival time:
                            # a dormant tenant's hot sessions are archived on
                            # its first load, which can be months later. The
                            # dreamer reads this field to keep a late-archived
                            # session out of "tonight's" brief (v4.21.5).
                            "timestamp": arch.get("last_exchange") or arch.get("archived_at", ""),
                            "created_at": time.time(),
                            "source": "tool",
                            "category": "session_log",
                            "additional_tags": ["archived-session"],
                            "schema_version": 3,
                        }
                        # Item 17 (a): a demoted or superseded archived id is
                        # not rewritten, sealed or re-indexed (item 16's rule
                        # for the other two fixed-id writers). Check + write
                        # are one step under the record's lock; was a plain,
                        # non-atomic write_text on the loop.
                        rec_path = memory_dir / f"{mid}.json"
                        prior = await asyncio.to_thread(write_unless_superseded, rec_path, entry)
                        if prior:
                            log.info(f"Archived session {arch['session_id']} for '{tenant_key}': "
                                     f"{mid} is superseded by {prior}; not rewritten")
                            continue
                        await asyncio.to_thread(get_ledger(memory_dir).seal, entry)
                        emb = await embedder.embed(summary, use_breaker=False, task_type="document")
                        # Item 17 (b): re-check after the embed await, no await before the upsert.
                        if is_superseded(rec_path):
                            log.info(f"Archived session memory {mid} for '{tenant_key}' was "
                                     "superseded after its write; not indexed")
                            continue
                        tenant["vec"].upsert(
                            mid, summary, emb,
                            source_file=(memory_dir / f"{mid}.json").as_posix(),
                            created_at=time.time(),
                            category="session_log",  # #468: matches the entry's category
                        )
                    except Exception as e:
                        # the memory may be on disk unindexed: owe it (a drain
                        # drops the id if the file never landed)
                        tenant["pending"].add(mid)
                        log.warning(f"Archived-session indexing failed for '{tenant_key}': {e} (queued for re-index)")
            except Exception as e:
                log.warning(f"Session archival error for '{tenant_key}': {e}")

            # Move expired warm → cold
            try:
                moved = sessions.archive_warm_to_cold()
                if moved:
                    log.info(f"Cold-archived {len(moved)} sessions for '{tenant_key}'")
            except Exception as e:
                log.warning(f"Cold archival error for '{tenant_key}': {e}")

            # v4 dreamer: reclassify uncategorized / regex-fallback stragglers.
            # use_breaker=False so this batch can't trip the live reasoning
            # breaker (batch-vs-live isolation); capped per cycle.
            if do_reclassify:
                try:
                    _vec = tenant["vec"]
                    rstats = await reclassify_memory_dir(
                        tenant["memory_dir"], classifier,
                        limit=config.classification.dreamer_max_per_cycle,
                        max_input_chars=config.classification.max_input_chars,
                        use_breaker=False,
                        # #468: keep vec_sources.category in step with the JSON
                        on_reclassified=_vec.update_category,
                    )
                    if rstats["reclassified"]:
                        log.info(
                            f"Dreamer reclassified {rstats['reclassified']} memories "
                            f"for '{tenant_key}' ({rstats['by_category']})"
                        )
                except Exception as e:
                    log.warning(f"Reclassification pass error for '{tenant_key}': {e}")

            # v4.1 Analyst pass — the smart-session-analysis layer.
            if do_analyze:
                try:
                    astats = await analyze_tenant(
                        tenant_key, tenant["memory_dir"], tenant["vec"],
                        reasoner, embedder, config=config.analysis,
                    )
                    if astats["scanned"]:
                        log.info(
                            f"Analyst '{tenant_key}': read {astats['scanned']} logs → "
                            f"{astats['notes_saved']} notes saved "
                            f"({astats['notes_deduped']} already known, "
                            f"{astats['notes_superseded']} demoted, "
                            f"{astats['failed']} failed)"
                        )
                except Exception as e:
                    log.warning(f"Analyst pass error for '{tenant_key}': {e}")

            # v4.8 Muse pass — creative idea-seed extraction (gate:
            # config.muse.enabled, default OFF pending Guy's-Gate).
            if do_muse:
                try:
                    mstats = await muse_tenant(
                        tenant_key, tenant["memory_dir"], tenant["vec"],
                        reasoner, embedder, config=config.muse,
                    )
                    if mstats["scanned"]:
                        log.info(
                            f"Muse '{tenant_key}': read {mstats['scanned']} logs → "
                            f"{mstats['notes_saved']} idea(s) saved "
                            f"({mstats['notes_deduped']} already known, "
                            f"{mstats['notes_superseded']} demoted, "
                            f"{mstats['failed']} failed)"
                        )
                except Exception as e:
                    log.warning(f"Muse pass error for '{tenant_key}': {e}")

    async def maintenance_loop():
        cycle = 0
        while True:
            await asyncio.sleep(300)  # every 5 minutes
            cycle += 1
            try:
                await maintenance_cycle(cycle)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # One bad cycle (a torn memory JSON, a provider blowup mid-
                # batch) must not end background maintenance forever.
                log.error(f"Maintenance cycle {cycle} failed: {e!r}")

    # Exposed for tests: run a single cycle deterministically against the
    # app's real tenant manager without waiting on the 5-minute timer.
    app.state.maintenance_cycle = maintenance_cycle
    app.state.tenants = tenants

    # ── Passport Lane (Phase 1) ──
    # Five MCP-facing routes under /passport/*. Self-contained: no shared state
    # with Mnemo's L1/L2/L3 cache. Data lives at $MNEMO_PASSPORT_DIR
    # (default ~/.mnemo/passport), auto-committed via git, never auto-pushed.
    from passport.api import router as passport_router
    app.include_router(passport_router)
    log.info("  Passport Lane: /passport/* endpoints active (5 tools)")

    return app


if __name__ == "__main__":
    import uvicorn
    cfg = load_config()
    assert_safe_auth_posture(cfg)
    port = int(os.environ["MNEMO_PORT"]) if os.environ.get("MNEMO_PORT") else cfg.server.port
    uvicorn.run("agentb.server:create_app", factory=True, host=cfg.server.host, port=port,
                reload=False, log_level=cfg.log_level)
