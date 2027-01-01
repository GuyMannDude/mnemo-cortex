import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { createHarnessToolGate } from "./harness-tool-filter.js";
import { z } from "zod";
import { readFile, readdir, writeFile, stat } from "node:fs/promises";
import { existsSync, readFileSync, appendFileSync, mkdirSync, unlinkSync } from "node:fs";
import { homedir, hostname } from "node:os";
import { join, basename, delimiter, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { execSync, execFileSync } from "node:child_process";
import { wikiGrepFiles, wikiGrepContext } from "./wiki-search.js";
import { DumpWriter } from "./dump.js";
import { LatencyWriter } from "./latency.js";
import {
  BOOT_TARGET,
  STARTUP_BUDGETS,
  capSection,
  beginBootAudit,
  getBootCuts,
  formatCutManifest,
} from "./boot-budget.js";
import { autoCommitBrainFile, sessionEndCommit, pageCommitBlocked, fastForwardBrain, lastCommitLine, brainStamp, fileUncommitted } from "./brain-git.js";
import { recordSeen, isCurrent, staleWriteRefusal } from "./write-guard.js";
import { refusesBrainWrite } from "./lane-guard.js";
import { laneCandidates, sessionPrefix, laneOwner } from "./lane-candidates.js";
import { budgetWarning } from "./write-budget.js";
import { summaryRefusal, appendCheckpointToLane } from "./checkpoint.js";
import { createTranscriptWatch } from "./transcript-watch.js";
import { pushSessionId, appendPush } from "./transcript-push.js";
import {
  SESSION_KEY_RE, REPLY_BUDGET, searchPath, getPath,
  formatSearch, formatManifest, formatTurns,
} from "./transcript-format.js";
import { listPath, resolvePath, formatList, formatResolve } from "./proposals-format.js";
import { searchScope } from "./search-scope.js";
import { fetchUnrepliedBusSummary } from "./bus-startup.js";
import { spoolFile, persistSpool, orphanSpools } from "./capture-spool.js";
import { createCaptureBuffer } from "./capture-buffer.js";
import { writebackVerdict, mnemoSaveLine, flushNotice, PAUSE_GATE_RULE } from "./writeback-render.js";
import { bridgeSeat, labelled, flushBatch, spoolWriter, seamLine, seatScope, createNotices } from "./seat-clock.js";
import { createDeployedHead, bootLines } from "./deployed-head.js";

// ── Configuration ──────────────────────────────────────────────
// MNEMO_URL: where your Mnemo Cortex API lives
// MNEMO_AGENT_ID: who this agent is in the memory system
// MNEMO_SHARE: cross-agent sharing mode (separate|always|never)
// BRAIN_DIR / WIKI_DIR: optional local knowledge dirs for the
//   read_brain_file / wiki_* tools. Skip if you don't have a
//   sparks-brain checkout — those tools simply error gracefully.
//
// OpenClaw users set these via env vars in their MCP config.

const MNEMO_URL = process.env.MNEMO_URL || "http://localhost:50001";
const AGENT_ID = process.env.MNEMO_AGENT_ID || "openclaw";
// MNEMO_LANE: optional lane-file override for an agent that shares a Mnemo
// tenant but keeps its own lane (CC2 on IGOR-2: MNEMO_AGENT_ID=cc,
// MNEMO_LANE=cc2-igor2.md). See lane-candidates.js.
const LANE_CANDIDATES = laneCandidates(AGENT_ID, process.env.MNEMO_LANE);
// Session ids start with this: the tenant, plus the lane tag when MNEMO_LANE
// is set (cc + cc3-igor.md → "cc-cc3"). See lane-candidates.js.
const SESSION_PREFIX = sessionPrefix(AGENT_ID, process.env.MNEMO_LANE);
// Filename stem session_end may commit: the lane's short name (cc3), not the
// tenant (cc) — see laneOwner.
const LANE_OWNER = laneOwner(AGENT_ID, process.env.MNEMO_LANE);
// MNEMO_SEAT: which seat of the tenant this bridge is (item 18c'). Default =
// SESSION_PREFIX. Sent on every write, pause and resume, so a pause here
// covers this seat only and other seats on the tenant keep capturing.
const { seat: SEAT, warning: SEAT_WARNING } = bridgeSeat(process.env.MNEMO_SEAT, SESSION_PREFIX);
if (SEAT_WARNING) process.stderr.write(`${SEAT_WARNING}\n`);
const BRIDGE_STARTED_AT_MS = Date.now();
// The jsonl sync's state file, for the pause reply's seat check.
const SYNC_STATE_FILE = process.env.MNEMO_CC_OFFSET_FILE ||
  join(process.env.HOME || homedir(), ".mnemo-cc", "cc-sync.offset.json");
// Bridge-side state that outlives a process: boot-cut log, capture spool.
const MNEMO_STATE_DIR = join(process.env.HOME || homedir(), ".mnemo-cortex");
// MNEMO_AUTH_TOKEN: optional bearer token for the Mnemo Cortex API. Read from
// env first, else from ~/.mnemo-auth-token (mode 0600) so the secret lives in
// one file rather than every agent's MCP config. Sent as X-API-KEY on every
// request. When the server has no auth_token configured the header is ignored,
// so it is safe to set this before the server begins enforcing auth.
const AUTH_TOKEN = (() => {
  if (process.env.MNEMO_AUTH_TOKEN) return process.env.MNEMO_AUTH_TOKEN.trim();
  const home = process.env.HOME || process.env.USERPROFILE || ".";
  const tokenFile = join(home, ".mnemo-auth-token");
  if (existsSync(tokenFile)) {
    try {
      return readFileSync(tokenFile, "utf8").trim();
    } catch {
      /* unreadable token file — fall through to no auth */
    }
  }
  return "";
})();
// BRAIN_DIR defaults to ~/mnemo-plan/brain (matches the public mnemo-plan
// template repo at github.com/GuyMannDude/mnemo-plan). Set BRAIN_DIR
// explicitly in your MCP config to point at any other brain checkout.
const BRAIN_DIR =
  process.env.BRAIN_DIR ||
  join(process.env.HOME || ".", "mnemo-plan/brain");
const WIKI_DIR = process.env.WIKI_DIR || join(process.env.HOME || ".", "wiki");
const DREAM_DIR =
  process.env.DREAM_DIR || join(process.env.HOME || ".", ".agentb/dreams");
const DISCOBUS_DISPATCHER = process.env.DISCOBUS_DISPATCHER || "";
const DISCOBUS_AGENT = process.env.DISCOBUS_AGENT || AGENT_ID;
// Bus name that keeps the brain: a blocked session-end commit is paged to it.
const DISCOBUS_STEWARD = process.env.DISCOBUS_STEWARD || "CC";

// Lane freshness is reported on EVERY boot (Guy, 2026-07-05: "every agent
// every time — I notice when the last session is missing"). Older than this
// many days escalates the always-on freshness line to a warning banner.
const LANE_BEHIND_DAYS = 1;

const SHARE_MODES = ["separate", "always", "never"];
const shareMode = SHARE_MODES.includes(process.env.MNEMO_SHARE)
  ? process.env.MNEMO_SHARE
  : "separate";
let sessionShareActive = shareMode === "always";

const FETCH_TIMEOUT_MS = 10_000;
// /writeback waits up to LOCK_DEADLINE_S (agentb/fsutil.py, 30 s) for a record
// lock another process holds. Aborting sooner does not stop the server: it
// finishes the write, and the capture buffer's retry lands a second copy
// (probed, #7525). /writeback waits past the deadline; everything else
// stays at 10 s.
const WRITE_TIMEOUT_MS = 40_000;
const MAX_RESPONSE_CHARS = 16_000;

// ── Optional integrations ──────────────────────────────────────
// Brain-lane and wiki tools only register when the directories
// they target actually exist. New users get a clean memory bridge
// (mnemo + passport = 9 tools). Sparks operators with a brain or
// wiki checkout get the rest automatically — same install, more tools.

async function dirExists(path) {
  try {
    const s = await stat(path);
    return s.isDirectory();
  } catch {
    return false;
  }
}

const BRAIN_AVAILABLE = await dirExists(BRAIN_DIR);
const WIKI_AVAILABLE = await dirExists(WIKI_DIR);

if (BRAIN_AVAILABLE) {
  process.stderr.write(`[mnemo-mcp] Brain dir found at ${BRAIN_DIR} — brain/session tools enabled\n`);
}
if (WIKI_AVAILABLE) {
  process.stderr.write(`[mnemo-mcp] Wiki dir found at ${WIKI_DIR} — wiki tools enabled\n`);
}

// ── Mnemo API client ───────────────────────────────────────────
// 10 s by default; /writeback passes WRITE_TIMEOUT_MS. Errors surface as tool
// errors — the agent sees a clean message, not a stack trace.

async function mnemoRequest(method, path, body, timeoutMs = FETCH_TIMEOUT_MS) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  const headers = { "Content-Type": "application/json" };
  if (AUTH_TOKEN) headers["X-API-KEY"] = AUTH_TOKEN;
  const opts = {
    method,
    headers,
    signal: controller.signal,
  };
  if (body) opts.body = JSON.stringify(body);

  let res;
  try {
    res = await fetch(`${MNEMO_URL}${path}`, opts);
  } catch (err) {
    clearTimeout(timer);
    if (err.name === "AbortError") {
      process.stderr.write(
        `[mnemo-mcp] Request timed out: ${method} ${path} (${timeoutMs}ms) to ${MNEMO_URL}\n`
      );
      throw new Error(
        "Mnemo Cortex request timed out. The server may be overloaded or unreachable."
      );
    }
    process.stderr.write(
      `[mnemo-mcp] Connection failed: ${method} ${path} to ${MNEMO_URL} — ${err.message}\n`
    );
    throw new Error("Cannot reach Mnemo Cortex. Is it running?");
  }
  clearTimeout(timer);

  if (!res.ok) {
    const text = await res.text().catch(() => "");
    process.stderr.write(
      `[mnemo-mcp] HTTP error: ${method} ${path} → ${res.status}: ${text}\n`
    );
    const err = new Error(`Mnemo Cortex returned ${res.status}: ${text}`);
    err.status = res.status;
    err.detail = text;
    throw err;
  }

  let data;
  try {
    data = await res.json();
  } catch {
    process.stderr.write(
      `[mnemo-mcp] Invalid JSON response: ${method} ${path}\n`
    );
    throw new Error("Mnemo Cortex returned an invalid response.");
  }

  return data;
}

// Every /writeback carries this bridge's seat and clock (item 18c').
async function mnemoWriteback(body) {
  return mnemoRequest("POST", "/writeback", labelled(body, SEAT), WRITE_TIMEOUT_MS);
}

// Text-bodied GET (the archive tier's format=raw is NDJSON, not JSON).
// Same timeout and error surface as mnemoRequest.
async function mnemoRequestText(path) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
  const headers = {};
  if (AUTH_TOKEN) headers["X-API-KEY"] = AUTH_TOKEN;
  let res;
  try {
    res = await fetch(`${MNEMO_URL}${path}`, { method: "GET", headers, signal: controller.signal });
  } catch (err) {
    clearTimeout(timer);
    if (err.name === "AbortError") {
      throw new Error("Mnemo Cortex request timed out. The server may be overloaded or unreachable.");
    }
    throw new Error("Cannot reach Mnemo Cortex. Is it running?");
  }
  clearTimeout(timer);
  const text = await res.text().catch(() => "");
  if (!res.ok) {
    process.stderr.write(`[mnemo-mcp] HTTP error: GET ${path} → ${res.status}: ${text}\n`);
    throw new Error(`Mnemo Cortex returned ${res.status}: ${text}`);
  }
  return text;
}

// ── Health check on startup ────────────────────────────────────

let mnemoHealthy = false;

async function checkHealth() {
  try {
    const h = await mnemoRequest("GET", "/health");
    if (h.status === "ok") {
      mnemoHealthy = true;
      process.stderr.write(
        `[mnemo-mcp] Connected to Mnemo Cortex (server ${h.version ?? "version unknown"}, share: ${shareMode})\n`
      );
    }
  } catch {
    process.stderr.write(
      `[mnemo-mcp] WARNING: Mnemo Cortex not reachable. Tools will retry on each call.\n`
    );
  }
}

// Raw transcript upload: POST /transcripts takes the JSONL BODY (not JSON),
// keyed by session_id; the server answers archived | replaced | unchanged |
// paused, or 409 when the bytes are not an extension of what it holds.
async function mnemoUploadTranscript(sessionUuid, body) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
  const headers = { "Content-Type": "application/x-ndjson" };
  if (AUTH_TOKEN) headers["X-API-KEY"] = AUTH_TOKEN;
  const host = hostname().replace(/[^A-Za-z0-9_.-]/g, "-").slice(0, 64) || "unknown";
  const q = new URLSearchParams({ agent_id: AGENT_ID, host, session_id: sessionUuid,
                                  client_now: new Date().toISOString() });
  if (SEAT) q.set("seat", SEAT);
  try {
    const res = await fetch(`${MNEMO_URL}/transcripts?${q}`, { method: "POST", headers, body, signal: controller.signal });
    const text = await res.text();
    if (!res.ok) throw new Error(`HTTP ${res.status}: ${text.slice(0, 300)}`);
    return JSON.parse(text);
  } catch (err) {
    if (err.name === "AbortError") throw new Error(`timed out after ${FETCH_TIMEOUT_MS}ms`);
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

async function ensureHealth() {
  if (!mnemoHealthy) {
    try {
      const h = await mnemoRequest("GET", "/health");
      if (h.status === "ok") {
        mnemoHealthy = true;
        process.stderr.write(
          `[mnemo-mcp] Mnemo Cortex reconnected (server ${h.version ?? "version unknown"})\n`
        );
      }
    } catch {
      throw new Error(
        "Mnemo Cortex is not connected. It may be down or unreachable."
      );
    }
  }
}

// ── Format memory chunks for display ───────────────────────────

// The /context API doesn't surface agent_id in chunks today, but we
// always write session IDs as `${SESSION_PREFIX}-YYYY-MM-DD-HH-MM-SS`, so we
// can recover the agent from the `source` string. Mem0 chunks and
// non-conforming sessions fall through and stay "?".
function inferAgent(source) {
  if (!source) return null;
  // session:cc-2026-04-27-19-37-28  → "cc"
  // session:cc-cc3-2026-09-23-20-23-31  → "cc-cc3" (tenant + MNEMO_LANE tag)
  // session:lmstudio-igor2-2026-04-27-...  → "lmstudio-igor2"
  const m = String(source).match(
    /^session:(.+?)-\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2}/
  );
  if (m) return m[1];
  // session:dream-2026-04-25  → "dream"
  const d = String(source).match(/^session:(.+?)-\d{4}-\d{2}-\d{2}$/);
  if (d) return d[1];
  if (String(source).startsWith("mem0:")) return "mem0";
  return null;
}

function formatChunks(chunks, showAgent) {
  if (!chunks || chunks.length === 0) return "No memories found.";

  const parts = [];
  let chars = 0;
  let included = 0;

  for (const c of chunks) {
    const rel = (c.relevance || 0).toFixed(2);
    const tier = c.cache_tier || "?";
    const agentTag = c.agent_id || inferAgent(c.source) || "?";
    // v3 provenance / decay surfacing — keep concise; full structured
    // data is still in the JSON tool result for programmatic callers.
    const provBits = [];
    // 2.26.0: the id is what mnemo_save(supersedes=[...]) and any demotion
    // need; without it a wrong memory can be overridden but never retired.
    if (c.memory_id) provBits.push(`id=${c.memory_id}`);
    if (c.category) provBits.push(`category=${c.category}`);
    if (c.provenance_source) provBits.push(`source=${c.provenance_source}`);
    if (typeof c.age_days === "number") {
      provBits.push(`age=${Math.round(c.age_days)}d`);
    }
    const provSuffix = provBits.length ? ` ${provBits.join(" ")}` : "";
    const header = showAgent
      ? `[${tier}] agent=${agentTag} (relevance: ${rel})${provSuffix}`
      : `[${tier}] (relevance: ${rel})${provSuffix}`;
    // Stale-warning banner — agents under context pressure may miss
    // the structured stale_warning field. Banner makes it eye-level.
    let warningBanner = "";
    if (c.stale_warning && c.stale_warning.message) {
      const sev = (c.stale_warning.severity || "warn").toUpperCase();
      warningBanner = `\n⚠️ ${sev}: ${c.stale_warning.message}`;
    }
    const block = `### ${header}${warningBanner}\n${c.content}`;

    if (chars + block.length > MAX_RESPONSE_CHARS && included > 0) {
      const remaining = chunks.length - included;
      parts.push(
        `[Results capped — ${remaining} more memories matched. Narrow your query for more detail.]`
      );
      break;
    }

    parts.push(block);
    chars += block.length;
    included++;
  }

  return parts.join("\n\n");
}

// ── Trajectory recipe formatter ────────────────────────────────
// Render one trajectory record as a readable, numbered recipe.

