# Mnemo Cortex MCP Bridge

The generic Node.js MCP server that every Mnemo Cortex integration spawns. Drop the right `command` + `args` into your MCP client config and your agent gets a tool list backed by Mnemo Cortex.

This is the shared bridge — **claude-desktop**, **claude-code**, **openclaw-mcp**, **lmstudio**, **anythingllm**, **agent-zero**, **hermes**, **ollama-desktop** all point at this same `server.js`. Each integration directory adds a thin host-specific wiring layer (install script + config example + README); the actual bridge logic lives here.

## Tools the bridge exposes

- `mnemo_recall` — semantic recall scoped to the calling agent, with v3 provenance/decay filters and structured `stale_warning` on aged records.
- `mnemo_save` — write a memory with optional `source` / `category` / `additional_tags`. Regex auto-suggester picks a category when omitted and returns its choice + matched keywords.
- `mnemo_search` — cross-agent recall (gated by share mode), same filter surface as `mnemo_recall`.
- `mnemo_share` — toggle cross-agent sharing for the current session.
- `mnemo_transcript_push` — archive the chat's turns as text (no file export): the bridge writes one append-only transcript per chat into the import folder and uploads it; re-sent turns are skipped; each push carries `fidelity` (verbatim | reconstructed).
- `agent_startup` — neutral session-boot tool that loads the calling agent's lane file, cross-agent docs, recent memories, and last dream brief.
- `session_end` — drains auto-capture, saves a session-summary memory, commits the agent's brain lane.
- `session_checkpoint` — the same save-and-commit WITHOUT closing the session: flushes auto-capture, saves a substantive summary (400+ chars, status-only saves refused), optionally appends a dated `## CHECKPOINT` line to the lane and commits + pushes it. Same session_id; `session_end` still runs later. For long or many-open-at-once sessions.
- `wiki_search` / `wiki_read` / `wiki_index` — query static wiki pages, a legacy WikAI archive (when `WIKI_DIR` is configured). No longer the primary discovery system — that's the Librarian (`librarian.py` in the main repo; see the README's Librarian section).
- `read_brain_file` / `write_brain_file` / `list_brain_files` — read/write the agent's brain repo (when `BRAIN_DIR` is configured). Writes are compare-and-write: an existing file must have been read this session and unchanged on disk since, or the write is refused with a re-read-and-merge instruction (2.31.0).
- `passport_observe_behavior` / `passport_get_user_context` — Developer's Passport pipeline.

The brain-lane, wiki, and Passport tools only register when their backing directories exist — new users without those checkouts get a clean memory bridge; operators with a brain or wiki dir get the full kit automatically.

## Prerequisites

- **Node.js 18+** (native fetch + ESM modules)
- **A running Mnemo Cortex server** — see the [main install guide](../../README.md)
- (Optional) **MCP-capable host** — Claude Desktop, Claude Code, OpenClaw, LM Studio, AnythingLLM, Agent Zero, Hermes Agent, Open WebUI, llama.cpp, LobeChat, Jan, Ollama (via MCPHost / ollmcp)

## Install

```bash
cd mnemo-cortex/integrations/mcp-bridge
npm ci
```

## Point your MCP host at it

The exact config syntax varies by host — see the host-specific README in the sibling integration directory. The common shape:

