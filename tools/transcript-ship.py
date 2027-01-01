#!/usr/bin/env python3
"""
transcript-ship.py -- ship client session transcripts to the Mnemo Cortex
archive tier (POST /transcripts, v4.25.0).

Walks every *.jsonl under each --root (a Claude Code projects dir, a Cowork
transcript import dir, a mirror of either), skips files unchanged since the
last run, and POSTs new or grown ones gzip-compressed. The server does the
parsing, redaction and indexing; it tolerates unknown line types and bad
lines, so this script reads content only to find appended bookkeeping (below).

Session ids come from the file layout Claude Code writes:
  <root>/**/<uuid>.jsonl                          -> <uuid>
  <root>/**/<uuid>/subagents/agent-<id>.jsonl     -> <uuid>_agent-<id>
Any other *.jsonl is skipped and counted (it is not a session transcript).

State (--state, JSON): per file path, the mtime, size and sha256 last
shipped. A file whose mtime and size match is skipped without reading; one
whose bytes hash the same is skipped after hashing. A 409 (the server holds
a different file under that session id) is recorded with the sha, so the
same bytes are not re-posted every run; the file retries once it changes.
A file whose only change since its last good ship is appended bookkeeping
lines (BOOKKEEPING_TYPES, an empty atis-latch, or a REPEAT_FIELDS line with no
text or text already shipped) is skipped and its state left as it was, so the next
real line ships the whole file (SKIP-BOOKKEEPING, counted skipped_bookkeeping).

Capture pauses (item 18c'): every POST carries this machine's clock
(client_now, ISO) and, with --seat, the seat the root's sessions belong to;
the server withholds lines timed inside a pause window for that seat (stubs)
and archives the rest. No --seat = every window on the tenant applies. An
upload the server HELD because it does not trust this machine's clock (more
than 60 s off) is not recorded as shipped: it is re-sent on the next run, and
the run says so and exits 1. The other two holds (an unfinished last line; a
trailing run of untimed lines a window may still reach) wait for the file to
grow, as before.

Dead link: the first transport error (connect failure or timeout) ends the
run. The next file would only hang on the same link while the cron cap runs
out with no summary line; the files not reached keep their state and ship on
the next run (STOP). An HTTP-level failure (non-200, 409, paused) is the
server answering, so the run goes on to the next file. --timeout is the wait
for the server's answer to one upload; connecting is capped by
--connect-timeout.

Environment:
  MNEMO_URL          default for --server (else http://127.0.0.1:50001)
  MNEMO_AUTH_TOKEN   sent as X-API-KEY when set

Exit codes:
  0  clean: every changed file shipped (or there was nothing to ship)
  1  partial: at least one file failed, conflicted, hit a capture pause, or
     was held because the server does not trust this machine's clock
  2  nothing shipped because the server is down or unreachable

Pure ASCII on purpose (Windows consoles, cp1252 logs).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx

UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
AGENT_STEM_RE = re.compile(r"agent-([A-Za-z0-9]{1,64})")

EXIT_CLEAN, EXIT_PARTIAL, EXIT_DOWN = 0, 1, 2


def session_key(path: Path) -> str | None:
    """The transcript session id for a file, or None if it is not one."""
    stem = path.stem
    if UUID_RE.fullmatch(stem):
        return stem
    m = AGENT_STEM_RE.fullmatch(stem)
    if m and path.parent.name == "subagents" and UUID_RE.fullmatch(path.parent.parent.name):
        return f"{path.parent.parent.name}_agent-{m.group(1)}"
    return None


def load_state(path: Path) -> dict:
    if not path.exists():
        return {"files": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data.setdefault("files", {})
        return data
    except (OSError, ValueError) as e:
        # A corrupt state file costs one full re-ship (the server answers
        # "unchanged" for everything already archived); say so and go on.
        print(f"WARN state file unreadable ({e}); treating every file as new",
              file=sys.stderr)
        return {"files": {}}


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def ascii_only(text: str) -> str:
    return text.encode("ascii", "replace").decode("ascii")


# Line types an app appends to a session file with no turn in it. ALLOW-list:
# only types proven to be bookkeeping. A Claude Desktop relaunch appends these,
# the REPEAT_FIELDS types and an empty atis-latch to every session it holds
# (S564 saw cost-state only; the others were seen 2026-12-29).
BOOKKEEPING_TYPES = frozenset({"cost-state", "data-flow-records", "api-request-route"})

# Types that carry typed text, and the field that holds it. The app writes the
# same text again on a relaunch: bookkeeping only when that text already stands
# in a shipped line of the same type, or when the line has no such field.
REPEAT_FIELDS = {"last-prompt": "lastPrompt", "custom-title": "customTitle",
                 "agent-name": "agentName"}


def _repeat_texts(data: bytes) -> set[tuple[str, str]]:
    """(type, text) of every REPEAT_FIELDS line in `data`; other lines and
    lines that do not parse are passed over."""
    found = set()
    for line in data.split(b"\n"):
        try:
            obj = json.loads(line)
        except (ValueError, RecursionError):
            continue
        kind = obj.get("type") if isinstance(obj, dict) else None
        if isinstance(kind, str) and kind in REPEAT_FIELDS:
            text = obj.get(REPEAT_FIELDS[kind])
            if isinstance(text, str):
                found.add((kind, text))
    return found


def bookkeeping_only_append(raw: bytes, prev: dict) -> str | None:
    """Why `raw` need not be re-sent, or None to send it. Skip only when the
    last good ship's bytes are unchanged and everything after them is whole,
    parseable lines, each one a BOOKKEEPING_TYPES line, an atis-latch with an
    empty atis, or a REPEAT_FIELDS line with no text or with text those bytes
    already hold under the same type. Unsure = send."""
    size = prev.get("size")
    if prev.get("status") not in ("archived", "replaced", "unchanged") \
            or not isinstance(size, int):
        return None
    head, tail = raw[:size], raw[size:]
    if not head.endswith(b"\n") or not tail.endswith(b"\n") \
            or hashlib.sha256(head).hexdigest() != prev.get("sha256"):
        return None
    lines = tail[:-1].split(b"\n")
    types, repeats = set(), set()
    for line in lines:
        try:
            obj = json.loads(line)
        except (ValueError, RecursionError):
            return None
        kind = obj.get("type") if isinstance(obj, dict) else None
        if not isinstance(kind, str):
            return None
        if kind in REPEAT_FIELDS:
            field = REPEAT_FIELDS[kind]
            if field in obj:
                if not isinstance(obj[field], str):
                    return None
                repeats.add((kind, obj[field]))
        elif kind == "atis-latch":
            if obj.get("atis") != "":
                return None
        elif kind not in BOOKKEEPING_TYPES:
            return None
        types.add(kind)
    # The shipped part can be many MB: read it only when a repeat needs it.
    if repeats and not repeats <= _repeat_texts(head):
        return None
    return (f"only {len(lines)} appended bookkeeping line(s) ({', '.join(sorted(types))}) "
            f"since the last ship")


def _count_unchanged(prev: dict, key: str, counts: dict) -> None:
    """An unchanged file is 'same' -- unless its last ship was a 409. A conflict
    the archive still holds is not resolved by time passing: report it again
    (no re-POST, the bytes have not changed) so the run stays PARTIAL until
    someone fixes the file or the archive (S373: a cached conflict went green)."""
    if prev.get("status") == "conflict":
        print(f"CONFLICT {key}: unresolved since {prev.get('at', '?')} -- file unchanged "
              f"since the 409; fix the file or the archive", file=sys.stderr)
        counts["conflict"] += 1
    else:
        counts["skipped_same"] += 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Ship Claude Code / Cowork session transcripts to Mnemo's archive tier.")
    ap.add_argument("--root", action="append", required=True,
                    help="directory to walk for *.jsonl (repeatable)")
    ap.add_argument("--agent", required=True, help="tenant (agent_id), e.g. cc, opie")
    ap.add_argument("--host", required=True, help="where the sessions ran, e.g. igor, igor-2, cowork")
    ap.add_argument("--seat", default=None,
                    help="the seat these sessions belong to (must match that seat's bridge, "
                         "e.g. cc-cc3); omitted = every pause on the tenant covers them")
    ap.add_argument("--server", default=os.environ.get("MNEMO_URL", "http://127.0.0.1:50001"))
    ap.add_argument("--state", default=None,
                    help="state JSON (default ~/.mnemo-transcript-ship-<agent>-<host>.json)")
    ap.add_argument("--timeout", type=float, default=120.0,
                    help="seconds to wait for the server's answer to one upload")
    ap.add_argument("--connect-timeout", type=float, default=10.0,
                    help="seconds to wait for the connection")
    ap.add_argument("--dry-run", action="store_true",
                    help="list what would ship; send nothing, write no state")
    args = ap.parse_args(argv)

    state_path = Path(args.state) if args.state else (
        Path.home() / f".mnemo-transcript-ship-{args.agent}-{args.host}.json")
    state = load_state(state_path)
    files_state: dict = state["files"]

    candidates: list[tuple[Path, str]] = []
    skipped_unrecognized = 0
    for root in args.root:
        r = Path(root).expanduser()
        if not r.is_dir():
            print(f"WARN root not found: {r}", file=sys.stderr)
            continue
        for p in sorted(r.rglob("*.jsonl")):
            if not p.is_file():
                continue
            key = session_key(p)
            if key is None:
                skipped_unrecognized += 1
                continue
            candidates.append((p, key))

    counts = {"archived": 0, "replaced": 0, "unchanged": 0, "skipped_same": 0,
              "conflict": 0, "paused": 0, "held_clock": 0, "failed": 0, "would_ship": 0,
              "gone": 0, "skipped_bookkeeping": 0}
    redactions = 0
    bad_lines = 0
    down = False

    headers = {"Content-Encoding": "gzip", "Content-Type": "application/x-ndjson"}
    token = os.environ.get("MNEMO_AUTH_TOKEN", "").strip()
    if token:
        headers["X-API-KEY"] = token

    client = None
    if not args.dry_run:
        timeout = httpx.Timeout(connect=args.connect_timeout, read=args.timeout,
                                write=30.0, pool=10.0)
        client = httpx.Client(base_url=args.server.rstrip("/"), timeout=timeout)
        try:
            client.get("/health", timeout=15).raise_for_status()
        except httpx.HTTPError as e:
            print(f"DOWN {args.server}/health: {ascii_only(str(e))}", file=sys.stderr)
            client.close()
            print(f"shipped 0 of {len(candidates)} candidate file(s): server down")
            return EXIT_DOWN

    try:
        for i, (path, key) in enumerate(candidates):
            spath = str(path)
            try:
                st = path.stat()
            except FileNotFoundError:
                # Listed by the walk, gone by the time we reach it: Claude
                # Code sweeps old sessions while the shipper runs. Nothing to
                # ship and nothing broken -- forget it, do not count it red
                # (2026-10-02: 8 of these made an hourly cron FAIL).
                if files_state.pop(spath, None) is not None and not args.dry_run:
                    save_state(state_path, state)
                print(f"GONE {key}: vanished after listing, dropped from state")
                counts["gone"] += 1
                continue
            except OSError as e:
                print(f"FAIL {key}: stat {ascii_only(str(e))}", file=sys.stderr)
                counts["failed"] += 1
                continue
            prev = files_state.get(spath)
            if prev and prev.get("status") == "skip":
                counts["skipped_same"] += 1
                continue
            if prev and prev.get("mtime") == st.st_mtime and prev.get("size") == st.st_size:
                _count_unchanged(prev, key, counts)
                continue
            try:
                raw = path.read_bytes()
            except OSError as e:
                print(f"FAIL {key}: read {ascii_only(str(e))}", file=sys.stderr)
                counts["failed"] += 1
                continue
            sha = hashlib.sha256(raw).hexdigest()
            if prev and prev.get("sha256") == sha:
                prev.update(mtime=st.st_mtime, size=st.st_size)
                if not args.dry_run:
                    save_state(state_path, state)
                _count_unchanged(prev, key, counts)
                continue
            why = bookkeeping_only_append(raw, prev) if prev else None
            if why:
                # State is NOT advanced: the next run compares against the
                # last good ship again, so a real line appended later ships.
                print(f"SKIP-BOOKKEEPING {key}: {why}")
                counts["skipped_bookkeeping"] += 1
                continue
            if args.dry_run:
                print(f"WOULD SHIP {key} {len(raw)} bytes {spath}")
                counts["would_ship"] += 1
                continue

            params = {"agent_id": args.agent, "host": args.host, "session_id": key,
                      "client_now": datetime.now(timezone.utc).isoformat()}
            if args.seat:
                params["seat"] = args.seat
            try:
                resp = client.post(
                    "/transcripts", params=params,
                    content=gzip.compress(raw), headers=headers)
            except httpx.TransportError as e:
                print(f"FAIL {key}: {ascii_only(str(e))}", file=sys.stderr)
                counts["failed"] += 1
                down = True
                print(f"STOP {key}: transport error, {len(candidates) - i - 1} "
                      f"candidate(s) left for the next run", file=sys.stderr)
                break

            if resp.status_code == 409:
                detail = resp.json().get("detail", {}) if resp.headers.get(
                    "content-type", "").startswith("application/json") else {}
                print(f"CONFLICT {key}: {ascii_only(str(detail.get('reason', resp.text)))} "
                      f"(server {detail.get('existing_sha256', '?')[:12]}, "
                      f"file {sha[:12]})", file=sys.stderr)
                counts["conflict"] += 1
                files_state[spath] = {"mtime": st.st_mtime, "size": st.st_size,
                                      "sha256": sha, "session_id": key, "status": "conflict",
                                      "at": datetime.now(timezone.utc).isoformat()}
                save_state(state_path, state)
                continue
            if resp.status_code != 200:
                print(f"FAIL {key}: HTTP {resp.status_code} {ascii_only(resp.text[:300])}",
                      file=sys.stderr)
                counts["failed"] += 1
                continue

            body = resp.json()
            status = body.get("status")
            if status == "paused":
                print(f"PAUSED {key}: server capture gate is paused; will retry next run",
                      file=sys.stderr)
                counts["paused"] += 1
                continue
            if status not in ("archived", "replaced", "unchanged"):
                print(f"FAIL {key}: unexpected status {status!r}", file=sys.stderr)
                counts["failed"] += 1
                continue
            manifest = body.get("manifest") or {}
            if body.get("held") and int(manifest.get("held_for_clock") or 0) > 0:
                # Not stored as shipped: same mtime and size must not skip it
                # next run, or a file that never grows never ships its lines.
                print(f"HELD-CLOCK {key}: {manifest.get('held_for_clock')} line(s) held, the "
                      f"server does not trust this machine's clock; re-sent next run",
                      file=sys.stderr)
                counts["held_clock"] += 1
                continue
            redactions += int(manifest.get("redactions_applied") or 0) if status != "unchanged" else 0
            bad_lines += int(manifest.get("bad_lines") or 0) if status != "unchanged" else 0
            counts[status] += 1
            files_state[spath] = {"mtime": st.st_mtime, "size": st.st_size, "sha256": sha,
                                  "session_id": key, "status": status,
                                  "at": datetime.now(timezone.utc).isoformat()}
            save_state(state_path, state)
            print(f"{status.upper()} {key} {len(raw)} bytes"
                  + (f" pointer={body.get('pointer')}" if body.get("pointer") else ""))
    finally:
        if client is not None:
            client.close()

    shipped = counts["archived"] + counts["replaced"] + counts["unchanged"]
    trouble = counts["failed"] + counts["conflict"] + counts["paused"] + counts["held_clock"]
    if counts["held_clock"]:
        print(f"CLOCK: {counts['held_clock']} file(s) held because the server does not trust "
              f"this machine's clock (now {datetime.now(timezone.utc).isoformat()}, more than "
              f"60 s from the server's); fix the clock, they ship on the next run",
              file=sys.stderr)
    print("summary: " + " ".join(f"{k}={v}" for k, v in counts.items())
          + f" not_a_session={skipped_unrecognized} redactions={redactions}"
          + f" bad_lines={bad_lines} candidates={len(candidates)}")
    if down and shipped == 0:
        return EXIT_DOWN
    return EXIT_PARTIAL if trouble else EXIT_CLEAN


if __name__ == "__main__":
    sys.exit(main())