function formatTrajectory(t) {
  const sim =
    t._score && typeof t._score.similarity === "number"
      ? ` (similarity: ${t._score.similarity.toFixed(2)})`
      : "";
  const lines = [
    `### ${t.task_type || "?"} — rating ${t.rating ?? "?"}/5${sim}`,
    `Goal: ${t.task_description || ""}`,
  ];
  const steps = Array.isArray(t.steps) ? t.steps : [];
  if (steps.length) {
    lines.push("Steps:");
    steps.forEach((s, i) => {
      const tool = s.tool_used ? ` [${s.tool_used}]` : "";
      const res = s.result_summary ? ` → ${s.result_summary}` : "";
      lines.push(`  ${i + 1}. ${s.action || ""}${tool}${res}`);
    });
  }
  if (t.outcome) lines.push(`Outcome: ${t.outcome}`);
  return lines.join("\n");
}

// ── Nudge system — remind the agent to save ────────────────────
// Counts non-save tool calls. After SAVE_REMINDER_THRESHOLD calls
// without a manual save, append a reminder to subsequent tool
// responses until the agent calls mnemo_save.

const SAVE_REMINDER_THRESHOLD = 20;
// Calls SINCE THE LAST SAVE. Drives the memory nudge, and is reset by every
// mnemo_save — which is correct for a nudge and wrong for anything else.
let toolCallCount = 0;
// Calls THIS SESSION. Never reset by a save; only by a new session.
// session_end used to report toolCallCount under the label "Total tool calls
// this session", and because session_end performs a save before printing, it
// reported 0 on essentially every session — deterministically, not
// intermittently. Found by Opie 2026-07-30 reading his own exit message: 0
// reported against ~25 real calls. A counter that returns a plausible wrong
// number is worse than one that errors, because nothing can tell it is wrong.
let sessionToolCalls = 0;
let sessionStartTime = null;
let sessionId = null;
// memory_ids saved by session_checkpoint THIS session. A later checkpoint
// or session_end is expected to near-duplicate them, so those saves pass
// force=true instead of being HELD by the dedup gate.
let checkpointIds = [];

// POST /writeback; if Mnemo HOLDS it and every near-duplicate is one of this
// session's own checkpoints, retry with force — that overlap is the expected
// shape. A hold against anything else is returned as-is for the caller to
// report. Never forces blindly, so the dedup gate stays on for the session.
async function writebackPastOwnCheckpoints(body) {
  const data = await mnemoWriteback(body);
  if (data.status !== "held" || checkpointIds.length === 0) return data;
  const dupIds = (data.near_duplicates || []).map((m) => m.id);
  const onlyOwn = dupIds.length > 0 && dupIds.every((id) => checkpointIds.includes(id));
  if (!onlyOwn) return data;
  process.stderr.write(`[mnemo-mcp] save HELD by this session's own checkpoint(s) ${dupIds.join(", ")} — retrying with force\n`);
  return mnemoWriteback({ ...body, force: true });
}

// Session timestamps use host-local time, not UTC, so the date portion
// matches every other timestamp the agents write (active.md, brain commit
// messages, kickstart files). UTC `toISOString()` rolls the date over at
// 17:00 PT, producing session IDs dated "tomorrow" while the rest of the
// brain still says "today".
function localTimestamp() {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}-` +
         `${pad(d.getHours())}-${pad(d.getMinutes())}-${pad(d.getSeconds())}`;
}

function localDateOnly(d = new Date()) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function nudgeCheck() {
  const parts = [];
  if (toolCallCount >= SAVE_REMINDER_THRESHOLD) {
    parts.push(`\n\n---\n⚠️ **Memory nudge:** ${toolCallCount} tool calls without a save. Call \`mnemo_save\` with a summary before this context is lost.`);
  }
  const transcriptNudge = transcriptWatch ? transcriptWatch.nudge() : null;
  if (transcriptNudge) parts.push(transcriptNudge);
  return parts.length > 0 ? parts.join("") : null;
}

function trackCall() {
  toolCallCount++;
  sessionToolCalls++;
  if (transcriptWatch) transcriptWatch.trackCall();
}

function trackSave() {
  // Only the nudge counter resets. sessionToolCalls is a session total and a
  // save is not the end of a session.
  toolCallCount = 0;
}

// ── Transcript watch — did the session transcript LAND here? ───
// Opie's Cowork seat is told to export every session transcript to this
// host's import folder; he forgot, and sessions 10-09 → 10-17 were lost
// (bus #4864/#4866/#4917, Guy 2026-10-19 "let's figure how to trigger
// autosave"). The bridge runs on the host the export lands on, so it checks
// the folder instead of trusting the agent: after TRANSCRIPT_NUDGE_CALLS
// tool calls with no new transcript file, every tool result carries a nudge
// until one lands. session_checkpoint transcript="denied" (the seat's
// classifier refused the copy) flips it to checkpoint nudges instead.
// On for agent opie by default; MNEMO_TRANSCRIPT_WATCH=1|0 overrides;
// MNEMO_TRANSCRIPT_DIRS (path-delimiter separated) overrides the folders.
const TRANSCRIPT_WATCH_ON = process.env.MNEMO_TRANSCRIPT_WATCH
  ? process.env.MNEMO_TRANSCRIPT_WATCH === "1"
  : AGENT_ID === "opie";
const TRANSCRIPT_DIRS = (process.env.MNEMO_TRANSCRIPT_DIRS || "")
  .split(delimiter).map((d) => d.trim()).filter(Boolean);
if (TRANSCRIPT_DIRS.length === 0) {
  TRANSCRIPT_DIRS.push(join(homedir(), ".mnemo-cortex", "imports", "cowork-transcripts"), join(homedir(), "Downloads"));
}
const TRANSCRIPT_NUDGE_CALLS = (() => {
  const n = Number(process.env.MNEMO_TRANSCRIPT_NUDGE_CALLS);
  return Number.isFinite(n) && n >= 1 ? Math.floor(n) : 25;
})();
const TRANSCRIPT_SHIP_HOWTO =
  `call mnemo_transcript_push with the turns since your last push, same chat_id as before (any seat, no file copy). ` +
  `Or (Cowork seat) cp /root/.claude/projects/-home-claude/<uuid>.jsonl to /mnt/user-data/outputs/transcripts/ then device_commit_files it to ${join(TRANSCRIPT_DIRS[0], "<uuid>.jsonl")}. ` +
  `If the copy is DENIED (PII classifier), or this seat has no Cowork VM transcript to ship, push the turns, or call session_checkpoint with transcript="denied" and the chat's substance in the summary.`;
let transcriptWatch = null;
if (TRANSCRIPT_WATCH_ON) {
  try {
    transcriptWatch = createTranscriptWatch({ dirs: TRANSCRIPT_DIRS, threshold: TRANSCRIPT_NUDGE_CALLS, shipInstructions: TRANSCRIPT_SHIP_HOWTO });
  } catch (err) {
    process.stderr.write(`[mnemo-mcp] transcript watch OFF: ${err.message}\n`);
  }
}
const transcriptBootLine = transcriptWatch
  ? `- **Transcript watch:** ACTIVE — after ${TRANSCRIPT_NUDGE_CALLS} tool calls with no transcript file landing in ${TRANSCRIPT_DIRS.join(" or ")}, every tool result nudges you to ship it; \`session_checkpoint\` with transcript="denied" switches it to checkpoint nudges.\n`
  : "";

// ── Auto-capture — ring buffer + periodic flush to /writeback ──
// Captures recall/save/read activity into Mnemo as background
// "what did the agent touch?" trail. Flushes when the buffer hits
// BUFFER_FLUSH_SIZE entries or after BUFFER_FLUSH_IDLE_MS idle.

const BUFFER_FLUSH_SIZE = 8;
const BUFFER_FLUSH_IDLE_MS = 120_000;
// Cap on held entries during a /writeback outage so a long server-side
// outage can't grow the buffer unboundedly (keeps the most recent activity).
const MAX_BUFFER_BACKLOG = 200;

// On-disk mirror of the buffer (capture-spool.js): rewritten on every change,
// removed when empty, so a bridge that dies with unsent entries leaves a file
// for the next same-agent bridge to replay. Two flush cycles untouched = no
// writer behind it.
const CAPTURE_SPOOL = spoolFile(MNEMO_STATE_DIR, AGENT_ID, process.pid);
const SPOOL_STALE_MS = BUFFER_FLUSH_IDLE_MS * 2;

const TOOL_CAPTURE = {
  mnemo_recall: "summary",
  mnemo_search: "summary",
  // A manual mnemo_save already persists the memory via its own handler.
  // Capturing it here re-wrote the same fact as a duplicate [AUTO-CAPTURE]
  // chunk, diluting recall (~5% of CC's store was these echoes). Skip it.
  mnemo_save: "skip",
  mnemo_share: "skip",
  agent_startup: "skip",
  opie_startup: "skip",
  read_brain_file: "summary",
  list_brain_files: "skip",
  write_brain_file: "full",
  session_end: "drain",
  session_checkpoint: "skip",
  wiki_search: "summary",
  wiki_read: "summary",
  wiki_index: "skip",
  passport_get_user_context: "skip",
  passport_observe_behavior: "skip",
  passport_list_pending_observations: "skip",
  passport_promote_observation: "skip",
  passport_forget_or_override: "skip",
};

// Lines the agent must SEE (a discarded flush, a 422): stderr reaches nobody
// on most seats, so they ride on the next tool reply too.
const notices = createNotices();

function loud(line) {
  process.stderr.write(`${line}\n`);
  notices.push(line);
}

// Returns true when Mnemo stored the batch (the buffer's "flushed" line).
async function sendCaptureBatch(entries) {
  const narrative = entries.map((e) => `- [${e.tool}] ${e.summary}`).join("\n");
  const keyFacts = entries
    .filter((e) => TOOL_CAPTURE[e.tool] === "full")
    .map((e) => e.summary.slice(0, 100));
  const sid = sessionId || `${SESSION_PREFIX}-auto-${Date.now()}`;
  const body = {
    session_id: sid,
    summary: `[AUTO-CAPTURE] ${entries.length} tool calls:\n${narrative}`,
    key_facts: keyFacts.length > 0 ? keyFacts : ["auto_capture_flush"],
    projects_referenced: [],
    decisions_made: [],
    agent_id: AGENT_ID,
    // Mnemo v3 — mechanical ambient capture, not agent inference. Tag
    // accordingly so default recalls don't drown in tool-call narratives.
    source: "tool",
    category: "session_log",
  };
  // Seat, clock and the entries' event span; the 422 rule (#7033) when the
  // server refuses the span: re-sent bare only if no window could apply,
  // else spooled to this machine's disk; the batch then leaves the buffer (a
  // retry would meet the same 422). If the re-send or the spool write fails,
  // that is said too and the batch stays for a retry. The agent is told.
  const { data } = await flushBatch({
    entries, body, seat: SEAT, startedAtMs: BRIDGE_STARTED_AT_MS,
    post: (b) => mnemoRequest("POST", "/writeback", b, WRITE_TIMEOUT_MS),
    readWindows: (since) => mnemoRequest(
      "GET", `/capture/windows?${new URLSearchParams({ agent_id: AGENT_ID, since: String(since) })}`),
    resend: (b) => mnemoRequest("POST", "/writeback", b, WRITE_TIMEOUT_MS),
    writeSpool: spoolWriter(join(MNEMO_STATE_DIR, "422-spool"), AGENT_ID),
    onLine: loud,
  });
  if (!data) return false;
  // A 200 is delivered, so the buffer drops these entries either way; a
  // flush that was not stored must still say so (item 18a).
  const notice = flushNotice(data, entries.length, AGENT_ID);
  if (notice) loud(notice);
  return notice === null;
}

// The state machine lives in capture-buffer.js (tested against a stubbed
// sender). Entries leave it only after /writeback accepts them.
const capture = createCaptureBuffer({
  send: sendCaptureBatch,
  spool: { persist: (entries) => persistSpool(CAPTURE_SPOOL, entries) },
  log: (line) => process.stderr.write(`${line}\n`),
  flushSize: BUFFER_FLUSH_SIZE,
  idleMs: BUFFER_FLUSH_IDLE_MS,
  maxBacklog: MAX_BUFFER_BACKLOG,
});

function captureCall(toolName, summary) {
  trackCall();

  const policy = TOOL_CAPTURE[toolName] || "skip";
  if (policy === "skip") return;

  capture.capture({
    tool: toolName,
    summary,
    ts: new Date().toISOString(),
    seat: SEAT,  // a replayed spool may hold other seats' entries: see batchSeat
  });
}

// Replay spools left by same-agent bridges that died with entries unsent
// (reboot, route loss, SIGKILL). Called at startup; logs a line either way so
// the Desktop log can answer "did it run". The claimed files are removed only
// once our own spool holds the entries, so a crash in between duplicates
// rather than loses.
function replayOrphanSpools() {
  let found;
  try {
    found = orphanSpools(MNEMO_STATE_DIR, { agentId: AGENT_ID, ownFile: CAPTURE_SPOOL, staleMs: SPOOL_STALE_MS });
  } catch (err) {
    process.stderr.write(`[auto-capture] spool scan failed: ${err.message}\n`);
    return;
  }
  const entries = [];
  for (const { file, entries: got, bad } of found) {
    if (bad) process.stderr.write(`[auto-capture] ${bad} unreadable line(s) dropped from ${basename(file)}\n`);
    entries.push(...got);
  }
  process.stderr.write(
    `[auto-capture] spool ${basename(CAPTURE_SPOOL)}; orphaned spools replayed: ${found.length} (${entries.length} entries)\n`
  );
  if (!capture.replay(entries)) {
    // Our own spool could not be written, so the claimed files are the only
    // durable copy. Leave them; they are re-claimed once this process is gone.
    process.stderr.write(`[auto-capture] keeping ${found.length} claimed spool(s): own spool write failed\n`);
    return;
  }
  for (const { file } of found) {
    try {
      unlinkSync(file);
    } catch (err) {
      process.stderr.write(`[auto-capture] could not remove replayed spool ${basename(file)}: ${err.message}\n`);
    }
  }
}

// Graceful shutdown — drain the buffer before exit
process.on("SIGTERM", async () => {
  await capture.drain();
  process.exit(0);
});
process.on("SIGINT", async () => {
  await capture.drain();
  process.exit(0);
});

// Diagnostic logging — capture WHY the bridge dies. Without these,
// silent exits leave no trace in Claude Desktop's MCP log.
process.on("uncaughtException", (err) => {
  process.stderr.write(`[mnemo-mcp] FATAL uncaughtException: ${err?.stack || err}\n`);
  process.exit(1);
});
process.on("unhandledRejection", (reason) => {
  process.stderr.write(`[mnemo-mcp] unhandledRejection: ${reason?.stack || reason}\n`);
});
process.on("exit", (code) => {
  process.stderr.write(`[mnemo-mcp] process exiting code=${code}\n`);
});
process.on("SIGHUP", () => {
  process.stderr.write(`[mnemo-mcp] SIGHUP received — exiting\n`);
  process.exit(0);
});
process.on("SIGPIPE", () => {
  process.stderr.write(`[mnemo-mcp] SIGPIPE received — exiting\n`);
  process.exit(0);
});
process.stdin.on("end", async () => {
  process.stderr.write(`[mnemo-mcp] stdin EOF — parent disconnected\n`);
  // Drain, then leave. A failed attempt arms a retry timer that would
  // otherwise keep an orphaned bridge alive after its parent quit; the spool
  // already holds anything unsent, so exiting loses nothing.
  await capture.drain();
  process.exit(0);
});

// ── MCP Server ─────────────────────────────────────────────────

// Version single-sourced from package.json — hardcoded copies here and in
// package.json drifted three ways (4.1.1 / 2.15.1 / 2.10.0) before this.
const BRIDGE_VERSION = JSON.parse(
  readFileSync(new URL("./package.json", import.meta.url), "utf8")
).version;

const server = new McpServer({
  name: "mnemo-cortex",
  version: BRIDGE_VERSION,
});

// v2.44.0: is this checkout the deployed commit? Checked once, after the
// client's initialize handshake; it never refuses or delays a tool call and
// never writes to stdout. Off unless a record file exists (deployed-head.js).
const deployedHead = createDeployedHead({
  serverDir: dirname(fileURLToPath(import.meta.url)),
  env: process.env,
  home: homedir(),
  stderr: process.stderr,
});
server.server.oninitialized = () => { deployedHead.start(); };

// ── Developer Dump (v2.9.0, Mnemo v4 Phase 1) ──────────────────
// Wraps every tool handler with JSONL capture when MNEMO_DUMP=on.
// Zero overhead when off. Monkey-patches server.registerTool so all
// existing and future tool registrations are covered with one diff.
// Output: ~/.mnemo-cortex/dumps/<agent_id>/<YYYY-MM-DD>.jsonl
const dump = new DumpWriter(AGENT_ID);
const harnessToolGate = createHarnessToolGate(process.env.HARNESS_ENABLED_TOOLS);
const latency = new LatencyWriter(AGENT_ID);
const _origRegisterTool = server.registerTool.bind(server);
server.registerTool = (name, schema, handler) =>
  harnessToolGate.register(
    _origRegisterTool,
    name,
    schema,
    dump.wrap(name, latency.wrap(name, notices.wrap(handler)))
  );