```json
{
  "command": "node",
  "args": ["/absolute/path/to/mnemo-cortex/integrations/mcp-bridge/server.js"],
  "env": {
    "MNEMO_URL": "http://localhost:50001",
    "MNEMO_AGENT_ID": "your-agent-name"
  }
}
```

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `MNEMO_URL` | `http://localhost:50001` | Where your Mnemo Cortex server is reachable. |
| `MNEMO_AGENT_ID` | `openclaw` | Identifies this client to Mnemo. Memories are scoped per agent — pick a unique name. |
| `MNEMO_SHARE` | `separate` | Cross-agent memory sharing. One of `separate` (default, see only your own memories), `always` (read other agents' memories via explicit `agent_id`; unscoped search stays self-scoped), `never` (block even `mnemo_share` toggle). |
| `BRAIN_DIR` | `~/mnemo-plan/brain` | Optional. Brain repo for `read_brain_file` / `write_brain_file` / lane-aware boot. Tools skip silently when the dir doesn't exist. |
| `MNEMO_LANE` | *(none)* | Optional. Lane file to boot from, when it is not named after `MNEMO_AGENT_ID` — for an agent that shares a tenant with another agent but keeps its own lane (e.g. `MNEMO_AGENT_ID=cc` + `MNEMO_LANE=cc2-igor2.md`). Also decides which protected lane `write_brain_file` lets you write. |
| `MNEMO_SEAT` | the session prefix | Optional. Which seat of the tenant this bridge is, for capture pauses (`[A-Za-z0-9_.-]`, 1-64). Default = `MNEMO_AGENT_ID`, plus `-` and the `MNEMO_LANE` file name up to its first `-` or `.` when that differs from the agent id (`cc` + `cc3-igor.md` = `cc-cc3`; no lane = `cc`). Sent on every write, pause and resume; the pause reply prints it. A pause then covers this seat and writers that send no seat, not other seats that send theirs. An unusable value sends no seat (every pause on the tenant covers the bridge). The jsonl sync's `MNEMO_CC_SEATS` must name the same seat for this session's folder. |
| `MNEMO_DEPLOYED_HEAD_FILE` | `~/.config/agentb-server/deployed-head` | Optional. The record of the commit you deployed, for the deployed-head check below. The check is off unless this is set or a file exists at the default path. |
| `WIKI_DIR` | `~/wiki` | Optional. Wiki dir for `wiki_*` tools. Tools skip silently when the dir doesn't exist. |
| `DREAM_DIR` | `~/.agentb/dreams` | Optional. Dream brief location for `agent_startup` to surface in session boot. |

## Deployed-head check (optional)

If you run the bridge straight from a git checkout, a branch checked out there
is what every client gets the next time it starts the bridge. The deployed-head
check catches that. Your deploy step writes the commit it deployed (the 40-hex
sha, e.g. `git rev-parse HEAD > ~/.config/agentb-server/deployed-head`) to a
record file; once per process, after the client connects, the bridge compares
it with the checkout's HEAD and its tracked changes.

- **Opt in** by creating the record at `~/.config/agentb-server/deployed-head`,
  or point `MNEMO_DEPLOYED_HEAD_FILE` at it. With neither, the check is off and
  silent. With the variable set but no file, it reports NO-RECORD.
- **It never refuses.** The bridge always starts and serves. On MISMATCH or
  DIRTY (tracked changes), and when it cannot confirm (NO-RECORD, GIT-FAILED,
  or CHECK-FAILED if the check itself fails), it writes one `DEPLOYED-HEAD …`
  line to stderr (your client's log) and puts one loud line at the top of the
  `agent_startup` boot.
  On MATCH the boot header shows `Deployed head: MATCH <sha>`.
- Re-write the record after every deploy and every rollback, before the restart.

## Heads-up: old path is back-compat only

If you have MCP config from before 2.8.1 pointing at `integrations/openclaw-mcp/server.js` — it still works via a symlink, but please update the path to `integrations/mcp-bridge/server.js` when convenient. The old path will be removed in a future major version. See `../openclaw-mcp/README.md` for the deprecation notice.

## See also

- [Main Mnemo Cortex README](../../README.md) — full install guide, integrations index, architecture.
- [CHANGELOG.md](CHANGELOG.md) — release history for this bridge.
- Host-specific install guides: `../claude-desktop/`, `../claude-code/`, `../openclaw-mcp/`, `../lmstudio/`, `../anythingllm/`, `../agent-zero/`, `../hermes/`, `../ollama-desktop/`.