if (dump.enabled) {
  process.stderr.write(
    `[mnemo-mcp] Developer Dump ON — writing to ${dump.dir}/${AGENT_ID}/<date>.jsonl\n`
  );
}

// ── Tool: mnemo_recall ─────────────────────────────────────────
// Semantic recall within this agent's own memories.

server.registerTool(
  "mnemo_recall",
  {
    description: `Recall memories from Mnemo Cortex for the current agent (${AGENT_ID}). Returns semantically relevant chunks from past sessions. Each chunk may carry a structured stale_warning when it exceeds its category's decay threshold — verify with a tool call before acting on stale topology/current_state facts.`,
    inputSchema: {
    query: z
      .string()
      .max(10000)
      .describe("What to search for in memory"),
    max_results: z
      .number()
      .int()
      .min(1)
      .max(20)
      .optional()
      .describe("Maximum number of memories to return (default: 3)"),
    source: z
      .enum(["user", "tool", "inferred", "brain", "migrated"])
      .optional()
      .describe(
        "Restrict to one provenance source. Use 'user' or 'tool' for highest-confidence facts."
      ),
    category: z
      .enum([
        "topology", "current_state", "doctrine", "incident",
        "identity", "relationship", "decision", "idea", "session_log", "unknown",
      ])
      .optional()
      .describe("Restrict to a single category."),
    exclude_categories: z
      .array(z.string())
      .optional()
      .describe(
        "Categories to drop from results. Defaults to ['session_log']. Pass [] to include everything."
      ),
    exclude_stale: z
      .boolean()
      .optional()
      .describe("Drop topology records past 1.5x their warn threshold."),
    max_age_days: z
      .number()
      .int()
      .min(1)
      .optional()
      .describe("Hard upper bound on record age in days."),
    mode: z
      .enum(["focus", "explore", "recent"])
      .optional()
      .describe(
        "Recall lens. 'focus': best match wins. 'explore': the serendipity lens — " +
        "what does this remind the store of; prefers the adjacent similarity band, ignores recency, " +
        "favors rarely-recalled memories. 'recent': the boot lens — similarity only gates, " +
        "every on-topic memory is served newest first. Omitted: the server's persona decides " +
        "(strict/default -> focus, creative -> explore; business vs artist mode). " +
        "Use explore for brainstorming and idea recall; use recent for 'what was I doing'."
      ),
    expand: z
      .boolean()
      .optional()
      .describe(
        "Thesaurus Loop escalation — reword the query several ways and search each, fusing by " +
        "max relevance. Costs ~5x latency (one Flash call plus up to 4 extra retrieval passes) " +
        "and is NON-DETERMINISTIC, so the same query can return different memories. Use it " +
        "deliberately when a normal recall came back weak or off-topic; do not set it by default."
      ),
  },
    annotations: { "title": 'Recall Memories', "readOnlyHint": true, "idempotentHint": true, "openWorldHint": true },
  },
  async ({ query, max_results, source, category, exclude_categories, exclude_stale, max_age_days, mode, expand }) => {
    try {
      await ensureHealth();
      const requestBody = {
        prompt: query,
        agent_id: AGENT_ID,
        max_results: max_results || 3,
      };
      if (source !== undefined) requestBody.source = source;
      if (category !== undefined) requestBody.category = category;
      if (exclude_categories !== undefined) requestBody.exclude_categories = exclude_categories;
      if (exclude_stale !== undefined) requestBody.exclude_stale = exclude_stale;
      if (max_age_days !== undefined) requestBody.max_age_days = max_age_days;
      if (mode !== undefined) requestBody.mode = mode;
      if (expand !== undefined) requestBody.expand = expand;
      const data = await mnemoRequest("POST", "/context", requestBody);

      const chunks = data.chunks || [];
      captureCall(
        "mnemo_recall",
        `${chunks.length} memories about: ${query.slice(0, 80)}`
      );
      const text = formatChunks(chunks, false);
      const count = data.total_found || chunks.length;
      const body = count > 0 ? `Found ${count} memories:\n\n${text}` : text;

      return {
        content: [
          { type: "text", text: body + (nudgeCheck() || "") },
        ],
      };
    } catch (err) {
      return {
        content: [{ type: "text", text: `Recall error: ${err.message}` }],
        isError: true,
      };
    }
  }
);

// ── Tool: mnemo_search ─────────────────────────────────────────
// Cross-agent search. Gated by share mode.

server.registerTool(
  "mnemo_search",
  {
    description: "Search memories in Mnemo Cortex. By default, searches only your own memories. Use mnemo_share to enable cross-agent search for this session. Returns structured stale_warning on results past their category's warn threshold — verify before acting on stale topology facts.",
    inputSchema: {
    query: z
      .string()
      .max(10000)
      .describe("What to search for"),
    agent_id: z
      .string()
      .optional()
      .describe(
        "Filter to a specific agent (rocky, cc, opie). Only works when cross-agent sharing is enabled. Omit to search your own memories — every search names a tenant; the server returns silent zeros for agent-less queries (#1941)."
      ),
    max_results: z
      .number()
      .int()
      .min(1)
      .max(20)
      .optional()
      .describe("Maximum number of memories to return (default: 3)"),
    source: z
      .enum(["user", "tool", "inferred", "brain", "migrated"])
      .optional()
      .describe(
        "Restrict to one provenance source. Use 'user' or 'tool' for highest-confidence facts."
      ),
    category: z
      .enum([
        "topology", "current_state", "doctrine", "incident",
        "identity", "relationship", "decision", "idea", "session_log", "unknown",
      ])
      .optional()
      .describe("Restrict to a single category."),
    exclude_categories: z
      .array(z.string())
      .optional()
      .describe(
        "Categories to drop from results. Defaults to ['session_log']. Pass [] to include everything."
      ),
    exclude_stale: z
      .boolean()
      .optional()
      .describe("Drop topology records past 1.5x their warn threshold."),
    max_age_days: z
      .number()
      .int()
      .min(1)
      .optional()
      .describe("Hard upper bound on record age in days."),
  },
    annotations: { "title": 'Search Memories Across Agents', "readOnlyHint": true, "idempotentHint": true, "openWorldHint": true },
  },
  async ({ query, agent_id, max_results, source, category, exclude_categories, exclude_stale, max_age_days }) => {
    try {
      await ensureHealth();
      const body = {
        prompt: query,
        max_results: max_results || 3,
      };

      const scope = searchScope({
        shareActive: sessionShareActive,
        requestedAgent: agent_id,
        selfAgent: AGENT_ID,
      });
      body.agent_id = scope.agentId;
      if (source !== undefined) body.source = source;
      if (category !== undefined) body.category = category;
      if (exclude_categories !== undefined) body.exclude_categories = exclude_categories;
      if (exclude_stale !== undefined) body.exclude_stale = exclude_stale;
      if (max_age_days !== undefined) body.max_age_days = max_age_days;

      const data = await mnemoRequest("POST", "/context", body);
      const chunks = data.chunks || [];
      captureCall(
        "mnemo_search",
        `cross-agent (${scope.agentId}): ${query.slice(0, 80)} → ${chunks.length} results`
      );
      const text = formatChunks(chunks, sessionShareActive);
      const count = data.total_found || chunks.length;

      let prefix = "";
      if (!sessionShareActive) {
        prefix =
          "(Restricted to your own memories. Use mnemo_share to enable cross-agent search.)\n\n";
      } else if (scope.selfScopedFallback) {
        prefix =
          `(Share mode: unscoped search self-scoped to "${AGENT_ID}" — the server returns silent zeros for agent-less queries (#1941). Pass agent_id to search another agent.)\n\n`;
      }

      const out =
        count > 0 ? `${prefix}Found ${count} memories:\n\n${text}` : `${prefix}${text}`;

      return {
        content: [
          { type: "text", text: out + (nudgeCheck() || "") },
        ],
      };
    } catch (err) {
      return {
        content: [{ type: "text", text: `Search error: ${err.message}` }],
        isError: true,
      };
    }
  }
);

// ── Tool: mnemo_save ───────────────────────────────────────────
// Write a memory to Mnemo Cortex. Always writes to this agent's slot.

server.registerTool(
  "mnemo_save",
  {
    description: "Save a summary or key facts to Mnemo Cortex for future recall. Use at session end or when something important should be remembered. Optional v3 provenance fields (source, category, additional_tags) let you mark how the fact was learned and how it should decay — when omitted, a regex auto-suggester picks a category from the content.",
    inputSchema: {
    summary: z
      .string()
      .max(10000)
      .describe("Summary of what happened or what to remember"),
    key_facts: z
      .array(z.string().max(1000))
      .optional()
      .describe("List of key facts to store (one fact per item)"),
    session_id: z
      .string()
      .optional()
      .describe("Session identifier. Auto-generated if omitted."),
    source: z
      .enum(["user", "tool", "inferred", "brain", "migrated"])
      .optional()
      .describe(
        "Where this fact came from. Defaults to 'inferred'. Use 'user' when the user stated it directly, 'tool' for deterministic outputs, 'brain' when pulled from a brain file."
      ),
    category: z
      .enum([
        "topology", "current_state", "doctrine", "incident",
        "identity", "relationship", "decision", "idea", "session_log", "unknown",
      ])
      .optional()
      .describe(
        "Drives decay behavior. Omit to let the regex auto-suggester choose — the response will tell you what it picked so you can override on the next save."
      ),
    additional_tags: z
      .array(z.string().max(64))
      .optional()
      .describe("Free-form human-readable tags for search."),
    force: z.boolean().optional().describe(
      "Save despite reported near-duplicates; records near_dup_of links."
    ),
    supersedes: z.array(z.string().max(64)).optional().describe(
      "Save and demote these existing memory ids while preserving history."
    ),
  },
    annotations: { "title": 'Save Memory', "readOnlyHint": false, "destructiveHint": false, "idempotentHint": false, "openWorldHint": true },
  },
  async ({ summary, key_facts, session_id, source, category, additional_tags, force, supersedes }) => {
    captureCall("mnemo_save", summary.slice(0, 150));
    trackSave();
    try {
      await ensureHealth();
      const sid =
        session_id ||
        sessionId ||
        `${SESSION_PREFIX}-${localTimestamp()}`;

      const body = {
        session_id: sid,
        summary,
        key_facts: key_facts || [],
        projects_referenced: [],
        decisions_made: [],
        agent_id: AGENT_ID,
      };
      if (source !== undefined) body.source = source;
      if (category !== undefined) body.category = category;
      if (additional_tags !== undefined) body.additional_tags = additional_tags;
      if (force !== undefined) body.force = force;
      if (supersedes !== undefined) body.supersedes = supersedes;

      const data = await mnemoWriteback(body);

      if (data.status === "held") {
        const matches = (data.near_duplicates || []).map((m) =>
          `  - ${m.id}: cosine=${m.cosine} overlap=${m.overlap} age=${m.age_days ?? "?"}d\n` +
          `    shared: ${(m.shared_tokens || []).join(", ")}\n` +
          `    ${m.excerpt || ""}`
        );
        return {
          content: [{ type: "text", text:
            `Save HELD: Mnemo found ${matches.length} near-duplicate(s).\n` +
            matches.join("\n") +
            "\nReview the existing home, then repeat with force=true, supersedes=[id], or abandon." }],
        };
      }

      // Only the stored status says Saved (item 18a): paused, superseded and
      // any status this bridge does not know say NOT SAVED / NOT STORED.
      const verdict = writebackVerdict(data, { agent: AGENT_ID });
      if (!verdict.stored) {
        return {
          content: [{ type: "text", text: [
            verdict.line,
            `  session:   ${sid}`,
            `  agent:     ${AGENT_ID}`,
          ].join("\n") }],
          isError: verdict.isError,
        };
      }

      // Surface what the server actually stored so the agent can learn.
      const lines = [
        "Saved to Mnemo Cortex.",
        `  memory_id: ${verdict.id || "(none returned)"}`,
        `  session:   ${sid}`,
        `  agent:     ${AGENT_ID}`,
      ];
      if (data.source_used) lines.push(`  source:    ${data.source_used}`);
      if (data.category_used) lines.push(`  category:  ${data.category_used}`);
      if (data.category_suggested && data.category_match_keywords && data.category_match_keywords.length) {
        lines.push(
          `  (auto-suggested from keywords: ${data.category_match_keywords.join(", ")})`
        );
      }
      return {
        content: [{ type: "text", text: lines.join("\n") }],
      };
    } catch (err) {
      return {
        content: [{ type: "text", text: `Save error: ${err.message}` }],
        isError: true,
      };
    }
  }
);

// ── Tool: mnemo_save_trajectory ────────────────────────────────
// Capture a proven task recipe AFTER a task succeeds (v4.5).

server.registerTool(
  "mnemo_save_trajectory",
  {
    description:
      "Save a proven task recipe to Mnemo Cortex AFTER you complete a task well, so you (or another session) can recall the working approach before a similar task. Capture the ordered steps you actually took, the outcome, and an honest 1–5 self-rating. Use after a non-trivial task that went well (or instructively badly — a low rating still teaches).",
    inputSchema: {
      task_type: z
        .string()
        .min(1)
        .max(128)
        .describe("Category tag, e.g. shopify_fix, bus_debug, security_triage, file_migration"),
      task_description: z
        .string()
        .min(1)
        .max(10000)
        .describe("The goal — what you set out to do"),
      steps: z
        .array(
          z.object({
            action: z.string().describe("What you did at this step"),
            tool_used: z.string().optional().describe("Tool/command used, if any"),
            args: z.record(z.string(), z.any()).optional().describe("Arguments, if any"),
            result_summary: z.string().optional().describe("What the step produced"),
          })
        )
        .min(1)
        .describe("Ordered list of the steps you took"),
      outcome: z.string().min(1).max(10000).describe("The final result"),
      rating: z
        .number()
        .int()
        .min(1)
        .max(5)
        .describe("Honest self-assessment 1–5 (5 = clean success)"),
      token_cost: z.number().int().min(0).optional(),
      model: z.string().optional(),
      duration_seconds: z.number().int().min(0).optional(),
    },
    annotations: { title: "Save Trajectory", readOnlyHint: false, destructiveHint: false, idempotentHint: false, openWorldHint: true },
  },
  async ({ task_type, task_description, steps, outcome, rating, token_cost, model, duration_seconds }) => {
    captureCall("mnemo_save_trajectory", `${task_type}: ${task_description.slice(0, 100)}`);
    try {
      await ensureHealth();
      const body = {
        agent_id: AGENT_ID,
        task_type,
        task_description,
        steps: steps.map((s) => ({
          action: s.action,
          tool_used: s.tool_used,
          args: s.args,
          result_summary: s.result_summary || "",
        })),
        outcome,
        rating,
      };
      if (token_cost !== undefined) body.token_cost = token_cost;
      if (model !== undefined) body.model = model;
      if (duration_seconds !== undefined) body.duration_seconds = duration_seconds;

      const data = await mnemoRequest("POST", "/trajectory/save", body);
      const verdict = writebackVerdict(data, { route: "trajectory", agent: AGENT_ID });
      if (!verdict.stored) {
        return {
          content: [{ type: "text", text: `Trajectory ${verdict.line}\n  task_type:     ${task_type}\n  agent:         ${AGENT_ID}` }],
          isError: verdict.isError,
        };
      }
      const lines = [
        "Trajectory saved to Mnemo Cortex.",
        `  trajectory_id: ${verdict.id || "(none returned)"}`,
        `  task_type:     ${task_type}`,
        `  rating:        ${rating}/5`,
        `  agent:         ${AGENT_ID}`,
      ];
      if (typeof data.total_for_agent === "number") {
        lines.push(`  (${data.total_for_agent} trajectories now stored for ${AGENT_ID})`);
      }
      return { content: [{ type: "text", text: lines.join("\n") }] };
    } catch (err) {
      return {
        content: [{ type: "text", text: `Save trajectory error: ${err.message}` }],
        isError: true,
      };
    }
  }
);

// ── Tool: mnemo_recall_trajectory ──────────────────────────────
// Recall proven task recipes BEFORE a similar task (v4.5).

server.registerTool(
  "mnemo_recall_trajectory",
  {
    description: `Recall proven task recipes for the current agent (${AGENT_ID}) BEFORE starting a task. Returns past trajectories ranked by semantic similarity, then rating, then recency — each with its full step sequence (the proven recipe). Call this when you're about to do something you may have done before.`,
    inputSchema: {
      query: z
        .string()
        .min(1)
        .max(10000)
        .describe("Describe what you're about to do"),
      task_type: z.string().optional().describe("Filter by category tag"),
      min_rating: z
        .number()
        .int()
        .min(1)
        .max(5)
        .optional()
        .describe("Quality threshold, default 3 (excludes ratings below this)"),
      max_results: z.number().int().min(1).max(20).optional().describe("Default 3"),
    },
    annotations: { title: "Recall Trajectory", readOnlyHint: true, idempotentHint: true, openWorldHint: true },
  },
  async ({ query, task_type, min_rating, max_results }) => {
    try {
      await ensureHealth();
      const body = { query, agent_id: AGENT_ID };
      if (task_type !== undefined) body.task_type = task_type;
      if (min_rating !== undefined) body.min_rating = min_rating;
      if (max_results !== undefined) body.max_results = max_results;

      const data = await mnemoRequest("POST", "/trajectory/recall", body);
      const trajs = data.trajectories || [];
      captureCall("mnemo_recall_trajectory", `${trajs.length} recipes for: ${query.slice(0, 80)}`);
      if (trajs.length === 0) {
        return {
          content: [
            { type: "text", text: "No matching trajectories found. (Nothing saved yet, or none above the rating threshold.)" },
          ],
        };
      }
      const text = trajs.map(formatTrajectory).join("\n\n---\n\n");
      return {
        content: [{ type: "text", text: `Found ${trajs.length} trajectory recipe(s):\n\n${text}` }],
      };
    } catch (err) {
      return {
        content: [{ type: "text", text: `Recall trajectory error: ${err.message}` }],
        isError: true,
      };
    }
  }
);

// ── Tool: mnemo_transcript ─────────────────────────────────────
// Read the transcript archive tier (Mnemo 4.25): full client session
// transcripts, redacted, FTS-searchable, never embedded — recall only ever
// sees one pointer memory per session, and this tool opens the door.

server.registerTool(
  "mnemo_transcript",
  {
    description: `Search or read the FULL archived session transcripts for the current agent (${AGENT_ID}) — every user turn, assistant turn, thinking block, tool call and tool output, secret-redacted. mnemo_recall finds a session's one pointer memory ("Full transcript archived: ..."); this tool reads what it points to. action=search: keyword (FTS) search over every turn, or with no q the newest sessions. action=get: format=manifest (what the session is), turns (paged by seq with from/to; replies are budgeted and name the next from), or raw (the redacted JSONL, cut to the reply budget).`,
    inputSchema: {
      action: z.enum(["search", "get"]).describe("search = find turns or list sessions; get = read one session"),
      q: z.string().max(1000).optional().describe("search: keywords (all must match). Omit to list the newest sessions."),
      limit: z.number().int().min(1).max(200).optional().describe("search: max results, default 20"),
      session_id: z.string().optional().describe("get: the transcript's session id (a UUID, or <uuid>_agent-<id> for a subagent)"),
      format: z.enum(["manifest", "turns", "raw"]).optional().describe("get: default manifest"),
      from: z.number().int().min(0).optional().describe("get turns: first seq, default 0"),
      to: z.number().int().min(0).optional().describe("get turns: last seq (inclusive); default a 50-turn page"),
    },
    annotations: { title: "Transcript Archive", readOnlyHint: true, idempotentHint: true, openWorldHint: true },
  },
  async ({ action, q, limit, session_id, format, from, to }) => {
    try {
      await ensureHealth();
      if (action === "search") {
        const data = await mnemoRequest("GET", searchPath(AGENT_ID, q, limit));
        captureCall("mnemo_transcript", `search ${q ? q.slice(0, 80) : "(list)"}`);
        return { content: [{ type: "text", text: formatSearch(data) }] };
      }
      if (!session_id || !SESSION_KEY_RE.test(session_id)) {
        return {
          content: [{ type: "text", text: "get needs session_id: a UUID, or <uuid>_agent-<id> for a subagent transcript." }],
          isError: true,
        };
      }
      const fmt = format || "manifest";
      captureCall("mnemo_transcript", `get ${session_id} ${fmt}`);
      if (fmt === "raw") {
        const raw = await mnemoRequestText(getPath(AGENT_ID, session_id, "raw"));
        const cut = raw.length > REPLY_BUDGET;
        const text = cut
          ? `${raw.slice(0, REPLY_BUDGET)}\n[raw cut at ${REPLY_BUDGET} of ${raw.length} chars; use format=turns with from/to to page]`
          : raw;
        return { content: [{ type: "text", text }] };
      }
      const data = await mnemoRequest("GET", getPath(AGENT_ID, session_id, fmt, from, to));
      if (fmt === "manifest") {
        return { content: [{ type: "text", text: formatManifest(data) }] };
      }
      const { text } = formatTurns({ ...data, session_id });
      return { content: [{ type: "text", text }] };
    } catch (err) {
      return {
        content: [{ type: "text", text: `Transcript error: ${err.message}` }],
        isError: true,
      };
    }
  }
);

// ── Tool: mnemo_transcript_push ────────────────────────────────
// The seat's transcript FILE cannot leave a Cowork seat (the classifier
// refuses the copy) and a cloud container has none; the turns as TEXT can.
// One chat = one append-only <uuid>.jsonl in the import folder (the
// shipper's and mirror's contract), uploaded right away; the hourly shipper
// is the retry when the upload fails. transcript-push.js has the why.

server.registerTool(
  "mnemo_transcript_push",
  {
    description: `Archive this chat's turns to the Mnemo transcript tier WITHOUT a file export: pass the conversation as text and the bridge writes and uploads the transcript itself. Use it at every checkpoint / topic change, from any seat — it works where the Cowork transcript copy is denied or there is no file. Send the turns since your last push (a re-sent tail is skipped). Verbatim beats paraphrase. One archive per chat for ${AGENT_ID}: the first push prints the chat handle — pass it back as chat_id on every later push of the same chat, because one Desktop can run several chats through this one bridge. The archived session id is readable with mnemo_transcript get.`,
    inputSchema: {
      turns: z.array(z.object({
        role: z.enum(["user", "assistant"]),
        text: z.string().min(1).max(100_000),
      })).min(1).max(500).describe("The turns in order: role = who spoke, text = what they said, verbatim where you can."),
      title: z.string().max(200).optional().describe("A short chat title; stored once, on the first push of a chat."),
      fidelity: z.enum(["verbatim", "reconstructed"]).optional().describe("verbatim = copied as said; reconstructed = re-typed from a compacted or summarized context. Default reconstructed. Stamped on every turn of this push; split a mixed batch into two pushes."),
      chat_id: z.string().regex(/^[A-Za-z0-9_.:-]{1,128}$/).optional().describe("This chat's handle: the one your first push printed, or the chat's own id if you know it. Same handle = same archive. Default: this bridge session's id."),
    },
    annotations: { title: "Push Transcript", readOnlyHint: false, destructiveHint: false, idempotentHint: true, openWorldHint: true },
  },
  async ({ turns, title, chat_id, fidelity }) => {
    // No agent_startup this process → mint the session id here, as the
    // checkpoint does. The archive key is always DERIVED from the handle:
    // a chat's own client uuid as a handle still gets its own push file,
    // never the client export's name (reviewer, 2.37.0).
    if (!sessionId) sessionId = `${SESSION_PREFIX}-${localTimestamp()}`;
    const handle = chat_id || sessionId;
    const uuid = pushSessionId(AGENT_ID, handle);
    const file = join(TRANSCRIPT_DIRS[0], `${uuid}.jsonl`);
    let result;
    try {
      result = appendPush({ file, turns, title, sessionUuid: uuid, version: `mnemo-transcript-push/${BRIDGE_VERSION}`, agentId: AGENT_ID, fidelity: fidelity || "reconstructed" });
    } catch (err) {
      return {
        content: [{ type: "text", text: `Transcript push FAILED before anything was written: ${err.message} (${file})` }],
        isError: true,
      };
    }
    captureCall("mnemo_transcript_push", `${result.appended} turns → ${uuid}`);
    if (transcriptWatch) transcriptWatch.scan(true);   // the file IS a landing
    const head = result.appended === 0
      ? `Nothing new: all ${result.skipped} turns were already archived (${result.total} on file).`
      : `Appended ${result.appended} ${fidelity || "reconstructed"} turns (${result.skipped} already archived; ${result.total} on file).`;
    let tail;
    try {
      const up = await mnemoUploadTranscript(uuid, readFileSync(file));
      tail = up.status === "paused"
        ? "Upload: capture is PAUSED on the server. The file is saved; the hourly shipper sends it after the pause."
        : `Upload: ${up.status}.`;
    } catch (err) {
      tail = `Upload FAILED: ${err.message}. The file is saved; the hourly shipper retries it.`;
    }
    return {
      content: [{ type: "text", text: `${head}\nChat handle: ${handle} — pass chat_id=${handle} on every later push of this chat.\nArchived as session ${uuid} (mnemo_transcript get session_id=${uuid}).\nFile: ${file}\n${tail}` }],
      isError: tail.startsWith("Upload FAILED"),
    };
  }
);

// ── Tool: mnemo_share ──────────────────────────────────────────
// Toggle cross-agent memory sharing for this session.

server.registerTool(
  "mnemo_share",
  {
    description: "Toggle cross-agent memory sharing for this session. When on, mnemo_search can read another agent's memories by passing agent_id; without agent_id, search stays scoped to you. When off, search is limited to this agent only.",
    annotations: { "title": 'Toggle Cross-Agent Sharing', "readOnlyHint": false, "idempotentHint": false },
  },
  async () => {
    if (shareMode === "never") {
      return {
        content: [
          {
            type: "text",
            text: "Cross-agent sharing is disabled for this agent. This cannot be overridden.",
          },
        ],
      };
    }
    if (shareMode === "always") {
      return {
        content: [
          {
            type: "text",
            text: "Cross-agent sharing is always on for this agent. Toggle not needed.",
          },
        ],
      };
    }
    sessionShareActive = !sessionShareActive;
    return {
      content: [
        {
          type: "text",
          text: `Cross-agent sharing is now ${sessionShareActive ? "ON" : "OFF"} for this session.`,
        },
      ],
    };
  }
);

// ── Brain-lane + session tools (conditional) ──────────────────
// Only register if BRAIN_DIR exists. New users without a brain
// checkout get a clean memory bridge. Sparks operators get the
// full kit automatically.

if (BRAIN_AVAILABLE) {

// ── Shared startup helper ──────────────────────────────────────
// Used by both agent_startup (neutral, agent-aware) and the legacy
// opie_startup alias. The two tools differ only in (1) which lane
// filename to load and (2) the identity-header text prepended to
// the response. Everything else — git pull, cross-agent docs,
// Mnemo context, dream brief, session writeback — is identical
// and agent-agnostic.

// Brain files (esp. the session lane + active.md) grow unbounded over time —
// CC's lane hit ~572 KB / 4,656 lines, which blew past the MCP tool-result cap
// and made agent_startup unreadable (audit finding 3.3). v2.16.0: each boot
// section now carries its own byte budget (see boot-budget.js) so the TOTAL
// boot block stays under ~45KB and lands inline. Files are newest-first /
// priority-first, so the top slice is the right slice.
const STARTUP_FILE_CAP = 40_000; // fallback for files without a named budget
// Append this boot's cut record to ~/.mnemo-cortex/boot-cuts.jsonl.
//
// The manifest tells the agent reading THIS boot what it is missing. The log
// is what makes "did it get worse since last time" answerable at all — the
// failure behind S137 was never a missing size ceiling, it was that nobody
// was watching the slope. A row is written on every boot, including clean
// ones: a file that only gets rows when something is wrong cannot be
// distinguished from a logger that has stopped working.
function recordBootCuts(agentId, cuts) {
  try {
    const dir = MNEMO_STATE_DIR;
    mkdirSync(dir, { recursive: true });
    appendFileSync(
      join(dir, "boot-cuts.jsonl"),
      JSON.stringify({
        ts: new Date().toISOString(),
        agent_id: agentId,
        total_dropped: cuts.reduce((n, c) => n + c.dropped, 0),
        sections: cuts.map(({ section, actual, delivered, dropped, dropped_identifiers }) => ({
          section,
          actual,
          delivered,
          dropped,
          dropped_identifiers: dropped_identifiers || [],
        })),
      }) + "\n"
    );
  } catch (e) {
    // Never fail a boot over telemetry — but never swallow it either, or
    // this becomes the exact defect it exists to catch.
    process.stderr.write(`[mnemo-mcp] boot-cut log FAILED: ${e.message}\n`);
  }
}

async function readBrainCapped(path, cap = STARTUP_FILE_CAP, label) {
  const content = await readFile(path, "utf-8");
  // The FULL file is what this session has now seen (write-guard compares
  // against the full disk copy, never the capped head).
  recordSeen(basename(path), content);
  return capSection(
    content,
    cap,
    `newest-first lanes → most-recent kept; active.md → highest-priority kept; ` +
      `use read_brain_file for the full file`,
    label || path.split("/").pop()
  );
}

async function _runStartup({ effectiveAgentId, sessionPrefix, identityHeader, laneCandidates }) {
  beginBootAudit();
  // Waits at most 3 s, counted from here, so it overlaps the brain pull.
  const deployedHeadBoot = deployedHead.forBoot();
  sessionStartTime = new Date().toISOString();
  sessionId = `${sessionPrefix}-${localTimestamp()}`;
  toolCallCount = 0;
  sessionToolCalls = 0;
  // One bridge process serves many Desktop chats: the transcript watch must
  // not carry a landing, a count or a denial from the previous chat.
  if (transcriptWatch) transcriptWatch.reset();
  // The capture buffer is deliberately NOT cleared: unsent entries are unsent
  // whichever session captured them.
  checkpointIds = [];
  replayOrphanSpools();

  // Pull the brain repo so we read the freshest cross-agent state,
  // not whatever was last on disk. Best-effort — if pull fails (no
  // network, dirty tree, etc.) we keep going with local files.
  // The brain dir is often a SUBDIR of its repo — sparks-brain/brain, or
  // the mnemo-plan default ~/mnemo-plan/brain — where .git lives at the repo
  // root, not inside BRAIN_DIR. Looking for join(BRAIN_DIR, ".git") missed
  // that and silently skipped the pull. Detect the work tree the way git
  // itself does (walking up the tree); git pull then runs fine from the
  // subdir (it's a repo-level op regardless of cwd).
  let pullStatus = "skipped (not a git repo)";
  let insideWorkTree = false;
  try {
    insideWorkTree =
      execSync("git rev-parse --is-inside-work-tree", {
        cwd: BRAIN_DIR,
        encoding: "utf-8",
        stdio: ["ignore", "pipe", "ignore"],
      }).trim() === "true";
  } catch {
    // Not a git repo (or git unavailable) — keep the "skipped" status.
  }
  if (insideWorkTree) {
    try {
      const out = execSync("git pull --ff-only", {
        cwd: BRAIN_DIR,
        encoding: "utf-8",
        stdio: ["ignore", "pipe", "pipe"],
      }).trim();
      pullStatus = out.split("\n")[0] || "OK";
      lastPullAt = new Date().toISOString();
    } catch (e) {
      pullStatus = `FAILED (${e.message.split("\n")[0]})`;
    }
  }

  try {
    const parts = [];

    // Try lane filenames in order; first one that exists wins.
    let laneLoaded = null;
    for (const candidate of laneCandidates) {
      try {
        const brain = await readBrainCapped(
          join(BRAIN_DIR, candidate),
          STARTUP_BUDGETS.lane,
          `${candidate} (your lane)`
        );
        parts.push(`# YOUR BRAIN LANE (${candidate})\n\n` + brain);
        laneLoaded = candidate;
        break;
      } catch {
        // try next candidate
      }
    }
    if (!laneLoaded) {
      parts.push(
        `# BRAIN LANE NOT FOUND\n` +
        `No lane file found for agent_id "${effectiveAgentId}". ` +
        `Looked for: ${laneCandidates.join(", ")} in ${BRAIN_DIR}.\n` +
        `Create one via write_brain_file when ready.`
      );
    }

    // Optional reply-chain inbox surface. Cody's standing startup already calls
    // this tool first, so wiring bus state here makes backlog visibility
    // mechanical without relying on a host-specific prompt hook. A configured
    // dispatcher failure is a visible UNKNOWN, never silent absence.
    const busSummary = await fetchUnrepliedBusSummary({
      dispatcher: DISCOBUS_DISPATCHER,
      agent: DISCOBUS_AGENT,
    });
    if (busSummary) {
      parts.unshift(
        capSection(
          busSummary,
          STARTUP_BUDGETS.bus,
          'call disco-bus inbox(filter="unreplied") for the full reply-chain backlog',
          "unreplied bus inbox"
        )
      );
    }

    // v2.15.x: lane-freshness report, EVERY boot (Guy, 2026-07-05). The
    // Lane Protocol's "update your own lane file" step lived only in tool
    // descriptions and was skipped by every agent except cc (opie.md found
    // 43 days stale). The boot block now leads with the lane's git age —
    // a gentle line when current, a warning banner once the last session
    // is missing from it.
    if (laneLoaded && insideWorkTree) {
      try {
        const ct = execFileSync("git", ["log", "-1", "--format=%ct", "--", laneLoaded], {
          cwd: BRAIN_DIR,
          encoding: "utf-8",
          stdio: ["ignore", "pipe", "ignore"],
        }).trim();
        if (ct) {
          const ageDays = (Date.now() / 1000 - Number(ct)) / 86400;
          // Local date, like the boot's "Today" line: a UTC date reads as
          // "tomorrow" on an evening commit west of Greenwich.
          const when = localDateOnly(new Date(Number(ct) * 1000));
          const rounded = Math.round(ageDays);
          if (ageDays > LANE_BEHIND_DAYS) {
            parts.unshift(
              `# ⚠️ YOUR LANE FILE IS BEHIND\n\n` +
              `${laneLoaded} last commit: ${when} (${rounded} day${rounded === 1 ? "" : "s"} ago). ` +
              `The sessions since then are MISSING from your lane, and the other agents are ` +
              `coordinating off that old reality. Before this session ends: update it ` +
              `(write_brain_file — date bump + what changed since) and call session_end to commit.`
            );
          } else {
            parts.unshift(
              `# LANE FRESHNESS\n\n` +
              `${laneLoaded} last commit: ${when} — current. Keep the streak: update your ` +
              `lane at the end of THIS session too (write_brain_file + session_end). ` +
              `Every agent, every session.`
            );
          }
        }
      } catch {
        // a failed git log is never worth breaking a boot
      }
    }

    // CLAUDE.md is the cross-agent operating doc — Lane Protocol
    // applied to this brain. Loaded BEFORE active/people/doctrines so
    // its session ritual frames everything else.
    for (const file of ["CLAUDE.md", "active.md", "people.md", "doctrines.md"]) {
      try {
        const content = await readBrainCapped(join(BRAIN_DIR, file), STARTUP_BUDGETS[file], file);
        parts.push(`# ${file.toUpperCase()}\n\n` + content);
      } catch {
        // skip if missing
      }
    }

    // SIMILARITY MATCHES: CUT 2026-08-14 (Guy's ruling, executed 08-15 by CC).
    // It fetched three semantic matches on a fixed boot phrase and pasted them
    // into every boot. Removed outright and replaced with NOTHING — Opie's
    // close-written-query counter-proposal was RETRACTED (#2517), so this is a
    // full removal, not a substitution.
    //
    // Why it had to go: the phrase was Guy's stopgap from when Mnemo was the
    // only continuity mechanism. The dated KICKSTART block now does that job,
    // and does it better — authored beats retrieved. Meanwhile this section had
    // become the single largest consumer of the boot budget and was itself
    // being truncated to fit: CC's boot on 2026-08-14 withheld 1,946 chars,
    // 49% of the section, and spent the withheld-characters alarm on it.
    // A retrieved guess was crowding out authored state and setting off the
    // alarm meant for real loss.
    //
    // The MNEMO ERROR branch went with it. That is not a silenced check — the
    // error only existed to report the failure of THIS fetch. No other boot
    // signal is lost, and every other Mnemo call still fails loudly on its own.
    //
    // Do not reinstate a "smaller" version. The ruling is removal.

    try {
      // v2.14.0: dreams are written on the Cortex host, which is not
      // necessarily this machine — ask the server first, keep the local
      // DREAM_DIR read as an offline fallback. 48h freshness gate on both.
      let brief = null;
      try {
        const d = await mnemoRequest("GET", "/dream/latest");
        if (d && (d.boot_content || d.content) && d.age_hours < 48) {
          // Prefer the dreamer-composed boot artifact: whole sections in
          // priority order ending in a named DROPPED: line, sized in the
          // same UTF-16 units capSection cuts in. content stays the full
          // brief; capSection below is the backstop for either shape.
          brief = { ageH: Math.round(d.age_hours), content: d.boot_content || d.content };
        }
      } catch {
        // server predates /dream/latest or is unreachable — try local disk
      }
      if (!brief) {
        // Anchor "latest" on full briefs only, then prefer the -boot sibling
        // ("-boot" sorts before ".md", so unfiltered ordering would break).
        const dreamFiles = (await readdir(DREAM_DIR))
          .filter((f) => f.endsWith(".md") && !f.endsWith("-boot.md"))
          .sort()
          .reverse();
        if (dreamFiles.length > 0) {
          const bootSibling = join(DREAM_DIR, dreamFiles[0].replace(/\.md$/, "-boot.md"));
          const latestDream = join(DREAM_DIR, dreamFiles[0]);
          const st = await stat(latestDream);
          const dreamAge = (Date.now() - st.mtimeMs) / 3600000;
          if (dreamAge < 48) {
            let text;
            try {
              text = await readFile(bootSibling, "utf-8");
            } catch {
              text = await readFile(latestDream, "utf-8");
            }
            brief = { ageH: Math.round(dreamAge), content: text };
          }
        }
      }
      if (brief) {
        parts.push(
          `# DREAM BRIEF (cross-agent overnight synthesis, ${brief.ageH}h ago)\n\n` +
            capSection(
              brief.content,
              STARTUP_BUDGETS.dream,
              "full brief via GET /dream/latest on the Cortex host",
              "dream brief"
            )
        );
      }
    } catch {
      // dreams are supplementary
    }

    try {
      await mnemoWriteback({
        session_id: sessionId,
        summary: `${effectiveAgentId} session started at ${sessionStartTime}. Brain lane loaded${laneLoaded ? ` (${laneLoaded})` : ""}.`,
        key_facts: ["session_start"],
        projects_referenced: [],
        decisions_made: [],
        agent_id: effectiveAgentId,
        // Mnemo v3 — deterministic startup marker, not agent inference.
        source: "tool",
        category: "session_log",
        additional_tags: ["session_start"],
      });
    } catch {
      // session-start marker is best-effort
    }

    const hasClaudeMd = existsSync(join(BRAIN_DIR, "CLAUDE.md"));
    const dh = bootLines(await deployedHeadBoot);
    const header = dh.top + identityHeader({ pullStatus, laneLoaded, sessionId, hasClaudeMd, deployedHeadLine: dh.bullet });

    // Guy's rule (2026-07-30): nothing gets cut silently — he is notified
    // BEFORE any more is. The manifest leads the block so it cannot itself
    // be truncated, and is written to a log so growth is diffable across
    // boots rather than re-observed from scratch every session.
    const manifest = formatCutManifest();
    recordBootCuts(effectiveAgentId, getBootCuts());

    // Per-section withholding is POLICY; the ceiling is CAPACITY, and the
    // manifest above only ever reported the first. Opie's 2026-08-11 boot
    // (#2355) showed why that matters: his lane truncated because opie.md is
    // 33,984 on disk against a 12,500 section cap — it would have truncated
    // identically whether a BOOT_TARGET change had landed or silently not.
    // A manifest that reads the same under both outcomes is not a check.
    // So the producer states the one number only it can know: how many units
    // it actually handed the host. Fixed-point because the line reports a
    // length it is itself part of — converges in two passes, and if it ever
    // does not, it says >= rather than asserting a figure it did not verify.
    let measure = "";
    let text = "";
    for (let pass = 0; pass < 4; pass++) {
      text = header + manifest + measure + "\n\n---\n\n" + parts.join("\n\n---\n\n");
      const next =
        `\n\n📏 **BOOT PAYLOAD: ${text.length.toLocaleString()} units delivered ` +
        `against BOOT_TARGET ${BOOT_TARGET.toLocaleString()}** — this figure is ` +
        `the producer's, counted after assembly, and it includes this line. It ` +
        `says what the host was HANDED; it cannot say what the host accepted.`;
      if (next === measure) break;
      measure = next;
    }
    if (!text.includes(`${text.length.toLocaleString()} units delivered`)) {
      measure = measure.replace("BOOT PAYLOAD: ", "BOOT PAYLOAD: >= ");
      text = header + manifest + measure + "\n\n---\n\n" + parts.join("\n\n---\n\n");
    }

    return { content: [{ type: "text", text }] };
  } catch (err) {
    return {
      content: [{ type: "text", text: `Startup error: ${err.message}` }],
      isError: true,
    };
  }
}

// ── Tool: agent_startup ────────────────────────────────────────
// Neutral session-boot tool. Loads the lane file matching
// MNEMO_AGENT_ID (or its `-session.md` variant), the shared docs
// the brain has, and the latest dream brief. Returns an
// agent-neutral header + content. Identity stays in the agent's
// system prompt (SOUL.md / instruction); this tool just provides
// continuity. Works for any agent.

server.registerTool(
  "agent_startup",
  {
    description: "CALL THIS FIRST in every new conversation. Loads your brain lane (named after your MNEMO_AGENT_ID env, e.g. <agent>.md or <agent>-session.md, or the file MNEMO_LANE names), the shared docs the brain has (CLAUDE.md, active.md, people.md, doctrines.md), and the latest dream brief. It does not search your memories: use mnemo_recall or mnemo_search for that. Returns an agent-neutral session-boot block — your identity comes from your system prompt, this gives you continuity.",
    annotations: { "title": 'Agent session boot', "readOnlyHint": false, "idempotentHint": false, "openWorldHint": true },
  },
  () => _runStartup({
    effectiveAgentId: AGENT_ID,
    sessionPrefix: SESSION_PREFIX,
    laneCandidates: LANE_CANDIDATES,
    identityHeader: ({ pullStatus, laneLoaded, sessionId, hasClaudeMd, deployedHeadLine }) =>
      `# AGENT BOOT — ${AGENT_ID}

This is your session boot from the Mnemo MCP bridge. Your **lane file** below is your continuity; your **system prompt** establishes who you are and how you work. ${hasClaudeMd ? "Lane Protocol applies if your brain follows it (read CLAUDE.md below for the six-step session ritual)." : "This brain has no CLAUDE.md, so there is no shared session ritual to read."}

- **Brain pull:** ${pullStatus}
- **Lane file loaded:** ${laneLoaded || "(none — see warning below)"}
- **Session ID:** ${sessionId}
- **Auto-capture:** ACTIVE — every ${BUFFER_FLUSH_SIZE} tool calls or 2 min idle, summary flushes to Mnemo. Reminder after ${SAVE_REMINDER_THRESHOLD} calls without a manual save.
${transcriptBootLine}${deployedHeadLine}- **Today:** ${new Date().toLocaleDateString("en-US", { weekday: "long", year: "numeric", month: "long", day: "numeric" })}

**Save protocol:** call \`mnemo_save\` after major decisions, specs, or deliverables. Call \`session_end\` before wrapping up — it flushes auto-capture, saves a summary, and commits your brain lane. Auto-capture is the safety net; manual saves are the high-signal memory.

`,
  })
);

// ── Tool: opie_startup (DEPRECATED — kept as alias for back-compat) ──
// Original Opie-specific boot tool. New installs should use
// agent_startup (which respects MNEMO_AGENT_ID). This alias forces
// agent_id="opie" and loads opie.md regardless of env, preserving
// existing Opie installs' behavior bit-for-bit. Will be removed in a
// future version once existing Opie configs migrate.

server.registerTool(
  "opie_startup",
  {
    description: "DEPRECATED — use `agent_startup` instead. Legacy alias that loads opie.md as the lane and forces agent_id=opie regardless of MNEMO_AGENT_ID. Kept for back-compat with existing Opie / Claude Desktop installs. Identity lives in opie.md, not in this tool.",
    annotations: { "title": 'Opie startup (deprecated alias)', "readOnlyHint": false, "idempotentHint": false, "openWorldHint": true },
  },
  () => _runStartup({
    effectiveAgentId: "opie",
    sessionPrefix: "opie",
    laneCandidates: ["opie.md"],
    identityHeader: ({ pullStatus, laneLoaded, sessionId, hasClaudeMd, deployedHeadLine }) =>
      `# OPIE STARTUP (deprecated alias — call \`agent_startup\` instead going forward)

This call loaded the **opie.md** lane and forced agent_id="opie" for back-compat.
Your identity, role, and operating instructions live in opie.md (above) — that's your brain lane,
not the bridge. If you don't have an opie.md, write one with \`write_brain_file\`.

Brain pull: ${pullStatus}.
Lane file: ${laneLoaded ? "loaded above" : "missing — create opie.md to define this agent's role"}.
${deployedHeadLine}Today: ${new Date().toLocaleDateString("en-US", { weekday: "long", year: "numeric", month: "long", day: "numeric" })}

# SESSION MEMORY
**Auto-capture is ACTIVE.** Every ${BUFFER_FLUSH_SIZE} tool calls (or after 2 minutes idle), a summary
flushes to Mnemo Cortex. The nudge system also reminds you after ${SAVE_REMINDER_THRESHOLD} calls
without a manual save.
Session ID: ${sessionId}

Call \`mnemo_save\` for important decisions, specs, and deliverables — auto-capture records
*what* you used; manual saves record *why* you decided.
Call \`session_end\` before wrapping — flushes auto-capture, persists the summary, commits the brain.

# LANE PROTOCOL

The brain follows the **Lane Protocol** — a six-step session ritual. ${hasClaudeMd ? "See CLAUDE.md (loaded below) for the full convention." : "This brain has no CLAUDE.md; the steps below are the default."} Brain pull above: ${pullStatus}.

This call handled steps 1–2 (pull + load your lane + shared docs). Continue:

3. **Read task-specific files** as needed via \`read_brain_file\`.
4. **Work normally.**
5. **Write back what changed** — mark done tasks in shared docs, update your own lane file last.
6. **\`session_end\`** — flushes auto-capture, saves the summary, commits the brain.

Per Lane Protocol: write only to your own lane file (opie.md). Read shared docs and other agents'
lanes; don't write them.
`,
  })
);

// v2.38.0: when THIS process last fast-forwarded BRAIN_DIR (agent_startup,
// write_brain_file's sync, or read_brain_file(pull=true)). Stamped onto every
// brain read so a stale clone names itself (snag-bridge-brain-read-stale-clone-2026-10-20).
let lastPullAt = null;
const noteSync = (sync) => {
  if (!sync.startsWith("pull --ff-only FAILED") && sync !== "not a git repo") lastPullAt = new Date().toISOString();
  return sync;
};

// ── Tool: read_brain_file ──────────────────────────────────────

server.registerTool(
  "read_brain_file",
  {
    description: "Read a file from the brain directory ($BRAIN_DIR). Use this to check brain lanes, reference docs, or any .md file in the brain. The last line is a stamp naming the clone (host), its commit, and when this bridge last pulled it — only agent_startup pulls by default, so pass pull=true when another agent just pushed.",
    inputSchema: {
    filename: z
      .string()
      .describe("Filename to read, e.g. 'my-agent.md', 'active.md'"),
    pull: z
      .boolean()
      .optional()
      .describe("Fast-forward pull the brain repo before reading. Use when another agent just pushed and you need their text, not this clone's boot-time copy."),
  },
    annotations: { "title": 'Read Brain File', "readOnlyHint": true, "idempotentHint": true },
  },
  async ({ filename, pull }) => {
    captureCall("read_brain_file", `read ${filename}${pull ? " (pull)" : ""}`);
    try {
      const safe = filename.replace(/[^a-zA-Z0-9._-]/g, "");
      const sync = pull ? noteSync(fastForwardBrain(BRAIN_DIR)) : null;
      const content = await readFile(join(BRAIN_DIR, safe), "utf-8");
      recordSeen(safe, content);
      const stamp = brainStamp(BRAIN_DIR, hostname(), lastPullAt) + (sync ? ` (pull: ${sync})` : "");
      return {
        content: [{ type: "text", text: content + "\n\n" + stamp + (nudgeCheck() || "") }],
      };
    } catch (err) {
      return {
        content: [
          { type: "text", text: `Error reading ${filename}: ${err.message}` },
        ],
        isError: true,
      };
    }
  }
);

// ── Tool: list_brain_files ─────────────────────────────────────

server.registerTool(
  "list_brain_files",
  {
    description: "List all files in the brain directory ($BRAIN_DIR). Use to discover what brain lanes and reference docs are available.",
    annotations: { "title": 'List Brain Files', "readOnlyHint": true, "idempotentHint": true },
  },
  async () => {
    try {
      const files = await readdir(BRAIN_DIR);
      const mdFiles = files.filter((f) => f.endsWith(".md")).sort();
      return {
        content: [
          {
            type: "text",
            text: `Brain files:\n${mdFiles.map((f) => `- ${f}`).join("\n")}\n\n${brainStamp(BRAIN_DIR, hostname(), lastPullAt)}`,
          },
        ],
      };
    } catch (err) {
      return {
        content: [
          { type: "text", text: `Error listing brain: ${err.message}` },
        ],
        isError: true,
      };
    }
  }
);

// ── Tool: write_brain_file ─────────────────────────────────────

server.registerTool(
  "write_brain_file",
  {
    description: "Write or update a file in the brain directory ($BRAIN_DIR). Use at session end to update your own lane file. Per the Lane Protocol convention, write only to your own lane (named after MNEMO_AGENT_ID, or the file MNEMO_LANE names), not other agents' lanes or shared docs. Compare-and-write: an existing file is refused unless this session read it (agent_startup or read_brain_file) and it has not changed on disk since — on a refusal, re-read, merge your changes into the current text, and write again.",
    inputSchema: {
    filename: z
      .string()
      .describe("Filename to write, e.g. 'my-agent.md', 'active.md'"),
    content: z.string().describe("Full file content to write"),
  },
    annotations: { "title": 'Write Brain File', "readOnlyHint": false, "destructiveHint": true, "idempotentHint": true },
  },
  async ({ filename, content }) => {
    captureCall(
      "write_brain_file",
      `wrote ${filename} (${content.length} bytes)`
    );
    try {
      const safe = filename.replace(/[^a-zA-Z0-9._-]/g, "");
      if (refusesBrainWrite(safe, LANE_CANDIDATES)) {
        return {
          content: [
            { type: "text", text: `Refused: ${safe} is not yours to write.` },
          ],
          isError: true,
        };
      }
      // Compare-and-write (snag-brain-file-clobber-concurrent-sessions):
      // fast-forward first so the other machine's push is on disk, then
      // refuse if this session never saw the file or it changed since.
      const target = join(BRAIN_DIR, safe);
      const sync = noteSync(fastForwardBrain(BRAIN_DIR));
      const onDisk = existsSync(target) ? await readFile(target, "utf-8") : null;
      const refusal = staleWriteRefusal({
        filename: safe,
        onDisk,
        lastCommit: onDisk === null ? null : lastCommitLine(BRAIN_DIR, safe),
      });
      if (refusal) {
        const syncNote = sync.startsWith("pull --ff-only FAILED")
          ? `\n(brain ${sync}; the disk copy may still be behind origin — resolve git by hand if the re-read looks stale)`
          : "";
        return { content: [{ type: "text", text: refusal + syncNote }], isError: true };
      }
      await writeFile(target, content, "utf-8");
      recordSeen(safe, content);
      // A failed fast-forward means the guard compared against the local
      // copy only; say so even on success (a diverged branch fails every time).
      const syncWarning = sync.startsWith("pull --ff-only FAILED")
        ? `\n⚠️ brain ${sync}: stale-write check used the local copy only; origin may differ.`
        : "";
      // Commit + push immediately so the write is visible fleet-wide even
      // if this session never reaches session_end (stranded-lane fix).
      const gitStatus = autoCommitBrainFile({
        brainDir: BRAIN_DIR,
        filename: safe,
        agentId: AGENT_ID,
        dateStr: localDateOnly(),
      });
      // Boot-budget check AFTER the write, never before: an oversized lane
      // still boots (head kept) and read_brain_file still returns it whole,
      // but a refused write at session end loses the update outright.
      // Silent unless the file is boot-loaded AND actually at risk.
      //
      // Its own try/catch, NOT the handler's: by this line the file is on
      // disk and committed, so a throw from the advisory would be reported
      // as `Error writing ${filename}` — telling an agent its lane update
      // was lost when it landed. That is worse than the overrun the
      // advisory exists to report.
      let warning = null;
      try {
        warning = budgetWarning({ filename: safe, content, ownedLanes: LANE_CANDIDATES });
      } catch {
        // advisory only — a broken warning must never shadow a good write
      }
      return {
        content: [
          {
            type: "text",
            text:
              `Wrote ${safe} (${content.length} bytes); git: ${gitStatus}` +
              syncWarning +
              (warning ? `\n\n${warning}` : ""),
          },
        ],
      };
    } catch (err) {
      return {
        content: [
          { type: "text", text: `Error writing ${filename}: ${err.message}` },
        ],
        isError: true,
      };
    }
  }
);

// ── Tool: session_checkpoint ───────────────────────────────────
// session_end without the end: flush auto-capture, save a substantive
// summary, optionally append a dated CHECKPOINT line to the lane and commit
// it. Same session_id, nothing rotated, session_end still runs later.
// Built for many-open-at-once Cowork sessions (Opie #3709): a session that
// never reaches session_end used to leave nothing behind.

server.registerTool(
  "session_checkpoint",
  {
    description: "Save-and-commit WITHOUT closing the session. Flushes auto-capture, saves your summary to Mnemo Cortex, and optionally appends a dated CHECKPOINT line to your lane file and commits + pushes it. The session continues under the same session_id; call session_end as usual when you are actually done. Use it during long sessions or when many sessions are open at once, so a session that never reaches session_end still leaves a record. The summary must carry substance (400+ chars: what changed, why, what is next) — status-only saves are refused.",
    inputSchema: {
    summary: z
      .string()
      .max(10000)
      .describe("What this session has learned, changed, and decided so far, and what is next. Substance, not status — the tool cannot see the chat."),
    key_facts: z
      .array(z.string().max(1000))
      .optional()
      .describe("Key facts to remember (one per item)"),
    category: z
      .enum([
        "topology", "current_state", "doctrine", "incident",
        "identity", "relationship", "decision", "idea", "session_log", "unknown",
      ])
      .optional()
      .describe("Decay class. Defaults to current_state."),
    tags: z
      .array(z.string().max(64))
      .optional()
      .describe("Extra free-form tags; 'session_checkpoint' is always added."),
    lane_kickstart_line: z
      .string()
      .max(2000)
      .optional()
      .describe("One dated line for your lane file. Appended under a '## CHECKPOINT <timestamp>' heading at the END of the lane (below any BOOT BOUNDARY), then committed + pushed as its own commit. Omit to save to Mnemo only."),
    force: z
      .boolean()
      .optional()
      .describe("Save despite reported near-duplicates. A second checkpoint in the same session is forced automatically."),
    transcript: z
      .enum(["shipped", "denied"])
      .optional()
      .describe("'denied' = the transcript export is not possible from this seat (the classifier refused the copy, or this chat has no Cowork VM transcript), so checkpoints are this session's record — the bridge then nudges checkpoints instead of exports, until the next agent_startup. 'shipped' is informational; the bridge verifies a landing by the file itself."),
  },
    annotations: { "title": 'Checkpoint (Save, Keep Going)', "readOnlyHint": false, "destructiveHint": false, "idempotentHint": false, "openWorldHint": true },
  },
  async ({ summary, key_facts, category, tags, lane_kickstart_line, force, transcript }) => {
    const refusal = summaryRefusal(summary);
    if (refusal) {
      return { content: [{ type: "text", text: refusal }], isError: true };
    }
    trackSave();
    if (transcriptWatch) {
      if (transcript === "denied") transcriptWatch.markDenied();
      transcriptWatch.markCheckpoint();
    }
    await capture.drain();
    const results = [];
    // No agent_startup this process → mint the session id HERE, once, so the
    // later checkpoints and session_end land under it ("same session_id").
    if (!sessionId) {
      sessionId = `${SESSION_PREFIX}-${localTimestamp()}`;
      if (!sessionStartTime) sessionStartTime = new Date().toISOString();
    }
    const sid = sessionId;
    const ts = localTimestamp();
    let memoryId = null;

    try {
      await ensureHealth();
      const data = await writebackPastOwnCheckpoints({
        session_id: sid,
        summary: `[CHECKPOINT] ${summary}`,
        key_facts: key_facts || [],
        projects_referenced: [],
        decisions_made: [],
        agent_id: AGENT_ID,
        source: "user",
        category: category || "current_state",
        additional_tags: ["session_checkpoint", ...(tags || [])],
        ...(force ? { force: true } : {}),
      });
      // One render for every writer (item 18a): only the stored status
      // says OK; paused / superseded / unknown say NOT SAVED / NOT STORED.
      const save = mnemoSaveLine(data, {
        agent: AGENT_ID, sid,
        heldHint: "Repeat with force=true if this checkpoint is meant to stand beside them.",
      });
      if (save.stored) {
        memoryId = save.id || null;
        if (memoryId) checkpointIds.push(memoryId);
      }
      results.push(save.text);
    } catch (err) {
      results.push(`Mnemo save: FAILED (${err.message})`);
    }

    // The lane append runs even when the Mnemo save failed: the brain is
    // the fleet's "now", and a checkpoint line on disk + pushed is worth
    // more than nothing while Mnemo is down.
    let lane = { lane: null, commit_sha: null, lane_check: "n/a", warning: null };
    if (lane_kickstart_line && lane_kickstart_line.trim()) {
      try {
        lane = appendCheckpointToLane({
          brainDir: BRAIN_DIR,
          ownedLanes: LANE_CANDIDATES,
          line: lane_kickstart_line,
          ts,
          agentId: AGENT_ID,
          dateStr: localDateOnly(),
        });
        if (lane.sync) noteSync(lane.sync);
        // The append changed the lane under this session's own feet: re-record
        // it or the session-end write_brain_file gets refused. ONLY when the
        // pre-append copy was what this session saw — if another writer got
        // there first, keep the stale hash so the later write is refused and
        // the agent re-reads (review finding, 2.31.0).
        if (lane.lane && isCurrent(lane.lane, lane.before)) recordSeen(lane.lane, lane.after);
        results.push(
          lane.lane
            ? `Lane: appended '## CHECKPOINT ${ts}' to ${lane.lane}; git: ${lane.git}; lane-check ${lane.lane_check} (${lane.status})`
            : `Lane: ${lane.git}`
        );
        if (lane.warning) results.push(lane.warning);
      } catch (err) {
        results.push(`Lane append FAILED (${err.message}) — lane untouched`);
      }
    } else {
      results.push("Lane: not touched (no lane_kickstart_line)");
    }

    if (transcriptWatch) results.push(transcriptWatch.status());
    results.push(`Session continues as ${sid} — not closed; call session_end when you are done.`);
    const receipt = JSON.stringify({
      memory_id: memoryId,
      commit_sha: lane.commit_sha,
      lane_check: lane.lane_check,
    });
    // The header must not outrun the facts: a checkpoint whose memory did not
    // land is INCOMPLETE, and one where nothing landed anywhere is an error.
    const header = memoryId
      ? "Checkpoint complete."
      : "Checkpoint INCOMPLETE — memory NOT saved to Mnemo.";
    const nothingLanded = !memoryId && !lane.commit_sha;
    return {
      content: [{ type: "text", text: `${header}\n${results.join("\n")}\n${receipt}` }],
      ...(nothingLanded ? { isError: true } : {}),
    };
  }
);

// ── Tool: session_end ──────────────────────────────────────────
// Drain auto-capture buffer, save final summary, commit + push
// brain lane changes.

server.registerTool(
  "session_end",
  {
    description: "Call this before ending a session. Saves a final summary to Mnemo Cortex and commits brain lane changes. This is your last chance to preserve what happened in this conversation.",
    inputSchema: {
    summary: z
      .string()
      .describe(
        "Final session summary — what was accomplished, decided, and what's next"
      ),
    key_facts: z
      .array(z.string())
      .optional()
      .describe("Key facts to remember from this session"),
  },
    annotations: { "title": 'End Session (Save & Commit)', "readOnlyHint": false, "destructiveHint": true, "idempotentHint": false, "openWorldHint": true },
  },
  async ({ summary, key_facts }) => {
    await capture.drain();
    trackSave();
    const results = [];

    try {
      const sid =
        sessionId ||
        `${SESSION_PREFIX}-${localTimestamp()}`;
      const data = await writebackPastOwnCheckpoints({
        session_id: sid,
        summary: `[SESSION END] ${summary}`,
        key_facts: key_facts || [],
        projects_referenced: [],
        decisions_made: [],
        agent_id: AGENT_ID,
        // Mnemo v3 — the user/agent wrote this recap, so source="user"
        // (most session_end calls come from an agent at the user's
        // explicit prompt). Default category is current_state since
        // session recaps are by definition "what's in flight" — the
        // regex auto-suggester would otherwise misfire on debug
        // narrative keywords like "bug" or "broke".
        source: "user",
        category: "current_state",
        additional_tags: ["session_end"],
      });
      results.push(mnemoSaveLine(data, {
        agent: AGENT_ID,
        heldHint: "Re-save via mnemo_save with force=true (or supersedes=[id]) before closing.",
      }).text);
    } catch (err) {
      results.push(`Mnemo save: FAILED (${err.message})`);
    }

    // v2.22.0: stages ONLY this agent's own files (pathspec commit) and
    // reports anything left dirty — the old `git add -A` swept every other
    // agent's in-progress edits into a commit under this agent's name
    // (snag-session-end-git-add-all). Never throws.
    // v2.40.0: ownership keys on LANE_OWNER (cc3), not the tenant (cc) —
    // CC3's session_end had committed CC's draft and skipped its own files
    // (snag-mnemo-bridge-session-end-commits-other-agents-files).
    const commitLines = sessionEndCommit({
      brainDir: BRAIN_DIR,
      agentId: AGENT_ID,
      owner: LANE_OWNER,
      dateStr: localDateOnly(),
    });
    results.push(...commitLines);
    // v2.35.0: a red pre-commit gate used to be reported ONLY here, to the
    // agent that is ending — and die with it, lane staged, every other
    // agent's pull --rebase blocked (snag-rocky-session-end-swallowed-red-gate).
    // Page the steward on the bus so the verdict has an audience outside this session.
    const page = await pageCommitBlocked({
      dispatcher: DISCOBUS_DISPATCHER,
      agent: DISCOBUS_AGENT,
      steward: DISCOBUS_STEWARD,
      lines: commitLines,
    });
    if (page) results.push(page);

    // v2.15.0: advisory line when this session (bridge lifetime) never
    // touched the agent's own lane file — the Lane Protocol step agents
    // kept skipping. Runs AFTER the commit so a lane updated moments ago
    // counts. Under-nags on long-lived bridge processes by design.
    try {
      let lane = null;
      for (const c of LANE_CANDIDATES) {
        if (existsSync(join(BRAIN_DIR, c))) { lane = c; break; }
      }
      const startEpoch = sessionStartTime
        ? new Date(sessionStartTime).getTime() / 1000
        : null;
      if (lane && startEpoch) {
        // Checkpoint commits are excluded: a CHECKPOINT block is a dated
        // record appended at the END of the lane, not the KICKSTART rewrite
        // the Lane Protocol asks for (and below a BOOT BOUNDARY it never boots).
        const ct = execFileSync("git", ["log", "-1", "--format=%ct", "--invert-grep", "--grep= checkpoint ", "--", lane], {
          cwd: BRAIN_DIR,
          encoding: "utf-8",
          stdio: ["ignore", "pipe", "ignore"],
        }).trim();
        if (ct && Number(ct) < startEpoch) {
          const ageDays = Math.round((Date.now() / 1000 - Number(ct)) / 86400);
          // v2.35.1: say WHICH kind of commit is missing. A checkpoint that
          // landed this session used to be reported as "NOT updated" — a
          // true verdict with a false reason, which trains agents to ignore
          // it (snag-session-end-ignores-checkpoint-commits-2026-10-18).
          const ctAny = execFileSync("git", ["log", "-1", "--format=%ct", "--", lane], {
            cwd: BRAIN_DIR,
            encoding: "utf-8",
            stdio: ["ignore", "pipe", "ignore"],
          }).trim();
          const checkpointOnly = Boolean(ctAny) && Number(ctAny) >= startEpoch;
          // The commit dates above cannot see a lane that was WRITTEN this
          // session but never committed (commit blocked, or written with a
          // plain file tool): "NOT updated" was a false reason there.
          const uncommitted = fileUncommitted(BRAIN_DIR, lane);
          results.push(
            uncommitted
              ? `⚠️ ${lane} has changes that are NOT committed (last commit ${ageDays} days ago). ` +
                `The file was written but the commit did not land it; see the commit line above. ` +
                `Fix what blocked it, then call session_end again.`
              : checkpointOnly
              ? `⚠️ ${lane}: only a CHECKPOINT landed this session (last KICKSTART rewrite ${ageDays} days ago). ` +
                `A checkpoint is a dated record appended at the end; the Lane Protocol asks for the KICKSTART rewrite, so checkpoints don't count by design. ` +
                `write_brain_file("${lane}", ...) with a date bump + what changed, then call session_end again.`
              : `⚠️ ${lane} was NOT updated this session (last commit ${ageDays} days ago). ` +
                `Per the Lane Protocol: write_brain_file("${lane}", ...) with a date bump + what changed, then call session_end again.`
          );
        }
      }
    } catch {
      // advisory only — never block a session end
    }

    // Boot-budget backstop, read from DISK. write_brain_file warns at the
    // moment of its own write, but a lane edited with a plain file tool (or
    // by hand) never passes through it, and session_end is the last surface
    // that runs before the overrun becomes next session's silent cut.
    // Deliberately re-reads instead of trusting anything this process wrote.
    try {
      let lane = null;
      for (const c of LANE_CANDIDATES) {
        if (existsSync(join(BRAIN_DIR, c))) { lane = c; break; }
      }
      if (lane) {
        const onDisk = await readFile(join(BRAIN_DIR, lane), "utf-8");
        const warning = budgetWarning({
          filename: lane,
          content: onDisk,
          ownedLanes: LANE_CANDIDATES,
        });
        if (warning) results.push(warning);
      }
    } catch {
      // advisory only — never block a session end
    }

    const elapsed = sessionStartTime
      ? `Session duration: ${Math.round(
          (Date.now() - new Date(sessionStartTime).getTime()) / 60000
        )} minutes.`
      : "";

    if (transcriptWatch) results.push(transcriptWatch.status());
    return {
      content: [
        {
          type: "text",
          text: `Session end complete.\n${results.join("\n")}\n${elapsed}\nCaptured tool calls this session: ${sessionToolCalls} (activity-trail subset — only capture-instrumented tools count, not every MCP call)`,
        },
      ],
    };
  }
);

} // end if (BRAIN_AVAILABLE)

// ── Wiki tools (legacy WikAI static pages — conditional) ───────
// Only register if WIKI_DIR exists. The wiki is no longer recompiled;
// live document discovery moved to the Librarian (file_find, FrankenClaw).

if (WIKI_AVAILABLE) {

server.registerTool(
  "wiki_search",
  {
    description: "Search the static wiki pages (legacy WikAI archive) — project docs, entities, and concepts compiled from Mnemo before the wiki was retired. Uses grep under the hood. Returns matching filenames and context lines. NOTE: pages are a snapshot, no longer recompiled nightly. For live document discovery, prefer the Librarian's file_find tool (FrankenClaw) if it's available to you.",
    inputSchema: {
    query: z.string().describe("Search term or phrase to find in the wiki"),
    section: z
      .enum(["all", "projects", "entities", "concepts", "sources"])
      .optional()
      .describe("Limit search to a wiki section. Default: all"),
    max_results: z
      .number()
      .optional()
      .describe("Max files to return (default 10)"),
  },
    annotations: { "title": 'Search Wiki', "readOnlyHint": true, "idempotentHint": true },
  },
  async ({ query, section, max_results }) => {
    const limit = max_results || 10;
    const searchDir =
      section && section !== "all" ? join(WIKI_DIR, section) : WIKI_DIR;
    captureCall("wiki_search", `wiki search: "${query}" in ${section || "all"}`);
    try {
      // No shell: see wiki-search.js (GHSA-h2jf-xmmf-2w8p).
      const files = wikiGrepFiles(query, searchDir, limit);

      if (!files.length) {
        return {
          content: [
            {
              type: "text",
              text: `No wiki pages found for "${query}".` + (nudgeCheck() || ""),
            },
          ],
        };
      }

      const results = [];

      for (const filePath of files) {
        const relPath = filePath.replace(WIKI_DIR + "/", "");
        try {
          const context = wikiGrepContext(query, filePath);
          results.push(`### ${relPath}\n\`\`\`\n${context}\n\`\`\``);
        } catch {
          results.push(`### ${relPath}\n(matched but could not extract context)`);
        }
      }

      const text = `Found ${files.length} wiki pages for "${query}":\n\n${results.join("\n\n")}`;
      return {
        content: [{ type: "text", text: text + (nudgeCheck() || "") }],
      };
    } catch (err) {
      return {
        content: [{ type: "text", text: `Wiki search error: ${err.message}` }],
        isError: true,
      };
    }
  }
);

server.registerTool(
  "wiki_read",
  {
    description: "Read a specific static wiki page by path (relative to ~/wiki/). Example: 'projects/my-project.md', 'entities/some-person.md'. Use wiki_search first to find the right page, then wiki_read to get the full content. Pages are a legacy WikAI snapshot — no longer recompiled nightly.",
    inputSchema: {
    path: z
      .string()
      .describe(
        "Relative path within ~/wiki/, e.g. 'projects/my-project.md' or 'entities/some-person.md'"
      ),
  },
    annotations: { "title": 'Read Wiki Page', "readOnlyHint": true, "idempotentHint": true },
  },
  async ({ path: wikiPath }) => {
    captureCall("wiki_read", `read wiki: ${wikiPath}`);
    try {
      const clean = wikiPath.replace(/\.\./g, "").replace(/^\//, "");
      const fullPath = join(WIKI_DIR, clean);

      if (!fullPath.startsWith(WIKI_DIR)) {
        return {
          content: [{ type: "text", text: "Path traversal blocked." }],
          isError: true,
        };
      }

      const content = await readFile(fullPath, "utf-8");
      const MAX_CHARS = 12000;
      const truncated =
        content.length > MAX_CHARS
          ? content.slice(0, MAX_CHARS) +
            `\n\n---\n*[Truncated — ${content.length} chars total, showing first ${MAX_CHARS}]*`
          : content;

      return {
        content: [{ type: "text", text: truncated + (nudgeCheck() || "") }],
      };
    } catch (err) {
      return {
        content: [
          {
            type: "text",
            text: `Error reading wiki page "${wikiPath}": ${err.message}`,
          },
        ],
        isError: true,
      };
    }
  }
);

server.registerTool(
  "wiki_index",
  {
    description: "Get the static wiki index — lists all projects, entities, and concepts in the legacy WikAI page set. Good starting point to see what the archive holds.",
    annotations: { "title": 'Read Wiki Index', "readOnlyHint": true, "idempotentHint": true },
  },
  async () => {
    try {
      const index = await readFile(join(WIKI_DIR, "index.md"), "utf-8");
      const MAX_CHARS = 8000;
      const truncated =
        index.length > MAX_CHARS
          ? index.slice(0, MAX_CHARS) +
            "\n\n---\n*[Index truncated — use wiki_search for specific topics]*"
          : index;
      return { content: [{ type: "text", text: truncated }] };
    } catch (err) {
      return {
        content: [
          { type: "text", text: `Error reading wiki index: ${err.message}` },
        ],
        isError: true,
      };
    }
  }
);

} // end if (WIKI_AVAILABLE)

// ── Tool: passport_get_user_context ────────────────────────────

server.registerTool(
  "passport_get_user_context",
  {
    description: "Read the user's portable working-style passport. Returns a prompt-ready text block plus structured claims. Call at session start to calibrate tone, workflow defaults, and negative constraints.",
    inputSchema: {
    scopes: z
      .array(z.string())
      .optional()
      .describe(
        "Filter by scope tags (general, build_mode, debug_mode, research_mode, public_facing). Omit for all."
      ),
    platform: z
      .string()
      .optional()
      .describe(
        "Platform hint (chatgpt, claude, gemini). Reserved for Phase 2 adapter layer."
      ),
    max_claims: z
      .number()
      .int()
      .min(1)
      .max(100)
      .optional()
      .describe("Cap the number of claims returned (default: 20)"),
  },
    annotations: { "title": 'Get User Passport Context', "readOnlyHint": true, "idempotentHint": true },
  },
  async ({ scopes, platform, max_claims }) => {
    try {
      await ensureHealth();
      const data = await mnemoRequest("POST", "/passport/context", {
        scopes: scopes || null,
        platform: platform || null,
        max_claims: max_claims || 20,
      });
      const n = data.claims?.length || 0;
      const o = data.overlays?.length || 0;
      return {
        content: [
          {
            type: "text",
            text: `${data.prompt_block}\n\n---\n*Structured: ${n} claim(s), ${o} overlay(s), passport v${data.passport_version}*`,
          },
        ],
      };
    } catch (err) {
      return {
        content: [
          { type: "text", text: `Passport context error: ${err.message}` },
        ],
        isError: true,
      };
    }
  }
);

// ── Tool: passport_observe_behavior ────────────────────────────

server.registerTool(
  "passport_observe_behavior",
  {
    description: "Record a candidate observation about the user's working style. REQUIRES 2+ evidence turn refs (minimum). Lands in pending queue; does NOT promote automatically. Never include credentials, project secrets, or client data.",
    inputSchema: {
    proposed_claim: z
      .string()
      .max(180)
      .describe(
        "Atomic, testable claim (≤180 chars). E.g. 'Prefers direct answers with minimal fluff.'"
      ),
    type: z
      .enum([
        "preference",
        "workflow_default",
        "negative_constraint",
        "style_default",
        "decision_pattern",
        "mode_trait",
      ])
      .describe("Claim type."),
    scope: z
      .array(z.string())
      .optional()
      .describe(
        "Scope tags: general, build_mode, debug_mode, research_mode, public_facing, personal, professional."
      ),
    confidence: z
      .number()
      .min(0)
      .max(1)
      .describe("Self-assessment 0.0–1.0."),
    proposed_target_section: z
      .string()
      .describe(
        "Dotted path for promotion. E.g. 'stable_core.communication', 'stable_core.workflow', 'negative_constraints'."
      ),
    source_platform: z
      .string()
      .describe(
        "Where the interaction happened (chatgpt, claude, cc, opie, rocky)."
      ),
    source_session_id: z
      .string()
      .describe("Session identifier (free-form)."),
    evidence: z
      .array(
        z.object({
          turn_ref: z.string().describe("Turn identifier, e.g. 'u12-a12'."),
          excerpt: z
            .string()
            .max(400)
            .describe(
              "Short verbatim excerpt (≤400 chars). Never a full transcript."
            ),
        })
      )
      .min(2)
      .describe("MINIMUM 2 evidence items. Fewer = rejected."),
  },
    annotations: { "title": 'Observe User Behavior (Pending Queue)', "readOnlyHint": false, "destructiveHint": false, "idempotentHint": false },
  },
  async (args) => {
    try {
      await ensureHealth();
      const data = await mnemoRequest("POST", "/passport/observe", args);
      if (data.status === "rejected") {
        const dup = data.duplicate_of
          ? ` (duplicate of ${data.duplicate_of})`
          : "";
        return {
          content: [
            {
              type: "text",
              text: `Observation rejected: ${data.rejection_reason}${dup}`,
            },
          ],
        };
      }
      return {
        content: [
          {
            type: "text",
            text: `Pending: ${data.observation_id}\nCommit: ${data.commit_sha?.slice(0, 7) || "—"}\nAwaiting passport_promote_observation to land in the stable passport.`,
          },
        ],
      };
    } catch (err) {
      return {
        content: [
          { type: "text", text: `Passport observe error: ${err.message}` },
        ],
        isError: true,
      };
    }
  }
);

// ── Tool: passport_list_pending_observations ───────────────────

server.registerTool(
  "passport_list_pending_observations",
  {
    description: "List candidate observations waiting in the pending queue. Filter by status (pending|promoted).",
    inputSchema: {
    status: z
      .enum(["pending", "promoted"])
      .optional()
      .describe("Filter by status (default: pending)"),
    limit: z
      .number()
      .int()
      .min(1)
      .max(200)
      .optional()
      .describe("Cap items returned (default: 25)"),
  },
    annotations: { "title": 'List Pending Passport Observations', "readOnlyHint": true, "idempotentHint": true },
  },
  async ({ status, limit }) => {
    try {
      await ensureHealth();
      const data = await mnemoRequest("POST", "/passport/pending", {
        status: status || "pending",
        limit: limit || 25,
      });
      const items = data.items || [];
      if (items.length === 0) {
        return {
          content: [{ type: "text", text: "No pending observations." }],
        };
      }
      const lines = items.map(
        (o) =>
          `- ${o.observation_id} [${o.type}] conf=${o.confidence} → ${o.proposed_target_section}\n  "${o.proposed_claim}"`
      );
      return {
        content: [
          {
            type: "text",
            text: `${items.length} pending:\n\n${lines.join("\n\n")}`,
          },
        ],
      };
    } catch (err) {
      return {
        content: [
          { type: "text", text: `Passport list error: ${err.message}` },
        ],
        isError: true,
      };
    }
  }
);

// ── Tool: passport_promote_observation ─────────────────────────

server.registerTool(
  "passport_promote_observation",
  {
    description: "Move a pending observation into the stable passport. Only promote claims you're confident in — this is the gate between candidate and canonical.",
    inputSchema: {
    observation_id: z
      .string()
      .describe("The obs_NNN id from passport_list_pending_observations."),
    target_section: z
      .string()
      .optional()
      .describe(
        "Override the observation's proposed target. Dotted path, e.g. 'stable_core.communication'."
      ),
    actor: z
      .string()
      .optional()
      .describe("Who is promoting (user, opie, cc, system). Default: system."),
  },
    annotations: { "title": 'Promote Observation to Stable Claim', "readOnlyHint": false, "destructiveHint": false, "idempotentHint": true },
  },
  async ({ observation_id, target_section, actor }) => {
    try {
      await ensureHealth();
      const data = await mnemoRequest("POST", "/passport/promote", {
        observation_id,
        target_section: target_section || null,
        actor: actor || "system",
      });
      if (!data.promoted) {
        return {
          content: [{ type: "text", text: `Promotion failed: ${data.reason}` }],
          isError: true,
        };
      }
      return {
        content: [
          {
            type: "text",
            text: `Promoted ${observation_id} → ${data.claim_id} (${data.target_section})\nCommit: ${data.commit_sha?.slice(0, 7) || "—"}`,
          },
        ],
      };
    } catch (err) {
      return {
        content: [
          { type: "text", text: `Passport promote error: ${err.message}` },
        ],
        isError: true,
      };
    }
  }
);

// ── Tool: passport_forget_or_override ──────────────────────────

server.registerTool(
  "passport_forget_or_override",
  {
    description: "Deprecate, forget, or replace an existing stable claim. Use override (with replacement_claim) to correct wording while preserving lineage. Use forget to remove a claim entirely. Use deprecate to retire without replacement.",
    inputSchema: {
    action: z
      .enum(["deprecate", "forget", "override", "replace"])
      .describe(
        "deprecate=retire; forget=remove; override/replace=new wording with supersedes link."
      ),
    target_claim_id: z
      .string()
      .describe("The claim_id to act on, e.g. 'pref_prefers_001'."),
    replacement_claim: z
      .string()
      .max(180)
      .optional()
      .describe(
        "Required for action=override/replace. The corrected claim text."
      ),
    reason: z
      .string()
      .optional()
      .describe("Free-text reason (lands in the audit log)."),
    actor: z
      .string()
      .optional()
      .describe("user | opie | cc | system. Default: user."),
  },
    annotations: { "title": 'Forget or Override Stable Claim', "readOnlyHint": false, "destructiveHint": true, "idempotentHint": true },
  },
  async ({ action, target_claim_id, replacement_claim, reason, actor }) => {
    try {
      await ensureHealth();
      const data = await mnemoRequest("POST", "/passport/override", {
        action,
        target_claim_id,
        replacement_claim: replacement_claim || null,
        reason: reason || null,
        actor: actor || "user",
      });
      if (!data.success) {
        return {
          content: [{ type: "text", text: `Action failed: ${data.reason}` }],
          isError: true,
        };
      }
      const line = data.new_claim_id
        ? `${action} ${target_claim_id} → ${data.new_claim_id}`
        : `${action} ${target_claim_id}`;
      return {
        content: [
          {
            type: "text",
            text: `${line}\nAudit: ${data.override_id}\nCommit: ${data.commit_sha?.slice(0, 7) || "—"}`,
          },
        ],
      };
    } catch (err) {
      return {
        content: [
          { type: "text", text: `Passport override error: ${err.message}` },
        ],
        isError: true,
      };
    }
  }
);

// ── Phase 3: Facts tools ───────────────────────────────────────
// Structured key-value facts with three-state confidence + audit history.
// Facts are workspace-shared (global), not per-agent. Use for "current truth"
// (Guy's location, Hoffman's GMC status) that should update in place rather
// than accumulate as parallel memory chunks.

server.registerTool(
  "mnemo_fact_get",
  {
    description: "Look up a single fact by (entity, attribute). Instant key-value retrieval, NOT semantic search. Use for queries like 'where does the user live' where you want one definitive answer. Returns {found: false} if missing. By default excludes facts with confidence='false' (use include_false=true to see them for audit).",
    inputSchema: {
      entity: z.string().describe("Thing the fact is about (person, machine, product, store, project). Case + spacing normalized."),
      attribute: z.string().describe("Property of the entity (location, owner, port, url, version). Snake_case normalized."),
      include_false: z.boolean().optional().describe("Include facts that were disproven. Default false."),
    },
    annotations: { "title": "Get Fact", "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true, "openWorldHint": false },
  },
  async ({ entity, attribute, include_false }) => {
    captureCall("mnemo_fact_get", `${entity}/${attribute}`);
    try {
      const qs = include_false ? "?include_false=true" : "";
      const data = await mnemoRequest("GET", `/facts/${encodeURIComponent(entity)}/${encodeURIComponent(attribute)}${qs}`);
      if (!data.found) return { content: [{ type: "text", text: `No fact for (${entity}, ${attribute})` }] };
      const lines = [
        `${data.entity} . ${data.attribute} = ${data.value}`,
        `  confidence: ${data.confidence}`,
        `  evidence:   ${data.evidence_source}`,
        `  source:     ${data.source_agent || "—"}${data.source_memory_id ? " (memory:" + data.source_memory_id + ")" : ""}`,
        `  updated:    ${new Date(data.last_updated * 1000).toISOString()}`,
      ];
      return { content: [{ type: "text", text: lines.join("\n") }] };
    } catch (err) {
      return { content: [{ type: "text", text: `Fact lookup error: ${err.message}` }], isError: true };
    }
  }
);

server.registerTool(
  "mnemo_fact_query",
  {
    description: "List facts matching filters. All filters optional; AND-joined. Use for queries like 'all facts about the user' or 'all unverified facts'. Default limit 20, max 100.",
    inputSchema: {
      entity: z.string().optional().describe("Filter to facts about this entity."),
      attribute: z.string().optional().describe("Filter to this attribute name."),
      value_contains: z.string().optional().describe("Substring match on the value."),
      confidence: z.enum(["verified", "high_probability", "false"]).optional().describe("Filter by confidence level."),
      limit: z.number().int().min(1).max(100).optional().describe("Max results. Default 20."),
    },
    annotations: { "title": "Query Facts", "readOnlyHint": true, "destructiveHint": false, "idempotentHint": true, "openWorldHint": false },
  },
  async ({ entity, attribute, value_contains, confidence, limit }) => {
    captureCall("mnemo_fact_query", `${entity || "*"}/${attribute || "*"}`);
    try {
      const params = new URLSearchParams();
      if (entity !== undefined) params.set("entity", entity);
      if (attribute !== undefined) params.set("attribute", attribute);
      if (value_contains !== undefined) params.set("value_contains", value_contains);
      if (confidence !== undefined) params.set("confidence", confidence);
      if (limit !== undefined) params.set("limit", String(limit));
      const qs = params.toString();
      const data = await mnemoRequest("GET", `/facts${qs ? "?" + qs : ""}`);
      if (data.count === 0) return { content: [{ type: "text", text: "No facts match." }] };
      const lines = [`Found ${data.count} fact(s):`];
      for (const f of data.facts) {
        lines.push(`  ${f.entity} . ${f.attribute} = ${f.value}  [${f.confidence}]  ${f.evidence_source}`);
      }
      return { content: [{ type: "text", text: lines.join("\n") }] };
    } catch (err) {
      return { content: [{ type: "text", text: `Fact query error: ${err.message}` }], isError: true };
    }
  }
);

server.registerTool(
  "mnemo_fact_save",
  {
    description: "Assert a structured fact. UPSERT semantics — same (entity, attribute) updates in place. Different value triggers contradiction handling: higher-or-equal confidence overwrites with audit log; lower confidence is REJECTED if existing is higher. Use confidence='verified' only when confirmed (source code, a direct statement by the user, tool output). Use 'high_probability' for strong inference. evidence_source uses prefix convention: memory:<id>, commit:<sha>, file:<path>:<line>, statement:<who>, bus:#<id>, dream:<date>.",
    inputSchema: {
      entity: z.string().describe("Thing the fact is about. Normalized lowercase."),
      attribute: z.string().describe("Property of the entity. Normalized snake_case."),
      value: z.string().describe("Current truth value."),
      confidence: z.enum(["verified", "high_probability", "false"]).describe("verified = confirmed from source. high_probability = strong inference. false = known wrong."),
      evidence_source: z.string().describe("Where the confidence comes from. Use prefixes: memory:<id>, commit:<sha>, statement:<who>, etc."),
      source_memory_id: z.string().optional().describe("Pointer to the originating memory entry, if any."),
    },
    annotations: { "title": "Save Fact", "readOnlyHint": false, "destructiveHint": false, "idempotentHint": false, "openWorldHint": true },
  },
  async ({ entity, attribute, value, confidence, evidence_source, source_memory_id }) => {
    captureCall("mnemo_fact_save", `${entity}/${attribute}=${value.slice(0, 60)}`);
    try {
      const data = await mnemoRequest("POST", "/facts", {
        entity, attribute, value, confidence, evidence_source,
        source_memory_id: source_memory_id || null,
        source_agent: AGENT_ID,
      });
      const locked = typeof data.reason === "string" && data.reason.startsWith("locked:");
      const lines = [
        data.written ? `Fact saved (${data.reason})`
          : locked ? `Fact HELD by authority tier (${data.reason})` : `Fact REJECTED (${data.reason})`,
        `  ${entity} . ${attribute} = ${value}  [${confidence}]`,
      ];
      if (data.was_contradiction) {
        lines.push(`  contradiction with previous: ${data.previous_value} [${data.previous_confidence}]`);
      }
      if (data.proposal_id) {
        lines.push(`  recorded as proposal #${data.proposal_id} — this slot is ${data.authority}; only its own kind of evidence writes it. The owner's word resolves it (mnemo_fact_proposals).`);
      }
      // A held write is the tier working, not an error.
      return { content: [{ type: "text", text: lines.join("\n") }], isError: !data.written && !locked };
    } catch (err) {
      return { content: [{ type: "text", text: `Fact save error: ${err.message}` }], isError: true };
    }
  }
);

server.registerTool(
  "mnemo_fact_demote",
  {
    description: "Force a fact to confidence='false' without supplying a new value. Use when you know something is wrong but don't yet know the correct answer. Required because the normal save path's promotion ladder blocks verified→false transitions that lack a replacement value. On a LOCKED slot (probe/declared) a demote is a write like any other: pass evidence_source of the slot's own kind (probe:/tool: for probe, statement:guy for declared) or it is recorded as a proposal to demote, never applied.",
    inputSchema: {
      entity: z.string().describe("Thing the fact is about."),
      attribute: z.string().describe("Property to demote."),
      reason: z.string().describe("Why this fact is wrong. Required, logged to history."),
      evidence_source: z.string().optional().describe("Provenance of the demote, e.g. 'tool:nc -z host 22 -> closed' or 'statement:guy S338'. Needed to write a locked slot."),
    },
    annotations: { "title": "Demote Fact", "readOnlyHint": false, "destructiveHint": true, "idempotentHint": true, "openWorldHint": true },
  },
  async ({ entity, attribute, reason, evidence_source }) => {
    captureCall("mnemo_fact_demote", `${entity}/${attribute}`);
    try {
      const data = await mnemoRequest("POST", "/facts/demote", {
        entity, attribute, reason, changed_by: AGENT_ID, evidence_source: evidence_source || null,
      });
      if (data.proposal_id) {
        return { content: [{ type: "text", text: `Demote HELD — ${entity}.${attribute} is ${data.authority}; recorded as proposal #${data.proposal_id}. The owner's word resolves it (mnemo_fact_proposals).` }] };
      }
      if (!data.written) return { content: [{ type: "text", text: `Demote: ${data.reason}` }] };
      return {
        content: [{ type: "text", text: `Demoted ${entity}.${attribute} (was ${data.previous_confidence}: ${data.previous_value}) — reason: ${reason}` }],
      };
    } catch (err) {
      return { content: [{ type: "text", text: `Fact demote error: ${err.message}` }], isError: true };
    }
  }
);

// ── Tools: authority tiers (v4.23) ─────────────────────────────
// A fact's tier says WHO may change it: `probe` answers to a machine
// (evidence probe:/tool:), `declared` to Guy (statement:guy…), `open` to
// anyone. Any other write to a locked slot becomes a proposal.
server.registerTool(
  "mnemo_fact_authority",
  {
    description: "Set a fact slot's authority tier: 'open' (anyone, default), 'probe' (only a machine may change it — evidence must start with probe: or tool:; needs probe_cmd, the command that re-asks it), or 'declared' (only the owner's word — evidence statement:guy…, the server's fixed prefix for the owner). Locking or unlocking is itself the owner's act: evidence_source must start with statement:guy, and you must be relaying their actual ruling (cite the turn or message). Writes that do not match a locked slot's tier land as proposals, never as the value.",
    inputSchema: {
      entity: z.string().describe("Thing the fact is about."),
      attribute: z.string().describe("Property to lock or unlock."),
      authority: z.enum(["open", "probe", "declared"]).describe("open = confidence ladder only. probe = machine-owned. declared = owner-only."),
      evidence_source: z.string().describe("Must start with statement:guy — name the ruling (e.g. 'statement:guy S337 chat')."),
      probe_cmd: z.string().optional().describe("probe tier only, required: the command that re-verifies the value (dmidecode -t 2, nc -z host 22, curl /health)."),
      probe_host: z.string().optional().describe("probe tier: which machine can run probe_cmd."),
    },
    annotations: { "title": "Set Fact Authority", "readOnlyHint": false, "destructiveHint": false, "idempotentHint": true, "openWorldHint": true },
  },
  async ({ entity, attribute, authority, evidence_source, probe_cmd, probe_host }) => {
    captureCall("mnemo_fact_authority", `${entity}/${attribute}=${authority}`);
    try {
      const data = await mnemoRequest("POST", "/facts/authority", {
        entity, attribute, authority, evidence_source,
        probe_cmd: probe_cmd || null, probe_host: probe_host || null, changed_by: AGENT_ID,
      });
      const text = data.written
        ? `Authority set: ${entity}.${attribute} is now ${data.authority} (${data.reason})`
        : `Authority NOT changed: ${data.reason}`;
      return { content: [{ type: "text", text }], isError: !data.written };
    } catch (err) {
      return { content: [{ type: "text", text: `Fact authority error: ${err.message}` }], isError: true };
    }
  }
);

server.registerTool(
  "mnemo_fact_proposals",
  {
    description: "List proposals, or resolve one. A proposal is a machine write that waits on the owner. kind 'fact' (the default): a write a lock held — the value some agent, the dreamer, or a seed script tried to put on a probe/declared slot. kind 'memory_category': a classifier (Jev shadow) disagrees with a memory's stored category; the memory is unchanged until accepted. kind 'memory_note': listed only, not yet acceptable. Listing is safe. Resolving is the owner's word relayed by you: 'accept' writes the proposed value (a fact lands verified past its lock; a category is amended, the first value kept as category_original), 'reject' closes it and leaves the target alone. Only resolve with an actual ruling from the owner — cite it in reason.",
    inputSchema: {
      kind: z.enum(["fact", "memory_category", "memory_note", "all"]).optional().describe("Which proposals to list (default fact)."),
      status: z.enum(["pending", "accepted", "rejected", "all"]).optional().describe("Which proposals to list (default pending)."),
      limit: z.number().int().min(1).max(200).optional().describe("Max rows (default 50)."),
      resolve_id: z.number().int().optional().describe("Proposal id to resolve (any kind). Omit to list."),
      action: z.enum(["accept", "reject"]).optional().describe("Required with resolve_id."),
      reason: z.string().optional().describe("Why — cite the owner's ruling. Logged to fact history."),
    },
    annotations: { "title": "Fact Proposals", "readOnlyHint": false, "destructiveHint": false, "idempotentHint": false, "openWorldHint": true },
  },
  async ({ kind, status, limit, resolve_id, action, reason }) => {
    captureCall("mnemo_fact_proposals", resolve_id ? `${action} #${resolve_id}` : `list ${kind || "fact"} ${status || "pending"}`);
    try {
      if (resolve_id) {
        if (!action) return { content: [{ type: "text", text: "action (accept|reject) is required with resolve_id" }], isError: true };
        const data = await mnemoRequest("POST", resolvePath(resolve_id), {
          action, by: AGENT_ID, reason: reason || "",
        });
        return { content: [{ type: "text", text: formatResolve(resolve_id, data) }] };
      }
      const data = await mnemoRequest("GET", listPath({ kind, status, limit }));
      return { content: [{ type: "text", text: formatList(data) }] };
    } catch (err) {
      return { content: [{ type: "text", text: `Fact proposals error: ${err.message}` }], isError: true };
    }
  }
);

server.registerTool(
  "mnemo_memory_demote",
  {
    description: "Demote one memory by id: it leaves recall (vector removed) but its JSON and ledger entry stay as history. Use for a memory that is WRONG (e.g. an auto-captured sentence that stated a falsehood as fact). Requires a reason. Not for tidying — a merely old or duplicate memory is not wrong. This is the route a supersedes-save used to be faked for.",
    inputSchema: {
      memory_id: z.string().describe("The memory id (shown as id=… in recall headers)."),
      reason: z.string().describe("Why it is wrong. Required, stored on the record."),
    },
    annotations: { "title": "Demote Memory", "readOnlyHint": false, "destructiveHint": true, "idempotentHint": true, "openWorldHint": true },
  },
  async ({ memory_id, reason }) => {
    captureCall("mnemo_memory_demote", memory_id);
    try {
      const data = await mnemoRequest("POST", "/memories/demote", {
        memory_id, reason, by: AGENT_ID, agent_id: AGENT_ID,
      });
      const text = data.demoted
        ? `Demoted ${memory_id} (superseded_by=${data.superseded_by}) — JSON kept, out of recall. Reason: ${reason}`
        : `Not demoted: ${data.reason}`;
      return { content: [{ type: "text", text }] };
    } catch (err) {
      return { content: [{ type: "text", text: `Memory demote error: ${err.message}` }], isError: true };
    }
  }
);

// ── Tools: capture pause gate (v4.1) ───────────────────────────
// "I'm about to handle a secret — stop recording." Pauses ambient capture
// for THIS seat of this agent_id (item 18c'; before it, the whole tenant):
// what this seat captures during the window never lands, whenever posted.
// Writers that send no seat are covered too; fleet-wide on request.
// Dead-man switch: auto-resumes at expiry even if everyone forgets. A
// mnemo_save with source user/inferred and a real summary still lands;
// source=tool, category=session_log and routine-shaped saves are discarded
// (server /writeback gate). The tool text says exactly that (item 18a).

server.registerTool(
  "mnemo_capture_pause",
  {
    description: "Pause Mnemo's ambient auto-capture before sensitive operations (key rotations, credential pastes). Scope is THIS SEAT of this agent_id (the reply names it): its auto-capture, the jsonl sync and transcript lines labelled with this seat, and any writer that sends no seat. Other seats that send their seat, and other agent_ids, keep capturing. Set fleet_wide=true only when every agent_id's capture must stop. Auto-resumes after `minutes` (default 15, max 240) even if you forget — a dead-man switch, not a toggle. While paused, auto-capture flushes and ingested exchanges are DISCARDED, not buffered, and so is any mnemo_save with source=tool, category=session_log or a routine-shaped summary or key_facts; a mnemo_save with source user/inferred and a real summary still lands. Transcript lines timed inside the window are archived as stubs; the rest of the file lands.",
    inputSchema: {
      minutes: z
        .number()
        .int()
        .min(1)
        .max(240)
        .optional()
        .describe("Pause duration in minutes. Default 15."),
      reason: z
        .string()
        .max(200)
        .optional()
        .describe("Why capture is paused — shown in /capture/status."),
      fleet_wide: z
        .boolean()
        .optional()
        .describe("true = pause EVERY agent's capture (default false: only this agent's)."),
    },
    annotations: { "title": "Pause Auto-Capture", "readOnlyHint": false, "destructiveHint": false, "idempotentHint": true, "openWorldHint": true },
  },
  async ({ minutes, reason, fleet_wide }) => {
    try {
      // Scoped by default (snag 2026-10-23: one agent's pause silenced every
      // agent's checkpoints for 4 h). Fleet-wide only on an explicit ask.
      const body = { reason: reason || "" };
      if (minutes !== undefined) body.minutes = minutes;
      if (!fleet_wide) {
        body.agent_id = AGENT_ID;
        if (SEAT) body.seat = SEAT;
      }
      // Anything buffered was captured BEFORE the pause: send it first, so
      // its batch does not straddle the window and get discarded with it.
      await capture.drain().catch(() => {});
      const data = await mnemoRequest("POST", "/capture/pause", body);
      const mins = Math.round((data.remaining_seconds || 0) / 60);
      // A pre-4.28 server ignores agent_id and pauses everyone; it also never
      // returns `fleet_wide`. Report what the server DID, not what we asked.
      const scope = data.fleet_wide === false
        ? seatScope(data, AGENT_ID, SEAT)
        : data.fleet_wide === true
          ? "⚠️ FLEET-WIDE — every agent's ambient capture is discarded until it lifts (the save and transcript rules below apply to every agent)"
          : "⚠️ FLEET-WIDE — this Cortex is older than 4.28 and cannot scope a pause; every agent's capture is discarded until it lifts";
      return {
        content: [{
          type: "text",
          text: [
            `⏸ Ambient capture PAUSED for ~${mins} min — ${data.reason}${data.window ? ` (window ${data.window})` : ""}`,
            scope,
            "Auto-resumes at expiry. Resume early with mnemo_capture_resume.",
            `mnemo_save: source user/inferred with a real summary still lands; ${PAUSE_GATE_RULE}.`,
            ...(Array.isArray(data.withheld) ? ["Withheld:", ...data.withheld.map((w) => `  - ${w}`)] : []),
            ...(Array.isArray(data.not_withheld) ? ["Not withheld:", ...data.not_withheld.map((w) => `  - ${w}`)] : []),
            ...(fleet_wide ? [] : [seamLine(SEAT, SYNC_STATE_FILE)].filter(Boolean)),
          ].join("\n"),
        }],
      };
    } catch (err) {
      return { content: [{ type: "text", text: `Capture pause error: ${err.message}` }], isError: true };
    }
  }
);

server.registerTool(
  "mnemo_capture_resume",
  {
    description: "Resume Mnemo's ambient auto-capture after a mnemo_capture_pause (early — it would auto-resume on its own at expiry).",
    inputSchema: {},
    annotations: { "title": "Resume Auto-Capture", "readOnlyHint": false, "destructiveHint": false, "idempotentHint": true, "openWorldHint": true },
  },
  async () => {
    try {
      // Lifts this agent's pause (and a fleet-wide one, which nobody owns).
      // Other agents' own pauses are left alone.
      const body = { agent_id: AGENT_ID };
      if (SEAT) body.seat = SEAT;
      const data = await mnemoRequest("POST", "/capture/resume", body);
      // A pre-4.28 server has one global switch and returns no `scopes`.
      const text = data && data.scopes !== undefined
        ? `▶ Ambient capture RESUMED for ${AGENT_ID}${SEAT ? ` seat ${SEAT}` : ""} (other seats' and agents' pauses untouched).`
        : "▶ Ambient capture RESUMED for every agent (this Cortex is older than 4.28 and has one switch for every agent).";
      return { content: [{ type: "text", text }] };
    } catch (err) {
      return { content: [{ type: "text", text: `Capture resume error: ${err.message}` }], isError: true };
    }
  }
);

// ── Start ──────────────────────────────────────────────────────

const harnessToolNotice = harnessToolGate.startupNotice();
if (harnessToolNotice) process.stderr.write(harnessToolNotice);
await checkHealth();
const transport = new StdioServerTransport();
await server.connect(transport);
