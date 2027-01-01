# Changelog

## Unreleased

## v4.29.4 — the redactor hides secrets in JSON inside a string, the tail of a private key and a value the words before it give away; odd transcript lines no longer stop an upload; MCP bridge 2.44.1 pulls before it commits (2026-12-31)

This release tags the 14 entries in this section (all Fixed), everything
on `master` since v4.29.3 as of this release. The changes made for the
release itself are the version numbers. The MCP bridge is 2.44.1 (the two
MCP bridge entries). The Claude Desktop bundle (`mnemo-cortex.mcpb`) is
unchanged and still holds bridge 2.43.1.

**Upgrading?** Update the server and restart it. At that start every
archived transcript is redacted again under the new rules
(`REDACTION_VERSION` 8 → 12, in one go), in the background while the
server is already answering (the Redactor entries say what is skipped).
Only archived transcripts are redacted again: a memory or a fact saved
before this release keeps the text it was saved with. A secret that was
readable before should be changed at its source; hiding it now does not
undo that. A bridge run from a checkout is loaded when the MCP client
starts, so restart the client to get 2.44.1. The Claude Desktop bundle
stays on bridge 2.43.1.

### Fixed

- Transcript archive: a text or a tool id of an odd type no longer stops an upload. A text block whose `text` was a number, a list or an object, or a tool result whose `tool_use_id` was a list, raised an error, and the session could not be archived. Such a text is now read as the strings in it, joined by line breaks; numbers and the key names of an object are left out, and with no string in it there is no turn. A tool result whose `tool_use_id` is no string keeps its text and has no tool name. The stored line stays as it was. Also: under a capture pause, an event time that falls in year 0 or year 10000 once it is turned into UTC raised an error too; the line is now withheld like any other, and its placeholder carries no time.
- Transcript archive: a line nested too deep no longer stops an upload. It raised a `RecursionError`, and the session could not be archived. The stored line is now `{"unread":"[REDACTED:unsettled]"}`, counted once as `unsettled`, and the lines around it are untouched. The cost: nothing else of that line is kept, and its turn is lost. In our check (Python 3.14) a line with 300 lists inside each other was still stored as it was, and one with 1200 was not.
- Transcript archive: half an emoji no longer stops an upload. A text cut in the middle of an emoji can leave half of a surrogate pair, which is legal in JSON but cannot be written as UTF-8; the upload raised an error. A line with nothing to hide is now stored byte for byte, and a line in which something was hidden is written with ASCII escapes, the half kept. The turns, and the title and folder of the session, show a `?` in its place.
- Redactor: a secret in JSON inside a string is now hidden by its place in that JSON. A string that is, as a whole, a JSON object or array is walked as the object or array it holds, and so are the strings inside it, up to 6 levels of strings inside strings. These were readable before and are now hidden: a password two or more strings deep, a number under a credential name (`"{\"password\": 88123457}"`), a list under one, a name/value record, and the earlier value of a key that is there twice. `REDACTION_VERSION` 11 → 12: archived transcripts are run through the new rule again at the next server start (skipped: the archive of an agent configured read-only, and a stored file that cannot be read). A string with nothing to hide comes back the same. One that this walk rewrites comes back with default spacing and ASCII escapes, without the earlier values of a repeated key, and with `1e999` as `Infinity`; one in which the text patterns alone hid everything keeps its spacing. `unsettled` counts each `[REDACTED:unsettled]` a string gained, and where a text pattern already hid a value under a credential name, the marker of that pattern stays (`[REDACTED:openai]`). Known limits, these stay readable in a string that is not one whole JSON value: a number, a list or a name/value record under or with a credential name, and the earlier value of a repeated key. Seen with a line or a word before the JSON, a word behind it, two JSON lines, a comma too many, and JSON that is cut off; not every value was tried with every form. The cost, text that is no secret and goes too: a string 7 levels down that is still JSON becomes `[REDACTED:unsettled]`, whatever it holds; so does a JSON string with a number of more than 4300 digits, or one nested too deep to walk (1200 lists inside each other in our check); and so does a JSON string with counts such as `"password=": 12` beside a field that is hidden. Many small JSON strings with a password in each are slower: 1500 of them in one list took 0.74 s, 0.04 s before, on our machine. On 15,678 lines of our own session files, all changes since v4.29.3 together took 287 s against 254 s; 9 stored lines came out different, all of them texts about redaction.
- Redactor: the tail of a private key is now hidden when its BEGIN line is missing. A key whose head was cut off (the last lines of a key file, a clipped tool result, a key split over two strings) kept its body lines readable, because the rule for private keys starts at the BEGIN line. `redact_text` now also starts at each `-----END ... PRIVATE KEY-----` line and walks back over the body lines above it: across line breaks and tabs (JSON-escaped ones too), spaces, a line number of up to 7 digits with nothing, a tab, a `:`, `-`, `>`, `|` or an arrow (`→`) behind it, a `>`, `|`, `-`, `:` or arrow that starts a line, and markers already there. The body and the END line become one `[REDACTED:private-key]`. The rules that were there are unchanged and finish first, the ones that read two neighbouring strings of a list included. `REDACTION_VERSION` 10 → 11: archived transcripts are run through the new rule again at the next server start (skipped: the archive of an agent configured read-only, and a stored file that cannot be read). Known limits, these stay readable: body lines with no END line after them; everything further than 32768 characters above the END line, line breaks counted, and a single run that reaches that far; a short plain word between body lines stops the walk, and what is above it stays; the whole tail when each line carries something else beside the body: a `#` or `*`, a second `>`, quotes, colour codes, a file name before the line number (`key.pem:12:`), a line number of more than 7 digits with a `:`, `-`, `>`, `|` or arrow behind it, a line number and then a quote sign (`9:> `), or an arrow written as `\u2192`; what stands above a slash written as `\/`; and a PGP private key block. The cost, words that are no secret and go too when they stand right above such an END line or right above the body: a word or a path of 16 or more characters, with the one plain word that stands between it and the END line (`file` in `/home/me/documents/keys file`), and a short word with a digit, a `/`, `+` or `=`, or an inner capital (`and/or`, a line of `=====`, the `2` of `Step 2`, `OpenSSL`, a line that holds only `10:30`); an END line with only a line number before it becomes a marker; a name that is glued to a marker above the body goes with it; and a text with more than 8 such END lines that each open the way for the next becomes `[REDACTED:unsettled]` as a whole.
- Redactor: a placeholder that holds a secret is no longer taken for a placeholder. Behind a flag or a credential name in a list, and under a credential name in a dict, `<...>` is spared (`<your password>`), but `<hunter2 ghp_...>` lost only the part that looks like a key and kept the rest readable; under a credential name the same went for a path with a key in it. Such a value now goes whole. In a list, a value behind a string that ends in `Bearer` is now hidden too when redacting that string took the word `Bearer` away (it stood right after a private key, or was itself hidden as a value: `token=Bearer`), and so is a value behind a flag or a credential name that itself looks like a key (`--sk-or-...-token`). The cost: a real placeholder with a marker in it goes as well.
- Redactor: a value that only the words before it give away is now hidden. `tool --password X` and `tool --api-key X`, `Authorization: Basic X` (the first word behind any scheme that is not Bearer, or behind no scheme at all), the same flag or a credential name as the list element before the value (`["--token", "X"]`, `["X-Api-Key", "X"]`, `["Bearer", "X"]`) and a name/value record (`{"name": "API_KEY", "value": "X"}`) all kept X readable. The patterns that were there are unchanged and run first; the new ones read only what those have finished with. `REDACTION_VERSION` 9 → 10: archived transcripts are run through the new rule again at the next server start (skipped: the archive of an agent configured read-only, and a stored file that cannot be read). Known limits, these stay readable: everything after that first word in a header (`Digest username="a", response="X"`); the part of a flag's value behind a backslash, or behind a quote inside an unquoted value, and all of it when fewer than 6 characters stand before that; a short flag (`-p X`, `-pX`, `-u user:X`); in text, a plain lowercase word under 16 characters behind a flag or in the header, and a value under 6 characters behind a flag; `--token: X`; `--authorization Basic X`, in text or as list elements; a header whose name only ends in authorization (`X-Authorization: X`); behind `Authorization:`, a value of 15 or fewer characters with no scheme word, one under 8 behind a scheme word, and a Bearer token under 20; a header split over list elements (`["Authorization: Basic", "X"]`); a list of arguments written as JSON inside a string; and a `value` that is itself a list or a dict. The cost, words that are no secret and go too: a list of exactly two strings whose first is a credential name loses the second even when it is no secret, unless it is a credential name itself, a placeholder or an environment reference (`["SORT_KEY", "created_at"]`, as `{"SORT_KEY": "created_at"}` already did); usage text loses a word of 6 or more characters behind such a flag (`[--password PASSWORD]`, with the bracket); and `Authorization: Basic Authentication` loses its second word.
- Redactor: a vendor key split by a line break or spaces is now hidden wherever it starts. The split-key step continued after its whole loose match, so a wrapped key that began inside another match could be missed: the rest of it stayed readable behind the marker of the key before it, or, behind a bare prefix such as `hf_x` and a few short words, all of it did. `redact_text` now notes the place of every piece of every such key in the text it is given, moves the places along with each replacement, and hides what still stands there once the patterns have settled. It goes by place, not by text, so the same word elsewhere is left alone. `REDACTION_VERSION` 8 → 9: archived transcripts are run through the new rule again at the next server start (skipped: the archive of an agent configured read-only, and a stored file that cannot be read). The archive holds text that was already redacted: where the old rule hid the first part of a key and left the rest, that rest no longer looks like a key and stays, also when the same file is uploaded again afterwards. On a sample of our own transcripts the redactor took about a quarter longer. Known limits: a key broken into more than five pieces, or with a later piece of only lowercase letters, can stay shown in part or whole; only the first 256 characters of a piece are read, so the rest of a longer one stays shown; a wrapped key right behind a literal `\n` (JSON-escaped text) is not seen; a plain word that follows a key can be taken for its next piece, now in a few more places than before (`Then` in `key key Then restart`); and wrapped keys glued to each other with nothing between them are not told apart: they can stay shown, or a long row of them can reach the cap, where the whole text becomes `[REDACTED:unsettled]`.
- MCP bridge: a checkpoint or a session end in a brain clone that was behind its remote committed on top of the old state, had its push refused, and left the clone diverged, so every later pull failed too. Both now pull before they commit. When a push is still refused because the remote moved, the bridge (also after `write_brain_file`) rebases the local commit once and pushes again, and the status line says so. A rebase that fails is undone; if it cannot be undone, the status line says the clone is stuck in the middle of it and how to get it out by hand. A push that fails is now reported with git's own error line. Nobody's uncommitted work is stashed, whatever the clone's autostash settings are. Limits that stay: with uncommitted changes to tracked files, or with an unpushed merge commit, the clone is not rebased, and the status line says that; one clone shared by several agents is not locked against two of them writing at once; offline, a checkpoint can wait for up to three network timeouts (15 seconds each) before it answers.
- MCP bridge: when the remote itself declines a push (a protected branch, a secret scan, a hook on the far side), the status line now gives the remote's own words after git's error line, at most 400 characters of them, and, when the clone is not behind, tells the reader to fix what the remote names; it used to advise a pull or rebase there. A rebase that fails is now reported with git's error line where git had put it right after its progress text; the status line used to show one of git's hint lines there.
- Transcript shipper (`tools/transcript-ship.py`): the lines a Claude Desktop relaunch appends no longer send a whole file again. A relaunch appends seven line types and the skip list knew one, so whole files went up again and an hourly run could hit its time limit. Skipped now too: `data-flow-records` and `api-request-route`; `atis-latch` with an empty `atis`; and `last-prompt`, `custom-title` and `agent-name` when the line has no text field, or when its whole text already stands in a shipped line of the same type. Anything else sends the file. A line whose `type` is a list or an object now sends the file too; it raised `TypeError` and ended the run.
- Transcript archive, server on Windows: an upload whose earliest or latest time is one Windows cannot convert (for example in the year 3500) is now answered normally. It was answered with an error (500) each time it was sent; the transcript was stored, but the session got no memory in recall. Send the file again after the update and it gets one. Only uploads whose line times are not clock-trusted were affected, such as those from a shipper that does not send its clock (`client_now`).
- Recall: a memory dated in year 0 no longer stops a recall. A `/writeback` can carry its own timestamp, and one that falls in year 0 once it is turned into UTC (`0001-01-01T00:00:00+14:00`) is stored; the next `/context` that found the memory was answered with an error (500), because the warning that an old memory should be checked could not write its date. The recall is now answered, and the warning says `from an unknown date`. On Windows a date before 1970 was enough to make that warning fail; it now shows the date. Only memories of a category that warns by age can have met this, `topology` in our check.
- Claude Code sync (`integrations/claude-code/mnemo-cc-sync.py`): a line time outside the years 2020 to 5138 in a session file no longer holds up that file or the run. A time in year 0 or year 10000, once in UTC, ended the whole run, so files changed later were not synced either. One in the year 60 made the server refuse the batch (422); with a capture pause on record for the tenant, the batch was not sent again but left in the `422-spool` folder. Such a line is now sent as a line without a time, with the rest of its batch. Also, on Windows, a time in the year 3500, which is inside that range, raised an error and its file was not synced; it is now sent with its time. The cost: near a capture pause it is judged like any line without a time, and can be withheld.

## v4.29.3 — the redactor hides a value left behind a name it took; MCP bridge 2.44.0 says when the checkout is not the deployed commit; the transcript shipper stops at a dead link (2026-12-25)

This release tags the 3 entries in this section (1 Added, 1 Changed,
1 Fixed), everything on `master` since v4.29.2 as of this release. The
changes made for the release itself are the version numbers. The MCP
bridge is 2.44.0 (the Added entry). The Claude Desktop bundle
(`mnemo-cortex.mcpb`) is unchanged and still holds bridge 2.43.1.

**Upgrading?** Update the server and restart it. At that start every
archived transcript is redacted again under the new rule, in the
background while the server is already answering (the Fixed entry says
what is skipped). Only archived transcripts are redacted again: a
memory or a fact saved before this release keeps the text it was saved
with. A secret that was readable before should be changed at its
source; hiding it now does not undo that. A bridge run from a checkout
is loaded when the MCP client starts, so restart the client to get
2.44.0. The Claude Desktop bundle stays on bridge 2.43.1.

### Added

- MCP bridge 2.44.0: an optional deployed-head check. With a record of the deployed commit (`MNEMO_DEPLOYED_HEAD_FILE`, else `~/.config/agentb-server/deployed-head`), the bridge compares it with the checkout it runs from once per start and says so on stderr and at the top of `agent_startup` when they differ or the checkout has tracked changes. It never refuses to start; with no record it is off and silent.

### Changed

- `tools/transcript-ship.py`: a run now stops at the first transport error (a timeout included) instead of trying every remaining file against a dead link. That file counts as failed, a `STOP` line names it and how many files were left, the summary still prints and unsent files keep their state. New `--connect-timeout` (default 10 seconds); `--timeout` is now the read timeout (the longest wait for data from the server during one upload) and its default went from 300 to 120 seconds. HTTP-level failures (a non-200 answer, a 409, a paused server) still go on to the next file. Exit codes are unchanged.

### Fixed

- Redactor: a value left behind its taken name is now hidden. When a vendor key, a key fragment or a URL password ended right before a `NAME=value` (a key on one line and `DB_PASSWORD=...` on the next, a key used as the name in `key=value`, a key inside a connection URL), a pattern took the NAME as part of the secret and the value stayed readable right after the marker. `redact_text` now runs its patterns until a pass changes nothing, then hides a value that sits right after a marker and `=` or `:` (new kind `orphan-value`; left alone: an absolute file path, a `<placeholder>`, an environment reference such as `$NAME`, a run of eight or more `x` or four or more `*`, a value that is already a marker, and a value behind an `orphan-value` marker itself), and repeats both until the text is settled, so a second call finds nothing new. Text that is still changing after 8 changing passes of either step fails closed: the whole text becomes `[REDACTED:unsettled]`, counted as `unsettled: 1`, and a caller that passes many lines gets that one marker for all of them. The counts are replacements made over all passes, so one secret can count more than once. `REDACTION_VERSION` 7 → 8: archived transcripts are run through the new rule again at the next server start (skipped: the archive of an agent configured read-only, and a stored file that cannot be read). Known limits, unchanged by this fix and pinned by tests: a quoted value is cut at a backslash; a value behind a redacted JSON key; `marker => value`; a quoted YAML name under a credential name; the tail of a second line-wrapped token behind a wrapped key.

## v4.29.2 — a Cortex Stick sync no longer deletes what it could not read; Windows file-lock fixes; the transcript shipper skips bookkeeping-only changes (2026-12-10)

This release tags the 8 entries in this section (1 Changed, 7 Fixed), all
merged to `master` after v4.29.1. The changes made for the release itself
are the version numbers. The MCP bridge (2.43.1) and the Claude Desktop
bundle are unchanged from v4.29.1: the bundle attached to this release is
the same file.

**Upgrading?** If you carry a Cortex Stick between hosts, update every
host before the stick's next visit: the first Fixed entry stops a sync
from deleting the other side's copies of files under a folder it could
not list. On Windows, a file another program holds open no longer fails
the server's capture checks, and its file writes are retried (the next
two Fixed entries; the second lists what is not covered yet).

### Changed
- **Packaging: the license is an SPDX expression (PEP 639).**
  `pyproject.toml` now says `license = "MIT"` with
  `license-files = ["LICENSE"]`, in place of the `license = {text = "MIT"}`
  table that setuptools deprecated (its build warning gives 2027-02-18 as
  the deadline). The `License :: OSI Approved :: MIT License` classifier is
  gone, as the packaging guide asks. The build now needs
  `setuptools>=77.0.3` (was `>=68.0`); older setuptools cannot read the new
  form. The built package's metadata carries `License-Expression: MIT`.

### Fixed
- **Cortex Stick: a folder the sync cannot list is no longer read as
  "everything in it was deleted".** The scan used `glob` and `rglob`,
  which drop a folder they cannot list without raising an error. Every
  file below it was then missing from the scan, and a missing file is
  what a delete looks like, so the sync removed the other side's copies.
  The scan now lists each folder itself and names any it cannot list;
  `stick sync` and `stick repair` treat every path they know below such
  a folder as unknown: skipped in this pass and carried forward
  unchanged. A sharded folder on the stick that cannot be listed stops
  the pass and names the folder (its records share no path prefix to
  skip by). On POSIX an unlistable stick folder is refused at the opening
  verify; on Windows, where such a folder still opens its files by name,
  the scan does the protecting.
- **Windows: a refused delete of the capture pause file no longer fails
  requests or leaves capture paused.** When the last capture pause ends,
  the gate deletes `capture-pause.json`. Windows refuses that delete
  (WinError 32) while any reader holds the file, and the
  `PermissionError` escaped: every gate check (ingest, writeback, chat
  save, transcript upload, status) answered 500 until the file could be
  deleted, and a refused delete at resume left the pause on. The gate now
  remembers the text it meant to delete, reads exactly that text as "no
  pauses", and tries the delete again on each later read. A new pause
  writes different text and is read normally.
- **Windows: an atomic file write no longer fails while a reader has the
  file open.** `atomic_write_text` / `atomic_write_bytes` (records, the
  capture pause file, transcript manifests, stick metadata and others)
  write a temp file and swap it in with `os.replace`. Windows refuses that
  swap while any other handle has the file open, and Python's `open()`
  always opens that way, so a server write of a record the stick sync was
  reading at that moment failed with `PermissionError`. On Windows the
  swap is now retried for up to 1 second (`REPLACE_RETRY_DEADLINE_S`),
  starting at 10 ms and doubling to 100 ms between tries; a file still
  held open after that raises the `PermissionError`. Other systems are
  unchanged. The Cortex Stick's own file copies (plain stick and
  encrypted, in both directions, conflict backups included) now use the
  same retry (`fsutil.replace_with_retry`), so a pull that lands a changed
  record on the host no longer stops part-way because the server was
  reading that record. A pull that deletes a host record (deleted on the
  other host) retries the delete the same way (`fsutil.unlink_with_retry`,
  same deadline and waits): Windows refuses to delete a file that is open
  (WinError 32), and the sync used to stop there. A reader still holding
  the record after the deadline still stops the sync, loudly: the record
  stays on the host and the stick's manifest keeps its generation, the
  error says how many of the pass's stick writes had already landed, and
  the next sync after the reader lets go resumes and finishes the delete.
  Not covered yet, each still replacing, renaming or deleting the file
  with no retry: the trajectory `recall_stats.json` (a failed write there
  is logged and the recall goes uncounted); Passport's YAML writes; the
  stick's layout move between folders on the stick itself; and files
  that only an outside
  program (a virus scanner or a backup tool) would hold open, such as the
  stick-side delete of a record deleted on the host, the watcher's
  position file, the transcript shipper's state file and the vector
  index's pending list.
- **Vector index: a failed open no longer leaves the index file open.**
  If opening a tenant's `vec_index.sqlite` failed partway (loading
  sqlite-vec, the schema step, or the one-time unit-norm migration), the
  half-opened store was never returned, so its sqlite connection stayed
  open until garbage collection. On Windows that kept the file locked, so
  the tenant folder could not be renamed or removed after the error. The
  connection is now closed before the error is raised.
- **CLI: `mnemo-cortex start` printed the wrong URL when the config set
  another port.** It printed `http://localhost:{--port or 50001}`, so with
  no `--port` flag and a config `server.port` of, say, 51234, the line
  named 50001 while the server listened on 51234. `status`, `test`, the
  watcher's default `MNEMO_URL` and `refresh` also knocked on 50001. They
  now all use the port the server binds (`MNEMO_PORT` if set, else the
  config's `server.port`), read through one shared function, and a
  watcher that `start` launches follows `--port` too. `watch --backfill`
  posts its catch-up to the same URL the watcher is given.
- **CLI: `mnemo-cortex watch` named a folder it might not watch, and a
  fleet nickname.** It always printed `~/.openclaw/agents/main/sessions/`,
  even when `OPENCLAW_SESSIONS` pointed the watcher somewhere else, and it
  told every user "Every exchange Rocky has is now auto-captured." It now
  prints the folder the watcher really reads, and the line says "New
  exchanges in those sessions are now auto-captured."
- **Transcript shipper: a session file whose only change is appended
  bookkeeping is no longer re-sent.** A Claude Desktop relaunch appends
  one `cost-state` line (cost and duration totals, no turn) to every
  session file it holds, and `tools/transcript-ship.py` re-sent each of
  those files whole; on one host that was about 105 MB in a single run.
  A file is now skipped (`SKIP-BOOKKEEPING`, counted as
  `skipped_bookkeeping` in the summary line) when the bytes of its last
  good ship are unchanged and everything after them is whole, parseable
  lines of an allow-listed bookkeeping type (only `cost-state`). Its
  state is not advanced, so the next real line ships the whole file.
  Anything else (an unknown line type, a torn last line, a shrunk or
  rewritten file, a conflict) is sent as before.

## v4.29.1 — the first release built for PyPI; a fresh install no longer answers 500; a slow write is stored once, not twice; fewer `/health` stalls (2026-12-04)

This release tags the 11 entries in this section, all merged to `master` after
v4.29.0. It is the first release built to go on PyPI: `pip install
mnemo-cortex` installs the server and the CLI, and the README's install
guide says what the package leaves out. The changes made for the release
itself are the version numbers, the README (its images and links now use
full GitHub addresses, so they also work on PyPI, plus a pip install
line), the MCP bridge version (2.43.1, for the write-timeout fix below)
and the rebuilt Claude Desktop bundle.

**Upgrading?** If a fresh install answers 500 to every request, this
release fixes it (the first Fixed entry). If you use the Claude Desktop
bundle, reinstall `mnemo-cortex.mcpb` from this release.

### Changed
- **CI: every CI job now also runs every night on master, and can be
  started by hand.** CI installs Mnemo's dependencies at their newest allowed
  versions, as a fresh install does. Until now it only ran when someone
  pushed, so a new upstream release that breaks a fresh install (as
  `opentelemetry-api` 1.46.0 did on 2026-12-04) could go unseen for days on a
  quiet week. The nightly run catches it within a day.

### Fixed
- **Install: a fresh install on or after 2026-12-04 answered 500 to every
  request.** `opentelemetry-api` 1.46.0, released that day, made the arguments
  of `get_logger` keyword-only. FastAPI 0.165.x passes them by position in its
  built-in telemetry, so each request died with `TypeError: get_logger() takes
  1 positional argument` before it reached any handler. FastAPI pulls
  `opentelemetry-api` in with no upper bound, so new installs got the broken
  pair. `pyproject.toml` now caps `opentelemetry-api` below 1.46. Installs made
  before that day are not affected. If you installed that day, upgrade from
  this commit or run `pip install "opentelemetry-api<1.46"` in the server's
  environment and restart it. The cap comes off when a FastAPI release works
  with 1.46.
- **Host: about once every 30 s one `/health` call waited 0.3 to 0.8 s for
  a provider probe (#7655).**
  `/health` ran the reasoning and embedding health probes (for OpenRouter a
  `GET /key`, up to 10 s if the provider is slow) whenever their 30 s cache
  ran out, so the caller that arrived then waited for the network. The probes
  now run in a background task every 30 s, both at once, each capped at 8 s;
  `/health` returns the last result and makes no provider call. The first
  probe runs before the server serves, alongside the startup embedding check
  and under the same 8 s cap, so start stays within that cap (a slow remote
  provider can now hold start up to 8 s, where it used to hold the first
  `/health` call instead). A probe that fails,
  raises or times out reports unhealthy; a provider going down shows within
  one refresh (at most 30 s plus two probe times).
- **Host, mostly Windows: every provider call blocked the server for about
  0.2 s while it loaded the CA certificate bundle (#7670).**
  After the #7655 fix, the live Windows host still paused about 0.3 s every
  30 s at idle (max 0.368 s in 346 `/health` calls), and once 2.08 s when a
  refresh landed inside an upload. Each provider call (generate, embed,
  health probe) built a new HTTP client, and each new client loaded the CA
  bundle synchronously on the event loop: about 200 ms on that host (Python
  3.12.10, httpx 0.28.1, OpenSSL 3.0.16: 195 to 203 ms per client, 190 to
  219 ms for the TLS context alone), about 4 ms on Linux. Every HTTP client
  the server and the providers build (generate, embed, health probes, query
  expansion, Jev) now shares one TLS context, built once per process: the
  server builds it at startup before serving, and a CLI that never starts
  the server builds it on first use. The one-shot requests in the CLI,
  doctor, health, watcher and refresher are covered by the next entry (#7703). Certificate checks are unchanged (same `SSL_CERT_FILE` /
  `SSL_CERT_DIR` / certifi order as httpx's default), and so is every timeout.
- **Client side, mostly Windows: every one-shot request from the CLI,
  `doctor`, `health`, the session watcher and the refresher loaded the CA
  certificate bundle again, about 0.2 s each (#7703).**
  These calls (`httpx.get` / `httpx.post`) built a throwaway client and a new
  TLS context every time; the session watcher paid it on every exchange it
  posted to `/ingest`, for as long as it ran. All 24 of them now pass the
  same shared TLS context as the server (above), built once per process on
  first use: a `mnemo-cortex test` run that makes four requests loads the
  bundle once. The helper lives in its own small module so the watcher and
  refresher, which also run as plain scripts without the package installed,
  can still load it. URLs, headers, timeouts, error handling and certificate
  checks are unchanged.
- **Host (Linux and macOS; off on Windows, see below): endpoints still
  crawled during a big transcript upload, about 0.27 s per `/health` on the
  live host after the #7605 fix (#7620).**
  The upload is redacted in a worker thread, and each time the event loop
  needed the GIL back it waited out a full switch interval (5 ms), about 19
  times per `/health` call. On Linux and macOS, `redact_text` now releases the GIL on purpose
  (`time.sleep(0)`) at the start of every non-empty call off the event loop, so a
  waiting thread gets it at once. On IGOR, during a 3 MB upload, `/health`
  went from about 0.14 s to about 0.03 s per call (mean); the upload
  takes about 20 to 25% longer. A thread that runs an event loop never yields, and what is
  redacted is unchanged (pinned by a test against the old output).
  **The hand-off is off on Windows (#7637):** on the live Windows host
  (Python 3.12.10) it made `/health` slower during a ~3 MB upload, not
  faster: mean 0.273 s (max 0.547 s) without it, against 0.607 s, 0.451 s
  and then a run of 4.916 / 0.592 / 0.543 s with it. Why is not known yet.
  Windows hosts stay at the #7605 level; Linux and macOS keep the hand-off.
- **Host: `/health` stalled for seconds during a big transcript upload (#7605).**
  Redaction of the upload runs in a worker thread that holds the GIL. The
  `/health` handler globbed and stat-ed every session file on the event loop,
  and each of those calls waited for the GIL back, so `/health` took about
  5 s at the hourly ship and, on 2026-12-03, long enough for the watchdog to
  kill a busy, healthy host mid-upload. `/health` now does no disk work on
  the event loop: the hot/warm/cold counts come from a value a background
  task refreshes off the loop every 30 s (so they can be up to 30 s plus one
  count old), and the capture-pause file is read in a worker thread. The
  response shape is unchanged. A test fails if `/health` globs, lists or
  stats anything on the event loop thread.
- **Bridge: an auto-capture batch could be stored twice (#7525).** The bridge
  gave every request 10 s, but the server waits up to 30 s
  (`LOCK_DEADLINE_S`) for a record lock another process holds. A `/writeback`
  that waited past 10 s was aborted on the client and still written by the
  server, and the capture buffer's retry then stored the same entries again
  under a new id (probed: a 15 s lock hold gave 2 sealed copies, a 5 s hold
  gave 1). `/writeback` calls now wait 40 s; reads stay at 10 s. The longer
  wait covers `/writeback` only: the bridge's other lock-taking posts
  (`/trajectory/save`, `/memories/demote`, `/facts*`) are not retried
  automatically, so they stay at 10 s. A test fails if the write timeout is
  not above the server's lock deadline, and a regression test replays the
  probe on a real server with a short injected lock deadline.
- **cc-sync: a Claude Code batch could be stored twice (#7545).** Same cause
  in `mnemo-cc-sync.py`: `POST /writeback` waited 15 s, kept its offset on a
  timeout and re-sent the batch next tick, while the server still finished the
  first write when the lock freed (probed with the real sync: a 20 s lock hold
  gave 2 copies, a 5 s hold gave 1). Its summary is a routine log and it sends
  no timestamp, so the near-duplicate hold is skipped and the ids differ. The
  write now waits 40 s (`WRITE_TIMEOUT_S`); the pause-window read stays at
  15 s. A test fails if the write timeout is not above the lock deadline, and
  a regression test runs the sync's real `main()` twice on a real server with
  a short injected deadline.
- **cc-sync: on a Windows pipe or log file, every batch was stored again each
  tick (#7554).** The success line printed an arrow (`→`) that a cp1252
  stdout cannot encode. The write was already stored, the print raised, and
  the offset was never saved, so the next tick sent the same batch again
  (probed with the real script and `PYTHONIOENCODING=cp1252`: 2 copies after
  two ticks, rc 1 both times). The line now prints `->`, and stdout and stderr
  use `errors="backslashreplace"`, so no character can make a print skip the
  offset save. A regression test runs the real script twice as a subprocess
  on a cp1252 stdout, once with a non-ASCII session id.
- **seed-facts: on a Windows pipe or log file, seeding stopped after the
  first held, overwritten or rejected fact (#7589).** `tools/seed-facts.py`
  prints an arrow (`→`) after a save that a lock held, that overwrote a value
  or that the server rejected, and a box rule (`─`) under the totals; a
  cp1252 stdout cannot encode either. The save was already sent, the print
  raised `UnicodeEncodeError`, and the loop ended, so every later fact was
  never seeded (probed with the real script and
  `PYTHONIOENCODING=cp1252`: 1 of 3 facts reached the server). stdout and
  stderr now use `errors="backslashreplace"`, so the glyphs print as `\u2192`
  and `\u2500` there and the loop runs to the end. A regression test runs the
  real script as a subprocess against a stub `/facts` server on 127.0.0.1,
  with a utf-8 control.

## v4.29.0 — catch-up release: default model off the retired gemini-2.5-flash; Cortex Stick schema 2 and resumable sync; a demoted memory stays demoted (2026-12-01)

This release tags what was already on `master`. The 37 entries below this
one, down to v4.28.4, were merged between 2026-11-13 and 2026-11-29 and were
in no tagged release until now. Each keeps its own date and detail; this
entry is the short version. The only changes made for the release itself are
the version number and the rebuilt Claude Desktop bundle.

**Upgrading? Two things to read first.**
- **The default model.** OpenRouter and Google retired `gemini-2.5-flash` on
  2026-12-01, and v4.28.4 and earlier ship it as the default. If your config
  names it, change that `model:` line to `google/gemini-3.8-flash`
  (OpenRouter) or `gemini-3.8-flash` (Google) and restart. Details and
  prices: the 2026-11-28 "default model" entry below.
- **Cortex Stick users: update every host before the stick visits it.** The
  first real sync on an updated host moves the stick to schema 2. A host on
  an older Mnemo then refuses that stick and writes nothing. Details: the
  2026-11-29 "schema 2" entry below.

**What is in it.**
- **Cortex Stick.** Memory files live in up to 256 sub-folders (schema 2),
  so a FAT32 or exFAT folder no longer fills. A sync that stops part-way
  resumes on the next sync. One file the stick cannot read no longer kills
  the sync and is never read as a delete. The stick refuses before any write
  when a folder would overflow. The Windows eject says why it failed.
- **Demoted memories stay demoted.** Recall never serves one, a re-send
  leaves it demoted, and a demoted memory no longer blocks a new save as its
  near-duplicate.
- **Two processes, one store.** One lock per record: a second process can no
  longer lose the server's update to a memory or trajectory file, and a
  closed server lets go of its lock files.
- **Vector index.** `/vec/status` counts index rows whose record is gone;
  `POST /vec/backfill?prune_orphans=true` removes them, archived first.
  Recall no longer serves a memory whose file is gone. A hosted embedding
  model gets the index's size, and a wrong size stops the server at startup
  instead of failing later.
- **Models.** New defaults (see above). Save-time classification and query
  expansion run on a small fast model, and a reply cut at the token cap is a
  miss, not an answer.
- **Dreamer.** Each dream is saved once; a dream whose save failed is saved
  on the next run; the nightly run tries once more when it fails.
- **Capture.** Clients send their seat and clock; a capture pause is a
  window on event time, per seat.
- **Installer and CLI.** The robot installer's service runs on the settings
  the installer writes and backs off when the server keeps failing to start.
  `mnemo-cortex health` no longer prints "0 memories". A read that names an
  unknown agent creates nothing on disk.
- **Docs.** The agent guides (`llms.txt`, `robot.info`, README) are held to
  the code by tests.
- **Claude Desktop bundle** rebuilt on bridge 2.43.0 (it carried 2.42.0).
  If you installed the one-click bundle, install the one attached to this
  release over it.

Upgrade: pull, restart the server, then restart every MCP host that runs
the bridge.

## In v4.29.0 — the stick keeps memory files in 256 sub-folders (schema 2), so a FAT32 folder no longer fills; the first sync moves an old stick (2026-11-29)

**Problem.** A FAT32 folder holds at most 65,536 directory entries, and one
memory file costs 3. So an agent's memory folder on a FAT32 stick filled at
about 21,800 files. Since the folder-cap check, a sync then refused before
writing, but the stick could not carry that agent any further.

**Fix.**
- **Schema 2.** Memory and trajectory files go in up to 256 sub-folders
  named by two hex digits (the first two of the SHA-256 of the file name).
  One layout on every file system. A FAT32 folder now fills at about 5.6
  million files per agent, and the folder-cap check counts each
  sub-folder. Host folders do not change.
- **A one-time move.** The first real sync on an updated host moves an old
  (schema 1) stick: it marks the manifest schema 2 first, then renames each
  file into its sub-folder, then rewrites the manifest keys. Renames only:
  nothing is copied, rewritten or deleted. A move stopped part-way ("LAYOUT
  MOVE STOPPED PART-WAY ... No memory was lost") finishes on the next real
  sync; until then `stick repair` and dry runs refuse and ask for a real
  sync. A file found in both its old and its new folder stops the move by
  name and nothing is deleted. Lab times for 25,000 files: about 34 s on
  FAT32 mounted with `flush`, 5.5 s on exFAT. The warning's count is what
  that run moved: a resumed move reports only its own part.
- **Old hosts refuse until updated.** From the first step of the move, a
  host on an older Mnemo refuses the stick and writes nothing: "Stick
  schema is newer than this host's Cortex Stick tool". Update every host
  before the stick visits it. (An old `stick status` prints SYNC REFUSED but
  exits 0.) One old command does not check: an old `stick encrypt` on a
  moved or half-moved PLAINTEXT stick encrypts its files, leaves it
  mid-encryption, and then refuses. Nothing is lost; on an updated host, run
  `stick encrypt` again with the same passphrase: it finishes the move if
  one was left half done, then the encryption. An encrypted stick is not
  affected: the old command refuses it as "already encrypted" first.
- **`stick encrypt` checks the layout first.** It now refuses a newer
  stick, and a stick whose move was interrupted, before it writes anything
  (it used to rewrite files and then get stuck). Finish the move with a
  real sync, then encrypt. A RESUMED encrypt (the stick already
  mid-encryption, same passphrase) finishes an interrupted move itself.
- **The rough edge is closed.** On a stick a stopped sync left, a file whose
  host copy cannot be read and whose stick copy stops being readable before
  the first write no longer ends in a raw operating-system error. The plan
  remembers what it read for a skipped file, and a facts file that cannot be
  read stops the sync by name: "cannot read ... Nothing was changed".

**Docs.** `docs/cortex-stick.md`: the layout and why, the first-sync move,
update every host first, which stick folders stay unsplit and why none can
fill, and how to move a FAT32 stick to exFAT (copy off, format, copy back,
`stick repair`; never `stick init`).

**Tests.** `tests/test_stick_shards.py`: the layout, the move stopped at
each step and resumed by the same host and by the other host (compared
file-for-file with an unbroken run), an encrypted schema-1 stick, a stopped
sync's plan marker carried through the move, a file found twice, and the
rough-edge case. `tests/fat32_probe.py` (by hand, real vfat) now checks that
one file more than a flat folder could hold syncs into the sub-folders.

## In v4.29.0 — a stick sync that stops part-way resumes on the next sync instead of refusing until `stick repair` (2026-11-28)

**Problem.** A sync that stopped in the middle (a write the OS refused, a
yanked stick, a failed readback) left some files at their new version and the
manifest at the old one. The next sync refused the stick as a TORN
GENERATION until someone ran `mnemo-cortex stick repair`. That is what
stranded a host's stick on 11-27. Nothing was lost: every file the apply
pass replaces or removes on the stick is one the finished sync would have
replaced or removed anyway (proven per kind below). Only the manifest's
agreement was lost. The message after a stop was also wrong in two corners.
It was computed from manifest entries, not from the stick. And a facts or
fact-history readback failure escaped as a Python Traceback.

**Fix.**
- **Plan marker.** Before its first write, a sync writes
  `state/apply-<generation + 1>.json`: every manifest key it will change,
  with the stick hash now and the planned one (stick paths and hashes only).
  It is written like every truth file (tmp, rename, readback), and the
  folder-cap check counts it. While the manifest is still at that
  generation, the manifest check accepts a listed file at either hash (a
  planned delete may be missing). It says "interrupted at generation N,
  resuming", and the sync carries on. Every commit removes the marker. A
  marker for another generation is stale: ignored, then removed. A marker
  that cannot be read, or is not exactly the shape a sync writes, counts as
  no marker. A file at any third hash still refuses TORN, as before.
- **Plan and apply agree.** The apply pass skips (PARTIAL, the next sync
  carries it) any file whose host or stick hash moved since the plan. So it
  writes only what the marker and the folder-cap check counted. The facts
  file is one file: when a fact was saved since the plan, the marker learns
  the new hash before the write.
- **The stop message reads the stick.** Each planned file is old, landed,
  or neither. "K of M planned stick write(s) had landed (J of them new
  file(s)); ... the next sync resumes from here." If any file is neither,
  the message names it as TORN, which is what the manifest check will say.
- **Facts and fact-history readback failures** raise the stick's own error:
  the SYNC STOPPED PART-WAY line, never a Traceback.
- **Adopted files are said.** Stick files the manifest did not list are
  still carried (a stopped pass's new files, or a stick copied by hand). The
  report now says, per channel, "N file(s) on the stick were not in the
  manifest: adopted".

**What you see after a yanked or refused sync.** Before: "SYNC STOPPED
PART-WAY ... the stick is TORN, and the next sync refuses until `mnemo-cortex
stick repair`", and the next sync refused. Now: "... 2 of 5 planned stick
write(s) had landed (0 of them new file(s)); the manifest is still generation
41, and the next sync resumes from here". The next sync finishes.

A resumed pass that skips a file the stopped pass had already written (the
server wrote it since, or it cannot be read) lists what is on the stick for
it, so the commit stays true. After a second stop while resuming, a file
also passes at the hash that pass's plan read from the stick. So until the
next commit, a file on an interrupted stick may be at one of three hashes:
the manifest's, the marker's planned one, or the one the marker's plan read
from the stick. Any other hash refuses TORN.

**Trust.** The marker adds no new way in. The manifest is a plain, unsigned
file and the marker is a plain file beside it: whoever can write one can
write the other. An encrypted stick's files still have to pass the decrypt
check on import.

**Also fixed: a merged JSONL was other bytes on a Windows host.** The union of
a both-edit JSONL went to the stick as bytes, but to the host in text mode,
which writes CRLF line ends on Windows. The host copy then hashed unlike the
stick copy. The next sync took the host file as edited and copied the CRLF
version up to the stick, and from there to other hosts. Nothing was lost (the
lines are the same), but every merge cost an extra copy each way. The host
copy is now written as the same bytes. (A Windows server still appends its
own trajectory lines with CRLF, so a file can hold both line ends; the merge
reads lines either way.)

**Known gap.** The apply pass now skips a file whose hash moved since the
plan, and the plan comes before the brain git sync. So a trajectory that a
live session appends during a slow brain push waits for the next sync
(PARTIAL, nothing lost) more often than before.

**Known gaps (found in review).** Closed: a resume no longer ends TORN
when the first stopped sync had already written a listed file, the resuming
sync could not read that file's host copy, and the resuming sync was then
stopped too. The resuming sync's plan now keeps the entry for what the stick
holds, so its marker still names that file. On a stick a stopped sync left,
a listed file that reads at the start of a sync but not a moment later now
stops the sync by name instead of being skipped (a skip would keep the old
hash for a file that may hold the new one); on a whole stick it is still a
skip. The crash-and-resume
matrix now also runs on an encrypted stick, and the fact-history plan entry
has its own test. Still open: the suite runs the matrix on the test
machine's own file system; FAT32 was checked by hand on a real image.
Closed later (schema-2 entry above): the rough edge found in review, where
a file whose host copy could not be read and whose stick copy stopped being
readable between planning and the first write ended the sync with a raw
operating-system error.

**Not changed.** `stick repair`, the schema, and the folder layout. A really
yanked stick also keeps its `state/lock` file. A sync within the hour after
the yank still says another sync holds the lock, as before.

**Tests.** `tests/test_stick_crash_resume.py`: for each kind of stick write
(host-to-stick copy, delete, both-edit with the host winning, both-edit with
the stick winning (loser backup), JSONL union, edit-vs-delete restore, facts,
fact history), the sync is stopped right after that write. Both recoveries
(repair, and plain resume) then end byte-identical to an uncrashed run: both
hosts and the stick. A control that loses one edit fails 7 of 8. Repair
passes on the old code (the key fact holds there), and resume fails there.
`tests/test_stick_plan_marker.py`: the marker's contents, a spoiled or stale
marker, a third hash, a second stop while resuming, a marker that reads back
wrong, drift between plan and apply, the facts drift, findings 1 and 2, the
facts readback, the adopted line, and one test each for the 9 mutants the
folder-cap review left alive, and a merged JSONL that must be the same bytes
on host and stick (it fails on Windows before the fix; Linux never
translated). The new and changed tests fail on 12ee4bb (the merged-JSONL
test on Windows only). 28
mutants (those 9 + 19 on the new code) each turn a test red.

## In v4.29.0 — default model off the retired gemini-2.5-flash; classify and expansion on a small model; a cut reply is a miss (2026-11-28)

**Upgrading? Read this first.** OpenRouter retires `google/gemini-2.5-flash`
on 2026-12-01. Google's own Gemini API retires `gemini-2.5-flash` the same
day and, by its deprecations page, answers those calls with
`gemini-3.5-flash-lite` from then on: a Google-direct config keeps working,
on a smaller model. If your config names it, change that `model:` line to
`google/gemini-3.8-flash` (OpenRouter) or `gemini-3.8-flash` (Google) and
restart. Re-running `robot-install.sh` prints that same line for a kept
config; it never rewrites a model you chose. Price: 3.8-flash is $0.825 /
$4.125 per 1M tokens (in / out), against $0.30 / $2.50 for 2.5-flash.
Save-time classification now runs on a small fast model by default
(`google/gemini-3.5-flash-lite`): about $0.0002 a classify, against $0.0009
to $0.0027 on 3.8-flash, which spends 137 to 575 tokens thinking first. Google
has retired `gemini-3.7-flash` on its own API and answers those calls with
3.8-flash; we do not know whether OpenRouter's 3.7 does the same.

**Problem.** Seven shipped defaults named `google/gemini-2.5-flash`, so a
fresh install after 2026-12-01 would get a model that no longer answers.
Separately, reasoning models spend `max_tokens` on thinking before they
write: the classify call asked for 8 tokens and got `"current"` or `""`
(cut), so every save fell back to the regex suggester (the live host logged
"LLM classification returned no valid category" 64,239 times since
2026-11-15); the expansion call (160 tokens) got half a phrasing
(`intent:**`), which was searched on and cached.

**Fix.**
- Defaults: reasoning `google/gemini-3.8-flash` (robot.install,
  robot-install.sh, robot.info, agentb.yaml.example, mnemo-wiki-compile.py),
  Google-direct wizard `gemini-3.8-flash` (agentb/cli.py), expansion
  `google/gemini-3.5-flash-lite` (ExpansionConfig.model).
- `agentb/retired_models.py`: the retired ids and their replacements.
  `tests/test_retired_models.py` fails if any shipped file names one, so the
  next retirement is caught by a test. `robot-install.sh` names a kept
  config's retired id in one plain line.
- Classify (`agentb/classify.py`): its own `classification.model` setting
  (default `google/gemini-3.5-flash-lite`, the main chain behind it as
  fallbacks). It applies only when the main reasoning provider is OpenRouter
  (its key is reused) or `classification.api_key` is set: a local-first
  config with OpenRouter only as a fallback keeps classifying locally. Empty
  `classification.model` -> the main chain, as before. The cap is 1024 so a reasoning model in that slot
  still answers. A reply cut at the cap is a miss even when it parses. Each
  miss logs ONE line, `LLM classification returned no valid category
  (<cut|empty|not a category>)`, once per save that misses (the dreamer
  retries those later).
- Providers (`agentb/providers.py`): every reasoning provider returns a
  `Reply` (a `str`) whose `truncated` says the provider stopped at
  `max_tokens` (OpenAI/OpenRouter `finish_reason`, Anthropic `stop_reason`,
  Ollama `done_reason`, Google `finishReason`). A null `content` is `""`.
- Expansion (`agentb/server.py`): a reply cut at `max_tokens`, or an empty
  one, is a miss: no variants, nothing cached, the search runs on the
  original query.

**Known gaps (review).** A server that is upgraded but whose installer is
never re-run prints no retired-model notice; a startup warning would reach
it and is not built. The session-summary and Pocket `/chat` calls still run
on the main model with small caps (300 and 700 tokens) and do not check
`truncated`, so a reasoning model can hand them a cut reply. `/health`
reports the main reasoning chain only, not the classify model's. No test yet
pins that `/writeback`, the reclassify pass and `migrate reclassify` use the
classify model (`/writeback` was checked by hand: OpenRouter primary sends
`google/gemini-3.5-flash-lite`; an Ollama primary with an OpenRouter fallback
stays on Ollama), nor the `${NAME}` form of `classification.api_key`.
## In v4.29.0 — the stick refuses before any write when a FAT folder would overflow; a write the OS refuses mid-apply is a plain error, not a Traceback (2026-11-28)

**Problem.** A FAT folder holds at most 65,536 directory entries, however
much free space the volume has, and a memory file's 21-character name costs 3
(two long-name entries and its 8.3 entry). On 11-27 a forced `stick sync` on
the IGOR-2 host planned +13,501 files into a stick folder that already held
17,446; the folder filled at 21,844, the OS answered `PermissionError` (Windows
reports a full FAT folder as access denied), the Traceback reached the human,
and the stick was left TORN at generation 42. Nothing checked the folder
before writing. Separately, the refusal line printed a StickError through
Rich markup, which ate `[dreamer]`, so the log never said which channel the
mass-delete guard had tripped on.

**Fix (`agentb/stick.py`, `agentb/cli.py`).**
- **Pre-flight, step 2b of `sync`**: after the plan pass (so in `--dry-run`
  too) and before the brain or any channel writes, every stick folder the plan
  writes to is counted: entries now (each name's real cost, plus `.` and `..`)
  + each new name the plan adds there (a new sub-folder's name counts in its
  parent) + the largest `.tmp` name a write there puts beside its target.
  Over the cap = `StickError` `FOLDER FULL (folder=…)` with the count, the cap,
  the file system and the way out (reformat exFAT, or the split-folder layout
  to come). Nothing is written, the manifest and generation stay, and
  `--force` does not override it. Deletes are not subtracted: the apply pass
  interleaves them with the adds.
- **File system**: Linux reads `/proc/self/mountinfo` (longest mount point
  holding the stick, `\040` unescaped); Windows calls `GetVolumePathNameW` +
  `GetVolumeInformationW` (ctypes, no new dependency, no privilege). FAT
  (`vfat`, `msdos`, `FAT`, `FAT32`, …) has the cap; ext4, btrfs, xfs, exFAT,
  NTFS, ReFS, APFS and the like are not checked. Anything else, macOS
  included (no probe there), is **unknown**: one warning line in the report,
  never a refusal: a guess that refused a good stick would block every sync.
  `sync(folder_cap=FolderCap(...))` injects the cap.
- **Mid-apply errors** (steps 5 and 6): an `OSError`, or a readback
  `StickError`, becomes `StickApplyError` (a `StickError`) carrying the OS
  reason (`PermissionError errno 13 …: Permission denied`) and the path, and
  the stick's real state, read from the manifest entries the pass had
  updated (they change only after a write lands): TORN when an entry the
  manifest listed was replaced or removed, facts included; "still matches its
  manifest" when only new files, or only host-side writes, had landed; or
  manifest written, passport not. "It is full" is added only for a STICK path
  whose folder counts at the cap (after a failed rename the leftover `.tmp`
  is already counted, so the target name is what must fit). The CLI prints
  these as `SYNC FAILED`; refusals stay `SYNC REFUSED`.
- A stick that refuses the lock write (read-only, write-protected, remounted
  `ro` after FAT errors) and a folder the pre-flight cannot list are now
  StickErrors that say what the OS said, not Tracebacks.
- **Rich markup**: every `console.print` of a StickError in `cli.py`, and the
  watcher's `sync FAILED` line, escape the text. The mass-delete guard now
  names `channel=<name>` instead of `[<name>]`. The Windows toast's XML rides
  in a PowerShell single-quoted string; a `'` in the body ended it early and
  the toast never showed. It is now doubled, and so are the curly quotes
  PowerShell also ends one on (U+2018 to U+201B).

**Sources.** Microsoft, "FAT: General Overview of On-Disk Format" v1.02:
a driver "must not allow a directory [...] to be larger than 65,536 * 32
(2,097,152) bytes". Linux `include/uapi/linux/msdos_fs.h`:
`FAT_MAX_DIR_ENTRIES (65536)`, and `struct msdos_dir_slot` holds 13 UTF-16
characters per long-name entry (`name0_4[10]`, `name5_10[12]`,
`name11_12[4]`).

**Measured** (`tests/fat32_probe.py`, a real vfat loop mount on IGOR,
Linux 7.0): plain creates of 16-hex `.json` names stop at **21,844** files
(the IGOR-2 count); the stick's own write path (`name.tmp`, then
`os.replace`) stops at **21,843**, because the temp name needs its 3 entries
beside the last file. The pre-flight's arithmetic gives the same 21,843.
Linux answers a full folder with `ENOSPC` (errno 28; Windows says access
denied), and the failed rename leaves its `.tmp` behind (scans skip it). A
real `sync` (file system detected, no injected cap) carried 21,843 memories
into the FAT32 folder; with one more on the host it refused `FOLDER FULL`
(65,531 now + 3 + 3 = 65,537 > 65,536), the stick's tree byte-identical and
the generation unchanged.

**Tests** (`tests/test_stick_folder_cap.py`, 41; `tests/test_cross_process_lock.py`,
2): the entry math; fits-exactly and one-more-refused with stick, host and
generation untouched; exactly AT the cap fits; `--force` and `--dry-run`
refuse too; only the full folder is named; a new tenant's name counts in
`memories/`; no-cap and unknown file systems; the mountinfo parse (longest
mount, `\040`); detection names a real file system on the runner (Linux and
Windows); a denied write mid-apply is a StickApplyError with the OS reason,
TORN only when listed files changed (a host-only conflict restore is not),
"full" only for a stick folder the count says is full (never a host folder,
and the target name after a failed rename); a readback failure mid-apply,
a read-only stick and an uncountable folder are StickErrors;
bracketed text survives the refusal line, the `SYNC FAILED` label, the
watcher's line and the Windows toast quoting; the watcher releases lock
handles in every tenant (kills the one-tenant-release mutant). All fail on
9f9c8b0; 34 mutants each turn a file red.

**Known gaps (found in review): closed by the entry above** (a stick that
stops part-way resumes). The part-way state line is now read from the
stick per planned file, so a merged file that reads back wrong is named
TORN and files already on the stick are not counted as written; the
pre-flight's write list, the "manifest written, passport not" line and the
escaped text on `stick init`, `unlock`, `encrypt`, `brain-clone` and
`repair` each have a test.

## In v4.29.0 — the boot's lane-freshness line prints the commit's local date, not UTC (2026-11-28)

**Problem.** `agent_startup` prints "Today" in local time, but the LANE
FRESHNESS / LANE FILE IS BEHIND line printed the lane file's last commit
date with `toISOString()`, which is UTC. West of Greenwich an evening commit
read as tomorrow's date; east of it an early-morning commit read as
yesterday's.

**Fix (`integrations/mcp-bridge/server.js`).** `localDateOnly()` takes an
optional `Date`, and the freshness line formats the commit time with it. The
age arithmetic is unchanged. A bridge change takes effect when the client
restarts its MCP server.

## In v4.29.0 — the stick watcher lets go of its lock files between passes; the guarded re-read never reads a stat error as absent (2026-11-27)

**Problem.** `mnemo stick watch` runs for days and takes host record locks
on every pass (`_host_unchanged`). fsutil keeps one handle per lock file, so
after the first pass that moved a memory or trajectory file the watcher held
`<tenant>/.record-locks/NN.lock` open for good, and on Windows a tenant dir
could not be moved even with the server stopped. Separately, the guarded
re-read under the record lock still used `is_file()`, which on Python 3.14
reads ANY stat error as False: with nothing on the host at the scan
(`expect=None`) a file the server wrote after the scan whose stat was denied
read as still absent, and a pull from the stick overwrote it.

**Fix (`agentb/cli.py`, `agentb/stick.py`).**
- The watch loop calls `release_lock_files(<host data dir>)` after every
  pass, also when the pass raised (a Ctrl-C mid-pass included). One call on the data dir covers every
  tenant, including one first seen this pass; the watcher holds no lock it
  needs to keep between passes. Not `for_good`: the next pass locks there
  again and keeps its handles for the length of that pass.
- One rule for "is this a file", `_is_regular`, shared by `_scan` and the
  guarded re-read: no such path, not a dir, a symlink loop (ELOOP on POSIX,
  winerror 1921 on Windows, whose errno is EINVAL) = absent; a directory =
  not a file; any other stat error = `unreadable on the host
  (...)`, skipped with base and manifest entry carried.
- A one-shot `mnemo stick sync` needs nothing: the process exits and the OS
  closes its handles.

**What still holds.** During a pass the watcher holds its lock handles, so a
move then still fails on Windows; stop the watcher (and the server) first. A
`memory/` symlinked outside the data dir is not released (as for the server).

**Tests** (`tests/test_cross_process_lock.py`, 8 new): after each watch pass
no lock handle under the host data dir (fsutil's books, and `/proc/self/fd`
on Linux) and the tenant dir renames, while the next pass still locks and
syncs; a pass that raises after taking a lock lets go too, for a logged
error and for a Ctrl-C; the guarded re-read with a stat error is skipped as
unreadable for both `expect=hash` and `expect=None` (host, stick, base and
manifest entry untouched); a real symlink loop, a faked Windows loop error
(on every OS) and a directory named like a memory file are absent, not
skipped. The six for the fixes fail on 9760ab0; eleven mutants each turn the
file red.

## In v4.29.0 — a closed server lets go of its record-lock files (2026-11-27)

**Problem.** The cross-process record lock (1d58995) keeps one open handle
per lock file, `<tenant>/.record-locks/NN.lock`, for the life of the process,
and nothing closed them. Windows refuses to rename or remove a directory
while any file under it is open (MS-FSA 2.1.4.2, "Algorithm for Detecting If
Open Files Exist Under a Directory"; FileRenameInformation fails with
STATUS_ACCESS_DENIED), so after the server closed, moving its tenant dir
failed with `WinError 32` (snag
mnemo-record-lock-handle-blocks-data-dir-move-windows). Linux moves open
files, so only Windows saw it.

**Fix (`agentb/fsutil.py`, `agentb/server.py`).**
- `release_lock_files(folder, for_good=False)` closes this process's lock
  handles under `folder`. A handle a thread is waiting on or holding is never
  closed under it: each handle counts its users, and it closes when the last
  one is done.
- `TenantManager.close` (the app's shutdown) releases every tenant's data dir
  `for_good`, also when its index close raises: a lock taken there later (a
  worker thread still finishing) closes its handle when done instead of
  keeping it. A throwaway read tenant releases its temp dir before removing it.
- Windows CI runs the three moved-data-dir test files and the new
  `tests/test_record_lock_release.py` (one older Windows failure deselected
  by name, snag mnemo-windows-ci-runs-a-subset).

**What still holds while the server is LIVE.** On Windows a tenant dir
cannot be moved, renamed or removed while the server (or `mnemo stick
watch`, which takes the same lock) is running: the server keeps its sqlite
indexes open, and NTFS refuses the move for any open file under the dir.
Stop the server and the stick watcher first. Linux and macOS are unchanged.

**Tests.** 12 in `tests/test_record_lock_release.py`: a closed server holds
no lock handle under its data dir (`/proc/self/fd` agrees on Linux) and the
dir moves; a throwaway read tenant releases its handles; release touches only
its own folder (a sibling `ab` is not under `a`); after a release the next
lock opens a fresh handle that still excludes a second process; a held lock
and a waiting lock (a real second process holds it) keep their handle through
a release and close it when done; a lock timeout lets go of its handle; a
lock taken after the server closed lets go of its handle (and the control:
without `for_good` it is kept); two users of one handle keep it open until
the last is done (POSIX); a data dir named through a symlink is released by
either name; a tenant whose index close raises still releases. The three
red CI tests fail on 1d58995..c490539 on Windows (run 46100687330). Twelve
mutants each turn the file red.

## In v4.29.0 — one file the stick cannot read no longer kills the sync, and is never read as a delete (2026-11-27)

**Problem.** The Cortex Stick's scan hashed every truth file and let a read
error propagate. One memory file another process held open (IGOR-2, 09-04:
57 watcher crashes in 20 minutes on one locked `memory/*.json`) raised
`PermissionError` and stopped the whole sync, every other file and channel
included. The obvious fix is wrong: a host file left out of the scan looks
exactly like a host delete, and the 3-way merge then unlinks the stick's
copy (`del_stick`). A locked file would delete itself off the stick.

**Fix (`agentb/stick.py`, `agentb/cli.py`).**
- `_scan(..., unreadable=dict)`: a file it cannot read (any `OSError`:
  locked, permission denied, gone between listing and read) is left out of
  the hashes and named with its reason (error class, errno, Windows error
  code). Without the dict it raises, as before.
- `sync_channel` treats an unreadable path, on either side, as **unknown**:
  out of the mass-delete count, out of the merge, and through the lock
  fix's skip path. One rule for both reasons: nothing done on either side,
  base and manifest entry carried forward unchanged. A file that is really
  gone is deleted on the next pass, when it no longer lists.
- The record-lock re-hash catches a read error the same way: a file
  readable at the scan and unreadable at the locked re-read (an AV lock
  landing between scan and write) is skipped, not raised.
- `_scan` decides "is a file" by `stat` + `S_ISREG`, not `is_file()`.
  `is_file()` reads any stat error as False (Python 3.14 swallows every
  `OSError`), so a listed file whose stat was denied (a host dir with read
  but no search permission) dropped out as absent, and the stick copy was
  deleted. A stat error is now unreadable = unknown. Only "no such path"
  (gone, a dangling symlink, a symlink loop) stays absent, so a dead link
  never becomes a permanent PARTIAL.
- `report.skip_reasons` names why each skipped path was skipped:
  `unreadable on the host (PermissionError errno 13 winerror 32)` or
  `changed since the scan (the server wrote it)`. The report prints it.
- `verify_manifest` names an unreadable stick file in its refusal
  (`unreadable: <path> (<reason>)`), not a traceback. `repair_manifest`
  keeps the old entry of a file it cannot read (never dropped) and
  `stick repair` lists it and exits 3.
- `stick sync` exits **3** (PARTIAL) when the sync committed with any skip,
  by lock or by read error; 0 clean, 1 refused or failed. A dry run exits 0.
  A partial sync without `--eject` says `⏭ PARTIAL`, not `safe to remove`.
- Tests join `tests/test_cross_process_lock.py` (so the Windows job runs
  them): a locked host file's stick copy, base and manifest entry survive
  while the rest syncs; a real OS lock (Windows share-mode 0 open, POSIX
  mode 000); vanish-then-delete; many unreadables neither trip the guard
  nor delete; stick-side skip and refusal; repair; exit 3 and its controls;
  unreadable at the guarded re-read; a stat error (patched everywhere, and a
  real POSIX `0o400` dir); a dangling symlink stays absent; and the delete
  control (a real host delete still deletes on the stick).

## In v4.29.0 — a read naming an unknown agent creates nothing on disk (2026-11-27)

**Problem.** Every endpoint, reads included, took its tenant from
`TenantManager.get`, which is get-or-create: one `GET /transcripts?agent_id=x`
for a name the server had never seen made `agents/x/` with its `memory/`,
`sessions/hot|warm|cold/`, `vec_index.sqlite` and `trajectories/`, and put
`x` in the registry (and in `/health` `agents_configured`) for the life of
the process. A probe by name, a typo, or a client asking "is this agent
here?" left an empty tenant behind (snag mnemo-read-creates-tenant).

**Fix (`agentb/server.py`, `agentb/ledger.py`).**
- `TenantManager.peek(agent_id)` serves the 11 read endpoints (`/context`,
  `/preflight`, `/trajectory/recall`, `/sessions`,
  `/sessions/{id}/transcript`, `/sessions/recent`, `GET /transcripts`,
  `/transcripts/{id}`, `/transcripts/{id}/turns`, `/vec/status`,
  `/ledger/verify`). A KNOWN tenant (cached, in `config.agents`, or its data
  dir already on disk) is the real one, as before. An unknown one is a
  throwaway: built by the same code as a real tenant (`_build`), in a fresh
  `mnemo-peek-*` dir under the system temp dir (never the data dir), never
  registered, never shared, and closed and removed when the request ends,
  also when it raises. The answer is today's empty answer by construction.
- `/vec/status` `db_path` and `/ledger/verify` `ledger` name the path the
  real tenant WOULD have, so the temp dir never leaves the server.
- Writes keep get-or-create: a write after an unknown read lands in a real
  tenant. `/chat` (it can save) keeps get-or-create for its recall leg too.
- `agent_id` validation is unchanged and runs before the lookup.

**Behaviour change.** The reply to an unknown-id read is unchanged. Across
requests: an unknown agent's reads no longer create its folder (it appears
on its first write), so a probe by name no longer adds the name to `/health`
`agents_configured`, and no longer turns a single-tenant install into a
multi-tenant one (where a later read without `agent_id` answered 400).
Cost: each unknown-id read now builds and removes a temp tenant (two small
sqlite files); measured on IGOR, one `/context` 166 ms on ext4 (master's
first call: 193 ms, paid once) and 3.9 ms on tmpfs.

## In v4.29.0 — a second process can no longer lose the server's update to a memory record or trajectory file (2026-11-27)

**Problem.** Item 17's record lock covered threads inside the server only.
The Cortex Stick sync and `mnemo migrate reclassify` write the same
`memory/<id>.json` records from their own process, and the stick also
rewrites trajectory JSONLs. A demote (or any change) the running server made
between that process's read and its write was overwritten. The stick's
one-sided pull and one-sided delete were the worst of it: they overwrote or
DELETED the host file with no re-check and no copy in `state/conflicts/`. A
server trajectory append landing during a stick rewrite was lost the same
way. And the 64 lock stripes were picked with Python's `hash()`, which is
salted per process, so two processes would not even agree on a stripe.

**Fix (`agentb/fsutil.py`, `agentb/stick.py`, `agentb/trajectory.py`, `agentb/vec.py`, `agentb/cli.py`).**
- Stripes are picked by `zlib.crc32` of the record's canonical key: the same
  in every process, for the thread stripes and the lock files alike.
- `locked_record(path)`: the record's thread stripe, then its stripe's lock
  file `<tenant>/.record-locks/NN.lock` (beside `memory/` and
  `trajectories/`, inside neither), locked with `flock` (POSIX) or
  `msvcrt.locking` (Windows). Non-blocking tries until a 30 s deadline, then
  `RecordLockTimeout` naming the file. One handle per lock file per process,
  not inherited by children; the OS drops the lock if the process dies.
- `update_record` and the fixed-id writers' `write_unless_superseded` take
  it, so every in-server record writer and `migrate reclassify` (which goes
  through `update_record`) are covered with no change of their own.
- The server's trajectory append takes the same lock on its JSONL, in a
  worker thread (`save_off_loop`), so a stick write of that file never stalls
  the event loop; the vec upsert stays on the loop. A lock still held at the
  deadline answers 503, trajectory not saved.
- The stick, on the memory and trajectory channels, takes the lock for every
  host-side write or copy (one-sided pull, one-sided push, one-sided delete,
  every conflict branch) and re-hashes the host file first. If it changed since the scan, the file
  is **skipped**: nothing written or deleted, base not advanced, listed as
  `⏭ skipped` in the report. The next sync sees a both-edit and resolves it
  with the loser saved to `state/conflicts/`. A skipped delete never unlinks.
  A sync with skips is not ejected (`--eject`), and its desktop note says
  `⏭ N skipped, sync again`. Before, a server write during a push made the
  readback check fail mid-pass and tore the stick's generation.
- The Windows CI job runs the new two-process tests.

## In v4.29.0 — a session shipped without a trusted clock gets a text-free transcript pointer instead of none (2026-11-27)

**Problem.** The transcript archive writes one recall "pointer" memory per
top-level session. When any archived line of a session came from a shipper
with no trusted clock (`lines_clock_trusted` false: a pre-18c' shipper, no
`client_now`), the pointer was judged by the capture-window gate on
`[first_ts - GUARD, now]`. Once any pause window falls inside that span, the
pointer is discarded on every upload, forever: the session never gets a door
in recall, and each upload retries it (seen on the IGOR-2 host, session
`755aa9c2`, `REPLACED ... pointer=paused` every hour). Nothing leaked: the
discarded pointer was never stored.

**Fix (`agentb/server.py`, `agentb/transcripts.py`).**
- Trusted clock (every archived line filtered under a trusted clock):
  unchanged. Text pointer, exempt from the window gate.
- Untrusted clock: a **text-free** pointer, exempt from the gate: session
  id, host and seat (validated upload parameters), first/last time
  re-rendered from the parsed time (a line's timestamp field can hold any
  text; one that does not parse, or falls outside the gate's time range,
  prints `?`), line and withheld counts, and the read-it-with line. No
  prompt, title, cwd or file name. The window gate is not a backstop here:
  it judges the same untrusted line times, so a fast clock, or one line with
  a timestamp that does not parse, used to let window text into a text
  pointer (on master too; both now have tests).
- **Behaviour change, said out loud:** every NEW session from a shipper that
  sends no trusted `client_now` now gets the text-free pointer, so recall
  finds it by id, host and time, not by its first prompt. Existing pointers
  are not touched.
- Whichever pointer lands is final: no later upload writes another.
- A held upload and a subagent transcript still write no pointer.
- A session left with no pointer by an earlier build gets its text-free
  pointer on its next upload. One that is never uploaded again keeps none
  (no backfill in this change).

## In v4.29.0 — the dreamer's git-sync check watches the repo root, never skips silently, and knows pinned checkouts (2026-11-24)

**Problem.** Three faults in the nightly git-sync check (`MNEMO_DREAM_GIT_SYNC_CHECK`):
- A watched path with no `.git` directly inside it was dropped with no line.
  A `BRAIN_DIR` that is a folder inside a checkout (not its root) was
  therefore never watched, and the log read like a clean night.
- A failed `git fetch` was ignored, so the check compared against a stale
  remote ref and could print "✅ up to date" when it knew nothing.
- A checkout held behind its upstream on purpose (moved only by a deliberate
  deploy) drew "⚠️ N behind — pull to refresh" and a letter every night.

**Fix (`mnemo-dream.py` only).**
- **Repo roots.** Every watched path is resolved with
  `git rev-parse --show-toplevel`; the checks run on the root. Two paths in
  one repo give one block. When the path given was a folder inside the repo,
  the block names the root and adds `— watched via <path>`.
- **Behaviour change, said out loud:** a `BRAIN_DIR` that is a subfolder of a
  checkout is now WATCHED. An install that never printed a brain line will
  print one, and will send the letter if that working tree is dirty, has
  unpushed commits or is behind at dream time. A `BRAIN_DIR` that is a plain
  folder (no git at all) now prints a `⚠️ not checked` line and sends the
  letter every night while the check is on: list only checkouts in
  `MNEMO_DREAM_GIT_SYNC_REPOS` to stop it.
- **Never silent.** A path that cannot be checked prints
  `- ⚠️ not checked: <reason>` (path does not exist / not inside a git
  checkout / git could not run: … / git said: …). It carries ⚠️, so it sends
  the letter, every night until the path or the list is fixed. No state is
  kept between runs: a skip is never by design, and the fix is one edit to
  the watch list.
- **Fetch.** A failed fetch prints `- ⚠️ fetch failed, so the counts below may
  be stale: <git's message>` and the "up to date" line is not printed. It
  sends the letter, pinned or not.
- **Compare failures.** When a compare with the upstream fails (the upstream
  branch was deleted on the remote and pruned, or git timed out), the line is
  `- ⚠️ could not compare with <upstream>: <git's message>`. Before, nothing
  was printed and no letter went out.
- **UTF-8.** git's output is read as UTF-8, so a non-ASCII folder name no
  longer garbles the path (or, on Windows, crashes the end of the run).
- **A git warning is not data.** When git succeeds (exit 0) the check reads
  stdout only; anything git wrote to stderr goes to the log as one warning
  line naming the repo, never into the block and never with ⚠️. Before, a
  clean tree whose `git status` warned about an unreadable folder (a cache
  folder the job's user cannot open) printed `⚠️ 1 uncommitted change(s):
  ning: could not open directory …` and sent a letter; the same warning on a
  compare printed a false "unpushed" or "behind". A failing git call still
  prints git's message (stderr first, then stdout). An upstream lookup that
  succeeds with no name is treated as no upstream.
- **Pinned checkouts.** New `MNEMO_DREAM_GIT_SYNC_PINNED` (comma-separated
  paths, same form as `MNEMO_DREAM_GIT_SYNC_REPOS`; any folder inside the
  checkout works). For a pinned checkout, being behind prints
  `- 📌 pinned: N behind <upstream>, expected for a pinned checkout`, with no
  ⚠️, so on its own it sends nothing. Dirty, unpushed, no upstream and a
  failed fetch still carry ⚠️ and still send it. Paths match after resolving
  symlinks; on Windows also regardless of case and slash direction.
- **A pin that matches no watched repo** prints
  `- 📌 pinned entry <path> matches no watched repo` (with the reason when the
  path cannot be resolved), and sends nothing. Why no letter: if the entry was
  meant for a watched repo (a typo), that repo is unpinned and still reports
  "behind" with its ⚠️, so the mistake is loud anyway.
- Unchanged: the letter rule (any line with ⚠️ sends the bus + Discord
  letter; now in `run_git_sync()`), the output for a clean repo given by its
  root, and everything for an unpinned repo except the fetch line.
- **Not covered:**
  - git missing from the PATH of the scheduled job, or git refusing a
    checkout owned by another user (`safe.directory`, "dubious ownership"):
    both now print a ⚠️ skip line every night, but fixing them is host setup.
  - A watched path given as a file, not a folder, gets "git said: …" rather
    than a friendlier reason.
  - The "not a git repository" reason is matched on git's English message; a
    git set to another language gets "git said: …" instead (still loud).
  - Behind/unpushed are still computed only for the checked-out branch's
    upstream; other local branches are not looked at (as before).
  - When `git status` warns that it could not open a folder, the block still
    says "✅ working tree clean": untracked files inside that folder were not
    seen. The warning is in the log only, by choice (a letter every night
    about an unreadable cache folder would be noise).
- Tests: `test_dream_git_sync.py` (30; real git, scratch repos with a scratch
  bare remote, scratch HOME; each asserts the block and whether the letter was
  sent). 3 run on Windows only (case and slashes for a watched path and a
  pin, 8.3 short names), 3 on POSIX only (symlinks; the real unreadable-folder
  warning, which also skips as root). All 5 stderr tests fail on the code
  before this fix; the empty-upstream one also fails if its guard is removed. Run before the fix
  (master's letter rule shimmed in, Linux): 16 fail; the 6 that pass are the
  unchanged-behaviour controls. 10 mutants of the fix all go red on Linux.
  CI: a `windows-latest` job runs this file on real Windows git.

## In v4.29.0 — the clients send their seat and clock (item 18c', 2026-11-23)

**Problem.** 18b' made a pause a window per (tenant, seat) on event time, but
no client sent a seat, a clock or an event span. A pause from any seat on a
shared tenant covered every seat on it, and late posts were judged on post
time only.

**Fix (clients only; the server is 18b').**
- **Bridge 2.43.0:** see its CHANGELOG. Seat = `MNEMO_SEAT`, else the session
  prefix. Writes, pause and resume carry the seat and `client_now`; flushes
  carry `event_span`. The 422 rule applies to flushes. Loud lines ride on the
  next tool reply.
- **jsonl sync (`mnemo-cc-sync.py`):** the seat comes from each session
  file's projects folder (`MNEMO_CC_SEATS`), not from the process: one sync
  serves every Claude Code seat on a machine. Each tick reads the tenant's
  windows and drops messages timed inside one for their seat (an untimed
  message: when a window touches the gap between its timed neighbours).
  Those messages are consumed and never re-sent. The rest are posted with
  seat, `client_now` and `event_span`. A server discard prints `DISCARDED`,
  where it used to print `posted ... memory_id=` with an empty id. A 422
  follows CC #7033: the session's start is the file's first timed line; with
  no window since then the save is re-sent bare, otherwise it is spooled to
  `422-spool/` beside the offset file; either way the tick exits 1. The
  folder-to-seat map is written to the offset file so the bridge can check
  the seam.
- **Watchdog:** three states. PAUSED (exit 0, with the line) when the sync
  withheld lines within the flush grace. FAIL outranks it on backlog and on
  any file in `422-spool/`: that stays red until someone moves the files.
- **Shipper (`transcript-ship.py`):** `--seat`, and `client_now` on every
  POST (ISO). A reply held because the server does not trust this machine's
  clock (`manifest.held_for_clock`) is not recorded as shipped: the file is
  re-sent on the next run although mtime and size match, the run prints a
  `CLOCK:` line with the count and this machine's time, and exits 1.
  `/transcripts` never answers 422 to these fields, so the 422 rule does not
  apply there.
- **Not covered:**
  - A backlog under a trusted clock: `client_now` proves this machine's clock
    at the moment of the upload or post, not when the backlog's lines were
    written. Lines written earlier while the clock was wrong carry wrong
    times, and they are trusted anyway. That is inherent to judging on event
    time (the archive filter's limit, and the pointer follows it). Accepted
    as a limit (CC #6946).
  - A transcript upload held for an unfinished last line waits for the file
    to grow, as before.
  - A trailing run of untimed transcript lines, behind a window that ended
    after its last timed line, can never be judged. If the file never grows,
    that run is never archived (a chosen loss).
  - A session that an old shipper (no `client_now`) archived a line of keeps
    its transcript pointer gated after the new shipper re-ships it (18b' F2,
    the intended under-share).
  - The seat strings are configuration: the bridge's `MNEMO_SEAT` (or prefix),
    the sync's `MNEMO_CC_SEATS` and the shipper's `--seat` must agree, or a
    pause does not cover the mis-seated lines. The pause reply checks only
    that the bridge's seat is somewhere in the sync map, not that it is the
    seat of this session's own folder. Nothing checks the shipper's flag;
    leaving `--seat` out is the safe default.
- Tests: `test_cc_sync_pause.py` (21: the sync against the real server app,
  including a truly late post that only its `event_span` stops, with a
  no-span control that lands; and the watchdog), 5 new in
  `test_transcript_ship.py`, `seat-clock.test.js` (21: the 422 rule, flush
  labelling, the replayed-spool seat) and one in `capture-buffer.test.js`.

## In v4.29.0 — a capture pause is a window on event time, per seat (item 18b', 2026-11-19)

**Problem.** A capture pause only answered "is capture off right now". Anything created during the pause but posted after it lifted landed: a bridge flush or jsonl-sync batch sent late, a `source=tool` save carrying an old timestamp, and every transcript upload after the pause (the shipper re-sent the whole file, pause lines included). A pause also covered a whole tenant, so one seat's pause (one of several Claude Code seats sharing a tenant) discarded every other seat's capture.

**Fix (server only; the client half is 18c').**
- **Windows.** Every pause now also writes a window to `capture-windows.jsonl` beside the pause file: keyed (agent, seat), on event time, padded `GUARD_SECONDS` (120 s) on both sides, append-only, **never pruned** (a pruned window is a way for an old file to leak). A re-pause of the same seat extends its open window. Resume or expiry closes it at the resume time + GUARD. A pause set before this version gets a window from its own `paused_at`. The pause file is now written atomically; an unreadable read of it never closes a window, and a live pause whose window was closed gets it reopened.
- **Seats.** `POST /capture/pause` and `/capture/resume` take an optional `seat` (e.g. `cc-cc3`). A seat's pause is lifted only by that seat's resume (or `all`). A writer that sends no seat could be any seat, so every window on its tenant applies to it: over-gated, never under-gated.
- **`/writeback`** (the ambient shapes only: `source=tool`, `category=session_log`, routine logs) takes `seat`, `event_span` and `client_now`. It is discarded when its event times overlap a window, or when it is posted inside one. Event times count only when `client_now` is within GUARD/2 (60 s) of the server's clock. A `timestamp` with no `event_span` is judged from that timestamp to the post time. Otherwise (a slow or fast clock, or an old client that sends no clock) it is judged on post time: discarded if a window overlaps the last 10 minutes. Deliberate saves (`source` user or inferred) are still never gated.
- **`/transcripts`** no longer answers `paused`. The server filters every upload itself: a line whose time is in a window becomes a stub (`{"type":"mnemo-withheld","window":…,"was":<type>}`), one for one, so turn order survives and the archive shows something was withheld. An untimed line (e.g. `api-request-blob`, which Claude Code writes BEFORE its timed sibling) is withheld when any window touches the gap between its two timed neighbours. Once any line of a session is withheld, every later content-bearing untimed line is withheld too: `last-prompt` repeats a prompt and `ai-title` summarises the chat, long after the fact. Only known content-free types (`mode`, `permission-mode`, `atis-latch`, `session-owner`, `cost-state`, `tools-used`, `agent-name`) are judged by their neighbours alone. A trailing run of untimed lines is held back while a window could still cover its next neighbour. Lines already archived are frozen: a later window never changes them ("anything already uploaded before the pause stays uploaded"). Takes `seat` and `client_now`. If the clock is off, no new line is archived while a window touches the time since the last upload. When nothing new could be archived, the reply is `unchanged` with `held: true`, so today's shipper records it and re-sends when the file grows. The manifest gains `withheld_lines`, `withheld_turns`, `windows`, `trailing_untimed_held`, `held_for_clock`, `filter_consumed_bytes`, `withheld_ranges`. With no window, the archive is byte-identical to before.
- **`GET /capture/windows`** (`agent_id`, `seat`, `since`): the windows that apply to a writer, for clients to filter their own lines. The pause reply now lists what is and is not withheld.
- **The transcript pointer is exempt from the window gate only when every archived line of the session was filtered under a trusted `client_now`.** It is written by the server from the filtered archive (first un-withheld prompt, or the title), so it holds no text the filter withheld, and the filter is only as good as the line times it was given. The manifest carries `lines_clock_trusted`, set by the archive, never by the wire, and sticky: one upload with no trusted clock that archives a line makes it false for good, and an archive made before this build (no marker) counts as untrusted. Without the sticky rule, a line an old shipper archived under a skewed clock rode into the pointer on the first trusted re-upload, or on the pointer retry of a byte-identical one. Judged like a client save on the session's first time, it was discarded for good whenever any window fell inside the session's life, so recall could never find our longest sessions. The exemption is a private argument of the save core: no request field or query parameter can claim it, and a pointer-shaped `/writeback` from a client is still gated. An upload with no `client_now` (every shipper before 18c') keeps the gated pointer: its line times may be skewed, the filter can then archive an in-window line, and the pointer is what recall serves. Until 18c', such a session's pointer is still lost when a window falls in its life, and a session any old shipper archived a line of stays gated after 18c' too (the intended under-share).
- **An event time must be plausible epoch seconds:** from 2020-01-01T00:00Z up to 1e11 (year 5138), for `timestamp`, `event_span` and `client_now`, numeric or ISO. Anything else is no event time and falls to the untrusted rule. Epoch milliseconds read as seconds were a far-future time outside every window, trusted, and landed. The live hole was a numeric `event_span`: `timestamp` is a string on the wire, and a `client_now` in ms was already too far from the server's clock to be trusted. `event_span` is new, so no old client sends it: a value that is not a plausible time is refused (422) rather than read as no event time, which would fall to the 10-minute lookback and still land a late post. NaN and infinity, which pydantic floats accept, are no event time too.
- `/ingest` and the pocket `/chat` save stay post-time: they are gated while any pause on the tenant is live, any seat's.
- Fixed the `capture_gate` docstring that said deliberate saves are NEVER gated: any save with `source=tool`, `category=session_log` or a routine-log shape is gated.
- **Old clients:** an old bridge or sync (no seat, no clock) is judged on post time across every window on the tenant. An old shipper (no `client_now`) is judged on its line times as written; GUARD covers a clock up to 120 s off. A clock further off than that can still land lines on an old shipper; 18c' closes that by sending `client_now`.
- **Not covered:** every ambient `/writeback` and every transcript upload reads and parses the whole (never-pruned) window log. Fine at our pause rate; a fleet that pauses thousands of times would want an index.
- Tests: 34 in `tests/test_pause_windows.py`, including CC's six: a late post through each pipe never lands; a bystander seat's events land; an unlabelled client is over-gated; an untimed line written before its in-window sibling is withheld; a file spanning a window uploaded twice gives no 409 and its stubs stay put; a client clock 10 minutes slow falls back and nothing in the window lands. Against the previous code 15 of the 16 fail; the 16th (a `source=tool` save posted inside an open window with an older timestamp is discarded) passes there by design: it guards the post-time check the old gate already had. A direct run on the previous code shows the leak itself: a write made during a pause and posted after it lands, and so do a secret line and an untimed blob. Seven mutants (untimed looks back only, the clock always trusted, a seatless writer seeing only unseated windows, seat ignored, no frozen replay, the trailing run always archived, no post-time check on a trusted span) each turn a test red. Five tests come from a code-review pass on the first draft and fail on it: a `last-prompt` copying an in-window prompt; an untimed line in an idle stretch inside a window; one torn read of the pause file; a timestamp-only save that started before the window; a half-written last line with no window. Five come from CC's review (#6942) and four of them fail on the first build: a session spanning a closed window gets its pointer on the first upload; a pointer never holds a first prompt from the window; a pointer written while the window is live holds no window text; epoch milliseconds are no event time. The fifth is the control and passes on both by design: a client's pointer-shaped save (same session id, tags, `timestamp`, plus `window_exempt`-style query and body fields) is still discarded. A sixth, from a code-review pass on the fix, guards the gated pointer for an upload with no `client_now` and a clock 10 minutes slow; it fails when the exemption is unconditional. Four more from CC's second review (#6944): a line archived with no trusted clock keeps the pointer gated when the file then grows under a trusted clock, and when it is re-sent byte-identical; a manifest with no marker is untrusted, re-sent or grown; and an `ai-title` never reaches the pointer through the title fallback. The first three fail on the previous build; the fourth passes there (CC probed it clean) and guards it. Two mutants (the marker not sticky; a missing marker read as trusted) each turn a test red. Three more tests from a code-review pass pin the paths those did not: a `client_now` sent but off archives lines as untrusted; a same-bytes repair that archives a previously held line without a trusted clock is untrusted; `reprocess` keeps the marker. Each has a mutant that only it catches. Two existing tests change with the contract (`test_transcripts`, `test_transcript_ship`: an upload during a pause is archived, not refused).

## In v4.29.0 — fixed-id writers: one lock per record, and a demote always wins (2026-11-18)

**Problem.** Eight code paths write a memory record (`memory/<id>.json`): writeback, Analyst/Muse notes, archived sessions, demote, the supersede mark, the lens marker, reclassify and the proposal applier. Some write from a worker thread (writeback, demote, supersede mark, the applier, which runs inside the facts transaction) while the loop keeps running others' read-then-write (reclassify, lens marker). A write landing between another writer's read and write was lost: a reclassify could write back a copy read before a demote, erasing the stamp while demote answered `demoted: true`; the next identical re-send then passed item 16's check and the memory came back live. Separately, a writer that wrote, then awaited its seal (or the archival embed), then upserted could put back the vector a demote had just deleted. And the archived-session writer had no superseded check at all: a demoted archived id was rewritten, re-sealed and re-indexed (with a plain, non-atomic `write_text` on the loop).

**Fix.**
- `fsutil.update_record(path, mutate)`: read, change and atomic-write one record under its lock; `mutate` gets the parsed record (None if missing) and returns the dict to write or None. An unreadable record raises before `mutate` runs. `mutate` must be pure: no I/O, no await, no database, no nested `update_record` (the applier holds the facts transaction while it takes a record lock, so nothing may hold a record lock and then ask for the facts DB). Called from a worker, never on the loop.
- The lock: 64 fixed `threading.Lock` stripes picked by a canonical key (the record's folder resolved once: symlinks, `..`, and case on Windows, not on macOS; plus the file name), so two spellings of one file share a lock. In-process only: the stick and `mnemo migrate reclassify` run in their own process (snag `snag-mnemo-cross-process-record-writers-2026-11-18`).
- `vec.write_unless_superseded(path, entry)`: the fixed-id writers' check and write as one step under the lock. An unreadable record reads as live and is overwritten, as before.
- All eight writers go through them. The three fixed-id writers (writeback, Analyst/Muse note, archived session) re-check the record right before their vec upsert, with no await between (the drain's rule): a demote deletes the vector after its stamp lands, so every interleaving ends with no vector for a demoted id. An Analyst note demoted between its write and its upsert still counts as `notes_saved` (it was written and sealed), unindexed.
- **(a) archived sessions:** a demoted or superseded `archived:<session>` id is not rewritten, sealed or re-indexed (logged); the write is now atomic and off the loop.
- **Behaviour change (R2):** a supersede mark keeps a record's FIRST stamp. Superseding an already demoted or superseded record no longer replaces `demoted:<by>:<t>` with the new id (demote already refused a superseded record). Its vector delete still runs (idempotent).
- **R3:** a proposal's `undo()` restores only the four fields `apply()` set (`category`, `classified_by`, `category_original`, `needs_reclassification`; a key apply added is removed, a key it popped comes back), through the lock. It used to write the whole old file back, erasing anything that landed between.
- **Cost, measured on a Linux laptop's NVMe (ext4), 1,000 writebacks through the real server, 3 runs each:** median 37.3 ms per write before, 38.1 ms after (+2 %, inside the run spread of 36.6 to 41.0 ms). The raw check-and-write step: 13.14 ms before, 13.34 ms after. The two lens-scan reads that 17 d moved onto the loop, on a 20,000-row index (10,000 session logs, half read): 0.64 ms (count) and 1.47 ms (pending, limit 120).
- Tests: 10 in `tests/test_fixed_id_writers.py`: two spellings share a lock; a writer under another spelling waits and both changes land; `update_record`'s contract (missing, raising mutate, unreadable); a demote written from a worker during reclassify's read-then-write survives; a real demote request served while the writeback awaits its seal leaves the record stamped and no vector; superseding a demoted memory keeps the demote; the same for an Analyst note (demote between write and upsert); a demoted archived session is not rewritten, re-sealed or re-indexed; a demote during the archival embed leaves no vector and nothing owed; a failed proposal close undoes only the applier's fields and keeps a demote. Four existing tests follow the write to its new module (`test_atomic_writers` x2, `test_proposal_envelope`, `test_transcripts`). Against the previous code all 10 fail: 6 show the bug (vector back, stamp replaced or erased, record rewritten); 3 cannot import the new helpers; the reclassify race test's demoter calls `update_record`, so it proves itself through the no-lock mutant instead. Eight mutants (no lock, raw-path key, each of the three re-checks dropped, the superseded check dropped, supersede overwriting a stamp, undo not removing an added key) each turn a test red.

## In v4.29.0 — ledger verify names an id sealed twice with different testimony (2026-11-18)

**Problem.** A fixed-id writer can seal one id twice with different testimony: an archived session summarised again under `sha256('archived:'+session)`, a writeback re-send whose sealed `decisions_made` / `projects_referenced` changed (the id covers session, timestamp and text only), an Analyst note whose key facts changed (the id covers the summary only). Each seal is honest, so `verify` read the record `sealed` against the latest one and said nothing about the testimony it replaced.

**Fix.**
- `VerifyReport.resealed`: `[{memory_id, seqs, distinct}]` for every id whose **trusted** ledger entries carry more than one distinct `content_sha256`. Entries past a break do not count (evidence, not proof). Testimony = every sealed field, so the same text sealed again with a new `timestamp` or `session_id` IS listed (an Analyst note re-written on a later day, when its dedup check could not run); the same testimony sealed twice is not. **Report-only**: `ok` is unchanged.
- `GET /ledger/verify` and `POST /ledger/seal` responses gain the key (additive). `mnemo-cortex ledger verify` prints `resealed N` on the tenant line and lists up to 8, like altered/missing/disputed.
- `docs/memory-ledger.md` and `robot.info` describe it.
- Tests: 6 in `tests/test_ledger_reseal.py`: different words named with their seqs and ok stays true; same testimony not named; two ids listed in id order; a reseal past a break not named; a real writeback re-send with new decisions (same id) named over HTTP; the CLI prints it. Against the previous `ledger.py` the five report tests fail (the HTTP re-send test included); against the previous `cli.py` the CLI test fails. Mutants (list an id sealed once, count untrusted entries, count seals instead of distinct words) each turn a test red.

## In v4.29.0 — the lens scan uses the shared vec connection on the event loop only (2026-11-18)

**Problem.** A tenant's `VecStore` is one sqlite3 connection shared with the event loop, and sqlite3 keeps transaction state per connection, not per thread. The Analyst/Muse candidate scan ran `session_log_source_count`, `pending_lens_sources` and `mark_lens_processed` (`with conn:` = INSERT then commit, or rollback on error) inside `asyncio.to_thread`. That commit could commit half of a loop-side `delete_many`; that rollback could undo a loop-side upsert.

**Fix.**
- `_gather_candidates`: the two index reads run on the loop before the worker starts; the worker does only the file reads and returns `(candidates, ids_to_mark)`; the loop marks them. The marks only happen for logs whose JSON already carries the lens marker but the index does not (pre-index stores), once each.
- Census (item 17 d), every `asyncio.to_thread` / executor / thread / background task / sync route in `agentb/`: this was the only use of a shared `VecStore` connection off the loop. `dedup._search` opens its own `VecStore` per call. The facts store opens a new connection in every method, so none of its `to_thread` calls share one.
- The stick's index-cleanup line says `1 memory ... its vector stays` in the singular (was `their vectors stay`).
- Tests: `tests/conftest.py` gains a `vec_thread_tripwire` fixture that records the thread of every call on a store's connection. `tests/test_vec_loop_thread.py`: a full lens pass (one legacy-marked log that gets marked, one candidate that becomes a note) makes every call from the loop thread; a control proves the tripwire sees a `to_thread` call. Against the previous `analyst.py` the first fails, naming the 5 off-loop calls (2 reads, the mark's enter/execute/exit). Mutants: the mark back in the worker, the mark dropped, the scan on the loop: each turns a test red (the third via the existing loop-starvation test).

## In v4.29.0 — the stick's sync report names the vec cleanup for memories it deleted here (2026-11-18)

**Problem.** A Cortex Stick sync that deletes a memory file on this host (deleted on the other host, carried here) leaves that memory's vector in the tenant's index. Recall drops it and `/vec/backfill?prune_orphans=true` can remove it (both below), but the sync said nothing about it.

**Fix.**
- `SyncReport.index_cleanup`: one line per tenant whose memories this sync deleted on this host, e.g. `cc: 2 memories removed here by the stick; their vectors stay in the index until POST /vec/backfill?agent_id=cc&prune_orphans=true`. The default tenant's line takes no `agent_id`. A dry run says `would be removed`. Only `memories/<t>/memory/*.json` deletes count (trajectory and pad files have no vec row).
- `mnemo stick sync` prints it as an `index:` line.
- **Report only** (CC ruling, round one): the stick never opens the VecStore (the server owns its one connection) and never runs the prune.
- Tests: 6 in `tests/test_stick_index_cleanup.py`: the line after a carried delete (two tenants, default without agent_id, and nothing on the host that deleted it first); a dry run says "would be"; the stick never opens the VecStore (a tripwire that a mutant opening it trips); no host deletes, no line; only memory-channel deletes count; the CLI prints it. Against the previous `cli.py`: the CLI test fails; against the previous `stick.py` the file cannot import `_index_cleanup`.

## In v4.29.0 — POST /vec/backfill?prune_orphans=true removes the index rows whose record is gone, archived first (2026-11-18)

**Problem.** Recall drops a vec row whose record file is gone, and `/vec/status` counts them (both below), but nothing removed them: every orphan kept costing a recall slot and a warning. Its `vec_sources.text` is the last copy of that memory's text, so removing it is destructive.

**Fix.**
- `POST /vec/backfill` gains `prune_orphans` (default **false**: a destructive pass stays an explicit ask) and `force`. It runs before the backfill walk, so a refusal leaves the index exactly as it was.
- An orphan is what recall drops: `count_orphans` (recall's `record_file` rule), so a data dir that moved is not orphaned and nothing of it is pruned.
- **Archive first.** Every orphan row (`memory_id`, `text`, `source_file`, `created_at`, `category`) is written to `<tenant data_dir>/vec-orphans/<agent>-<UTC stamp>.jsonl` (exclusive create, fsynced) before any delete. If the write fails, nothing is deleted. The folder sits beside `memory/`, outside every memory walk (backfill, reindex and `iter_memory_entries` glob `memory/*.json`, non-recursive) and outside every stick channel (`agents/<t>/memory/*.json`, `agents/<t>/trajectories/*.jsonl`, `<data_dir>/pad/**`).
- **Guards** (`409`, nothing archived or deleted): the memory folder is missing or holds no `*.json` record (a stray `desktop.ini` or `*.json.tmp` does not count), **always**, `force` included (every row would read as an orphan: that is a reindex question, never a prune); orphans are more than 25 % of `indexed` (the stick's mass-delete number) unless `force=true`, and `force` overrides only that guard.
- The count runs off the event loop; the prune runs on it with no await, and re-checks each id first, so a save that re-indexed one meanwhile keeps its row.
- Deletes go through the one delete path: new `VecStore.delete_many(ids)` clears `vec_sources`, `vec_lex` and `vec_embeddings` in ONE transaction, chunked `IN (...)` of 500; `delete(id)` now calls it, so every caller keeps the same behaviour. Per-id deletes commit (fsync) once each and `vec_lex` keys `memory_id` UNINDEXED (a table scan per DELETE): the reviewer measured 5,000 of 20,000 rows (exactly the 25 % guard) at ~18 s on a Linux laptop, the whole loop blocked; one transaction: 0.61 s.
- `dry_run=true` runs the same checks and refusals and returns the count; it archives and deletes nothing. The response gains `orphans_found`, `orphans_removed`, `orphans_archive` (only when `prune_orphans` is set).
- The recall warnings now name the cleanup: `POST /vec/backfill?prune_orphans=true removes it`.
- **The analyst's dedup gate and the rulekeeper's scan** read the stored path only: on a moved data dir they missed every record (superseded marks unseen), and an orphan counted as a live twin. Both now use the writeback dedup gate's rule: `record_file` finds the record (stored path, then the memory folder by name); a hit whose record is gone, or is demoted, is skipped. The analyst's lens scan also finds a moved session log by name.
- `robot.info` describes the two new parameters.
- Tests: 17 in `tests/test_vec_orphan_prune.py`: off unless asked; archive then removal from all three tables; dry run touches nothing; over a quarter refuses and force overrides it; an empty and a missing folder refuse even with force; a folder holding only stray files refuses; a 1,200-row prune clears every table across chunks; a moved data dir prunes nothing; an id saved again after the count keeps its row; an archive that cannot be written deletes nothing; the refusal touches nothing; the recall warning names the prune; the analyst is not swallowed by an orphan and finds a moved twin (and its demotion); the rulekeeper skips an orphan and finds a moved twin (and its demotion). Against the previous code: old analyst + rulekeeper = the 4 note tests fail; old server = 7 fail (all but the off-by-default control and the function tests). Five mutants (no re-check, delete before archive, force beats the empty folder, any file counts as a record, first chunk only) each turn the file red. Full suite 1389 → 1406 passed, 1 skipped.

## In v4.29.0 — /vec/status counts the index rows whose record is gone (2026-11-18)

**Problem.** Since "recall no longer serves a memory whose file is gone" (below), recall drops a vec row with no record behind it, but the row stays in the index and nothing counted it: `/vec/status` `indexed` included every one. A memory folder that is not mounted, a stick sync that removed files on this host, or a hand delete left no number a health check or a deploy could read.

**Fix.**
- `/vec/status` gains `orphans` (rows recall drops because `record_file` finds no record) and `source_unknown` (rows with no `source_file`; recall serves those as they are). `indexed` and `memory_entries_on_disk` are unchanged; `indexed` is now read together with the rows, before the folder is listed, so one answer cannot mix two moments.
- The count uses recall's own rule, so the two never disagree. One SELECT of `memory_id, source_file` (on the loop: the store has one shared connection), one listing of the memory folder's regular files (a directory or a broken link with a memory's name is not its record), compared by file name; each row the listing misses is then checked with `record_file` itself, so a record kept outside the folder still counts as there. A data dir that moved counts no orphans: its rows' file names are in the new folder. No JSON is read. With the folder missing, a row is an orphan unless its stored path still holds its record, which is what recall sees too.
- The file name is taken the way `record_file` takes it, per platform: on Windows, where the Mnemo host runs, the compare folds case and reads both `/` and `\`; on Linux and macOS it is exact and splits on `/` only. `agentb.vec.orphan_candidates` takes names, not the disk, plus the path module, so each rule is pinned on every platform with `ntpath` and `posixpath`. `VecStore.source_files()` is new.
- `robot.info` describes the two new fields.
- Tests: 5 in `tests/test_vec_orphan_count.py`: the Windows compare folds case and reads both separators; the POSIX compare is exact and leaves a backslash path to the disk check; the disk check (a record outside the folder is there; a deleted record, a directory and a broken link with a memory's name are orphans; a missing folder) and, on the same rows, that the count equals recall's own `record_file` rule row by row; `/vec/status` counts 1 orphan and 1 row with no source after a record is deleted (0 and 0 before, the control); a moved data dir counts no orphans (and 2 once its files are gone). The 2 `/vec/status` tests fail on the server before this change. Each of these fails a test: ignoring the case fold, dropping the `record_file` pass, splitting on both separators on every platform, zeroing `source_unknown`, listing every name instead of regular files.
- Nothing is deleted; the prune is item 14 C.

## In v4.29.0 — a re-send of a demoted memory leaves it demoted (2026-11-18)

**Problem.** `/writeback` derives the memory id from `session_id`, timestamp and text, so an identical re-send maps to the same id: an import retried, a backfill or stick carry that reuses one timestamp, the dreamer's re-send of a dream whose answer was lost. If that memory had been demoted (or superseded by a later save) in between, the re-send overwrote the record with a fresh one without `superseded_by`, sealed it in the ledger again and put its vector back: `/context` served a memory the user had demoted. The Analyst and Muse have the same shape (note id = lens + agent + summary): a note derived again after its demote was rewritten the same way. The dedup gate could not catch it, because the demote had taken that note's vector out of the index.

**Fix.**
- `/writeback`: when the id's record exists and carries `superseded_by`, nothing is written, sealed or indexed, and `supersedes` in the request is not applied. The answer is 200 with `status: "superseded"`, the `memory_id` and the new `superseded_by` field (what demoted it). A 200, not an error: a caller retrying an old import, or the dreamer's re-send, counts it as landed and stops retrying. The check runs after the embed and classify awaits, right before the write, so a demote that landed while they ran is seen. A re-send of a live record overwrites it as before.
- Analyst and Muse: the same check right before the write, with no await in between; the note is skipped and counted in the new `notes_superseded` stat, and the server's pass log line names it (`N demoted`). The source log is still marked processed.
- `agentb.vec.superseded_by(path)` returns the record's `superseded_by` value; `is_superseded` is now `superseded_by(path) is not None` (still one reader).
- Who reads the answer's `status`: the MCP bridge (`held` / `paused` branches; anything else reads as saved, and it never sends a timestamp, so it cannot reach this), `mnemo-cc-sync.py` (reads `memory_id` only, sends no timestamp), the dreamer (any 200 is saved: the failed mark clears), `/chat` (passes `save_status` through, sends no timestamp), the robot installer's smoke save (unique marker, no timestamp), and the transcript upload's pointer save (it sends the session's first timestamp, so it can reach this: a pointer whose first save landed but was not recorded, then demoted, then re-uploaded, records the demoted memory's id and answers `pointer: "superseded"`; only tests read that field). None needed a change.
- Tests: 4 in `tests/test_resend_stays_superseded.py` and 1 in `tests/test_dream_records.py`. An identical import re-sent after a demote answers `superseded` with the demote stamp, the record's bytes and its ledger entries are unchanged, the vector stays out, and `/context` serves the live neighbour from the VEC lane but not it; a re-send of a memory superseded by a later save names the newer id; the Analyst skips a demoted note (counted, record and ledger unchanged, not indexed, source marked); the dreamer's retry of a demoted dream gets `superseded`, clears its mark, and the demote holds. Control: a re-send of a live memory still answers `archived` and stays indexed. All 5 fail on the code before this change; with only the server check off the 3 server tests fail, with only the Analyst check off the Analyst test fails, and with `superseded_by` always None all 4 behaviour tests fail.

## In v4.29.0 — recall no longer serves a memory whose file is gone (2026-11-18)

**Problem.** A memory's vector can outlive its record file: a hand delete, a sync that removed the file on this host, a memory folder that is not mounted right now. `/context` (VEC, LEX and the recent lens) served such a row from the index text alone, with no category, no stale warning and no `superseded_by` check; `/preflight` showed it to the reasoner; the write-time dedup gate let it hold a new save. And because `source_file` is stored as an absolute path, a data dir that moved (new disk, restored copy, another home) made every row look like that: recall skipped the record read for every hit, so category filters, the demoted-memory drop and stale warnings were all silently off.

**Fix.**
- `agentb.vec.record_file(source_file, memory_dir)` finds a row's record: the stored path if it is there, else `<memory_dir>/<its file name>` (a data dir that moved), else nothing. `/context` (all three lanes), `/preflight` and the dedup gate drop a row whose `source_file` is set but finds nothing. A row with no `source_file` is served as before; a record that is there but cannot be parsed stays live, as before. The existing over-fetch (3× for `/context`, 4 for 2 at `/preflight`, 2× at dedup) pays for the dropped slots.
- `/context` and `/preflight` log each dropped id once, for the first 5 ids; after that, one summary line per request with the count, so an unmounted memory folder does not log a line per row. The dedup gate drops without its own line (recall reports the same rows). The vectors stay in the index; nothing is deleted.
- `agentb.vec.is_superseded(path)` is now the one reader of `superseded_by`, replacing three private copies (`server._is_superseded`, `vec._superseded_now`, `dedup._is_demoted`, which the analyst and the rulekeeper imported). Same behaviour: a missing or unreadable record reads as live. The analyst and the rulekeeper still read the stored path only (no moved-dir rebase).
- Tests: 11 in `tests/test_recall_drops_orphans.py`. The 7 behaviour tests fail on the code before this change: an orphan is not served by the VEC lane, the LEX lane or the recent lens; 8 orphans log 5 id lines and one "3 more" line, and a second request logs nothing; `/preflight` still shows two live memories when the nearest is an orphan; an orphan does not hold a save (and the same text IS held while the record is there); and the negative case: after a data dir is moved away whole, `/context` still serves a memory FROM THE INDEX with its record's category (the disk walk would also find it if every row were dropped, so the test checks the chunk's tier), a demoted memory in it is dropped as demoted with no orphan line, `/preflight` still shows it, and the dedup gate still holds a duplicate. Controls that pass before and after: no `source_file` is served, an unparseable record is served, plus the two helpers' own tests. Mutants each fail the file: no rebase, each of the three drops removed, the warning cap, the report call, reading the stored path instead of the found one; and the moved-dir test alone fails with the rebase off, with `/preflight` given no memory folder, or with the dedup gate given none.
- `find_near_duplicates` and `dedup._search` take `memory_dir` as a required keyword: left out, a moved data dir would turn the gate off without a sound.
- When every vec row a `/context` request reaches is an orphan (an unmounted or moved-away memory folder), the VEC lane serves nothing, and the slow L3 disk walk runs, as it does for an empty index.

## In v4.29.0 — a dream whose save failed is saved on the next run (2026-11-18)

**Problem.** Since "the dreamer saves each dream once in its tenant" (below), a dream whose `/writeback` fails is not searchable at all, and the only sign was an error line in the dreamer's log.

**Fix.**
- When the `/writeback` fails, the dreamer marks its record in `dreams/records/` with `"writeback": "failed"`. At the start of the next run (not a `--dry-run`), it sends each marked record once more; a save clears the mark, a failure keeps it for the run after. Each failure is still logged at error, and now says the next run retries it.
- The dreamer now sends the record's own `timestamp` with the save, the first time and on a retry. The save carries the dream's time, so a late save never moves the "since last dream" window, and a re-send of a save that did land (the answer was lost on the way back) gets the same memory id on the server instead of a second copy.
- Tests: 5 in `tests/test_dream_records.py`, two of them against a real server app: a failed save marks the record; a failed retry keeps the mark and an unmarked record is not sent; the next run saves the marked dream into the index and the window does not move; a re-send of a save that landed adds no file; `main()` retries before the run and never on a dry run. All 5 fail on the code before this fix; removing the timestamp from the save fails both server tests, never clearing the mark fails them too, and sending unmarked records fails the not-sent test. The record is rewritten atomically when the mark is set or cleared. `test_main_wires_the_retry` in `tests/test_dream_retry.py` now stubs the retry so it never reads the real records folder.
## In v4.29.0 — /preflight still shows the reasoner its two nearest live memories when a demoted one is nearer (2026-11-18)

**Problem.** Since "recall never serves a demoted memory" (2026-11-16, below), `/preflight` drops a demoted hit from the memories it shows the reasoner. It fetched exactly 2 hits, so each dropped one left the reasoner with 1 memory, or none.

**Fix.**
- `/preflight` fetches 4 hits and keeps the first 2 live ones, so up to 2 demoted hits cost nothing.
- `/context` is unchanged: it already fetches 3 × `max_results` (more with a category filter) and widens once when it comes back short.
- Tests: one in `tests/test_recall_drops_superseded.py`, with an embedder that makes the demoted memory the nearest and fixes the order behind it: the reasoner sees the two nearest live memories, not the demoted one, and only two. It fails on the code before this fix, and fails with the two-memory cap removed. `_client` there takes an optional embedder.
## In v4.29.0 — a demoted memory no longer blocks an analyst or muse note, or shows up in the rulekeeper's pairs (2026-11-18)

**Problem.** Two more readers of the vector index trusted it the way the write-time check did before the entry below. The analyst and muse note gate (`agentb/analyst.py`) compared a new note only with the single nearest memory. If that was a demoted memory whose vector was back in the index, the note was counted as already known and never saved. The nightly rulekeeper advisory (`agentb/rulekeeper.py`) already skipped demoted memories as the new side of a pair, but it could still report one as the existing side, and a demoted hit used up one of its `top_k` slots.

**Fix.**
- The note gate fetches the 4 nearest hits and compares the note with the nearest live one. A demoted memory no longer counts as already known.
- The rulekeeper skips demoted hits, fetches `2 × (top_k + 1)` hits, and still looks at no more than `top_k` live ones besides the record itself.
- Both use the same disk check as the write-time check (`superseded_by` on the hit's record; a record that cannot be read counts as live).
- Tests: two in `tests/test_analyst.py` (a demoted memory does not swallow a new note; a live twin ranked behind a demoted one still dedups it) and two in `tests/test_writeback_dedup.py` (the rulekeeper reports the live twin, not the demoted hit, with `top_k=1`; it still looks at no more than `top_k` live hits). The first analyst test and the first rulekeeper test fail on the code before this fix. Removing the over-fetch fails the second analyst test and the first rulekeeper test, and removing the rulekeeper's cap fails the last.

## In v4.29.0 — a demoted memory never holds a save as its near-duplicate (2026-11-18)

**Problem.** The write-time near-duplicate check (`agentb/dedup.py`) trusted the vector index the way `/context` did before "recall never serves a demoted memory" (2026-11-16, below). A demoted memory whose vector was back in the index (an older backfill, a hand repair) could hold a new interactive save as its near-duplicate, quote the demoted text back as the reason, and land in the new record's `near_dup_of` when the save was forced. A demoted hit also took one of the `top_k` candidate slots, so a live twin ranked just behind it was missed.

**Fix.**
- The check skips any hit whose record carries `superseded_by`, the same disk check recall uses. A record that cannot be read counts as live, as before.
- It fetches `2 × top_k` hits and still looks at no more than `top_k` live ones, so dropped demoted hits do not cost live candidates (up to `top_k` of them).
- Tests: four in `tests/test_writeback_dedup.py`: a demoted memory back in the index does not hold the save; a forced save does not record it in `near_dup_of`; a live twin ranked behind a demoted one is still found with `top_k=1`; and the check still looks at no more than `top_k` live hits. The first three fail on the code before this fix; removing the over-fetch fails the third, removing the `top_k` cap fails the fourth.

## In v4.29.0 — moving the dreamer's old copies takes them out of the vec index first (2026-11-18)

**Problem.** The `--move-direct-copies --apply` published just below moved every proven copy out of the dreamer memory folder, including copies that a backfill or reindex had already put in the vec index. On one live host 46 of 176 copies were indexed. Moving such a file leaves its vector behind for good: recall reads the record to drop a demoted hit, and with the file gone it serves the hit, so that dream is recalled twice. Backfill and reindex only walk files, so nothing ever visits that row again.

**Fix.**
- `--apply` now demotes each copy through the server's `POST /memories/demote` (agent `dreamer`, by `dreamer`) before moving it: that stamps the record and deletes its vector. The dreamer then reads the tenant's index (`vec_index.sqlite`, read-only) and moves the copy only if it is out of it. Unindexed copies take the same path; their demote changes only the file.
- A copy whose demote fails (any answer but 200) stays where it is. If the server cannot be reached, the run stops there and the rest stay. A copy still in the index after the demote (one stamped earlier by something else, so the server skips its vector) stays too, with a note: run `POST /vec/backfill` for agent `dreamer` (it removes a demoted record's vector while the file is still there), then run the move again. A rerun after a partial run moves a copy that an earlier run demoted but did not move.
- The dry run reports how many copies are in the index, marks each one, and says what `--apply` will do. The last line of `--apply` reads `moved N, taken out of the index N, left N`; anything left = exit 1.
- `--dry-run` together with `--apply` is refused (exit 2), instead of `--apply` silently winning.
- Run it on the host that runs both the dreamer and the server, with the dreamer's usual `MNEMO_URL` and auth token. The stick note in the entry below still applies, with one addition: a stick never carries vec indexes, so a second host that syncs the dreamer tenant and once ran its own backfill over it holds its own vectors for these copies. When the stick removes the files there, those become orphans on that host. Run `POST /vec/backfill` for agent `dreamer` on that host before its next stick sync, while the files are still there.
- Tests: 8 new in `tests/test_dream_records.py`, five of them against a real server app (four after its own `/vec/backfill` indexed the copy): an indexed copy leaves the index and moves; the dry run counts it and changes nothing; an unindexed copy moves; a rerun moves a demoted copy; a copy still indexed after demote stays; a failed demote and an unreachable server leave the copies; `--dry-run --apply` is refused. 7 of the 8, plus the reworded dry-run test, fail on the code before this fix (the rerun test passes there by design). Every test in the file now runs against tmp folders, and the two refused-command-line tests fail at once if any action runs: an earlier fail-before run without that guard reached a real dreamer folder (restored from a snapshot, nothing lost).

## In v4.29.0 — the dreamer saves each dream once in its tenant (2026-11-18)

**Problem.** `mnemo-dream.py` put every dream into the dreamer's memory folder (`agents/dreamer/memory/`) twice: its own `<dream_id>.json`, which was never indexed, and the `/writeback` save of the same brief under a second id, which is. Anything that walks that folder looking for memories missing from the index (`POST /vec/backfill`, the full reindex `mnemo-cortex migrate reindex`) would index every dream a second time. On one live host, 127 of the dreamer's 127 unindexed records were such copies. The dreamer's own copy was only there so `get_last_dream_time` could find when the last dream ran.

**Fix.**
- The dreamer keeps its own record at `<data_dir>/dreams/records/<dream_id>.json`. Nothing that indexes memories looks there: they walk `agents/<agent>/memory/`, and the brief readers (`GET /dream/latest`, the bridge's offline fallback) read only `dreams/*.md`.
- `get_last_dream_time` reads `dreams/records/` and the dreamer memory folder. The "since last dream" window holds across the upgrade, and still moves when a `/writeback` fails.
- `python3 mnemo-dream.py --move-direct-copies` lists the copies older versions left in the memory folder; add `--apply` to move them into `dreams/records/`. It runs no dream. A file is moved only when it has no `schema_version` (the server stamps every save; the dreamer never did), says `agent_id` "dreamer", is named by its own id, and has a twin in the same folder that does carry `schema_version`, with the same `session_id` and the same summary or the same key facts. Anything else is listed and left in place. It never overwrites or deletes; a name already taken in `dreams/records/` is skipped and the run exits 1. Run it once on the host that runs the dreamer before the next backfill there. *(Corrected below, 13c: as first published, `--apply` moved copies that an earlier backfill or reindex had already indexed and left their vectors behind. Use the version below.)* If that host syncs a Cortex Stick that carries the dreamer tenant, the move takes about half the files out of `memories/dreamer/memory` at once, so the stick's mass-delete guard (over 25 %) stops the next sync once; check the plan, then sync with `--force`. With `--force` the stick and the other host drop those files; the dreamer host keeps them in `dreams/records/`.
- Changed: a dream whose `/writeback` fails is no longer reachable by recall at all. Before, its unindexed copy in the memory folder could be picked up by a later backfill (the same path that duplicated every other dream). The brief and the record are still written and the window still moves. The failure is now logged at error, not warning, and says the dream will not be searchable.
- Tests: `tests/test_dream_records.py` (14): where the record lands, that the dreamer itself writes nothing into the memory folder and the vec walker finds no copy there, the window read from both places, the twin rules, dry run, move, skip on a taken name, and `--apply` refused without `--move-direct-copies`. 11 of them fail on the code before this fix. One line each in `tests/test_dream_provider.py` and `tests/test_dream_retry.py` now looks for the record in `dreams/records/` (3 tests).

## In v4.29.0 — recall never serves a demoted memory, whatever put its vector back (2026-11-16)

**Problem.**
- The fix below keeps backfill from re-indexing demoted memories, but `/context` and `/preflight` still trusted the index. A demoted memory whose vector was back in it (an older backfill, a hand repair, an old copy of the index) was served as live, and fed to the preflight reasoner as memory context.
- The pending list drains in order and stops at the first failure. One record that fails every time (not an outage) sat at the head and held up every id behind it, with one failing embed per save.

**Fix.**
- `/context` drops any hit whose record carries `superseded_by`, in the vector lane, the recent lens and the lexical lane. `/preflight` drops it from the two memories it shows the reasoner. Each such id is logged once at warning ("Demoted memory <id> is still in the vec index"), since it means the index is damaged; `POST /vec/backfill` removes it. A record that cannot be read is served as before.
- A drain that stops on a failure moves that id to the tail of the pending list, so the next drain starts on the others. During an outage this only changes the order; one embed is still tried per drain.
- Tests: `tests/test_recall_drops_superseded.py` (4): the vector lane (with warn-once), the lexical lane with the kNN blinded, preflight's reasoner prompt, and the drain tail. Each fails on the code before this fix. One assertion in `tests/test_vec_catchup.py` now expects the failed id at the tail.

## In v4.29.0 — a demoted memory stays demoted, and a save the embedder missed is indexed later (2026-11-15)

**Problem.**
- `POST /vec/backfill` put demoted memories back. Demoting a memory (a `supersedes` save, or `POST /memories/demote`) keeps its file and takes its vector out of the index, and that is all that keeps it out of recall. The backfill walker never looked at `superseded_by`, so one backfill re-indexed every demoted memory in the tenant. `mnemo-cortex migrate reindex` used the same walker and did the same.
- A save made while the embedding model was unreachable (an Ollama restart, say) was kept on disk but never indexed: the log said "raw memory retained unindexed" and nothing came back for it. Only a hand-run backfill would.
- Server, watcher and refresher log lines carried a time but no date, so a log that lives for months could not say which day an error happened.

**Fix.**
- The walker skips records with `superseded_by`. Backfill and reindex never embed them, and they delete any they find still in the index, so a store an earlier backfill damaged is mended by the next one. Backfill reports `superseded_indexed` and `superseded_removed`; reindex reports `superseded_removed`.
- `POST /vec/backfill?dry_run=true` embeds and deletes nothing. It returns `unindexed` (live memories not in the index) and `superseded_indexed` (demoted memories that are), so you can see the damage before repairing it.
- When a save cannot be indexed (a writeback, or the summary memory of an archived session), its id goes on the tenant's pending list, `vec_pending.txt` in the tenant's data dir. The server indexes the list on that tenant's next save that embeds, and at startup. It uses the primary embedding model only, as `/vec/backfill` does, never a fallback: two models' vectors in one index would not compare, and a hosted fallback would send memory text off the machine. A drain stops at the first failure, so a model that is still down is not hammered; a pending id that was demoted, deleted or indexed meanwhile leaves the list without an embed. Drain and backfill re-read the demotion mark after each embed, so a memory demoted while its embed was running is not put back. One tenant that cannot be opened at startup is logged and skipped; the others still drain.
- Log times read `2026-11-15 20:27:03` (`%Y-%m-%d %H:%M:%S`) in `server.py`, `watcher.py` and `refresher.py`. Nothing in the repo parses the old form.
- Tests: `tests/test_vec_catchup.py` (14) and one archived-session test in `tests/test_m_group_server.py`; each of 16 deliberate breaks of the fix fails at least one.

## In v4.29.0 — the installed service backs off when the server keeps failing to start (2026-11-15)

**Problem.** The systemd unit `robot-install.sh` writes restarts the server 5 s after every failure, forever. systemd's default start limit (5 starts in 10 s) never trips at that pace. So a server that refuses its config (a wrong-size embedding model, or a network address with no auth token) restarted every 5 s until someone noticed, and with a hosted embedding model each start is a paid call.

**Fix.**
- The unit backs off: `RestartSteps=4` and `RestartMaxDelaySec=60` next to `RestartSec=5` in `[Service]`. Retries come at about 5, 9, 17 and 32 s, then once a minute, so a refused config costs at most 1,440 starts a day. It never gives up: a server whose LAN or Tailscale address is not up yet at boot still comes back by itself once the address is. A start limit was the other choice, and it would have left that server down until someone ran `systemctl --user reset-failed`.
- Seen on systemd 259: a good run does not reset the backoff. A later failure waits the next step up, not 5 s. That is why the cap is short: after a slow boot, every later crash waits up to the cap. A manual start or restart (rerunning the installer is one) starts it over at 5 s.
- systemd older than 254 ignores the two keys with a warning and keeps the plain 5 s loop.
- `tests/test_robot_install_unit.py` pins the keys to `[Service]`, checks they take effect, and checks there is no start limit.
- The units shown in `docs/cortex-stick.md` and `docs/install-chatgpt.md` get the same two lines. The ChatGPT gate's unit also gets `RestartSec=5`: with systemd's 0.1 s default it hit the default start limit within a second and stayed down.
- macOS, documented only: on a startup refusal launchd restarts the server every 10 s until the config is fixed. launchd has no backoff setting. The comment in `deploy/macos/com.mnemo-cortex.server.plist` says so.

## In v4.29.0 — hosted embedding models get the index's size; a wrong size stops the server at startup (2026-11-15)

**Problem.** Mnemo's index holds 768 numbers per memory. OpenAI's text-embedding-3 models answer 1536 or 3072 unless asked, and the OpenAI and OpenRouter embedders never asked, so with either as the embedding model every save failed with a 500. Nothing said why until the first save.

**Fix.**
- The OpenAI and OpenRouter embedders send `dimensions: 768` for text-embedding-3 models. Other models get the field only from `extra.dimensions` in the embedding provider config (`0` = never send it), because OpenAI-compatible servers reject it for models that cannot shorten their vectors.
- At startup the server embeds one short string with the primary embedding model. If the answer is not 768 numbers it refuses to start, with one line naming the model, both sizes and what to use. An embedder that is down or slow (8 s, well inside the installer's 15 s wait for /health) only logs a warning, and the server starts as before.
- `agentb.yaml.example`, `robot.install` and the Model Tiers note in `integrations/claude-code/README.md` say so. Google gemini-embedding still needs `extra.output_dimensionality: 768`, as before.

## In v4.29.0 — the agent guides are held to the code (2026-11-15)

**Problem.** `robot.info`, `robot.install` and `llms.txt` are what an agent
reads instead of the code, and nothing checked them against it. Two of them
had drifted into claims the code never backed: `robot.info` listed a
`POST /mcp` Streamable HTTP endpoint, an OAuth 2.1 Resource Server mode and
`sk-mnemo-*` API keys, and `llms.txt` named the same HTTP MCP facade. None of
that exists in the code, and none of it ever did. `robot.info` was also
missing five bridge tools (`mnemo_save_trajectory`,
`mnemo_recall_trajectory`, `mnemo_transcript_push`, `mnemo_capture_pause`,
`mnemo_capture_resume`) and the `idea` category.

**Fix.** The guides now say what the server does. MCP clients connect
through the stdio bridge; there is no hosted HTTP MCP endpoint. The setup
wizard and the installer bind loopback (127.0.0.1), where no token is
needed; any other bind needs `server.auth_token` or scoped tokens, sent as
`X-API-Key` or `Authorization: Bearer`, and the server refuses to start
without one unless `server.allow_unauthenticated` is set. The five tools and
the category are listed. If you were planning around the HTTP endpoint or
OAuth: they were a documentation error, not a removed feature.

New `tests/test_guide_facts.py` pairs each checkable claim in the three
files with its source of truth (version, Python floor, dependency floors,
port, wizard and installer defaults, embedding size, sources, categories,
decay, MCP tools in both directions, REST endpoints, CLI commands and
flags), so a guide edit or a code change that breaks a pair fails the
build and names the file to fix. New CI job `robot-install-e2e` runs the
real installer against a real Ollama on every push;
`ROBOT_E2E_REQUIRE_OLLAMA=1` makes a missing Ollama a failure there instead
of a skip. No server or bridge code changed.

The REST endpoint check now goes both ways, like the MCP tool check:
`robot.info` gained the 16 routes the server served and the guide left out
(`/ingest`, `/sessions*`, `/capture/*`, `/proposals*`, `/passport/*`), each
with a purpose line, and a route added to the server without a line in
`robot.info` now fails the build. The CI Ollama is pinned to 0.40.16, the
version our own Mnemo host runs.

## In v4.29.0 — Cortex Stick: the Windows eject says why it failed (2026-11-14)

**Problem.** On IGOR-2 the Shell.Application Eject verb returned 0 while
the volume stayed mounted: something held a handle (GoogleDriveFS is the
suspect). All anyone got was "still mounted, a cloud-sync client?" — no
step, no error, nothing to act on.

**Fix.** Windows now ejects through Win32 first: open `\\.\E:`, then
`FSCTL_LOCK_VOLUME` (20 tries over 10 s, the window of Microsoft's own
eject sample, since a holder may let go), `FSCTL_DISMOUNT_VOLUME`,
`IOCTL_STORAGE_MEDIA_REMOVAL` (allow removal) and
`IOCTL_STORAGE_EJECT_MEDIA`, via ctypes (no new dependency; the control
codes are derived with `CTL_CODE` from the SDK's `winioctl.h`, derivation
in the code). Every failure names the step and the Win32 error by name and
number, e.g. `FSCTL_LOCK_VOLUME failed after 20 tries: ERROR_ACCESS_DENIED
(5), a process still has files open on H: …`; codes without a name fall
back to the FormatMessage text. When the open or the lock fails, the Shell
verb still runs as the fallback, and if that fails too the message says
both routes failed and why each did. A failure from the dismount on is
final (the volume's state already changed) and says so. Success is still
the volume being gone after 30 s, never an exit code, and the EJECT FAILED
line and toast carry the named reason. Linux and macOS are unchanged. New
`tests/test_stick_eject_win32.py` (kernel32 is always faked; no test
touches a real volume).

## In v4.29.0 — the nightly dream tries once more when a run fails (2026-11-14)

**Problem.** The dream gets one attempt a night. On 2026-11-13 the run started
during a two-hour Anthropic outage (503s on every call), exited 1 with no
brief, and nothing tried again until the next night.

**Fix.** A run that fails before writing its brief waits
`MNEMO_DREAM_RETRY_MINUTES` (default 120; 0 turns it off) and runs ONCE more
in the same process. It is never retried after the brief is written, on a
dry run, or for a missing key or a non-Claude model id. A second failure
exits 1 as before. A machine that is off at the scheduled time is not
covered: that is a Task Scheduler setting. New `tests/test_dream_retry.py`.

## In v4.29.0 — `mnemo-cortex health` stops printing "0 memories" (2026-11-13)

**Problem.** `/health` stopped sending `memory_entries` in v2.11.0, but the
health command kept reading it with a default of 0, so every working install
printed "0 memories" in its API server line, even right after a save. It
made a working install look empty.

**Fix.** The line shows a count only when the server sends one (servers
before v2.11.0). New `tests/test_health_cli_api_line.py`.

## In v4.29.0 — the robot installer's service runs on the settings it writes (2026-11-13)

**Problem.** `robot-install.sh` wrote its settings to
`~/.config/mnemo-cortex/mnemo-cortex.yaml`, but the service it installed
never loaded that file: the env file set no `AGENTB_CONFIG`, and the file is
not on the server's search path. With no config, the server's bind address
defaults to `0.0.0.0`, and since v4.9.5 (the fail-closed auth check) a
server on `0.0.0.0` with no token refuses to start. So **every robot install
since v4.9.5 failed its smoke test, and an install made before v4.9.5
stopped starting after an upgrade.** Those older installs ran on the
built-in defaults and kept their memories in `~/.agentb`, not the
`data_dir` the manifest named. Two more gaps sat behind the first: the
generated config had no `api_key`, so even a loaded config would have sent
the reasoning provider an empty key; and a re-run used `systemctl enable
--now`, which leaves an already-running service on its old settings.

**Fix.**
- The env file sets `AGENTB_CONFIG` to the generated config. Five env
  lines nothing read (`AGENTB_DATA_DIR`, `AGENTB_REASON_MODEL`,
  `AGENTB_EMBED_MODEL`, `AGENTB_REASON_URL`, `AGENTB_PORT`) are gone; the
  config is the one place those settings live.
- The generated config names keys as `api_key: "${VAR}"` (reasoning, and
  embedding when its block sets `api_key_env`); the key itself stays only in
  the 0600 env file. Values are written quoted, so a path with `:` or `#`
  can't break the YAML.
- A provider whose `api_key_env` variable is unset stops the install
  before anything is written, with a plain-words error that points at the
  all-local reasoning block.
- Re-runs restart the service (`enable` + `restart`). Once a config
  exists it is kept and decides `data_dir`, providers, host and port; the
  unit binds the host and port the config names, so the auth check and
  the real bind address can't disagree. Keys a kept config names as
  `${VAR}` come from the environment or, if unset there, from the
  previous env file; one with no value anywhere stops the run before
  anything changes.
- Upgrading an older install: when the env file has no `AGENTB_CONFIG` line,
  the installer asks the server's own config loader where the old service
  kept its data. If that folder holds files and the configured `data_dir`
  holds none, it stops the old service, copies everything across, checks
  every file by SHA-256, leaves the originals in place, and reports it in
  `steps.migration`. If both folders hold files, if one is inside the
  other, or if the config names a different embedding model than the one
  the memories were made with, it stops and changes nothing. A config an
  older installer generated gets the missing `api_key` line, with a
  `.bak-<time>` copy of the file as it was. Safe to run twice.
- The smoke test now fails unless `/health` reports the config's reasoning
  and embedding providers and the test memory lands in the config's data
  folder. Before, a server running on the wrong settings passed. When the
  server doesn't come up, the error quotes its last log line (for example
  the auth refusal) and the JSON carries the log tail.

**If your robot install stopped starting after v4.9.5:** run
`./robot-install.sh` again. Your memories are kept: they are copied from
`~/.agentb` into the configured folder and the originals stay where they
were. One change you will notice: the old service reasoned on local
Ollama (its built-in default); after the re-run it reasons on the provider
your config names, OpenRouter by default, so memory text goes there. The
installer prints that line and records it in `steps.migration`
(`reasoning_from`, `reasoning_to`). To stay local, switch reasoning in
`~/.config/mnemo-cortex/mnemo-cortex.yaml` to the all-local block shown in
`robot.install` and run the installer again.

Verified in scratch home folders with the real installer and a real server
start: fresh install; an older install with memories in `~/.agentb`
(copied, found by recall through the new server, originals unchanged);
both folders populated (stopped, nothing changed); run twice; all-local
config with no key; key unset (stopped before writing); embedding model
changed (stopped, nothing changed). With the `AGENTB_CONFIG` line removed,
the new smoke test fails. The cases ship as `tests/robot-install-e2e.sh` (scratch
homes, the real installer, a real server start through a systemctl
stand-in, a fake OpenRouter key check; cases that save memories skip
without Ollama): `bash tests/robot-install-e2e.sh`. Docs (`robot.install`, `robot.info`
`install.install_paths`, INSTALL.md §2a, README, `llms.txt`) describe the
fixed behaviour.

## claude-desktop bundle rebuilt on bridge 2.40.1; the build is now a script CI runs (2026-11-09) — no server change (server stays v4.28.4)

**Problem.** The published `mnemo-cortex.mcpb` still carried bridge 2.17.0 from
July; the bridge beside it was 2.40.1, 31 bridge releases on. The one-click
install was missing every tool and fix since (transcript push, fact
authority, proposals, memory demote, session checkpoint), **including the
2.40.1 security fix: the old bundle's `wiki_search` still ran a shell
(GHSA-h2jf-xmmf-2w8p). If you installed the bundle before this date and use
a wiki directory, reinstall it.** The cause was the same as the
July rebuild: `BUILD.md` listed the bridge's files by name, the bridge had
grown from 3 sibling modules to 19, and nothing ran the recipe. The bridge's
19 unit-test files were not in CI either, and CI tested Python 3.11 and 3.12
while the machines that run Mnemo daily are on 3.13 and 3.14.

**Fix.** `scripts/build-mcpb.sh` builds the bundle with plain `zip` (no `mcpb`
CLI): it takes every runtime module by glob, installs production dependencies
from the lockfile, refuses a manifest whose version or tool list disagrees
with the bridge, and replaces the output only after the built bundle answers
an MCP handshake (`scripts/mcp-handshake.mjs`). The manifest is 2.40.1 and
lists 32 tools (22 by default, 10 more when a brain or wiki directory exists).
CI gains three things: a `desktop-bundle` job that runs the build on every
push, a `bridge-tests` job (Node 18, 22, 24), and Python 3.13 and 3.14 in the
test matrix. Verified before commit: a real `mnemo_recall` through the
unpacked bundle against an auth-enabled server returns memories with the key
and a loud `401: Unauthorized` without it.

## v4.28.4 — Anthropic provider: Sonnet 5.5 default, thinking blocks skipped (2026-11-05)

**Problem (PR #25, SamHofmannOfficial).** The setup wizard offered
`claude-sonnet-4-5-20250929` as the Anthropic default, and Anthropic retires
that model on 2026-11-30 (recommended replacement `claude-sonnet-5-5`).
`AnthropicReasoning.generate` also read `content[0]["text"]`; Sonnet 5.5 and
Haiku 5.5 think by default, so the first block can be a thinking block and
the call raised `KeyError`.

**Fix.** Wizard default is `claude-sonnet-5-5`; `generate` joins the `text`
blocks and skips every other block type, the same way `mnemo-dream.py` already
did. New `tests/test_anthropic_generate.py` covers a thinking-first reply and
an empty reply. Noted for later: `generate`'s `max_tokens=2048` budget covers
thinking plus answer on thinking models.

## v4.28.3 — httpx request logging no longer prints Discord webhook URLs (2026-11-05)

**Problem (bus #6034).** `httpx` and `httpcore` log every request URL at INFO.
A Discord webhook URL *is* the credential, so the dreamer's daily Discord post
(`mnemo-dream.py`) and the embedder alert (`agentb/providers.py` via
`agentb/server.py`) wrote the live `mnemo-dreamer` webhook, token included,
into `dreams/cron.log` (15 lines) and `server.log` (4 lines) on the IGOR-2 host.
Found by Winston (CC2) during the guards audit; the hook was rotated the same
day and the logs masked.

**Fix.** Right after `logging.basicConfig` in both `mnemo-dream.py` and
`agentb/server.py`, the `httpx` and `httpcore` loggers are pinned to WARNING.
Request URLs no longer reach any log; failures still do. Patch authored by
Winston (CC2), applied and shipped by CC.

## v4.28.2 — Jev shadow proposes session_log for session wrap-ups (2026-10-30)

**Problem (issue #23).** When an agent saved a multi-topic `[SESSION END]`
summary under `current_state` or `decision`, the Jev shadow correctly
noticed the category was off but proposed `incident`, because `session_log`
is not among the criteria Jev is asked about. The reviewer had to reject a
proposal that spotted a real mis-filing.

**Fix.** `agentb/jev_live.py`: when Jev disagrees with the stored category
AND the text reads as a session summary (a `[SESSION END]` marker, or three
or more numbered items), the proposal names `session_log` and carries a
second evidence quote saying what Jev said and why the label changed. Jev
remains the trigger; agreement still files nothing; the stored category
still never moves without an accept. Counters are unchanged (the call is
still Jev's disagreement). Nine tests added in `tests/test_jev_live.py`.

## v4.28.1 — SECURITY: wiki_search ran shell commands from the query (2026-10-30)

**Problem.** GHSA-h2jf-xmmf-2w8p, reported by Artur Chlebicki
(@Artur12555), CVSS 3.1 7.8 High (AV:L, UI:R). The MCP bridge's read-only
`wiki_search` tool built a shell command string and put the query inside
double quotes. `$(...)` and backticks still expand inside double quotes, so
a search term shaped that way ran commands as the bridge user. Reproduced
over stdio against bridge 2.40.0 with a canary file. Preconditions: a wiki
directory exists (`WIKI_DIR`, default `~/wiki`) so the tool registers, and
the host invokes the search with attacker-chosen text. Stdio-local; not a
network RCE. The Mnemo server itself is unaffected.

**Fix.** MCP bridge **2.40.1**: grep receives its arguments directly
(`execFileSync`, new `wiki-search.js`); the query is one argument after
`-e`, so a leading dash or any shell character is plain text. Semantics
unchanged (case-insensitive, `*.md` only, result and context caps).
`wiki-search.test.js` covers eight injection shapes plus option- and
path-shaped queries. The two remaining `execSync` calls in the bridge are
fixed strings (`git rev-parse`, `git pull --ff-only`) with no user input;
`wiki_read` already guards path traversal and `wiki_index` reads one fixed
file. Thank you, Artur.

## v4.28.0 — capture pause is per-agent; fleet-wide only on request (2026-10-24)

**Problem.** The v4.1 capture gate was one switch for the whole server. On
2026-10-23 CC paused capture for 240 min to handle a leaked password, and the
pause silently discarded Opie's `session_checkpoint` writeback and failed the
hourly transcript ship for every tenant (Opie #5185, cron-report #5184). The
pauser was the only one who knew. Snag:
`snag-mnemo-capture-pause-is-server-wide-and-checkpoint-says-ok.md`.

**Fix.** `CaptureGate` holds one pause per scope in `capture-pause.json`
(`{"pauses": {scope: entry}}`; the pre-4.28 single-entry file is read as a
fleet-wide pause so an in-flight pause keeps its expiry across the upgrade).
`POST /capture/pause` takes `agent_id`: set → only that agent's ambient
writes (`/writeback` auto-shaped, `/ingest`, `/chat` saves, `/transcripts`
uploads) are discarded; omitted → fleet-wide, and the reply carries a
`warning` saying so. `POST /capture/resume` takes `agent_id` too: clears that
agent's pause and any fleet-wide one (owned by nobody), leaves other agents'
pauses alone; no body clears everything (old wire shape). `/capture/status`
and `/health.capture` gain `fleet_wide` + `scopes`; the legacy top-level
fields stay for existing readers. Writes with no `agent_id` are gated by the
`default` scope and by fleet-wide pauses only.

**Bridge 2.39.0.** `mnemo_capture_pause` sends `agent_id=MNEMO_AGENT_ID` by
default and gains `fleet_wide: true` for the old behaviour; the reply names
the scope the SERVER applied (a pre-4.28 Cortex returns no `fleet_wide` and
the bridge then says the pause is fleet-wide — it is). `mnemo_capture_resume`
is scoped the same way.

**Review fixes (code-reviewer, same day).** A re-pause on a scope keeps the
later `resume_at` (CC, CC2 and CC3 share tenant `cc`; a 5-min pause must not
cut a 240-min one short). The pause reply carries the fields of the pause
just set, plus `scope`. A bare resume (pre-4.28 bridge) lifts only the
fleet-wide and `default` scopes; `all=true` clears everything. `agent_id` on
both endpoints runs through `validate_agent_id` (`""` and `"*"` → 400). The
bridge's resume reply says "fleet-wide" when the server returns no `scopes`.

**Tests.** 12 new in `tests/test_capture_gate.py` (scoped vs other agent,
fleet-wide, two independent pauses, scoped resume lifts fleet-wide, legacy
file, per-scope expiry, both endpoints, bare resume spares scoped pauses,
bad agent_id → 400, re-pause never shortens, reply names its own pause);
suite 1215 passed. Bridge `test.js` 7/7 + a stdio seam test against a
scratch 4.28 server (scoped pause lands as `scopes={cc-handshake}`,
`fleet_wide=false`; resume clears it; fleet-wide form reports itself).

## v4.27.0 — SECURITY: no wildcard CORS, foreign origins and hosts refused without auth (2026-10-18)

**Problem.** GHSA-682p-grrx-wrwg (high, reported 2026-08-20 by kasparovabi).
The server shipped `cors_origins: ["*"]` by default, and the default auth
posture is none. A browser on the same machine is a loopback client, so any
web page the user visited could read `/facts`, `/sessions`, transcripts and
dreams, write facts, pause capture, and plant trajectories — the loopback peer
check never saw a difference. A DNS-rebinding page did the same with no
`Origin` header at all. Deployments with `auth_token` or scoped tokens were
not affected (the token is the gate, and a page cannot attach it).

**Fix** (contributed by kasparovabi, merged as-is after maintainer review).
`server.cors_origins` now defaults to `[]` in the dataclass, the YAML loader
and `agentb.yaml.example`; `CORSMiddleware` is only installed when origins are
listed. When no auth is configured and `allow_unauthenticated` is off, the
request-time loopback guard also refuses any request whose `Origin` is neither
loopback nor listed (a `"*"` left in an old YAML does not reopen it, and CORS
"simple" requests that skip preflight are covered), and any request whose
`Host` is not a loopback address, `localhost`, the configured bind host or this
machine's own hostname. Origin-less clients (CLI, curl hooks, the MCP bridges)
and the same-origin Pocket UI are unchanged.

**Maintainer follow-up (code review of the fix).** The Origin check now
applies whenever no token is configured, `allow_unauthenticated: true` (the
Docker opt-in) included — opting open trusts LAN peers, not every web page a
LAN user visits. The peer and Host checks stay loopback-mode only, so an
opted-open server reached by name from other machines keeps working; it
remains exposed to DNS-rebinding READS until it sets a token. An Origin
naming this machine's hostname is accepted like the matching Host (a Pocket
tab opened at `http://<hostname>:50001/app/` could load but not post).
`socket.getfqdn()` dropped from startup: a blocking reverse lookup that can
stall for seconds on macOS or with broken DNS; `gethostname()` covers it.

**Operator note.** If you reach an unauthenticated loopback server through a
hosts-file alias or a Host-preserving reverse proxy, set `auth_token` or
bind an alias your machine owns. `file://` pages and browser extensions now
need an entry in `cors_origins`. Tests: `tests/test_cors_origin_guard.py`.

## Unreleased — dreamer: Claude API direct, Haiku 5.5, OpenRouter as a loud fallback (2026-10-09)

**Problem.** Every Dreamer LLM call went through OpenRouter to
`google/gemini-2.5-flash`. The fleet's cheap bulk LLM jobs now run on the
Claude API (Guy, 10-09; spec `spec-haiku-direct-2026-10-09.md`). The key lands
on IGOR-2 AFTER this code pulls, so a dream run in between must not break.

**Fix.** `_call_openrouter` → `_call_llm`, provider chosen by env.
`ANTHROPIC_API_KEY` set → `_call_anthropic`: native Messages API over `httpx`
(`x-api-key`, `anthropic-version: 2023-06-01`, top-level `system`, no
`temperature`, since Haiku 5.5 400s on a non-default value). The default model
is `claude-haiku-5-5` (`MNEMO_DREAM_MODEL` still overrides). The answer is the
join of `text` blocks (adaptive thinking may put an empty `thinking` block
first). Usage is mapped to `prompt_tokens`/`completion_tokens`, so the
run's usage line keeps working. A `refusal` (no server-side fallback on Haiku)
logs an error and raises; a transport error (timeout, connect) or a 200 whose
body is not a JSON object raises RuntimeError too, so each stage's existing
`except RuntimeError` costs one call, not the night's run; a 200 with no text (e.g. thinking spent the
whole `max_tokens`) raises, the same guard as OpenRouter's "200 but no choices";
`max_tokens` with text returns it with a `TRUNCATED` warning. Unset → today's
OpenRouter path, byte-for-byte, with ONE `dreamer on OpenRouter fallback —
ANTHROPIC_API_KEY unset` warning per run; its default model stays
`google/gemini-2.5-flash`. `_call_openrouter_adaptive` → `_call_llm_adaptive`
(same halving loop) also treats Anthropic's oversize answers as size errors: 400
"prompt is too long" and 413 `request_too_large`. The startup check accepts
either key. SUNSET: delete the OpenRouter path after the first green Anthropic
dream. Effort and caps (CC ruling 10-09; Haiku 5.5's adaptive thinking
spends from `max_tokens`): the contradiction judge sends `output_config:
{"effort": "low"}` (cap 1024 unchanged). Per-agent briefs and the rollup keep
the default effort with doubled caps: per-agent 2048 → 4096, rollup and its
retry 4096 → 8192. Fact extraction (8192) and strategy distill (16384) are
unchanged. `effort` is Claude API only; the OpenRouter path ignores it.
**Follow-up 2026-10-10.** First real night: stage 2 rollup returned a 200 with
`stop_reason=max_tokens`, one thinking block, no text — adaptive thinking spent
the whole 8192 — and the guard above ended the run (no brief, exit 1). Caps
raised to the platform's non-streaming guidance: per-agent 4096 → 8192, rollup
and its retry 8192 → 16384. Unused tokens cost nothing. The two cap-pinning
tests follow.
Tests: `tests/test_dream_provider.py` (18, HTTP faked); `test_dream_cap`
and `test_dream_contradiction_triage` patch the renamed functions.

**Deploy note.** `MNEMO_DREAM_MODEL` must name a model of the provider in
use. If the env still pins an OpenRouter id (`vendor/model`, e.g. `google/...`)
while `ANTHROPIC_API_KEY` is set, `main()` logs an ERROR and dreams on
`claude-haiku-5-5` instead of letting every call 404. Fix the env when you see it.

**Sunset 2026-10-10.** The gate is met: brief `2026-10-10.md` boots stamped
`Provider: anthropic · Model: claude-haiku-5-5 · Truncated: no`. The OpenRouter
path is gone: `_call_openrouter`, its key and URL, the fallback warning and the
vendor/model scream. `_call_llm` calls `_call_anthropic` directly. No
`ANTHROPIC_API_KEY`, or a `MNEMO_DREAM_MODEL` that is not a `claude-` id, now
logs an ERROR and exits 1 in `main()` before any harvest (supersedes the deploy
note above: no silent fall back to Haiku). A `--dry-run` skips that gate unless
Stage 0.7 is on, since only Stage 0.7 calls the API on a dry run.
`_call_llm_adaptive` halves only on Claude's oversize shapes (400 "prompt is too
long", 413 `request_too_large`). The header stamp is unchanged and still names
the provider. Caps from 228e396 untouched.
Tests: the OpenRouter cases in `tests/test_dream_provider.py` become the
exit-1 gate cases (21 → 20); `test_dream_cap` fakes Claude's errors and pins that
the retired shapes are no longer retried.

## Unreleased — tools: transcript-ship counts a vanished file as GONE, not FAIL (2026-10-02)

**Problem.** The walk lists every `*.jsonl`, then stats each one; Claude Code
sweeps old sessions while that runs, so a listed file can be gone by stat
time. The shipper counted the ENOENT as `failed` and exited PARTIAL -- the
17:12 hourly cron went red on 8 of them with nothing to ship and nothing broken.
Tools only; the server is unchanged.

**Fix.** `FileNotFoundError` at stat is `GONE`: dropped from the state file,
counted (`gone=N`), exit unaffected. Any other stat error is still `FAIL`.
Test: `test_ship_file_vanished_after_listing_is_gone_not_failed`.

## v4.26.4 — redact: bounded credential-name prefixes, hostile runs stay linear (2026-10-02)

**Problem.** `redact_text("-hf_" * 20000)` (80k chars) took ~93 s. The snag
blamed the strict vendor patterns; timing each pattern alone showed the whole
cost in `generic-assignment`, whose name prefix `[a-z0-9_-]*` swallowed the
entire run and backtracked a character at a time from every `\b` -- O(n^2).
`env-credential` had the same unbounded `[A-Z0-9_]*` for uppercase runs.
Ingest is synchronous, so one pathological paste stalled a writeback.

**Fix.** Both prefixes bounded to `{0,64}` (the bound is on the part BEFORE the keyword; no real name carries 65+ chars there; `credential-assignment` still catches an over-long `NAME=` form).
80k hostile chars now redact in ~0.4 s (uppercase run ~0.2 s); every existing redaction test
unchanged. Regression: `test_hostile_prefix_run_stays_linear` (< 1 s).

## Unreleased — tools: transcript-ship keeps an unresolved conflict red (2026-09-29)

**Problem.** After a 409 the shipper cached `status: conflict` in its state
file and, on every later run, counted the unchanged file as `skipped_same`
and exited 0. The cron alerted once (CC #3989) and then went green for as
long as the archive and the file disagreed -- a silent degradation. Tools
only; the server is unchanged.

**Fix.** `_count_unchanged`: an unchanged file whose last ship was a
conflict is reported again (`CONFLICT ... unresolved since <at>`, counted,
EXIT_PARTIAL) without re-POSTing. Test updated to lock the new verdict.

**Specimen.** Opie's Cowork transcript `b6014bf8`: Cowork rewrote the export
as a post-compaction fragment; the archive held the full transcript and
refused it. Resolved by merging full + fragment (prefix-verified) -> REPLACED.

## v4.26.3 — Redactor: a leading half of a key standing alone (2026-09-25)

**Problem.** 4.26.2 joins a split key when both halves sit next to each
other. The same `ls` that listed the key-named file also printed
`ls: cannot access 'AIzaSyB…nxcN'` -- each half on its own line -- and 14
characters are not a key by the strict shape, so the halves survived the
v6 re-scrub (CC2 #3902).

**Fix.** Two fragment patterns: `AIzaSy` + 6..29 key characters (every
Google key starts `AIzaSy`; the bare prefix survives as prose) and
`sk-ant-api<digits>-` + 4..19. `REDACTION_VERSION` 6 → 7 re-scrubs stored
transcripts. The TRAILING half has no prefix and no shape: it is a hand fix
at the source `.jsonl.gz`, never at the index (the index is rebuilt from
the gz on every reprocess, which is how the two hand-redacted index rows
came back).

## v4.26.2 — Redactor: keys split by whitespace or a file name (2026-09-25)

**Problem.** Every vendor pattern matches a key as ONE unbroken run of
characters. A key broken by a space passed every scrub, the v5 re-scrub
included: on 2026-09-24 an `ls ~/Downloads` tool_result listed a file NAMED
with a (dead) Google key that had a space in it, and the two halves (14 + 25
characters) sat in the cc session archive until a loose byte scan found
them by hand (`snag-redactor-misses-whitespace-split-keys.md`, CC2 #3891).
The same shape arrives from a wrapped terminal line or a JSON-escaped
newline in raw JSONL.

**Fix.**
- A loose pass at the end of `redact_text`: a vendor prefix (`AIza`,
  `sk-or-`, `sk-ant-`, `sk-proj-`, `gh*_`, `github_pat_`, AWS, `xox*-`,
  Stripe, `tskey-`, `hf_`, `npm_`, Shopify), then key-character runs
  separated by whitespace or a literal `\n` `\r` `\t`, up to four gaps.
  It runs before the strict patterns. Leading fragments are joined while
  the strict vendor pattern accepts the join and the next fragment is not a
  plain lowercase word; the longest such span goes as one
  `[REDACTED:<kind>]`. Prose after the key survives (`sk-ant- keys are
  rotated` is prose), a wrapped tail goes with its head, a join that never
  passes is left alone and the scan restarts inside it. A code-like token
  right after a key (`AIza… v2`) may be taken with it -- fail toward
  redaction.
- `REDACTION_VERSION` 5 → 6, so `reprocess_all` re-scrubs every stored
  transcript on the next start.

**Not covered (by design).** A lone fragment with no vendor prefix has no
shape to match; the 09-24 row also held the halves separately (`ls: cannot
access` splits at the space) and those were redacted by hand. A generic
prefix-less split stays a human job.

## v4.26.1 — Redactor: short secrets after a credential name, and Cookie headers (2026-09-24)

**Problem.** The `name=value` patterns needed a value of 16+ characters, so
`password=abc123`, `password="abc123"`, `api_key=abc12345` and
`PASSWORD=abc123` passed unredacted into storage and, with the Jev shadow on,
out to TypeSafe (`snag-redactor-short-kv-secret-passes.md`, batch 2 leftover
#4). Cookie and Set-Cookie headers were not redacted at all (leftover #3).

**Fix.**
- New kind `credential-assignment`: a value of **6+** characters after a
  credential-NAMED key (`*password`, `*passphrase`, `*token`, `*secret`,
  `credentials`, `authorization`, `cookie`, and `*_KEY` only after a
  credential word: api/access/secret/private/client/signing/encryption/
  master/auth/session/service, any case). Two shapes: a quoted literal with
  any spacing (`password = "abc123"`, escaped quotes in raw JSONL too), and
  an unquoted value with no spaces that ends at whitespace, `&`, `;`, `,`,
  `)`, a quote, a backslash or the end (env files, CLI flags, `?token=` in a
  URL, kwargs). Generic names keep the 16-character floor; the 16+ patterns
  still fire first, so a long secret reports the kind it did before.
- CC rulings (#3837). **I1:** a bare UPPERCASE `*_KEY` (`SORT_KEY`,
  `PRIMARY_KEY`, `PUBLIC_KEY`, `CACHE_KEY`) does not get the 6 floor; it
  keeps 16, which `env-credential` now enforces (`SHOPIFY_KEY=<16+>` was not
  redacted in text before this release). **I2:** a spaceless
  `token=self.access_token` IS redacted — fail closed. **D4:** `,` and `)`
  end a value instead of failing it open, so `f(password=pw_var1, x=1)` loses
  the argument, and a comma between value characters stays inside the value
  (`PASSWORD=abc,123` goes whole) unless the next chunk starts a new
  `name=`, a call, an index or a comparison. The 6 floor counts non-comma
  characters (it may count into a following `name=`, erring toward redaction).
- Code that still keeps its right-hand side: a call (`(`), an index (`[`), a
  comparison (`==`) and an `x = y` assignment (spaces).
- New kind `cookie`: the whole value of a `Cookie:` / `Set-Cookie:` header,
  when it starts with `name=value` (prose about cookies survives); a quoted
  cookie value goes whole. `cookie` joins the credential field names, so a
  JSON headers dict loses the value too, and a list under a credential name
  (Node's `set-cookie` array) loses every scalar element.
- Linear time: `=` is not an unquoted value character (except trailing
  base64 padding) and a cookie name has no `:`, so no input makes the scan
  restart and re-read to the end (the review of the draft found 12 s at
  100k characters; now about 0.1 s at 200k).
- `REDACTION_VERSION` 4 → 5: the startup sweep re-scrubs archived transcripts.

**Tests.** 12 short-assignment and 5 Cookie cases plus the JSON shapes (all failing on 00309b6),
17 ruling cases and a bare-`*_KEY` 16-floor test (#3837), a
49-line false-positive corpus that must come back byte-identical (config
lines, names that merely contain a credential word, code, placeholders, prose
about cookies), a linear-time check on 200k-char name runs and the review's
rescan inputs, and a transcript
re-scrub test (a v4 archive is re-run and the short secret leaves the raw
file, the turns and FTS).

**Known gaps (not in this release).** YAML/INI with spaces or a colon
(`password: abc123`, `password = abc123` unquoted) still needs 16+
characters: those shapes are indistinguishable from type hints and code
assignments. A value followed by `,` or `)` in prose is left alone for the
same reason. Also not covered: `--password abc123` (space, no `=`); a
quoted value after a colon (`password: "abc123"`, compose files, JS objects);
Python-repr dicts (`{'password': 'abc123'}`); a raw-JSON list under a
credential name (`"set-cookie": ["…"]` as text; the parsed form is caught);
an escaped quote inside a quoted value; `pwd=` / `pass=` names.

## v4.26.0 — Proposal envelope: one home for machine proposals, and the Jev shadow as its first writer (2026-09-24)

**Problem.** Machine writers had different shapes and only one of them had a
review path. The locked-fact proposals (v4.23) held a string of evidence; the
planned Jev live-path shadow would have added a second machine opinion
(`jev_category`) to the memory JSON with no review path at all. Spec:
`brain/spec-blend-build1-proposal-envelope.md` (v1, Opie-approved #3823);
why: `spec-fleet-memory-blend-v0.md` §3.3.

**Fix.**
- **One table, widened in place.** `fact_proposals` gains `target_kind`
  (`fact` | `memory_category` | `memory_note`), `target_ref`,
  `evidence_quotes` (JSON list, each quote passed through `redact_text`),
  `confidence_score` (0–1) and `source_run`, through the existing idempotent
  `_NEW_COLUMNS` ALTER path; plus `idx_proposals_target`. Old rows read as
  `fact` with no quotes. `entity`/`attribute` stay NOT NULL: a memory proposal
  writes the sentinel `entity='memory:<tenant>/<id>'` (facts.sqlite is global,
  memory ids are per tenant), `attribute='category'|'note'`.
- **`FactsStore.propose_memory`** refuses an unknown kind, no quotes, a quote
  over 500 chars, a confidence outside 0–1, a category that is not one, or a
  memory not on disk for the tenant. An identical pending proposal bumps
  `seen_count`; one rejected within 30 days is held (`held_by_rejection`, no
  row), so a nightly machine opinion is not refiled after Guy said no.
- **Routes.** `POST /proposals` (memory kinds), `GET /proposals?kind=&status=`
  (with `pending_by_kind`), `POST /proposals/{id}/resolve` (every kind),
  `GET /proposals/jev-stats?days=`. `GET /facts/proposals` is now
  `GET /proposals?kind=fact`; `POST /facts/proposals/{id}/resolve` is kept and
  resolves every kind. **Master token only:** no `/proposals` route is in
  `SCOPABLE_ENDPOINTS` — facts.sqlite is global, and a scoped GET would show
  Guy's locked facts (the same reason `/facts` is not scopable).
- **Resolution.** `fact` keeps its exact semantics. Accepting a
  `memory_category` proposal is an append-only amendment: `category_original`
  is written the first time only, `category` moves through the atomic writer,
  `needs_reclassification` is cleared and `classified_by='proposal:#N'` so the
  nightly reclassify pass never overwrites Guy's word, and `fact_history` gets
  a `memory:<tenant>/<id>` row. If the proposal cannot close after the file
  moved, the file is put back (file and proposal never disagree). After the
  commit the vec index `category` column follows (recall pre-filter, #468) —
  on the event loop, beside every other write to that one connection. Category is a filing field (outside
  `SEALED_FIELDS`), so no re-seal: `ledger verify` stays intact. Accept is
  manual only. `memory_note` lists but cannot be accepted yet.
- **Jev live-path shadow** (`agentb/jev_live.py`). Off unless
  `MNEMO_JEV_KEY_FILE` names a readable key (read once at startup; header only;
  never logged, never in a URL, never in a repr). After a writeback commits, a
  background task asks Jev for the category and files a `memory_category`
  proposal only on disagreement; the stored category never changes. Only
  tenants in `MNEMO_JEV_TENANTS` (default `cc`) are sent. `redact_text` runs on
  the outbound payload. At most 8 calls in flight; overflow is dropped and
  counted, never queued. A 5 s total deadline (`asyncio.wait_for`, since httpx
  timeouts are per network operation). `session_log` and regex-placeholder
  categories are skipped. Counters per UTC day × tenant × stored category ×
  0.1 confidence band: `eligible, dropped, attempted, ok, timeout, error,
  agree, disagree` (table `jev_shadow_stats`, counters only, no text). Every
  call ends in exactly one terminal counter: a malformed answer, an unexpected
  exception or a crash between counter writes is an `error`, never a silent
  dead task; a lost proposal row is logged as LOST; held drop counts survive a
  failed write. A day is RED when writebacks qualified but no call was made,
  or when error+timeout exceed 20 % of calls. A key file that is named but
  does not load reads RED, not OFF.
- **Dream brief.** The proposals block reads `GET /proposals` — locked-fact
  rows first, with the whole ten-row cap, so nightly Jev rows cannot crowd
  them out — groups by kind, and its count line reads `Pending proposals: N fact · M category` (it
  replaces the old "to locked facts" line). One `jev shadow` line sits second
  in the block (the boot composer trims from the bottom); `OFF` when no key.
- **Stick.** `memory:` audit rows stay on their host (`dump_history` skips
  them): a memory's history belongs to its tenant.
- **Bridge 2.33.0:** `mnemo_fact_proposals` gains `kind` (default `fact`, same
  route and same text as 2.32.0) and shows quotes and score for memory kinds.

**Known gap (not fixed here).** The redactor's generic `key=value` pattern
needs a value of 16+ characters, so a short secret such as a 6-character
`password=` value passes unredacted — into storage and, with the shadow on,
out to TypeSafe. Tracked as `snag-redactor-short-kv-secret-passes.md` (batch
2, leftover #4); it needs its own REDACTION_VERSION bump. The acceptance tests
use an 18-character secret and prove the wiring, not the threshold.

**Not in this build:** dreamer/analyst rerouting, auto-accept at any
confidence, echo-guard on facts (#7), the cronalarm-report line.

## v4.25.4 — Re-scrub archived transcripts under the v4.25.3 redactor (2026-09-24)

**Problem.** v4.25.3 fixed the redactor (JSON-key credentials, partial PEM) but
left `REDACTION_VERSION` at 3, so transcripts archived before it kept those
secret shapes on disk.

**Fix.** `REDACTION_VERSION` 3 → 4. The startup reprocess sweep re-runs every
archived transcript whose manifest carries an older version through the current
redactor. No other change.

## v4.25.3 — Security: the four HIGHs from the CC3 code inspection (2026-09-24)

**Problem.** CC3's read-only inspection (`code-inspection-2026-09-24-cc3.md`,
findings #1-#4, re-probed by CC on ea89ebb) found four ways a secret reached
storage or the logs:
- **#1 JSON-key credentials unredacted.** `{"password": "…"}`, `{"api_key": …}`,
  `{"GITHUB_TOKEN": …}` passed through. `redact_obj` walked the key and the
  value as separate strings, and the name-then-`[=:]` patterns never match raw
  JSON (the closing quote sits between the name and the colon).
- **#2 Partial private keys stored raw.** The PEM pattern needed both BEGIN and
  END lines, so `head` of a key file or a clipped tool_result kept its body.
- **#3 Google API key in the URL.** `?key=…` on every Google call; httpx logs
  every request URL at INFO and HTTPStatusError text carries the URL into the
  failure-path warnings.
- **#4 `/trajectory/save` had no redaction.** Description, step args, outcome
  and evidence_source were embedded (possibly remotely) and stored verbatim.

**Fix.**
- `redact_obj`: a value under a credential-named key is replaced whatever its
  shape. New kind `credential-field`. Names are whole-name matched,
  case-insensitive: `*password`, `*passphrase`, `*secret`, `*token`,
  `credentials`, `authorization`, and api/access/secret/private/client/
  signing/encryption/master `key`. The bare `*_KEY` catch-all is UPPERCASE
  only, so ordinary code names (`sort_key`, `primary_key`, `public_key`) are
  untouched (found in review). Empty values, placeholders and booleans are
  left alone.
- `redact_text`: new `credential-field` pattern for the JSON `"name": "value"`
  shape. Value-capturing patterns now splice by span, so a value that also
  appears in the name (`"password": "pass"`) cannot leak.
- PEM: a BEGIN line with no END still redacts, through the key-shaped runs
  after it (base64 lines, a short final line, `Proc-Type:` headers). Prose
  after the key and the closing quote of a JSON string survive (the first
  draft ate prose up to the next punctuation; found in review).
- Google reasoning, embedding and the auth probe send the key in the
  `x-goog-api-key` header; no URL carries it.
- `/trajectory/save` runs `redact_obj` over all four fields before the embed.

**Not in this release.** `transcripts.REDACTION_VERSION` is unchanged (3), so
already-archived transcripts are not re-run through the new patterns yet;
bumping it triggers the startup reprocess sweep and is a rollout decision.

**Tests.** One regression test per finding, each failing on ea89ebb:
`test_inspection_1_json_key_credential_redacted`,
`test_inspection_2_partial_pem_redacted`,
`test_inspection_3_google_key_not_in_url_or_error_text`,
`test_inspection_4_trajectory_save_redacts`. The existing Google probe test
asserted `?key=` and now asserts the header. Suite: 980 passed, 1 skipped.
`robot.info` version and changelog bumped with it.

## v4.25.2 — Transcript archive: the second review's two bugs and two partials (2026-09-23)

**Problem.** CC's review of 1717aeb (#3760) confirmed 4.25.1's tail, pointer
and reprocess fixes and found two new bugs and two partial fixes. The Mnemo
restart was held because 4.25.1's startup sweep would have run the first bug
over the two archived sessions.
- **B (critical): invalid JSON written.** 4.25.1 ran `redact_text` over the
  re-serialized line as a "belt and braces" pass. Text patterns match across
  JSON field boundaries: `https://github.com","author":"guy@` reads as a URL
  with a password to the url-credential pattern. The walk found nothing, the
  scan rewrote the serialized JSON, and the stored line no longer parsed
  (`format=raw` broken for it, and a later reprocess counted it as a bad line)
  plus a phantom redaction was counted.
- **A: colliding keys lost data.** Two different secrets of one kind used as
  keys in one dict both became `[REDACTED:kind]`; the dict kept the last, and
  the first value vanished from gz, turns and FTS.
- **Count (partial):** raw-scan counts were added only when the walk and the
  residue pass found nothing, so a duplicate-key secret beside another secret
  on the same line under-counted. The bytes were clean.
- **Torn gz (partial):** the unchanged path checked exists + non-empty, so a
  truncated non-empty gz kept answering `unchanged` until a read failed.

**Fix.**
- The raw-line scan only DECIDES whether a line is rewritten; it never edits
  and never counts. A rewrite is `json.dumps` of the walked object, checked
  with `json.loads` before it is stored.
- Counts are exact: the values a duplicated key threw away are captured by the
  JSON object hook and walked (never stored), so each removed secret is
  counted once, and a cross-field false match counts nothing.
- `redact_obj`: a key that lands on an occupied slot becomes `...#2`, `#3`, ...
- `_gz_intact` decodes the whole gz; a truncated one gets `repaired` from the
  next same-bytes upload. A leftover `<id>.manifest.json.tmp` is swept along
  with the gz `.tmp`.
- `POST /transcripts/reprocess` answers 403 for a read-only agent, and the
  startup sweep skips read-only agents (with a log line), matching upload.
- Shutdown waits up to 5 s for a running startup sweep, then logs that it is
  still running (a thread cannot be cancelled; unreached sessions are redone
  at the next start).
- `REDACTION_VERSION` 3, so anything the unreleased 4.25.1 logic touched is
  redone too.

**Tests.** 6 new in `tests/test_transcripts.py`: URL then email in the next
field stays valid JSON, counts 0, and survives a reprocess; colliding keys in
`redact_obj` and through the archive (both values stored and searchable, both
keys gone); duplicate-key secret + another secret counts 2; truncated
non-empty gz repaired and manifest `.tmp` swept; reprocess 403 for a read-only
agent. Negative control: 4.25.1's `redact.py` + `transcripts.py` fail 5 of them.

## v4.25.1 — Transcript archive: four gaps the review found in 4.25.0 (2026-09-23)

**Problem.** CC's Opus review of 3138ba7 (#3753) found two redaction gaps and
two durability gaps in the archive tier, before any backfill ran (two
sessions were in it: CC2's `d591140d`, Opie's `b6014bf8`).
1. **Secrets as keys.** `redact_obj` redacted values only and rebuilt dicts
   with the original keys, so a secret used as a dict key (a tool_use input,
   an attachment map) produced no count, the original line was kept
   byte-exact in the `.gz`, and `json.dumps(input)` carried the key into
   `turns.text` and FTS. A duplicated JSON key hid the same way: `json.loads`
   keeps the last copy, so the first copy's value was never scanned.
2. **Unfinished last line.** An upload taken while the client was still
   appending (a big tool_result, e.g. `cat key.pem` cut before its END line)
   failed JSON parsing and went through `redact_text` alone; the private-key
   pattern needs BEGIN and END together, so the key body was archived.
3. **Torn gz.** The `.gz` was written with `gzip.open` + `os.replace` and no
   fsync, while the manifest after it was fsynced: a power cut could leave a
   good manifest over an empty gz, every later same-bytes upload answered
   `unchanged`, and `format=raw` failed forever.
4. **Pointer never retried.** The pointer write ran only on
   `status == archived`; a failed first writeback was never retried.

**Fix.**
1. `redact_obj` walks keys too (also covers `/ingest` metadata). A transcript
   line is kept byte-exact only when the parsed walk AND a scan of the raw
   line find nothing and no key is duplicated; otherwise it is re-serialized
   from the cleaned object (which drops the duplicate), and the result is
   scanned once more.
2. A last segment with no newline that does not parse as a complete JSON
   object is dropped (`unfinished_tail_bytes` in the manifest); it arrives
   whole in the next upload. `sha256`/`bytes` still cover the full raw upload,
   so the prefix check is unchanged. A complete JSON tail without a newline is
   kept.
3. The gz goes through `fsutil.atomic_write_bytes` (tmp + fsync + replace +
   dir fsync); 4.25.0's leftover `.tmp` is removed. A gz that fails to decode
   answers 500 and marks the manifest `gz_corrupt`; the unchanged path also
   checks the gz exists and is non-empty. Either way the next upload of the
   same bytes rebuilds it (`status: repaired`).
4. The pointer is written whenever a top-level session's manifest has no
   `pointer_memory_id`, whatever the upload status, including `unchanged`.
5. **Reprocess.** Manifests carry `redaction_version` (2 from this release; a
   manifest without it is 1). `POST /transcripts/reprocess?agent_id=` and a
   once-per-start sweep of every tenant (off the event loop, logged) re-run
   the current redaction over stored transcripts that predate it, rebuild gz
   + turns + FTS, and keep the original upload's sha256/bytes so the client's
   next upload still matches. A same-bytes upload over an older version
   rebuilds from the upload itself (`repaired`). Item 2 cannot be repaired
   server-side (those bytes were never stored); the client's re-upload
   covers it.

**Tests.** 11 new in `tests/test_transcripts.py`: secret as a key in tool_use
input, in an attachment map, and as a duplicated top-level key (absent from
gz, turns and FTS, counted); `redact_obj` keys; unfinished PEM tail dropped
then healed by the grown upload; complete tail without a newline kept; torn
and missing gz repaired by same bytes; stale `.tmp` removed; reprocess of a
v1 archive (idempotent, sha kept, client's next upload still `unchanged`);
v1 + same bytes = `repaired`; the endpoint and the startup sweep; corrupt raw
= 500; a failed pointer retried on an unchanged upload, exactly once. A
negative control (4.25.0's `redact.py`) fails the key tests.

## v4.25.0 — Transcript archive tier: the whole session, not the summary (2026-09-23)

**Problem.** Mnemo kept what an agent chose to save and what the auto-capture
summarised: the recall feed (`mnemo-cc-sync` posts budgeted turn summaries to
`/writeback`) is lossy by design, and the hot/warm/cold tiers hold the live
wire's exchanges, not the client's own transcript. When a question needed
what was actually said or run, word for word (the tool output, the exact
command, the reasoning before a decision), the only copy was the client's
JSONL on whichever machine ran the session, and a Cowork VM's copy dies with
the VM. Guy (via CC #3747): complete transcripts for Cowork (Opie), CC and
CC2, kept in Mnemo Cortex and its archives. "No bandaids... full build."

**Fix.** A fourth session tier beside hot/warm/cold, `sessions/archive/` per
tenant (`agentb/transcripts.py`, `TranscriptArchive`):
- **Store.** `<session_id>.jsonl.gz` (the redacted transcript; lines with no
  secret are kept byte-exact) + `<session_id>.manifest.json` (sha256 and byte
  count of the RAW upload, line/bad-line/line-type counts, user/assistant/
  tool_use/tool_result counts, first/last timestamp, client version, cwd,
  host, title, redaction count by kind, upload count, pointer memory id) +
  `index.sqlite` (`sessions`, `turns`, FTS5 over `turns.text`). The manifest
  is written last, as the commit marker.
- **Parser.** One parser for the Claude Code session JSONL, which covers all
  three clients (Cowork is Claude Code in a VM). One row per content block:
  text, thinking, tool_use (input as JSON, tool name kept), tool_result (tool
  name resolved through `tool_use_id`, images as `[image]`), system lines,
  attachments. Unknown line types are archived and counted; a line that is
  not JSON is archived as redacted text and counted; neither aborts.
- **Redaction.** The v4.1 patterns run over EVERY string of every line before
  anything touches disk, not only text/tool blocks: the `toolUseResult` copy
  of a tool's output and attachment payloads carry the same secrets. Counted
  in the manifest; the server logs kinds, never values.
- **Idempotency.** The client file is append-only, so only the sha256 and
  length of the raw upload are kept: same sha = `unchanged`; longer, and its
  first N bytes hash to the stored sha = `replaced`; anything else = 409 with
  both shas. The unredacted bytes never reach disk.
- **Subagent transcripts** (`<uuid>/subagents/agent-<id>.jsonl`, which carry
  the PARENT's sessionId) are keyed `<uuid>_agent-<id>`, archived and
  searchable, and write no pointer of their own.
- **Never embedded.** Recall learns one thing per top-level session: on its
  first upload the server writes ONE memory through the normal `/writeback`
  path (category `session_log`, source `tool`, tags `transcript-archive` +
  `session:<id>`, text `Full transcript archived: <first prompt> ...
  <N user turns, first_ts to last_ts, host>`, timestamped at the session's
  start). A replace never writes another. `session_log` is hidden from the
  default recall lens; the `recent` lens and `category=session_log` see it.
- **Endpoints.** `POST /transcripts?agent_id=&host=&session_id=` (raw body or
  `Content-Encoding: gzip`; session_id derived from the lines when omitted);
  `GET /transcripts?agent_id=&q=&limit=` (FTS, words quoted so query syntax is
  text; no q = newest sessions); `GET /transcripts/{id}?format=manifest|turns|raw`;
  `GET /transcripts/{id}/turns?from=&to=&limit=` (paged, `next_from`). 404 when
  absent, 400 on an id that is not a UUID or `<uuid>_agent-<id>`, 409 on a
  divergent upload. Capture gate: a paused server writes nothing and answers
  `status: paused`. Scope pin, read-only agents and the multi-tenant
  "agent_id required" rule apply as on `/context`.
- **Body caps.** A session file outgrows the 16 MB general cap, so
  `/transcripts` has its own: `server.max_transcript_bytes` (64 MB as sent)
  and `server.max_transcript_decompressed_bytes` (512 MB after gunzip, so a
  gzip body cannot expand without bound). Every other path keeps
  `max_body_bytes`.
- **Shipper.** `tools/transcript-ship.py --root <dir> (repeatable) --agent
  --host [--server --state --dry-run]`: walks `*.jsonl`, skips files whose
  mtime+size (then sha) match its state file, POSTs new or grown ones gzipped,
  records 409s so the same bytes are not re-posted. Exit 0 clean, 1 partial
  (failure, conflict or capture pause), 2 server down. Pure ASCII.
- **Bridge 2.30.0:** `mnemo_transcript` (see below).

Multipart upload was in the order and is not here: `python-multipart` is not
a dependency, and a raw (optionally gzipped) body carries the same file.

**Measured on IGOR-2** (28 real CC2 transcripts, 28.6 MB): 13.9 s total,
about 0.5 s per MB (4.1 MB session: 1.9 s, off the event loop), 0 bad lines,
10 redactions (2 real-shaped tokens in a subagent, 8 `postgres://user:pass@`
examples in prose: the patterns fail toward redaction, as designed); archive
6.6 MB gz + 16.1 MB index.

**Tests.** `tests/test_transcripts.py` (19: every block type + a bad line + an
unknown type; redaction of message text AND `toolUseResult`, nothing secret
on disk; same sha no-op, superset replace, smaller and divergent 409 with
both shas; FTS hit + operator-safe queries + paging; one pointer only, and
the pointer is the only embedding; subagent writes no pointer; capture gate;
tenant isolation; per-path body cap; gzip bomb) and
`tests/test_transcript_ship.py` (7: the real shipper against the real app:
layouts, ship/skip/grow, 409 recorded and not re-posted, pause, dry run,
server down = exit 2, pure ASCII).

## mcp-bridge 2.30.0 — `mnemo_transcript`: read the archive tier (2026-09-23)

**Problem.** Mnemo 4.25.0 archives whole transcripts, but recall only ever
returns the one pointer memory per session. An agent needs a door from the
pointer to the text.

**Fix.** New tool `mnemo_transcript` for the calling tenant (`MNEMO_AGENT_ID`):
`action=search` (q: FTS over every archived turn; no q: newest sessions) and
`action=get` (`session_id`, `format` manifest | turns | raw, `from`/`to` for
turns). Replies are budgeted at 60,000 characters; a turns page that runs out
names the `from` to resume at, a single oversized turn is cut and says so,
raw is cut with a pointer to paging. Pure parts in `transcript-format.js`;
unit tests: `node transcript-format.test.js`. Listed in the Desktop
extension manifest. Every client restarts once to see the tool.

## v4.24.2 — The dreamer's corrective retry copied the checker's display period (2026-09-22)

**Problem.** The 2026-09-22 dream was discarded. The first rollup had 45
stated lines and 19 violations (all-caps tokens like NVIDIA, AWS, WSL2 and
three CVE ids the allowlist did not know; two headers missing their `#`).
The corrective retry was handed the checker's report, whose `clip()` renders
every non-ASCII character as `.` for console safety — so all 19 quoted
examples and the grammar footer showed ` . ` where the separator is ` · `.
The model wrote ` . ` on all 45 lines; the retry failed 45/45; per-line
salvage ran only on the retry and dropped everything; the gate refused to
bless an empty check (correctly) and the night was lost. Quarantine kept the
text (degrade to raw worked).

**Fix.** Four small pieces, two here and two in the brain's checker.
1. `_validate_stated_lines` runs the checker with `PYTHONIOENCODING=utf-8`
   so the report fed back to the model keeps its middle dots on Windows.
2. `_normalize_ascii_period_separator` repairs a line joined by ` . ` when it
   has no middle dot, splits into exactly four fields, names a known owner
   second and a date-shaped third field; everything else stays for the
   validator. Applied to both attempts via `_repair_stated_lines`.
3. `_salvage_best_attempt` salvages BOTH attempts when the retry also fails
   and keeps the larger validated remainder (last night: 26 lines of the
   first attempt instead of nothing). The retry prompt now names U+00B7 and
   warns that the report may print it as a period.
4. Brain `tools/stated-line-check.py`: `clip()` keeps ` · ` visible, the
   grammar messages use the real separator, stdout never crashes on it,
   CVE ids (`CVE-YYYY-NNNN…`) are exempt from the allowlist, and NVIDIA /
   AWS / WSL2 join `stated-line-allow.txt`.

**Tests.** 5 new in `tests/test_dream_cap.py` (separator repair, ambiguous
lines untouched, best-attempt salvage picks the larger remainder, all-salvage
failure keeps the validation prefix, retry prompt names the character); the
existing double-failure and retry-call-failure tests still pass unchanged.

## v4.24.1 — One window gate for both harvesters; session ids survive a Windows clock tick (2026-09-16)

**Problem.** Two snags, both filed by the S328/S334 review passes and left
for "the next Mnemo touch". (1) The dreamer gained a second harvest gate in
4.21.5 — a memory whose own `timestamp` predates the window is late-arriving
history, not news — but `mnemo-wiki-compile.py` still harvested on file
mtime alone, so the nightly wiki and the nightly dream disagreed about what
happened last night. (2) `SessionManager._generate_session_id()` hashed
`time.time()`, which ticks every 1–15 ms on Windows, so two sessions started
in the same tick shared an id and `test_safety_cap_starts_new_session`
failed 2 of 4 runs on IGOR-2 (CC2 #3492).

**Fix.**
- New `agentb/window.py` holds `LATE_ARRIVAL_GRACE` + `predates_window()`;
  `mnemo-dream.py` imports it (old names stay bound) and
  `mnemo-wiki-compile.py` now applies the same gate and logs the skip count.
  Pinned by `tests/test_wiki_window.py`, mirroring `test_dream_window.py`.
- The session-id suffix hashes `time.time_ns()` plus a process-wide counter;
  `test_session_ids_differ_within_one_clock_tick` freezes the clock and
  asks for 50 distinct ids.

No schema change, no index rebuild. The scripts deploy on pull; the
`sessions.py` change rides the next server restart.

## v4.24.0 — Media association: a file's extension is a format, not its name (2026-09-15)

**Problem.** Guy has asked "where is RockLobster.mp3" more than once; every
time an agent went hunting the disk, found nothing, and reported the miss. The
file has always been `.ogg`. The store HELD the truth (the `.ogg` path, ranked
second), but the lexical lane read his words as `rocklobster` + `mp3`: the
glued CamelCase name matched nothing (the store spells it "Rock Lobster" /
"rock-lobster"), and `mp3` was a rare token that picked out exactly one
memory — the one that had learned the wrong extension from his own words.
Recall then agreed with the mistake instead of correcting it. Guy's framing
(S339): "the association between .mp3 and .ogg should stand out screaming —
media — associate."

**Fix.**
- `vec_lex` gains a `media` column (LEX_SCHEMA 4 → 5; every tenant's
  lexical table is re-made and rebuilt on first open, the 4.22 path). It
  holds the media CLASSES of the file extensions in the memory text —
  `audio` / `image` / `video` / `model` (the 3D-print formats) — from a
  fixed table of extensions (`MEDIA_CLASSES`). `media_classes(text)`.
- Query side: a media extension is removed from the prompt before
  tokenising (`mp3` is never a text term) and its class is OR-ed as
  `media:"audio"` — so a prompt naming any audio file is lexical evidence
  for every memory naming one. A class most of the store carries is pruned
  like a common word (same ceiling). A bare word (`mp3` with no dot) is
  still a word.
- A CamelCase run (`RockLobster`, `OpenClaw`) contributes its words after
  the prompt; the glued token is kept, because the store writes `OpenClaw`
  glued.
- `FactsStore.locked_for_prompt` reads the prompt the same way (extension
  dropped, CamelCase split, `-._/` → space on both sides), so a declared
  fact about `rock lobster` answers "where is RockLobster.mp3", and
  `igor-2` matches `igor 2`.
- `lexical_search(media=...)`, `term_doc_count(col=...)`. `/context` passes
  the prompt's classes. Off-switch is `ranking.lexical_enabled` as before.

**Store repair (live, same session).** The false memory (`9e4dca88…`, "prefers
Rock Lobster.mp3") superseded by the probed truth (source `user`); fact
`rock lobster alert.file_igor` saved verified from a disk probe. Locking it
is Guy's gate (first locked rows).

**Also: CI red on Python 3.11 (two runs, 4.23.0).** `facts_store.demote` nested
an f-string inside an f-string with the same quotes — legal on 3.12+ (PEP 701),
a SyntaxError on 3.11, which the CI matrix runs and neither machine does. Split
into two statements; the tree compiles under 3.11 again.

**Tests.** `test_media_extension_is_a_format_not_a_word`,
`test_a_4_22_index_is_migrated_to_the_media_shape`, and the locked-prompt
cases in `test_facts_authority`. 903 passed / 1 skipped.

## v4.23.0 — Authority tiers: a fact's tier says who may change it (2026-09-15)

**Problem.** On 2026-09-15 an agent said in chat that Tailscale was the only
path to IGOR-2. It was false; SSH and RDP were open on the LAN too. Ambient
capture filed the sentence as `topology`/`inferred`, and the next recall served
it above the verified correction. Root cause, read from the code: the category
was right and the dreamer never touches it — `composite_score` ranks by
similarity, recency, category, access and lexical overlap and never reads
`source`; the analyst's only write gate is a ≥0.90 near-duplicate check, which
a contradiction (similar-but-different) sails through; the facts store had a
confidence ladder, demote and contradiction detection, but `/context` never
asked it and nothing distinguished "a machine answered" from "someone said".
Guy's framing (S337): "real" objects — hardware, firmware, important settings —
and "I have to decide" switches must not be rewritable by an agent's sentence.

**Fix.**
- `facts.authority` ∈ `open` (default; every existing row, unchanged rules) ·
  `probe` (only `probe:`/`tool:` evidence writes; carries `probe_cmd` +
  `probe_host`) · `declared` (only `statement:guy…` evidence writes). Locking or
  unlocking needs `statement:guy` evidence itself. `POST /facts/authority`,
  bridge `mnemo_fact_authority`. Existing databases get the columns on first
  open (idempotent ALTER).
- A write that does not match a locked slot's tier lands in `fact_proposals`
  — `written=false, reason="locked:<tier>", proposal_id` — never the value,
  never an error. Same value, wrong evidence: quiet, nothing proposed. The
  dreamer's `dream:` and the seed script's `file:` writes become proposals
  automatically. `GET /facts/proposals`, `POST /facts/proposals/{id}/resolve`
  (accept = Guy's word relayed: verified, evidence names the proposal, tier
  stays; reject = closes it), bridge `mnemo_fact_proposals`. Proposals also
  show in `/facts/contradictions`.
- `/context`: locked facts whose entity the prompt names (whole word) lead the
  window as `[FACT:<tier>] entity.attribute = value` chunks, `cache_tier=FACT`,
  at most `max(1, max_results // 2)` and never more than 3 — the same
  "pin leads, never owns" contract as exact identifiers. Soft memories are
  neither filtered nor reclassified.
- `POST /memories/demote {memory_id, reason, by, agent_id}` (bridge
  `mnemo_memory_demote`): `superseded_by="demoted:<by>:<ts>"`, vector removed,
  JSON + ledger entry kept. The route #3533 had to fake with a supersedes-save.
- Dreamer: a "Pending proposals to locked facts" section in every brief; zero
  says zero, an unreachable facts store says UNKNOWN.
- Tests: `tests/test_facts_authority.py` (15) + `tests/test_context_authority.py` (8).

**Pre-deploy review (same day, before first push) — seven findings, all fixed
or ruled here.** The reviewer proved each one on a throwaway DB.
1. `demote` walked around every lock: any agent could set a locked fact to
   `false`, which silences it in `/context`. A demote is now a write — on a
   locked slot it needs the slot's own evidence (`evidence_source` on
   `/facts/demote` and the bridge tool) or it becomes a **proposal to demote**
   (confidence `false`); accepting one lands `false`, not `verified`.
2. **The lock is honor system.** `statement:guy` is a prefix any writer can
   type, and `resolve(accept)` takes any `by`; every agent carries the master
   token and `/facts/*` is not scopable. So in 4.23.0 a tier is an **audit
   trail plus honor system**: every lock, accept and held write names who did
   it and with what evidence, and the bridge descriptions say "relay Guy's
   actual ruling, cite it". Real enforcement is a door only Guy can open —
   accept/lock from the CLI on the Mnemo host, or a Guy-only token class; that
   is the next step and this text is here so nobody reads "declared" as
   "enforced" before it lands.
3. Every held write returned `was_contradiction=True` against a `verified`
   value, so the dreamer's `post_facts` raised the verified-vs-extracted
   contradiction alarm (bus + Discord) for each proposal. A `proposal_id`
   in the reply now means "held, listed in the brief" and is skipped there;
   `tools/seed-facts.py` prints HELD instead of "overwrote".
4. Identical held writes piled up (the dreamer re-extracts the same sentence
   nightly: thirty rows a month, burying the brief's ten-row block). Pending
   proposals dedupe on (slot, value, confidence): `seen_count` + `last_seen`
   bump, one history row per proposal, brief and bridge print `x3`.
5. `/memories/demote` built `memory_dir / f"{memory_id}.json"` from an
   unvalidated id — `../x` read and rewrote any JSON. One regex for a memory
   id (`^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$`, no dot, no slash) now guards
   that route AND the pre-existing writeback `supersedes` join; a bad id is a
   400 naming it, never a silent skip.
6. The pin served the GLOBAL facts store on the tenant-scoped `/context`, so
   a scoped partner token would read Guy's declared facts. A scoped caller
   gets no pin (under-share is the only allowed failure); noted beside
   `SCOPABLE_ENDPOINTS`.
7. `max_results=1` gives the pin 100% of the window. Kept, documented: it is
   the same `max(1, n // 2)` floor `exact_first` uses, and a hard fact about
   the named entity is the best single answer.

Second review pass on the fixes, five more, all in: `fact_proposals` gets its
own column migration (a 4.23.0-shaped table would have 500'd every held
write); accepting a demote proposal marks the slot's CURRENT value false
instead of reverting to the value frozen at proposal time; a held demote always
carries its reason in the proposal row (`<evidence> — demote: <reason>`); a
deduped repeat refreshes the row to the latest asker and evidence, and the
brief/bridge show the latest date; `demote`'s early returns name the tier.

**Not in 4.23.0 (named so nobody assumes):** running `probe_cmd`; routing the
capture analyst's topology notes about locked entities into proposals (the
read-side pin makes it non-load-bearing); **lock enforcement** (see review #2 —
a host-CLI or Guy-only-token door, the next release); any ranking-weight
change; locking vector memories.

## mcp-bridge 2.29.0 — `session_checkpoint`: save-and-commit without closing the session (2026-09-22)

**Problem.** `session_end` was the bridge's only save-and-commit, so a session
that never ends never commits. Guy runs many Cowork sessions open at once; the
09-21 IGOR reboot ate one whole. Spec: Opie #3709, Guy's go the same evening.

**Fix.** New tool `session_checkpoint(summary, key_facts?, category?, tags?,
lane_kickstart_line?, force?)`. In order: flush the auto-capture buffer →
`/writeback` the summary as `[CHECKPOINT] …` (source user, category
current_state, tag `session_checkpoint`) → if a lane line was given, append
`## CHECKPOINT <ts>` + the line at the END of the lane (below any BOOT
BOUNDARY), commit that one path as `brain: <agent> checkpoint <ts>`, push, and
report the lane's boot-budget verdict → return a receipt
`{memory_id, commit_sha|null, lane_check: green|red|n/a}`. It does NOT close
the session, rotate the session_id, or write a session-end summary.
- **Substance floor:** summaries under 400 chars (trimmed) are refused before
  anything runs — the tool cannot see the chat, and a status-only checkpoint
  is the failure mode it exists to prevent.
- **The lane gate never blocks the save:** a red lane still lands on disk and
  in git; the overage comes back in the receipt (`doctrine-degrade-to-raw`).
- **Dedup with `session_end`:** memory_ids saved by checkpoints are kept for
  the session. When Mnemo HOLDS a later checkpoint or `session_end` and every
  near-duplicate it names is one of those ids, the save is retried with
  `force=true` — near-duplicating your own checkpoint is the expected shape.
  A hold against anything else is reported, never forced (the dedup gate
  stays on). `session_end` now also REPORTS a HELD save instead of printing
  "OK" with no memory_id (it did that before — a silent loss).
- **Honest header:** a checkpoint whose memory did not land says
  `Checkpoint INCOMPLETE — memory NOT saved`; when neither the memory nor a
  lane commit landed the response is an error.
- **Session id:** with no `agent_startup` in this process, the first
  checkpoint mints the session id once and later calls reuse it.
- `session_end`'s "lane NOT updated this session" advisory ignores checkpoint
  commits: a CHECKPOINT block is a dated record at the end of the lane, not
  the KICKSTART rewrite the Lane Protocol asks for.
- `brain-git.js` `autoCommitBrainFile` takes an optional commit `message`.
- Unit tests: `node checkpoint.test.js` (floor, block/append, verdict, and
  the append + pathspec commit against a throwaway bare remote, including
  "another agent's dirty file is not swept").

## mcp-bridge 2.28.0 — `MNEMO_LANE`: a lane that is not named after the tenant (2026-09-22)

**Problem.** The bridge derived an agent's lane file from `MNEMO_AGENT_ID`
(`<agent>.md` / `<agent>-session.md`) in three places: `agent_startup`,
`session_end`'s lane nag + budget check, and the `write_brain_file` lane
guard. CC2 on IGOR-2 runs as `MNEMO_AGENT_ID=cc` on purpose (one memory
store with CC) and its lane is `cc2-igor2.md`, so `agent_startup` there
would have booted CC's lane and stamped CC's session marker — and the lane
guard let CC2 overwrite `cc-session.md`. CC2 was never told to call
`agent_startup`, so it booted without a session marker, without the
lane-budget gate, and its auto-capture ran under the `cc-auto-<epoch>`
fallback session id. Found 2026-09-22 when Guy asked whether CC2 boots
the way CC does.

**Fix.** `lane-candidates.js`: `laneCandidates(agentId, MNEMO_LANE)` —
the override, when set, is the only candidate; otherwise the tenant-named
pair as before. All three sites use it; the lane guard takes the owned-lane
list instead of the agent id, so a shared-tenant agent with its own lane is
refused the tenant's lane. Review caught a fourth site: `write-budget.js`
keyed "is this a lane?" on the tenant name too, so an override lane would
never have got the over-budget warning — it now takes the same owned-lane
list. Unit tests for all three modules (`node lane-candidates.test.js`,
`node lane-guard.test.js`, `node write-budget.test.js`). README documents the
env. Deploy: CC2 adds `MNEMO_LANE=cc2-igor2.md` to its `mnemo-cortex` MCP
env and restarts Claude Code; its next `agent_startup` should print
`Lane file loaded: cc2-igor2.md`.

## mcp-bridge 2.27.0 — authority tiers + memory demote (2026-09-15)

`mnemo_fact_authority`, `mnemo_fact_proposals` (list / accept / reject),
`mnemo_memory_demote`. `mnemo_fact_save` now reports a held write as
"HELD by authority tier … recorded as proposal #n" and does not flag it as an
error — the hold is the tier working. Pre-deploy review: `mnemo_fact_demote`
takes `evidence_source` and reports a hold the same way (a demote on a locked
slot is a write); the proposals list shows `x3` for a write held three times.

## mcp-bridge 2.26.0 — recall headers carry the memory id (2026-09-15)

**Problem.** `mnemo_recall` / `mnemo_search` rendered every chunk as
`[VEC] (relevance: 0.61) category=topology source=inferred age=0d`. The server
sends `memory_id` on the wire; the bridge dropped it. `mnemo_save(supersedes=[…])`
and every demotion path take ids, so from the bridge an agent could override a
wrong memory but never retire it. Found when an agent's own loose sentence about
network topology was auto-captured as a fact and the demotion had to be done
server-side by hand.

**Fix.** The header now reads `[VEC] (relevance: 0.61) id=<memory_id>
category=topology …` whenever the chunk carries `memory_id`. Rendering only; the
JSON tool result was already complete. Inert until each MCP client restarts.

## v4.22.2 — A name search is not a word search (2026-09-14)

Problem: the 4.22.1 live proof passed on the surface (a never-typed
misspelling found the photographer's memory) but the raw phon lane told a
different story: the surname's key is also the key of "fresh", "fresh" sits
in ~1,000 memories of the cc tenant, and the name's phonetic evidence
ranked 428th of 1,005 — the top hit had come from the vector lane. Every
word of every memory was keyed, so any name that sounds like an everyday
word was drowned by that word.

Fix (Guy's ruling: names and words are different searches with different
criteria): only name-shaped words — capitalised in the memory, not
all-caps, letters only — enter the phon column. "fresh" contributes
nothing; "Fershaw", "Ferchau", "Eleanor", "Williston" do. The query side is
unchanged: an unseen word still asks by sound. LEX_SCHEMA 3 → 4 rebuilds
each tenant's phon column on first open (~7 s per big tenant). Test: 200
"fresh" memories cannot bury "Andre Fershaw" for the query "fershow".

## v4.22.1 — "ch" is a sound, not two letters (2026-09-14)

Problem: the 4.22.0 live proof used the wrong name. The photographer the
brain had carried as "Fershaw" since the AL-export dig is spelt Ferchau —
Guy's own early misspelling, corrected by Guy on the deploy night — and
the phonetic key did not fold the two: "ch" was left as a hard c, so
"ferchau" keyed frk while "fershaw" keyed frx. The exact case the feature
was built for was the one it could not do.

Fix: "ch" now folds to the sh-symbol, Metaphone's rule, with Metaphone's
two hard-k exceptions kept: "sch" → sk (school) and "chr" → kr (Christina
= Kristina, an existing test pair that a plain fold broke). "anchor" and
"Michael" key as x — the stated trade. LEX_SCHEMA 2 → 3 so every tenant
rebuilds its phon column on first open after the restart (~7 s per big
tenant, same as 4.22.0). Tests: Ferchau/Fershaw and Michelle/Mishelle
join the fold list; 877 passed / 1 skipped on IGOR.

## v4.22.0 — A misspelled name still finds its person (2026-09-13)

Problem: Guy had Opie search a family line for "Elenore"; the records
spell her "Eleanor". Mnemo has the same blind spot. The lexical lane
(4.21) matches exact tokens, so a misspelled proper name matches nothing;
the vectors know what a memory is about, not how a name is spelled; and
the Thesaurus Loop rewords the meaning of a question, never its spelling.
Probed live: "Fershow" finds Andre Fershaw's memory only when the rest of
the prompt carries it, and alone returns noise at the relevance floor.

Fix: a phonetic column beside the words. `vec_lex` gains `phon`, the
distinct consonant-skeleton keys of each memory's words (`phonetic_key`,
built from zero — Soundex was tried and folds "guy"/"gay", "rocky"/"ricky",
"andre"/"andrea"; this key keeps the first letter and the consonant
skeleton after ph/ck/sch/sh/th/gh, soft c, q and z are normalised, letter
runs collapse, and "elenore"/"eleanor"/"elinor" agree while "hutchins"
and "hutchinson" do not). At query time a plain word of four or more
letters that NO memory contains (one vocab seek) adds `phon:"<key>"` to
the MATCH — so a correctly spelled name never picks up its sound-alikes,
and an identifier never takes part (the exact pass runs with the fallback
off). At most four keys per query. Off switch: `ranking.phonetic_enabled`.

What the reviewer caught in the first draft, all fixed: (1) `CREATE IF NOT
EXISTS` cannot add a column, so a real 4.21 index raised on open — the
table and its vocab are now dropped and re-made in the new shape, then
rebuilt (one tenant, one time; the test builds a genuine 4.21-shaped index).
(2) An unqualified FTS5 term matches every column, and 130 dictionary
words ("msg", "url", "err", "ids") are some other word's key — every
lexical term is now `text:`-qualified. (3) The `'row'` vocab counted keys
as words, inflating document counts and silently pruning real rare terms —
the vocab is `'col'` mode and every count reads the text column alone.

Cost, measured on a synthetic 4.21-shaped index of 17k rows averaging
5.2 KB over a 6,000-word Zipf vocabulary: migrate + rebuild 7.4 s, once
per tenant, inside the first open after the upgrade (so the first request
to a big tenant waits that long; the ledger seal that follows every
restart touches each tenant and pays it there). Keys are memoised per
distinct word (23k misses, 9.5M hits on that corpus); the first draft
without the cache measured 23 s on a 50-word vocabulary and the reviewer
saw 104 s on a vocabulary-dense one. Second open: 9 ms. Phonetic-only
query 2.3 ms; a mixed prompt 0.4 ms. The phon column adds ~4% to the
lexical table.

Limits, stated: the key is tuned for English-spelled names; the first
letter is kept, so "Geoffrey"/"Jeffrey" do not fold (ph/ck/sch/sh/th and
soft/hard c are normalised, so "Catherine"/"Katherine" do); a word whose
skeleton is under three characters ("Knight"/"Night" -> "nt") is too generic
to search and never takes part; a misspelling the store also contains is
treated as its own word by design; a key can look identifier-shaped
("birthday" -> "br0d") but keys never enter the exact pass.

## v4.21.5 — Late-arriving history is not tonight's news (2026-09-12)

Problem: the 2026-09-12 boot brief opened with a run of bus messages from
April — "Bus received a ping-notification-loop message from CC to Tester
· 2026-04-22" and twenty more — inside a window that claimed to cover
one day. Mechanism: the `bus` tenant has been dormant since its watcher
retired on 04-22, so its April hot sessions were never archived; the
first time the tenant was loaded again (the ledger seal walks every
tenant) the maintenance loop archived them all, writing 22 fresh
session_log memories stamped with the ARCHIVAL time. The dreamer's
harvest gates on file mtime only, so months-old events arrived as the
night's news. Same shape for `bw`, `ollama-igor2`, `lmstudio-igor2`,
`guy-prof` and `pocket`, and for any import that lands old material in
one go.

Fix, two halves:
- `agentb/server.py`: an archived-session memory's `timestamp` is now the
  session's `last_exchange`, not `archived_at` — when it happened, not
  when the janitor got to it. (`created_at` is unchanged: recall decay
  still counts from the write.)
- `mnemo-dream.py`: `harvest_agentb` adds a second gate — a memory whose
  own `timestamp` predates the window by more than one hour of
  write-latency grace is skipped and counted in the log. Missing or
  unparseable timestamps keep the mtime verdict (fail open). The window
  now means "events in the window", not "files that landed in it".

Stated limit: a memory stamped more than an hour before the window but
written inside it is dropped from this brief and never revisited — the
window is never re-examined. The skip log names each tenant's count so a
recurrence says where it came from.

Tests: `tests/test_dream_window.py` (predicate + harvest, the April
specimen pinned) and a server test that an archived session's memory
carries the exchange time in a form the dreamer's gate can parse.

Deploy: the dreamer half runs from the IGOR-2 checkout on the next 03:15
run after a pull; the server half needs the usual restart.

## v4.21.4 — Dreamer keeps the lesson, drops the blame (2026-09-12)

Problem: the nightly dream brief is injected into every agent's boot.
Its "Lessons learned" item asked the model for "failures, workarounds,
doctrines reinforced", and the model obliged: session notes written in
the heat of a bad night (who missed what, "again", "should have") were
carried whole into the next morning's brief for every agent. A lesson
needs its specimen — the concrete trap is what makes it stick — but it
does not need the story of fault, and replaying that story each boot
is a cost with no return.

Fix: the Lessons-learned item in all three prompts (`DREAM_SYSTEM_PROMPT`,
`PER_AGENT_SYSTEM_PROMPT`, `ROLLUP_SYSTEM_PROMPT`) now asks for one
specimen and one rule per line: what exactly happened, then what to do
next time. Keep the specimen; drop the story of fault. No blame, no
shame, no "again", no "should have". Prompt wording only: the stated-line
grammar, the validator, the section headers and the budget cap are
unchanged.

Idea credited to Merlin ("burn the trauma, keep the lesson"), from Guy's
memory-methods thread; the wording is ours.

Tests: one new test pins the tone contract across all three prompts and
asserts the old phrasing is gone.

## v4.21.3 — Dotted versions pin, pins hold still (2026-09-10)

Problem 1: 4.21.1 stated its own limit — a version string never pinned,
because FTS5's tokenizer splits `4.20.2` into `4`, `20`, `2` and the
lane OR-ed the one survivor (`20`) in with the words. CC2's diagnostic
on the production `cc` tenant put the memory holding `4.20.2` at
lexical rank 19, cut before the ranker saw it. A version is the
identifier the fleet names most often.

Fix: the tokenizer is unchanged (no index rebuild, `LEX_SCHEMA` stays
1). `lexical_terms` lifts each dotted number run out of the prompt whole
and searches it as an FTS5 PHRASE — the same tokens, adjacent, in order
— a three-part run in both spellings, `4.20.2` and `v4.20.2`, because
the store writes them about equally (changelog vs bus receipt) and a
phrase matches its tokens adjacent and in order, so each spelling has
to be asked for. Other shapes (an address, a price, a four-part build)
get one spelling: the `v` form of `192.0.2.7` is a guaranteed miss
that still costs a term slot and two doc counts (review). The run's
own digits never reach the word loop, and a run glued to letters
(`rev4.20.2`, `python3.12.1`) yields no run at all — the stated limit.
A phrase has no vocab row, so `term_doc_count` counts it with a MATCH:
under 1 ms on a 17k-row tenant for a version, up to ~8 ms when every
token of the phrase is in nearly every row (spike + review,
2026-09-10). Three or more parts is identifier-shaped (`4.20.2`,
`2026.9.7`) and pins under the same 1–25 document cap; two parts
(`3.12`, `1.5`) stays a topic — as often a Python or a page size as a
release. Text holding `4 … 20 … 2` non-adjacent does not match;
`4.20.1` does not match `4.20.2`. Known: a prompt listing six versions
fills the 12-term cap with numbers and starves its words — it is asking
about versions.

Problem 2: pins flickered. Two hash-bearing memories at composite 0.515
and 0.519 swapped order between two calls a minute apart (CC2, #3356):
the first call's access bump moved the second call's score. Every pin
already holds the identifier the prompt named, so the composite has
nothing honest to add between them.

Fix: `ranking.exact_first` orders the pinned group newest first,
`memory_id` as the tie-break; the cap takes from the front of that
order and the unpinned chunks keep their scored place. `created_at`
changes only when a memory is written, so the same prompt serves the
same order until the store does.

Stated, not fixed — release-note contamination: CC's own "4.21.1
shipped, smoke with 379f571" memory holds the hash and now leads the
pins as the newest one; the deploy memory the question meant sits
second. Newest-first, composite and single-term BM25 all favour the
short new note over the long old answer on that specimen, so no cheap
ordering rule beats it and none is pretended to. The window still holds
both when `max_results` allows two pins.

Tests: dotted runs as phrases in both spellings (unit), phrase counting
and search on a store where the same tokens sit non-adjacent, pin order
by date and id with the cap, and the end-to-end pin of a `v4.20.2`
memory from a bare `4.20.2` prompt beside a `3.12` that stays a topic.

## v4.21.2 — Durable writes and travelling history (2026-09-10)

Two findings from the Memory Challenge harness, both boring, both real.

Problem 1 (S06 crash durability): memory JSON went through
`atomic_write_text` as tmp + `os.replace` with no fsync of the file or
the directory. That is process-crash durable — the S06 SIGKILL test
passed 8/8 — but a power cut between the rename and the kernel's
writeback could lose an acknowledged memory. The ledger seal already
fsynced; the memory it sealed did not.

Fix: `atomic_write_text` and `atomic_write_bytes` fsync the temp file
before the rename and the parent directory after it. The directory
fsync is best-effort — Windows cannot open a directory and some
filesystems refuse to fsync one — so those platforms keep the old
guarantee rather than fail the write. A refused re-open of the temp
file (a Windows antivirus sharing violation) is likewise not a
durability signal and does not fail the save. Cost is two fsyncs (file
and directory) per memory save on the writeback path; the ledger seal
already paid one.

Problem 2 (S04 offline carry): the Cortex Stick courier carried current
fact rows only. Host B answered "40w" but could not answer "what did it
used to be" — A's `fact_history` never crossed, and B's history held
only the courier's own audit row.

Fix: a second stick file, `facts/fact_history.jsonl`, the set-union of
every host's ORIGIN audit rows (written by `save()`/`demote()`),
identified by a content hash so the merge is idempotent and commutative.
Encrypted and manifest-covered like `facts.jsonl`; a flipped byte
torn-gates the sync. The courier's own rows (`changed_by='stick:…'`)
stay local by design — carrying them would make every sync a change on
the other side. `SyncReport` gains `history_to_host`/`history_to_stick`;
the CLI prints them when non-zero.

Stated limits: `fact_history` is never pruned, so the carried log grows
with elapsed time, not with fact count, and each host holds every host's
rows. A settled sync reuses the stick's own bytes instead of
re-encrypting the union, but still decodes it. Fleet tenants hold
hundreds of rows; a carry horizon is the follow-up if one crosses the
low tens of thousands. Reviewer finding fixed before ship: the
"table missing" guard used to swallow every sqlite operational error,
so a locked database read as "no history" and re-imported the stick's
whole log as duplicates — it now probes `sqlite_master` by name and lets
real errors abort the sync.

Tests: 5 new for the fsync order, both refused-directory branches and
the refused tmp re-open; 6 new for the history channel (the S04 scenario
end to end, idempotence + no version churn, ciphertext + torn gate,
two-way demotion history, locked-table abort, pre-history database).
Full suite 855 passed, 1 skipped.

## v4.21.1 — Exact identifiers first (2026-09-10)

Problem: the first live smoke of the lexical lane on the production `cc`
tenant (17,646 memories) asked "what happened with commit 379f571". The
lane had built and fired (server log: `lexical lane built over 17646
row(s)`), the one memory holding that hash was in the pool as a LEX
chunk — and twenty vector chunks about other commits were served ahead of
it. The harness worlds could not show this: their memories are one
sentence, so the identifier memory's cosine sat inside the pool's band
and a 0.10 bonus was enough. A real session-end memory is 2,000
characters of unrelated detail; its cosine to a seven-word prompt sits
far below the pool's top, the pool-anchored similarity term reads 0, and
no honest lexical weight lifts it (0.20 already broke a paraphrase query
on the E2 world).

Fix: a rule, not a bigger weight. A prompt that names a rare identifier
has already picked its answer; ranking that memory by meaning answers a
different question. `vec.exact_terms` marks the prompt's identifier-
shaped terms — letters and digits mixed at 4+ chars (`379f571`, `7q2x`),
or digits only at 5+ (`50001`, `40412`) — that appear in 1–25 memories
(`LEX_EXACT_MAX_DF`): a commit hash, an advisory id, a CVE. Never a year
or a port everyone mentions (hundreds of memories); the cap is 25 rather
than 5 because auto-capture echoes every query and bus receipt that
mentions a hash, and a discussed identifier is still the thing the prompt
named. The lane runs one bounded seek per exact term (no pruning pass:
the term is known rare), pools every memory holding it even when the
OR-query's own top_k cut it — the live case, rank 19 of 15 — and flags
them `exact`; `ranking.exact_first` serves flagged chunks ahead of the
scored order in focus mode (composite ranking on) and recent mode, where
a pinned chunk also passes the band gate. **Pins re-order the window,
they never own it:** at most half of `max_results` slots lead with pins
(the rest of the pinned chunks keep their scored place), because a prompt
that pastes five hashes beside a real question would otherwise fill a
five-slot window with the hashes' session logs and evict the answer —
the raw bound is 12 terms × 25 memories, not "a handful". Explore keeps
its serendipity.

Stated limits: alpha-only identifiers (`ECONNREFUSED`, `ledger.torn`) get
the ordinary lexical bonus, not the pin — a rare word is not always a
name. Version strings never pin: `4.20.2` tokenises to `4` `20` `2`, all
too short — a version lookup still rides the 0.10 bonus, which the live
smoke showed is not enough on a 17k-row tenant (follow-up: phrase-match
dotted number runs). Bare 4-digit numbers (`9137`, a year, "2000 words")
never pin — a bare number pinned an unrelated memory in review, and the
4-digit ports go with it.

Reviewed (code-reviewer pass, 2026-09-10, five findings, all applied):
the unbounded pin (now capped at half the window); the bare 4-digit pin
(now the shape rule); a length rule no test exercised (now seeded so the
df rule cannot mask it); a recent-mode test the date sort satisfied
without the pin (now a newer decoy); the exact seeks paying a redundant
COUNT(*) per term (now `prune=False`, 3 ms → 0.1 ms per term).

Verified: 7 new tests (844 passed, 1 skipped) — the antipodal identifier memory is served first
and the unpinned word-match world still puts meaning first; five pasted
hashes beside a real question take two of four slots and the answer is
served; a bare 4-digit number pins nothing in focus or recent; a term in
more than 25 memories is a topic, not a pin; recent pins past a newer
decoy, explore does not; exact_terms accepts the hash and the 5-digit
port and rejects the year, the short, the bare 4-digit and the unknown
with each present in the store; exact_first is a stable partition with
the cap. Honest note on the gates: the identifier world was already at
MRR 1.000 after 4.21.0 (it can catch a regression here, not an
improvement) and the E2 world yields exact terms on 0 of 35 queries — the
proof of this change is the live tenant, not a harness, and the harnesses
are unchanged (identifier world 1.000 / 0.848 control; E2 1.000 / 0.901 /
hard 0.505).

## v4.21.0 — The lexical lane: exact identifiers stop getting lost in similarity (2026-09-10)

Problem: recall was vector-only. An embedding knows what a memory is
*about*; it does not know that the prompt's `GHSA-8cw4-87c7-c6xx`, its
`ECONNREFUSED 127.0.0.1:50001`, its commit hash or its `ledger.torn` is
the one string that picks the answer out of thirty memories on the same
topic. On a store with many same-shaped memories (every closed advisory,
every restart incident) the kNN pool fills with look-alikes and the one
that carries the identifier can sit outside it. Measured on a 75-memory
world of identifiers with look-alike decoys: pure vector recall put the
right memory first on 8 of 11 identifier queries (MRR 0.848).

Fix: a second candidate generator beside the vectors, in the same
per-tenant `vec_index.sqlite`. An FTS5 table (`vec_lex`) indexes the same
text the vectors were built from, kept in step on every upsert and delete,
and rebuilt once from the stored text when an index that predates it is
opened. On every `/context` the prompt becomes a quoted, OR-ed FTS5 MATCH
expression (identifiers first, filler dropped, no prompt character reaches
the parser) and BM25 ranks the matches. Two effects on the pool:

- a memory the vectors already pooled gets its lexical evidence attached;
- a memory the vectors missed joins as a `LEX` chunk, scored on the SAME
  cosine scale as everything else (its stored vector against the query,
  on VEC's wire relevance) — it earns its rank on meaning plus words,
  never on words alone.

The composite ranker gains one term, `w_lexical` (default 0.10), on the
evidence normalised to the pool's best word match. 0.10 is the low end of
the plateau on the recall harness: 0.10–0.15 score the same, 0.05 costs
MRR, 0.20 loses a query. (The weights now sum to 1.10, not 1.00 —
harmless for ordering; similarity's share is 0.55/1.10.) Terms present
in more than a tenth of the store, past a 50-row floor, are pruned before
the match runs: they are what BM25's idf values least and what makes the
query slow; a prompt of only common words yields no lexical evidence, the
honest answer. `ranking.lexical_enabled: false` restores 4.20's RECALL
exactly (it is a recall switch, not a storage switch: the FTS5 table is
created and maintained either way). Category filters (include / exclude /
NULL-never-hidden) mirror the vector search exactly; the explore and
recent lenses take the lane's candidates but ignore the term (adjacency
and date are their criteria, not word overlap). The lane is gated on the
query's dimension the way the kNN is: on a mismatch the vectors scream
and serve nothing so the L3 disk-walk can rescue the recall, and the lane
must not fill the pool with cosines over a truncated vector.

Measured (tests/recall/): the E2 paraphrase world goes from recall@5
0.971 to 1.000 at unchanged MRR 0.901 — one query the vectors could not
reach (q13) is served, one paraphrase query (q02, "windows workstation")
drops from first to second because the prompt's words match the machine
memory verbatim; the hard-subset MRR rises 0.422 → 0.505. The new
identifier world: lane ON MRR 1.000, lane OFF 0.848 (the control that
proves the lane is doing something). E2's gates are re-baselined under
the fixture file's own rule (floor = baseline minus one query; hard subset
re-marked, 7 queries, floor 0.433); the demotion control now leaves
rank-1 hits alone so it still discriminates.

Disclosed (measured on a synthetic 17,400-row index with 3.5 KB rows,
near the 4,000-char embed cap, and a 3,000-word vocabulary — the first
figures in this entry were taken on 300-byte rows and were 2–25× too
kind; the reviewer caught it): the lexical table stores each memory's
text a second time; the first open of that index builds it once, 1.4 s,
then stamps `vec_meta.lex_schema` so a routine open costs nothing extra
(dedup opens a fresh store on every save, so the probe had to be free).
The lane adds one FTS5 query per retrieval pass: 3 ms for a rare
identifier, 7 ms for a mixed real prompt, 12 ms for a prompt of only
common words (all pruned, no evidence) — before pruning the last two were
64 and 87 ms. A delete now also removes the lexical row: 26 ms on that
index (unindexed scan; deletes are supersedes, rare). A downgrade to 4.20
writes memories the lexical table never sees; they stay findable by the
vectors, and clearing the `lex_schema` key (or bumping `LEX_SCHEMA`)
rebuilds the table on the next open. Wire: `cache_tier` can now be
`"LEX"`, a value no prior release emitted (Mnemo's own CLI and refresher
print it verbatim; a downstream consumer validating the tier set will
see a new one); `cache_hits` gains a `LEX` key (additive); a LEX chunk's
`relevance` is on VEC's 1/(1+d) scale.

Credit (Clapton Method — the idea, never the code): the "keyword lane
beside the vectors" point from the aiagentmemory.dev thread on Guy's
Facebook post "What are you using for your AI's memory?" (2026-09-06).

Reviewed (code-reviewer pass, 2026-09-10; eight findings, all applied):
robot.info not bumped (ship-blocker); the dimension gate above; the
per-open count probe (now the stamp); "byte for byte" overclaimed; the
E2 demotion control's docstring gave a wrong reason for a change made to
keep it discriminating (it now states the arithmetic and its 0.008
margin); the perf figures; a test that could not tell a no-op reopen from
a rebuild (now a sentinel survives the reopen); no test on the server
block (now five). Fuzzed clean: 4,037 prompts of FTS5 syntax, unicode,
NULs and 100 KB tokens through the tokenizer into a live MATCH — zero
errors.

Verified: 21 new tests — tokenizer (identifiers first, term cap, FTS5
syntax inert, an embedded quote escaped), upsert/delete keep the lexical
row in step, a pre-4.21 index is built once on open and the stamp stops
a rebuild, common terms pruned past the floor and kept under it, BM25
finds the identifier the vectors cannot see, category filters mirror
`search()`, the ranker term counts and clamps and cannot outrank meaning,
a memory outside the kNN reaches the wire as `LEX`, lane off is pure
vector recall, a lexical row without a vector is skipped, a broken FTS5
table degrades to 4.20 out loud, a dimension mismatch keeps the lane out
of the pool, and the lexical harness with its lane-off control. Full
suite: 837 passed, 1 skipped (was 816 + 21).

## v4.20.2 — `ledger seal --all` survives a slow tenant; `--json` is pure again (2026-09-06)

Problem: on the production host the first-time adopt of the `cc` tenant
(17,425 records) took the server about 150 s. The CLI's per-tenant POST
carried a 120 s timeout, so it died with an uncaught `httpx.ReadTimeout`
traceback on tenant 5 of 22 while the server finished the job cleanly
behind it — 17 tenants never posted, and the operator had to rerun. And
the 4.20.1 `skipped <name>` notices for archived tenant directories went
to stdout, so `ledger verify --all --json` was no longer parseable JSON.

Fix: the seal POST has no read cap (connect 10 s; the server owns the
work and the tail); an `httpx.HTTPError` prints red with a "the server
may still finish this tenant — rerun verify" hint and the run continues,
exiting 1 at the end. Skip notices go to stderr.

Verified: 2 new tests — a transport error on one tenant does not stop the
tenants after it and exits 1; `verify --all --json` with an archived dir
present parses as JSON and the skip notice is on stderr. Full suite:
816 passed, 1 skipped (was 814 + 2 new).

## v4.20.1 — `ledger --all` no longer dies on an archived tenant directory (2026-09-06)

Problem: the 4.20.0 upgrade step, `mnemo-cortex ledger seal --all`, built
its tenant list from every `agents/<dir>/memory` on disk and POSTed each
name to `/ledger/seal`. The production host has four archived tenant
directories with dotted names (`rocky.archived-20260516` and kin) that the
server's agent_id validator rejects — sorted first, so the run died with a
400 on tenant 1 of 26 and sealed nothing. A non-200 for any tenant also
raised on the spot, stranding every tenant after it.

Fix: `_ledger_tenants` runs each on-disk name through `validate_agent_id`
and skips the ones the server would refuse, printing `skipped <name>: not
a valid agent_id (archived tenant?)`; the validator itself is untouched
(an archived tenant is not an agent). The `seal --all` loop reports a
non-200 for one tenant and continues, exiting 1 at the end, the same way
it already handled a 409.

Verified: 2 new tests — an archived dotted directory is skipped out loud
and the valid tenants are still verified; a mid-run non-200 no longer
stops the tenants after it. Full suite: 814 passed, 1 skipped (was 812 + 2 new).

## v4.20.0 — Memory Ledger: a tamper-evident chain over what the store was told (2026-09-06)

Problem: a memory record could change on disk and nothing would ever say
so. A bad migration, a half-finished patch script, a stick sync that
mangled a file, a tool writing past the server — every one of them leaves
a record whose words are no longer the words that were saved, and recall
serves the new words with the same confidence as the old. Mnemo never
deletes memories (demotion keeps the JSON) precisely so the history is
load-bearing; a history that can be silently rewritten is not one.

Fix: every record has two halves, and the ledger seals one of them. The
TESTIMONY is what the person or agent said — `id`, `session_id`,
`agent_id`, `summary`, `key_facts`, `decisions_made`,
`projects_referenced`, `timestamp`. The FILING is what the store did with
it afterwards — category, tags, `superseded_by`, reclassification marks —
and it is allowed to change. New `agentb/ledger.py`: one append-only
`ledger.jsonl` per tenant beside `memory/`; each entry carries the SHA-256
of the sealed fields in canonical JSON, the previous entry's hash (genesis
= all zeros) and its own hash over the whole entry, written with flush +
fsync. Every in-process writer seals — `/writeback`, the Analyst and Muse
notes, archived-session indexing — through one process-wide instance per
file, so the chain never forks. The record hits disk first, then the seal:
a crash between the two leaves an unsealed record, never a seal with no
record behind it. `verify` walks the chain (sequence gap, prev mismatch,
entry-hash mismatch, torn line → `broken` at that seq) and then checks
every sealed record on disk: `sealed` / `altered` / `missing` / `unsealed`.
`seal_unsealed` adopts pre-ledger and carried records, never re-seals an
altered one — that would launder a tamper into a fresh seal — and refuses
outright while the chain is broken (a deleted ledger line takes a forged
record's seal with it, and "adopt the unsealed" would seal the forgery).
New `GET /ledger/verify` and `POST /ledger/seal` (409 with the report on a
broken chain), both scopable (a scoped token may omit `agent_id`; the pin
decides and the report names it; a multi-tenant install without one is a
400). New CLI `mnemo-cortex ledger verify --agent|--all [--json]`
(read-only, exit 1 on any not-ok tenant or on zero tenants; `--all` unions
the on-disk scan with configured agents, so a `data_dir` override is not
skipped) and `ledger seal` (probes `/health`: server answers → through the
server, which owns the tail; port refuses → direct to disk; anything
ambiguous → refuse, because a disk seal beside a live server forks the
chain). Docs:
`docs/memory-ledger.md`. This is local evidence, not third-party proof:
whoever can write the memory files can rewrite the ledger — it catches the
ordinary disaster, every time, with zero dependencies.

Upgrade note: every existing memory is `unsealed` until you run
`mnemo-cortex ledger seal --all` once. Unsealed is a to-do, not a failure —
`ok` stays true. Run it again after each Cortex Stick sync; carried records
arrive unsealed on the receiving host (each host keeps its own chain).

Credit: the idea is MAYA Memory Lane's sealed session blocks (SHA-256
fingerprints folding into a chain). Built from zero for Mnemo's per-record
JSON store and tenant layout — the Clapton Method.

Reviewed (code-reviewer), and the first cut had three real holes it
caught: (1) a torn final line would swallow the next seal — `seal()`
appended without checking the file ended in a newline, and the test only
inspected the returned dict, never the file; (2) `verify()` stopped
walking at the first break, so every alteration after it read `unsealed`
(the docs' "to-do, not a failure") and `seal` would have adopted a forged
record whose ledger line had been deleted; (3) the CLI decided "server
running" from the PID file only `mnemo-cortex start` writes — on systemd
and launchd installs `ledger seal --all` (the upgrade step) would have
written beside the live server and forked every chain. Also from the
review: the endpoints reported `agent_id: null` for a scoped token; two
of the three writers fsynced on the event loop; `--all` skipped tenants
with a `data_dir` override and reported success over zero tenants. The
second pass caught two more in the fixes themselves: an entry that failed
its own checks still wrote into the per-record map, so a ledger line
rewritten in place (or junk appended re-claiming an earlier id) certified
a forged record as `sealed`; and refusing adoption on any break meant one
crash mid-append bricked a tenant's `ledger seal` forever. Now only a
valid entry may speak for a record, and a crash fragment (an unterminated
tail — the only shape a crash leaves) is quarantined to `ledger.torn` by
the next write or by `ledger seal`; a bad line mid-file is tampering and
stays broken. `_torn_tail` reads backwards from the end, O(1) on the hot
path. The liveness probe honours `server.host` unless it is a wildcard.
Fixing the first of those exposed the real shape of the problem: a hash
chain cannot say WHICH of two neighbours was rewritten, only that the link
broke, so "valid entry" is undefined past a break. `verify` now trusts the
chain up to the first break (a prev-mismatch at seq k puts both k-1 and k
on the untrusted side); trusted entries give verdicts, untrusted ones can
only dispute — new per-record state `disputed` (matches an entry the
chain cannot vouch for), never `sealed`, and never overruling a trusted
verdict. Third pass, two more: the trusted/untrusted split was made by
seq VALUE, so one appended line with a replayed low seq and junk hashes
walked back into the prefix and certified a forgery — trust is now
positional (the leading n validated entries, and only those); and "no
trailing newline" was read as "crash", so a complete final line an editor
had stripped the newline from was quarantined and the chain gapped —
quarantine now fires only when the unterminated tail does not parse, a
parseable one is kept and the next entry starts on its own line, `seal`
reloads its tail after any quarantine, and a quarantine logs at WARNING
with path and offset. All fixed above.

Verified: 28 new tests (`tests/test_ledger.py`) — chain from genesis,
reopen continues the chain, filing changes keep the seal, an edited ledger
line / a dropped line each report `broken` with the seq and reason, a torn
final line is broken until the next seal quarantines it to `ledger.torn`
and the chain reads intact on disk, a crash fragment does not brick
adoption, junk mid-file stays broken and is not quarantined, an
edited-in-place ledger line / appended junk re-claiming an earlier id
leave the records `disputed`, never `sealed`, while the trusted seal still
names its forgery `altered`; a forgery after a break is still named
`altered`, an untouched record past it `disputed`, and adoption is
refused; a replayed low seq appended after a break cannot re-enter the
prefix; an unterminated but complete final line is kept, not quarantined;
adopt-but-never-launder,
one instance per path; through the server: writeback seals, altered
summary named, filing change keeps the seal, supersede keeps both seals,
missing file named, `/ledger/seal` adopts a carried record and 409s on a
broken chain, tenants keep separate chains, multi-tenant needs `agent_id`,
scoped token pins the ledger and the report names the pin (other tenant
403; no token 401); CLI: `--all` includes a config-relocated tenant, zero
tenants exits 1, an ambiguous `/health` refuses to touch the file while a
refused connection seals to disk. Full suite: 812 passed, 1 skipped (was 784 + 28 new).

## v4.19.0 — Pocket Mnemo: the phone is the door, the engine stays home (2026-09-05)

Problem: the people who most need a memory of their own — an 18-year-old
builder with a phone and a laptop, Guy at the dentist — had no way in that
wasn't a terminal. Every door to Mnemo assumed an agent runtime on a desk.
The one phone plan on the books (`mnemo-remote-mcp-mobile`) was a PUBLIC
`/mcp` doorway for vendor clouds, and its whole cost was exposure; it stays
parked.

Fix: a private door. `POST /chat` is one turn inside one tenant: recall via
the `/context` handler (persona-aware, the caller's lens), the reasoning
provider already wired for classification and preflight, then a save via
the `/writeback` handler (`source=user`, tag `pocket`: the person's words
ARE the memory, the reply rides along as a labelled `key_fact` so the
model's words are never attributed to the person). Reusing the handlers
means every rule they enforce applies to the phone unchanged — scope pin,
read-only tenants, secret redaction on the store, the near-duplicate hold
— and `/chat` adds the two rules the composition would otherwise miss: the
message and history are redacted BEFORE they reach the (possibly remote)
reasoner, and a capture pause discards the save. The outcome comes back as
`save_status` (archived / held / paused / skipped / failed), never a silent
drop. Pocket recall hides no category: the classifier may file a
chat-shaped turn as `session_log`, which `/context` hides by default, and a
door that forgets what it was told is the one failure this product cannot
have. A reasoning failure is a 503 and saves nothing. `/chat` joins
`SCOPABLE_ENDPOINTS`; a scoped token may omit `agent_id` because the pin IS
the identity, so the phone holds a token and nothing else, and a lost phone
is one token revoked.

`/app/` is the door itself: a phone-sized web app served by the memory
server (one origin, no CORS, nothing new listens; a closed allowlist of
four files, no traversal, no listing; the shell carries no secret so it
bypasses auth). Chat pane, a "what I remember" pane that shows exactly the
memories the last reply was given, and a close-the-lid button: the phone
forgets the conversation, the engine does not — open it again and ask.
Neon Arcade palette from `spec-neon-arcade-v0.md`, dimmer mandatory. The
service worker caches the shell only (never `/chat`) and registers only in
a secure context, so over plain http on the tailnet the page still works
but installs as a shortcut rather than a full PWA — HTTPS via Tailscale
Serve is the follow-up, not a v0 blocker.

Verified: 20 new tests (`tests/test_chat.py`) — the lid test (save, new
session, recalled), history in the prompt, session id validation, blank
message 422, 503 on provider failure with nothing saved, read-only refused
before reasoning, multi-tenant 400, `held` on a repeat, `paused` under the
capture gate, redaction before the reasoner, recall survives a
`session_log` classification, agent_id validated even on a store-less
call, scoped token fills its tenant / cannot name another / cannot call
`/context` or `/writeback` directly, shell public + allowlist-only +
secret-free. Reviewed (code-reviewer): the redaction gap, the unreachable
`paused`, the session_log trap and the 403-wipes-token front-end bug were
all its catches.

## v4.18.5 — CI green again: the Windows eject test no longer crashes pytest on 3.11 (2026-09-05)

Problem: every push since 4.18.0 turned the `test (3.11)` CI job red and
sent Guy a "CI workflow run failed" email — six in a row — while 3.12
stayed green. `_eject_stick` built a concrete `Path(stick_dir)` BEFORE
branching on `os.name`; the cross-host Windows test fakes `os.name = "nt"`,
and on Python 3.11 `Path()` then resolves to `WindowsPath`, which raises
`NotImplementedError: cannot instantiate 'WindowsPath' on your system`
off-Windows (3.12 dropped that check). Worse, pytest builds a `Path`
while REPORTING the failure, so the run died with INTERNALERROR instead
of a readable red — the S285 trap in a new coat: the error killed its own
report.

Fix: the Windows branch uses only `PureWindowsPath` (all it ever needed);
the concrete `Path` moves into the POSIX branch that resolves the mount.
The test scopes its `os.name` patch in `monkeypatch.context()`, so a
future failure restores `os.name` before pytest reports it. No behaviour
change on any real host. Verified: 764 passed under 3.11 and 3.12 via
`uv run --python <ver> --isolated`, the same matrix CI runs.

## v4.18.4 — Vectors normalised at the boundary; revision order in the served window; the `recent` lens (2026-09-05)

Problem (found by the memory proving ground, E1): S02 `ranker-current`
served the stale nozzle memory and S03 `latest-present` missed the
newest session. The first probe showed WHY, and it was not the weights:
every hit entered the composite with similarity exactly 1.0. The VEC tier
maps L2 distance back to cosine assuming unit vectors on both sides;
Ollama's nomic-embed-text happens to return unit vectors, fastembed's
returns norm ~20, so every distance was 8-17, every cosine clamped to -1
and the pool collapsed to a tie — similarity inert, recency and access
count alone ordered recall (the S289 finding, reproduced). With that
fixed the failures INVERTED: on S02 the stale memory echoes the question
("is the nozzle clogged" — cosine 0.92 vs 0.80 for "replaced") and at the
shipped weights recency can flip ~0.07 cosine, not 0.12; on S03 a
0.06-cosine wording gap between near-identical session lines outweighed
13 days of age and the latest session ranked 12th of 13. Neither is a
weight problem: raising recency breaks the standing contract that an old
exact doctrine beats a fresh marginal state.

Fix, three parts:
1. `vec.unit_vector` — every embedding is normalised on insert and on
   query. Exact cosine mapping for any provider; a no-op on unit vectors.
   An index written before this by a non-normalising provider is migrated
   ONCE on open (`_ensure_unit_norm`: scale non-unit rows in place, no
   re-embed, stamp `vec_meta.unit_norm`) — without that every old row sat
   at L2 ~|v| behind every new one, for ever. Batched (500 rows per
   transaction, idempotent, resumes after a crash), connection timeout
   30 s so a concurrent opener waits instead of raising. Cost: one read
   of every stored vector, once per index, on the first request that
   opens the tenant (~3 s per 20k rows).
2. Revision order (`ranking.order_revisions`): the dedup gate already
   names the near-duplicate a forced write was held against and the
   record carries `near_dup_of`. Inside the SERVED window, a memory that
   revises another served memory comes first — the stale truth still
   serves, right behind it. Membership is the score's decision; this only
   orders. (Review caught the first cut: an unbounded demotion ejected a
   0.90 top hit on the say-so of a 0.10 chunk, and in explore mode zeroed
   both.) The link only counts when the caller FORCED the write past the
   hold (`near_dup_forced` on the record): batch imports and routine-log
   writes skip the hold, chose nothing, and keep `near_dup_of` as audit
   only. session_log revisers never move; fan-in puts both revisers first;
   chains settle by iteration (bound is n², one move per pass — review
   found n+1 left 7 of 200k random graphs unsettled).
3. `mode: "recent"` — the boot lens for "what was I doing": the pool is
   the kNN neighbours UNION the newest rows (`VecStore.newest`, so the
   newest session is retrieved even when it is outside the kNN pool of a
   log-heavy store; metadata first with the category filter in SQL and an
   index on created_at, embeddings by id second — a join against vec0
   scanned every blob, 2.7 s on 20k rows; same dim guard as the kNN, so a
   mismatch screams instead of fabricating distances); similarity only
   gates (inside the pool's band = on
   topic), the date orders, the noise band is excluded. `recent` shows
   session_log unless the caller excludes it — the lens's own question
   lives there, and the default hiding would have answered everything but
   that. The bridge's `mnemo_recall` enum lists it (bridge 2.25.0). No
   fleet caller names it yet: the proving ground's S03 is the spec.

Also: `tests/test_trajectory.py` encoded distance as vector MAGNITUDE,
which normalisation erases — re-encoded as an angle, same band pinned.

Tests: +15 (normalisation, one-open migration, six order_revisions
units incl. the convergence repro, forced-duplicate outranks at recall,
batch write does NOT, recent lens: ordering + noise band, session_log
default, retrieval beyond the kNN pool, SQL-side category filter, dim
guard, 422 on a typo); suite 764 passed / 1 skipped. Proving ground after: Mnemo strict
AND creative PASS on S01/S02/S03 (was S02 5/6, S03 creative 2/3; S03's
noise fixture is now dated NEWER than 11 of 13 sessions so a date sort
alone cannot pass it); planted-failure control still flips all five
recency checks.

## v4.18.3 — Writeback ids mix in content; timestamp handling is observable and clamped (2026-09-04)

Problem (found by code review of 4.18.2, confirmed end-to-end): the memory
id was `sha256(session_id:ts)[:16]`, so two writes sharing a timestamp
string — every import, stick carry and backfill that reuses one stamp —
silently overwrote each other: both 200 OK, one file on disk, the vec row
replaced. 4.18.2 made callers pass timestamps and so made this common.
Also: a future-dated stamp was accepted unclamped (recency pinned at 1.0
forever, stale warnings suppressed, `max_age_days` never filters it); an
unparseable stamp fell back to now with no signal; and the rulekeeper's
7-day window read `created_at`, so a backdated import was never scanned
for duplicates. Plus 4.18.2 shipped with `robot.info` still at 4.18.1 —
the test suite was run BEFORE the version bump, not after.
Fix: id = `sha256(session_id:ts:content)` (identical re-sends stay
idempotent); future stamps clamp to now; fallback sets
`created_at_fallback: true` on the record and logs a warning;
`ingested_at` (arrival) is recorded and the rulekeeper windows on it;
`robot.info` bumped. Seven new tests including the vec-tier assertion,
the collision, the idempotent re-send and the rulekeeper window.


## v4.18.2 — Writeback: a caller's timestamp is the memory's birth (2026-09-04)

Problem: `/writeback` accepted `timestamp` and stored it on the record, but
stamped `created_at=now` in both the JSON record and the vec index. Every
recency consumer — the composite ranker, `age_days` on `/context` chunks,
stale warnings, the dedup gate's age — therefore saw an imported, carried
or backfilled 30-day-old memory as newborn. Found by the Memory Proving
Ground's truth-changes scenario: an aged fixture ranked as if written today.
Fix: `created_at` derives from the caller's ISO timestamp when one is given
(`Z` and naive stamps read as UTC); unparseable stamps fall back to now,
never to an error. No timestamp → unchanged behaviour. Four tests:
old stamp → old age (record + `/context` age_days), no stamp → newborn,
garbage stamp → now, `Z`/naive parse equal.


## v4.18.1 — Cortex Stick: the Windows eject actually fires (2026-09-04)

Problem: the first Windows eject after 4.18.0 "succeeded" with the volume
still mounted — the watcher caught it (`EJECT FAILED … still mounted`, toast
included, which incidentally proved the Windows toast works). A read-only
probe of the drive's shell verbs showed why: the shell offers the verb as
`E&ject` (accelerator ampersand), and `InvokeVerb('Eject')` matched no verb
and returned 0, so the eject was never invoked at all. Same class as the
localization note in 4.18.0's review — the verb NAME is a claim, not an API.
Fix: enumerate `Verbs()`, match on the name with `&` stripped
(case-insensitive), invoke that verb with `DoIt()`; no such verb → a loud
non-zero exit with the reason, which the existing failure path surfaces. The
still-mounted message now names the likely holder (a cloud-sync client such
as Google Drive grabbing the new volume), because that is the other thing
the probe found running.

## v4.18.0 — Cortex Stick: eject after the verified sync (2026-09-04)

Problem: "✓ safe to remove" was a claim, not an act. The watcher verified
the hashes and toasted, but the volume stayed mounted, so every carry ended
with a yank — and a FAT volume yanked while mounted keeps its dirty bit.
The next Windows desk then nags "scan and fix" (the first two-desk carry
logged "not properly unmounted" twice in one afternoon), and a human
reading that nag reasonably asks whether the stick is the wrong format.
It is not; the courier just never let go of it.
Fix: `_eject_stick` unmounts the stick's volume after a verified sync —
`udisksctl unmount -b <dev>` on Linux (device via findmnt; `umount` if
udisks is absent), `diskutil unmount` on macOS, Shell.Application's Eject
verb on Windows. Success means the volume is GONE, verified by probe, not
by the command's exit code (Windows' eject returns early). `stick watch`
ejects by default (`--no-eject` restores stay-mounted + interval re-sync);
`stick sync --eject` opts a manual sync in. The eject refuses anything that
is not a removable volume — on POSIX the mount must sit under a stick mount
root (the walk-up would otherwise reach `/`), on Windows the drive must be a
plain letter and not the system drive — and it is skipped when the sync left
conflict losers in `state/conflicts/`, since those live only on the stick and
want a human at a mounted one. The console line becomes
"✓ ejected — pull it now" and the toast says the same; an eject that fails
is loud — "EJECT FAILED: unmount by hand" with the reason in the body —
because that is exactly the case where the human must not yank. A dry run
or a refusal never ejects. Proven on the return leg of the first fleet
carry: a manual `udisksctl unmount` after the 10,722-file sync was seen
by the watcher as "stick removed", which is the behaviour the default now
produces on its own.

## v4.17.4 — Cortex Stick: the watcher outlives a failed sync (2026-09-04)

Problem: the first real two-desk carry failed silently. On the Windows desk
the store's files carried inherited ACLs an unelevated process cannot read
(a leftover of the machine's own migration history); the sync's scan raised
`PermissionError`, which is not a `StickError`, so `stick watch` died with a
traceback in a log nobody watches. Task Scheduler restarted it, it found the
stick again, died again — 57 times in twenty minutes — and the human standing
at the desk saw nothing at all. The absence of a toast was the only signal.
Fix: the watch loop catches any exception from a sync, prints the traceback,
raises a `sync FAILED, nothing moved` toast, and then waits for the next
plug-in (or the re-sync interval) instead of hammering the same failure every
poll. Proven live against a chmod-0 host file: the failure is announced and
the watcher is still running afterwards. Nothing moved is literal — the crash
is in the plan pass, before any byte is written.

## v4.17.3 — Cortex Stick: Windows toast + honest "brain: not configured" (2026-09-04)

Problem: the zero-terminal courier was half a product — `stick watch
--notify` toasted on Linux and macOS only, so the Windows desk of a
two-desk setup needed a terminal to know what crossed. And on any host
with no brain repo configured the report said `brain: skipped`, which reads
as a failure for what is a non-event (found in Guy's first look: the brain
rides GitHub here, the stick channel is simply unused).
Fix: `_notify_desktop` gains a Windows branch that raises a toast through
the WinRT notifier from a `powershell` subprocess — no module to install,
needs an interactive session, which is why the Task Scheduler unit must run
"only when the user is logged on". `SyncReport.brain` defaults to
`not configured`; `skipped` now means only "configured but not a git repo".
Test added for the default. No sync path changed.

## v4.17.2 — Cortex Stick: discovery skips unreadable mounts (2026-09-04)

Problem: `stick watch` scans every mount under the user's media root for a
`cortex/passport.json`. A sibling drive the user cannot read — root-owned
while mid-mount, an autofs stub — made `Path.is_file()` raise
`PermissionError` from `stat()`, and the watcher died. systemd restarted it
15 s later, so each crash was a silent gap plus a stack trace in the
journal; on IGOR it happened three times across two months, each on a
different drive. Found while reading the watcher journal for Guy's first
look at the product.
Fix: discovery treats an unreadable candidate as absent (`_is_file_quiet`
/ `_is_dir_quiet` swallow `OSError` at the probe, nowhere else). Regression
test provisions a stick beside a `chmod 0` sibling and asserts discovery
returns the stick and never raises. No sync path changed.

## v4.17.1 — `/context` refuses an empty prompt (2026-09-03)

Problem: `POST /context` with `prompt: ""` (or whitespace only) returned
HTTP 200 and, in explore mode, one chunk — a "memory" recalled against
nothing. Every other request model already requires a non-empty string;
this one had `prompt: str` with no floor. Found by the mcp-bridge
integration suite, whose "empty query" case had been printing the status
instead of asserting it, so the gap had been reported as a pass.
Fix: `ContextRequest.prompt` carries `min_length=1` and a validator that
rejects whitespace-only, so the request fails at the door with 422 like the
rest. No recall path changed. Bridge 2.24.3 makes its case assert non-2xx.

## v4.17.0 — Business / artist mode: the persona picks the recall lens (2026-09-02)

Problem: Guy wanted one switch, set once, between a literal memory for
business work and an open, associative one for art — not a per-query knob.
The per-query `mode` already existed (v4.8 explore), but every call that
named no mode got focus, and the persona field that already declared this
axis (`context_bias`: factual / neutral / associative) was read by nothing.
Fix: a `/context` call that names no `mode` now takes the lens from its
persona — strict and default (factual / neutral) -> focus, creative
(associative) -> explore — and a new top-level `default_persona` config key
is the server-wide switch (validated against the configured personas at
load; fails loud on a typo). `/health` reports the value in force instead of
a literal, and every `/context` response names which lens served in a new
`mode` field. An explicit `mode` on the call still wins; nothing changes for
callers that pass one, and an unconfigured server stays on focus. Persona
`strict` = business mode, `creative` = artist mode. Review follow-ups, same
release: an `agents:` entry that names no `persona:` now follows
`default_persona` (it used to be pinned to the literal "default", which
would have masked the switch for every named tenant), and the ChatGPT gate
no longer pins `mode: focus` on every forwarded recall (it forwards mode
only when the caller passed one, like the MCP bridge). Scope note (Opie
review #3199): `default_persona` switches the whole persona, so artist mode
is the explore lens AND the creative persona's permissive `/preflight`
posture; business mode is focus AND strict's aggressive posture. One
posture end to end, by design — not a lens-only flag.

### E5 explore ablation: negative result, constants unchanged, fixtures 16→23

Problem: E4 left a standing question — does explore's adjacency term earn its
0.55 weight, or is the edge coming from novelty or band width? Fix: a 60-run
ablation (`tools/experiments/e5-ablation/`) over a 23-query fixture set. Verdict:
no point satisfies the pre-fixed selection rule; band width hurts (falsified),
novelty buys divergence only by trading precision, and the shipped lens stays.
The explore gate is re-baselined on the 23 (fixture change, disclosed); the
fixture integrity test now rejects `session_log` targets, which `/context`
hides by default (one of the eight new fixtures was unservable for that reason).

## v4.16.0 — Recall science: VEC-only pool, explore rescale, L1/L2 retired (2026-09-02)

Problem: the recall ranker was carrying inert and dead machinery — a similarity term that never moved rank, three cache tiers nothing read, explore-mode constants on a raw scale an embedder change silently retuned, and a `/preflight` memory lookup whose threshold sat above the embedder's band. Fix: the review items below, each gated by a measured harness. Sections are in reverse order of landing.

### `L1Cache` and `L2Index` deleted

With `/preflight` on VEC and the writers gone (previous entry), nothing
read or wrote the L1 bundle cache or the L2 index. Both classes are
deleted from `agentb/cache.py` along with the tenant wiring
(`cache/l1`, `cache/l2` are no longer created), the `CacheConfig` fields
`l1_max_bundles`, `l1_ttl_seconds`, `l1_similarity_threshold`,
`l2_similarity_threshold`, `l2_max_entries`, the persona
`l1_similarity_override` / `l2_similarity_override` fields (the strict and
creative personas carried values for them), and the four lines
`agentb init` wrote for them. Existing `config.yaml` files that still
carry those keys keep loading: the loader copies only the keys the
dataclass has. `migrate.py` still wipes leftover `cache/l1` and `cache/l2`
files on a reindex, now as legacy cleanup rather than to prevent
cross-space comparison. Eighteen tests that existed only to exercise the
two classes are removed (`TestL1Cache`, `TestL2Index`, the L2-based
tenant-isolation and persona-threshold tests, the L2 atomic-save and cap
tests, the L1 disk-truth seeding tests); the L2 *residue* test stays — a
pre-E3 store may still hold an `index.json`, and recall must keep ignoring
it. 715 passed; E2 and E4 harnesses byte-identical. Review follow-up in
the same change: `/preflight`'s VEC read now hides `session_log` exactly
as `/context` does by default — without it, raw auto-capture and
archived-session summaries (the bulk of a live store) could reach a
verdict, a new exposure the empty L1 block never had; two negatives pin
it (no memories → no block; a session_log memory → no block). The
installer no longer creates `cache/l1`/`cache/l2`; `agentb.yaml.example`
drops the six removed keys; a direct cross-tenant `/context` test
replaces the deleted L2-only isolation test. 717 passed.

### E3 follow-up: `/preflight` reads VEC; the dead L1 writers and `search_hot` are gone

E3 retired HOT, L1 and L2 from `/context` but, by the non-bundling rule,
left three things standing that only made sense while those tiers were
read (tracked in `snag-mnemo-l1-dead-writes-after-e3`): the maintenance
loop's L1 precache step (embed the ten most recent memories into bundles,
every cycle, every tenant), the `/writeback` per-project bundle writer (one
embed per referenced project), and `/preflight`'s memory block, which read
L1 and L2 (top 2 each) at the persona's L1 cosine threshold — default 0.75,
a bar the embedder's on-topic cosines (~0.6–0.74) essentially never
cleared, so the reasoner's "MEMORY CONTEXT" was empty in practice. Now:
`/preflight` shows the reasoner the two nearest memories from the same VEC
index `/context` serves (a small improvement, not just a cleanup; a test
pins that the block arrives and is VEC-sourced); both L1 writers are
removed (`l1_bundles_updated` stays on the wire and reports 0, like the
retired `cache_hits` keys); `SessionManager.search_hot`, with zero
production callers since E3, is removed with its two tests. The
maintenance-loop concurrency test that used the precache step as its
mid-cycle trigger now hooks session archival, which still runs for every
tenant. The `L1Cache` and `L2Index` classes, their config fields and the
persona overrides are now unread and unwritten; they come out in the next
entry. 733 passed; E2 and E4 harnesses byte-identical.

### Explore mode reads the pool-normalised similarity; band constants are span fractions (review item E4)

`/context` with `mode: "explore"` (the serendipity lens, v4.8) scored its
adjacency band on the raw tier relevance — VEC's `1/(1+L2)` — with band
constants sized to that scale (offset 0.03, scale 0.05, floor 0.08). Two
problems, both found in the Experiment One review and tracked as
`snag-mnemo-explore-constants-raw-scale`: the constants were relative in
anchor but absolute in size, so an embedder change silently retuned the
lens; and after E1 focus mode scored on a cosine, pool-anchored similarity
(`pool_similarities`, span 0.20) while explore still read raw relevance, so
an L3 hit (raw cosine, ~0.74 for the same true similarity a VEC hit reports
as ~0.58) entering the same pool set a top the whole VEC band sat below,
and the floor zeroed the pool. E3 made that coexistence rare (L3 runs only
when VEC served nothing); it did not make it impossible.

Explore now reads the same `pool_similarities` output focus reads — every
tier on one cosine scale, the pool's best hit at 1.0 — and the three band
constants are fractions of `SIMILARITY_SPAN`. Wire `relevance` unchanged.
A hit a full span below the top normalises to 0.0 and is zeroed whatever
the floor says. Per the spec the constants were not ported from the raw
numbers: they were re-derived by a new harness, `tests/recall/
test_explore_harness.py`, with explore's own fixtures (16 queries over the
E2 world, each with a curated ADJACENCY SET labelled from the world's ground
truth before any explore output was read) and its own criterion, because
explore scored by best-match-first can only pass by collapsing into focus:
**differential** (adjacency-set items explore@5 serves that focus@5 does
not), **adj MRR** (its rank-sensitive twin), **precision** (served items
that are on-topic — the noise floor) and **divergence** (Jaccard distance
from focus@5 — anti-collapse). Grid of 159 points
(`tools/experiments/e4-explore-rescale/sweep.py`; both tables in
`RESULTS.md` beside it); selection rule fixed
before the pick: most explore-only finds subject to precision ≥ focus
mode's own precision on the same queries (0.525) and divergence ≥ 0.5.
Result: offset 0.05, scale 0.30, floor 0.80 — on real embedder geometry
the on-topic band is ~0.07 cosine wide, so "one step sideways" is 0.01
cosine and the adjacency term is a 0.06-cosine band-pass that novelty and
importance then re-order.

Measured, pre-E4 → E4 (same 16 queries): precision 0.322 → 0.556 (two
thirds of what explore served was noise; it is now cleaner than focus on
these queries), adj recall@5 0.335 → 0.506, adj MRR 0.369 → 0.611,
differential 0.563 → 0.438 per query (the raw lens found more explore-only
items, amid the noise), divergence 0.706 → 0.512 (explore and focus share
three of five on average and differ by two). Gate floors are the measured run minus one granularity
unit on one query; three controls prove they can fail — and two of them
taught something. Demoting every first adjacent item one rank fails adj MRR
alone (0.436), the set metrics unmoved. Removing the adjacency term lands
EXACTLY on the differential floor (it loses one find, the headroom is one)
and fails on adj MRR (0.506) and precision (0.381): differential is the
existence claim, precision and rank are the discriminators. A
similarity-only lens fails divergence (0.418) while finding adjacent items
at least as well as the live lens (adj MRR 0.630, precision 0.562): the
band floor plus similarity locates the adjacency band by itself; the live
lens's measured edge is divergence and one more explore-only find over 16
queries. Modest, real, and now instrumented. Two queries still collapse
into focus entirely (same five ids, reordered) — recorded, not hidden.

Focus mode is untouched: the E2 harness is byte-identical across the change
(recall@5 0.971 / MRR 0.901 / hard-subset MRR 0.422). `test_explore_mode.py`
geometry was moved to the normalised scale (the "far" fixture now sits a
full span below the top, where the old 0.32 L2 step landed inside the new
band). `embed_fixtures.py` embeds the explore queries into the same cache
(95 vectors). Not changed: the 0.55 / 0.30 / 0.15 weights (carried per the
spec; the similarity-only control suggests the adjacency TARGET term earns
less than assumed — a re-check for a later experiment, not this one).

### Recall pool is VEC-only: HOT, L1 and L2 retired from `/context` (review item E3)

`/context` pooled five tiers — HOT (keyword search over live session logs, a
fixed 0.75 relevance), L1 (the precache bundle store, cosine ≥ 0.75), VEC (the
sqlite-vec index), L2 (a legacy read-only index that stopped taking writes in
v4.1) and the L3 disk-walk escape hatch. Read-only probes before this change
(2026-09-01/02, every configured tenant, 366 queries, 3,665 served chunks;
script and method in `tools/experiments/e3-tier-retirement/`) found VEC
serving 99.8 %, L1 0.2 % in one tenant, HOT and L2 zero everywhere — served
counts, i.e. after the trim, so a lower bound on what the tiers pooled. HOT
could never serve more than it did: its rows are `session_log`, hidden by
default, and three of four tenants have no hot sessions at all — the one that
does holds heartbeat polls, which a presence probe confirmed HOT serves when
opted in. What HOT was, structurally: the only `/context` route to a live
session's raw exchanges before archival summarises them into VEC (`hot_days`,
default 3) — those exchanges are now reachable only through `/sessions/{id}`
and `/sessions/recent`, transcript endpoints, not search. Each of the three
tiers also brought its own relevance scale into a pool whose VEC hits top out
near 0.58; the mixing is now down to VEC and L3 (L3 emits raw cosine; focus
mode normalises both, explore mode still reads them raw — tracked in the
explore-rescale snag, E4). `/context` now pools VEC plus the L3 escape hatch
only; `cache_hits` keeps every key on the wire and reports zero for the
retired ones. One gate tightened with the cut: L3 used to run whenever the
pool was short of `max_results` unless a category-filtered VEC pass had
served something. With nothing left to pad the pool between VEC and L3, an
un-filtered request (`exclude_categories: []`, no `category`) that VEC
under-filled by one would have walked the disk — review measured 0 → 80
document embeds on a thin store — so the short-circuit is now uniform: L3
runs only when VEC served nothing, filter or no filter. The E2 harness is
byte-identical across the cut (recall@5 0.971, MRR 0.901, hard-subset MRR
0.422) — its fixtures never touched the removed tiers, which is the point.
Not touched: `/preflight` still reads L1 and L2 for its memory block, the
maintenance precache and project-bundle writers still fill L1, and
`SessionManager.search_hot` has no production caller; with no reader on the
recall path those are dead code and dead writes, tracked separately rather
than bundled here.

### Recall ranking: similarity term was numerically inert (Experiment One)

The v4.1 composite promised similarity "the majority share" and the test suite
agreed — with inputs of 0.9 vs 0.2 that the VEC tier cannot produce. In
production VEC relevance is `1/(1+L2)`, which on unit vectors squashes the
entire on-topic band into ~0.52–0.58: the 0.55-weighted similarity term spanned
~0.015 inside a served pool while recency spanned up to 0.20 and access 0.10. A
read-only probe of 187 live `/context` recalls on 2026-09-01 (scripts and
numbers in `tools/experiments/ranker-exp1/`) measured Spearman(served rank, raw
similarity) = +0.05; the most-similar memory was served first 15% of the time
and otherwise landed uniformly across all ten slots. The ranker was a recency
+ access + category sort. Fix (`ranking.pool_similarities`, used by `/context`
focus mode): every tier's relevance is put on cosine (VEC via `1 − d²/2`, exact
for the Ollama `/api/embed` path, whose vectors probe at L2 norm 1.000000),
then each candidate is scored by its cosine distance below the pool's best hit
over a fixed span of 0.20 — the best hit is always 1.0 and the pool's off-topic
tail never influences the on-topic head. Anchoring on the top rather than
min-max over the pool is deliberate: `/context` ranks the full overfetch pool,
and a min-max span stretches to the tail; replayed with one outlier injected
per pool, min-max fell to rho +0.50 while the anchored form held +0.70 (74%
top-1 agreement; pure min-max scored +0.90 but decided two-item near-ties on
noise and broke the standing "doctrine beats noise inside a tie-band" test).
Replay caveat: the recorded pools are the served top-10, so the reading covers
re-ordering inside the served band, not which ten get selected — that is the
Q&A harness's job (review item E2). The wire `relevance` field, the Thesaurus
whiff gap and explore mode keep their raw units on purpose: explore's band
constants are sized to the raw scale and would collapse on normalised input.
Same experiment, free finding: cache_hits over 1,865 served chunks were 99.7%
VEC, 0.3% L1, zero HOT/L2/L3/MEM0 (feeds review item E3).

### Recall harness: the gate for ranker changes (review item E2)

Experiment One's replay could only re-order the ten memories that had been
served; it could not say whether the RIGHT ten were selected, and the fix was
first tuned on that visible pool before review caught it. The instrument that
was missing is now `tests/recall/`: 44 fictional memories (a made-up workshop
fleet, so nothing from a real corpus lands in the repo) with categories, ages
and access counts, 35 queries with known right answers — needles, paraphrases,
multi-hit, and decoys that share words or topic with the query but are wrong —
embedded ONCE by the production embedder (nomic, same task prefixes the server
applies) and cached in `embeddings.json`, so the suite runs offline in two
seconds on real geometry. Every query is served through the real `/context`
handler against a fresh store with `recall_stats` restored to the fixture's
counts first, so trials are independent; the score is recall@5 and MRR, floored
by measured gates in `fixtures.json`: the first honest run (recall@5 0.971,
MRR 0.901) minus one full query miss, so floors of 0.942 / 0.872 — one rank
moving is churn, two queries lost is a regression; never tuned to pass. A control runs the same fixtures with the
similarity weight at zero and must fall BELOW the gate (it does: recall@5
0.314, MRR 0.120) — a check that cannot fail is not a check. The harness also
settles the selection question Experiment One left open: the pre-E1 ranker
(raw tier relevance) scores recall@5 0.429 / MRR 0.303 / top-1 23% on these
fixtures against 0.971 / 0.901 / 86% for the anchored cosine span, with twenty
queries improving and none regressing. `python tests/recall/embed_fixtures.py`
tops up the cache when fixtures change; `--all` rebuilds it after an embedder
change, and the harness refuses a cache built by a different model. Explore
mode has no fixtures yet — its success criterion is not "best match first"
and arrives with the explore rescale spec (review item E4).

### Dream contradiction triage: non-competing flags become drift notes

The dreamer's verified-vs-extracted contradiction fan-out had a lifetime score
of 0 real conflicts / 8 flags — every flag was two TRUE statements (same value
spelled differently, or descriptions at different granularity collapsed onto
one attribute slot), so the report was reliably noise and trained its readers
to skim. Flags now pass through two downgrade stages before notification:
deterministic identifier normalization (casefold, whitespace, basename for
path-shaped values), then one batched LLM call applying the discriminator
"can both statements be true of the entity at the same instant?". Downgrades
ship as one-line drift notes; a run with zero survivors says so in one line
instead of shipping its rejects; and a triage failure keeps every flag — the
judge can only downgrade, never swallow. Twenty-one tests pin the real
specimens (Opie/role, IGOR.type, opie.md-vs-brain/opie.md), the
fail-toward-noise contract (judge outage, null content, non-list JSON,
malformed flag dicts), and the review-caught trap that two DIFFERENT paths
sharing a filename ("brain/opie.md" vs "archive/opie.md" — a real move) must
reach the judge rather than the identifier downgrade.

### Thesaurus Loop defaults off, explicit escalation works

Automatic query expansion now defaults off after production measurement found a
~5x latency path, non-deterministic result sets, and no demonstrated quality win.
`expand: true` explicitly forces expansion on a weak/empty first pass;
`expand: false` forbids it; omission follows the server default. The explicit
override is implemented server-side as well as in mcp-bridge 2.24.0—without that
second seam, disabling the default would also have disabled deliberate expansion.
The stale cost comment now accounts for Flash plus up to four extra retrieval
passes and no longer claims merged results are identical to plain recall.

## mcp-bridge 2.24.0 — `mnemo_recall` can ask for the Thesaurus Loop (2026-08-23)

**Problem.** The server's `/context` has accepted an `expand` flag since v4.3, but
`mnemo_recall` never exposed it, so no agent could ask for query expansion or
refuse it — the Thesaurus Loop was reachable only by its automatic trigger.

That trigger is being defaulted OFF (it fires on 70% of recalls at ~5x latency,
blind-tested at 2 wins / 1 loss / 4 ties, and is non-deterministic — Flash at
`temperature: 0.7` returned 3 distinct result sets across 4 identical calls).
**Turning the default off WITHOUT this passthrough would have removed expansion
from all five agents with no way to ask for it back** — a config change on one
side of a seam nobody could reach from the other (`doctrine-both-halves-green`).

**Fix.** `integrations/mcp-bridge/server.js` — `mnemo_recall` takes an optional
`expand` boolean and forwards it to `/context`. Omitted = server default, so
behaviour is unchanged for every existing caller. The description states the cost
and the non-determinism so callers escalate deliberately.

Evidence and method: `brain/snag-thesaurus-loop-trigger-rate.md`.

### Also since v4.15.0

- **Dreamer: the stated-line gate no longer discards the night's synthesis — one corrective retry, then redacted quarantine; prompts now bridge the lowercase-id seam** (`mnemo-dream.py`; tests in `tests/test_dream_cap.py`). Problem this fixes: the gate's first live night (2026-08-21) rejected the rollup with 79 violations — nearly all `SUBJECT claim starts lowercase`, because the harvest names agents by their lowercase ids (`cc`, `cody`) and the model faithfully led claims with them, while the prompts never stated the capitalization rule the validator enforces. The producer and the real validator had only ever met through a monkeypatched fake in tests, so the seam shipped unproven; on the first real night the run exited 1 and the whole paid two-stage synthesis was discarded with nothing persisted. Fix, three parts: (1) both system prompts now require every claim to begin with its capitalized subject, spell the agent names (CC, Cody, Opie, Rocky, Dave — never lowercase ids), and forbid bare-verb openers (the checker's *other* SUBJECT rule, which a capitalize-only instruction would have converted violations into); (2) a validation failure on the rollup triggers exactly one retry with the validator's report handed back to the model; (3) if the retry is also rejected — or the retry call itself dies, labeled distinctly so the file tells the true story of which attempt's text it holds — the text plus reports are preserved at `dreams/rejected-<UTC date>.txt`, a name invisible to the server's `*.md` brief glob and the dreamer's `*.json` memory glob, after passing the same `agentb.redact` choke point as every other on-disk write of LLM output; the run still exits non-zero, so CronAlarm keeps screaming (degrade to raw, never to nothing; fail-closed serving is unchanged), and the LLM-usage total is now logged even on the failure path. The seam itself is under test: where `BRAIN_DIR` provides the real `stated-line-check.py` (dev hosts, the deployed runtime), a new test pipes representative capitalized lines through it live; public CI without a brain skips it by name.

- **AgentB server imports are side-effect free; ASGI serving now uses an explicit app factory.**
  Removed module-level `app = create_app()` from `agentb/server.py`, which previously loaded the
  user's configured YAML and initialized stores at real production paths on any import. Supported
  uvicorn launchers now use `agentb.server:create_app --factory`; `python -m agentb.server` uses
  the same factory contract. A subprocess regression test points `AGENTB_CONFIG` at deliberately
  invalid YAML and proves a bare module import neither reads it nor constructs an app.

- **Boot: the SIMILARITY MATCHES section is CUT — removed outright, replaced with nothing** (`integrations/mcp-bridge/server.js`; its 2,000-unit budget retired from `boot-budget.js`). Problem this fixes: every boot ran a fixed-phrase semantic recall ("recent session summary, current projects, what happened last") and pasted the top three matches into the payload. That phrase was Guy's stopgap from when Mnemo was the only continuity mechanism; the dated KICKSTART block now does that job and does it better, because authored beats retrieved. Meanwhile the section had become the largest single consumer of the boot budget and was being truncated to fit — CC's 2026-08-14 boot withheld 1,946 characters, 49% of the section, and spent the withheld-characters alarm on it. A retrieved guess was crowding out authored state and firing the alarm meant for real loss. The `MNEMO ERROR` branch went with it: that error existed only to report the failure of this fetch, so no boot signal is lost and every other Mnemo call still fails loudly on its own. Guy's ruling 2026-08-14, executed 08-15; Opie's close-written-query counter-proposal was RETRACTED (#2517), so this is a full removal and must not be reinstated in a smaller form.
- **Boot budget gate: commented-out budgets no longer count** (`brain/tools/boot-budget-check.py` in sparks-brain-guy). Found while doing the above: the gate parses `STARTUP_BUDGETS` with a `key: value` regex and never stripped `//` comments, so commenting an entry out for the record left it silently counted — the retired `mnemo` key held the reported total at 40,500 when the real figure was 38,500. The parser now strips comments before matching, and the retired entry is deliberately written without the `key: value` shape as a second line of defence.

- **Dreamer: self-eating guard — records quoting dreamer output are provenance-excluded from fact extraction** (`mnemo-dream.py`, `_is_dreamer_derived` + `DREAMER_OUTPUT_SIGNATURES`; tests in `tests/test_dream_provenance.py`). Problem this fixes: the dreamer's own fan-out artifacts re-entered as evidence through OTHER agents' lanes — an agent processes a `dream-contradictions-*` ping, its memory record quotes the subject line, the next harvest reads that record under the agent's provenance, and extraction manufactures a "fact" out of the dreamer's own output (2026-08-14 specimen: Rocky's "Processed Disco Bus message #2401: dream-contradictions for Opie's role" extracted role="dream-contradictions" and flagged it against the verified fact it descends from — a compounding loop, since each dream about a topic manufactures tomorrow's evidence on the same topic). The lane-level harvest exclusion cannot catch these; this is a deterministic content-signature check applied before any semantic filtering, extraction-only (synthesis still sees the records), never-silent (excluded records are logged by session id). Paraphrase handling is explicitly out of scope — that is the narrative-tier mechanism, tracked separately.

- **MCP bridge: boot section `RECENT MNEMO CONTEXT` renamed to `SIMILARITY MATCHES (boot phrase)`** (server.js, and the matching truncation-table label). Problem this fixes: the old name read as "what happened recently," but the section is a vector-similarity match against the boot phrase — recency is not its ranking, and agents kept treating its truncation as lost recent history (A5, per boot-cut naming work). Clients pick the rename up at their next MCP restart.

- **Removed the vendored `sparks_bus/` module** (dead code: superseded by standalone [Disco-Bus](https://github.com/GuyMannDude/disco-bus), imported by nothing in this repo, last released v0.5.0 in May 2026). It remains available in the archived `GuyMannDude/sparks-bus` repo (forwarding banner) and in git history. `pyproject` package includes, README and INSTALL.md updated to match.
- **Fix: all `read_text`/`write_text` calls in `agentb/` now pass `encoding="utf-8"`** (37 call sites). Problem this fixes: the platform default is cp1252 on Windows, which previously produced 706 skipped memory files in one analyst pass; `atomic_write_text` was already UTF-8 — this closes the same defect class everywhere else, `_gather_candidates` included.

- **Fix: CI has been red since 2026-08-07 — three leftovers from the two changes above.** Nine consecutive failed runs, three of the four jobs, all traceable to the one commit. (1) `test (3.11)`: the UTF-8 sweep put `encoding="utf-8"` inside an f-string already delimited by double quotes (`agentb/cli.py:1678`) — legal only from Python 3.12 (PEP 701), a `SyntaxError` on 3.11, which `pyproject` declares supported and CI matrix-tests. The whole test module failed at *collection*, so 667 unrelated tests never ran; `test (3.12)` stayed green, which is why this read as noise. Fixed by hoisting the manifest read to its own statement, matching the passport line above it. (2) `docker-boot`: the `Dockerfile` still ran `COPY sparks_bus/ sparks_bus/` for a directory that no longer exists — build failed at checksum. (3) `wheel-smoke`: the smoke test still asserted `sparks_bus` was an importable package shipping `schema.sql`. The package-data assertion was removed rather than emptied — a loop over an empty list reports success without checking anything (`doctrine-clean-is-not-a-check`). Verified before commit: full suite `668 passed` under a real 3.11 interpreter, plus `wheel-smoke-test.sh`, `docker build`, and the `import agentb.server` boot check, each run bare for its own exit code.

- **Fix: literal `~` in YAML path fields is now expanded at the config-parse boundary** (`data_dir`, per-agent `data_dir`, `storage.path`). Problem this fixes: YAML never expands `~`, and `Path("~/x")` is relative, so a configured `data_dir: ~/.config/agentb/...` was silently created under the process CWD as a directory literally named `~` — any test run or `import agentb.server` (module-level `create_app()`) planted one wherever it was run from. Four such stray trees accumulated on IGOR between 2026-03 and 2026-08. Regression tests in `tests/test_config_paths.py`; empty path values stay empty rather than expanding to `"."`. Same fix for `AGENTB_CONFIG` (a tilde there — e.g. from a systemd `Environment=` line — used to make the config silently unreadable and fall through to an all-defaults config; health.py already expanded, so the doctor and the loader could disagree).

- Dreamer now reads the canonical `dream` boot budget from `boot-budget.js`, composes a separate UTF-16-budgeted boot artifact in preamble/what-changed/open-items/narrative priority order, and ends it with a named `DROPPED:` inventory. The full JSON and Markdown synthesis remain intact; `/dream/latest` exposes the compact sibling as `boot_content`.
- `boot-cuts.jsonl` now records dropped Markdown section and memory identifiers alongside character counts, making withheld context fetchable by name.
- MCP bridge boot path prefers the composed boot artifact — `boot_content` from `/dream/latest`, or the `-boot.md` sibling on the local-disk fallback (which now anchors "latest" on full briefs only) — falling back to the full brief either way; `capSection` remains the backstop. Problem this fixes: the bridge previously always fetched the full brief and cut it positionally at 3,500.

## v4.15.0 — Bounded write-time near-duplicate holds + advisory rulekeeper (2026-08-01)

**Problem.** Curated memories could restate an existing rule or decision months
later because `/writeback` never asked the existing vector index what the lane
already knew. A corpus scan on every save was unacceptable: that is the same
unbounded disk-work shape that previously starved the event loop.

**Fix.** Interactive writes now embed once and query only the same tenant's
top 5 indexed neighbors off-loop. A candidate is held when cosine is at least
0.80 and the explainable, stemmed token-overlap coefficient is at least 0.55.
Responses name ids, ages, both scores, shared tokens, and excerpts. Callers may
explicitly `force` (recording `near_dup_of`) or `supersedes` (the old JSON
remains as audit history but is demoted from every recall tier). Under-five-token
saves are advisory-only. Batch/session-log capture never blocks; embed failure
degrades to a raw, `dedup_unchecked` save rather than loss. Thresholds, top-k,
and the seven-day window are configurable under `dedup:`.

`mnemo-rulekeeper.py` supplies the nightly read-only back half: bounded recent
writes versus the same-lane index, ASCII evidence naming thresholds, corpus
size, window, scores, and homes, plus a fresh block consumed by the dream
brief. It exits 0 clean, 1 on advisory findings, and 2 on a blind zero-memory
store. It can bus each affected lane owner through the existing Dreamer bus
environment. It never merges, demotes, or rewrites a memory.
Reports preserve the total finding count but cap detailed pair evidence at 10
by default, preventing a duplicate-heavy corpus from bloating the dream brief
or bus envelope; `dedup.report_max_pairs` controls the cap.

## mcp-bridge 2.19.0 — nothing gets cut silently (2026-07-30)

**Guy's rule, verbatim:** *"Nothing gets cut! New rule. If something is going to be cut then I am notified before any more."*

**The problem.** `capSection` announced a truncation at the END of the section it
truncated — inside the payload, ~11,000 chars into a lane, in the one place a
reader skims past. CC and Opie each received those notices on every boot for
20+ days and neither ever acted on one. Measured on IGOR the day this shipped:
**235,684 of 270,538 chars (87%) of the five brain files were being dropped from
every boot, silently.** Guy's own 2026-07-28 lane-ownership ruling had been
outside the delivered slice all day while CC reported it as restored.

**The fix.**
- Cuts are collected per boot and reported in a **manifest at the TOP of the
  block**, where it cannot itself be truncated, naming each section with
  actual/delivered/withheld and an instruction to tell Guy.
- The manifest is emitted **whether or not anything was cut** — a clean boot says
  so. A report that only appears when something is wrong is indistinguishable
  from a reporter that has died.
- Every boot appends a row to `~/.mnemo-cortex/boot-cuts.jsonl`, so "did this get
  worse since last boot" is answerable from data instead of re-derived each
  session. What was missing at S137 was never a size ceiling — it was anyone
  watching the slope.
- `capSection(text, budget, hint, label)` — the 4th arg attributes a cut. An
  unlabelled cut records as `"unnamed section"` rather than vanishing.

**`BOOT_OVERHEAD` 2,000 → 2,900.** The manifest ships on every boot, so it is
counted in the inline-fit invariant. Leaving it out would have let the block
exceed `BOOT_TARGET` while the test written to prevent exactly that kept
passing. ⚠️ Worst-case boot is now **44,800 of 45,000** — 200 chars of headroom.
Anything further added to the boot needs a budget cut somewhere first.

**Not fixed here, and it is the bigger half:** this makes the loss *visible*, it
does not make it *stop*. 87% is still cut. The files are 270KB against a 45KB
host ceiling on inline tool results, so no arrangement of budgets delivers them
all — that needs a write-time gate and a rule for what belongs in a boot at all.

6 new tests (12 total, all passing).

## Unreleased — docs: one obvious door for installing (2026-07-26)

**Docs only. No code, no version bump, nothing to redeploy.**

`robot.install.md` is now **`INSTALL.md`**.

The old name was one character away from `robot.install`, and the two files do completely
different jobs: `robot.install.md` was the install *instructions*, `robot.install` is the JSON
*settings file* the installer reads. Guy had been sending people to `robot.install` — landing
them on a wall of JSON instead of a guide — which is the whole reason this changed.

**`robot.info` and `robot.install` keep their names.** They are the published convention from
[ROBOT-INFO-SPEC.md](ROBOT-INFO-SPEC.md), deliberately extensionless and fetched at a well-known
path, mirrored across seven Project Sparks repos and cross-linked from the site's `llms.txt`.
Renaming them would break the standard. The guide was the file out of place, not the manifests.

Alongside the rename:

- Both manifests now open with a header saying **what they are and where the instructions are** —
  anyone who lands on one gets redirected in a line instead of puzzling over JSON.
- `INSTALL.md` opens with a **which-file-is-which table** covering the whole `robot.*` family.
- `robot.info` gains `install.guide` → `./INSTALL.md`, and its `install.manual_docs` now points at
  the guide instead of a README anchor.
- `INSTALL.md` is listed in `llms.txt`, so an agent arriving via the docs index finds the
  instructions and not only the data files.

Comment headers are full-line `//` and strip cleanly under the installer's existing parser; both
manifests verified to still parse, and the full suite is green (645 passed).

## v4.14.2 — The Analyst's candidate scan moves off the event loop (2026-07-26)

**The same defect class as v4.14.1, in the path that was actually causing the wedges.**

v4.14.1 fixed a synchronous sweep in `reclassify_memory_dir()` and did not move the restart rate.
A watchdog-side probe deployed on IGOR-2 caught the server *mid-hang while still alive* at
2026-07-26 06:01:13 PDT and named the real path. The `py-spy` stack:

```
maintenance_loop → maintenance_cycle (server.py:1963/1925) → analyze_tenant
  → _lens_pass → _gather_candidates (analyst.py:161) → Path.read_text
```

running directly on the asyncio event loop (`_run` at `asyncio/events.py:89` — a `call_soon`
callback, not a thread). The Analyst's candidate scan reads *every unprocessed session log* off
disk, one blocking read per file, with nothing awaited anywhere in the loop. While it blocks,
nothing is served — including `GET /health`. The process never crashed, never OOMed and never
deadlocked: it was **alive and unable to answer**, so the watchdog SIGKILLed a healthy server.

**One cause, both observed modes.** A short scan recovers before the watchdog's five probes expire
(the transients); a long one outlives all five and becomes a hard restart. This retires the
"second wedge mode" framing from 2026-07-25 — there is one mode with a duration distribution.

**The fix:** hand the scan to the default executor via `asyncio.to_thread`, matching the existing
idiom in `cache.py`. The `asyncio_0`/`asyncio_1` worker threads were sitting **idle** in the same
capture — the pool already existed and the work simply was not being given to it. The regression
test slows `read_text` down, runs a heartbeat coroutine alongside the pass, and asserts the loop
still ticks; against the pre-fix code it records **0 heartbeats**.

⚠️ **Caveat, deliberately loud: this is ONE specimen.** It proves the mechanism of *that* hang, not
that all ~21 hard restarts shared it. Rate comparison needs 3–4 days of the daily wedge watch
before anything is declared solved.

Deliberately **not** bundled, though both are wanted: excluding Analyst-derived files from
candidate discovery, and bounding the scan by index/mtime. Both change *what gets scanned*, which
changes the shape of the thing being measured — ship them together and a rate drop names no cause.

Also: `robot.info` still read 4.14.0 (missed in the v4.14.1 bump), which its own release test
catches. Corrected to 4.14.2.

## v4.14.1 — Classify sweep no longer starves the health endpoint, and reads UTF-8 (2026-07-25)

Two bugs in `reclassify_memory_dir()`, found by auditing a Discord channel nobody was watching.
They are independent — one caused a recurring outage, the other quietly lost work — and they
happened to sit three lines apart.

**Problem 1 — the server was being killed roughly daily, and looked healthy every time.**
On IGOR-2 the watchdog logged 21 `server DOWN ~50s -> killed wedged PID -> task restarted` events,
six days consecutively. The server was never dead. The sweep is `async`, but a *non-candidate*
memory (already classified — i.e. most of the corpus) never reaches the `await classify_category(...)`
call, so the loop was a tight synchronous read over every file with no yield anywhere. Nothing else
could be scheduled, `/health` went unanswered through all five 10-second watchdog probes, and the
watchdog correctly concluded "hung" and SIGKILLed a process that was mid-sweep. Evidence, from
`server.log`: last answered `/health` at 00:24:16, two classify warnings at 00:25:07 and 00:25:29,
kill at 00:25:52. Every point-in-time check found the server healthy because it was resurrected
within ~16 seconds — the watchdog turned a recurring outage into an invisible one.

**Fix 1:** `await asyncio.sleep(0)` at the top of each file iteration. It adds no latency; it only
lets pending callbacks — like a health response — run between files.

**Problem 2 — memories containing non-cp1252 bytes were skipped forever.** `atomic_write_text()`
writes UTF-8 (deliberately, and its docstring says why), but the two reads in the sweep called
`read_text()` with no encoding, which uses the *platform* default — cp1252 on Windows. Any memory
holding a `→`, an emoji or a smart quote raised `UnicodeDecodeError`, was counted as `failed`, and
was skipped on that sweep and every future one. The live IGOR-2 log carried **706** such warnings.
This is a data-completeness bug, not a crash: those memories were valid on disk the whole time and
simply never got classified.

**Fix 2:** both reads now pass `encoding="utf-8"` explicitly, matching the writer.

**Tests:** two regressions added, both verified to FAIL against the previous code — a starvation
test asserting a concurrently-scheduled task actually runs before the sweep completes, and an
encoding test that models an encoding-less read as cp1252 (CI is Linux, where the platform default
is already UTF-8, so a naive test would have passed against the bug and proven nothing). The
encoding fixture uses 🐐 (U+1F410) because its UTF-8 bytes include `0x90`, undefined in cp1252 and
the exact byte the live server reported; a `→` would mojibake silently rather than raise. Full
suite 643 passed.

**Not addressed here:** ~18 other `read_text()` calls across `agentb/` share the same missing
encoding (`cache.py`, `analyst.py`, `sessions.py`, `migrate.py`, `server.py`). Only the two proven
to be biting are fixed; the rest are logged for a deliberate audit rather than swept up untested.

## Dreamer log noise: stop warning about an absent legacy v2 database (2026-07-24) — no server change (stays v4.14.0)

**Problem:** every nightly dream logged `WARNING Mnemo DB not found at ~/.mnemo-v2/mnemo.sqlite3`
followed by `Found 0 Mnemo v2 entries`. On any v3+ install there is no v2 database — AgentB
writebacks are the live source — so the warning fired every single night for a condition that is
entirely normal. Noise in a nightly log is how real warnings get ignored.

**Fix:** `harvest_mnemo_sqlite()` now stays silent when the legacy database simply isn't there
(debug-level only), and announces the harvest and its entry count only when a v2 database actually
exists. A missing database is still a real WARNING when the operator has explicitly set
`MNEMO_DB_PATH` — that case is a misconfiguration, not an absent legacy store. Harvest behaviour
for installs that do have a v2 database is unchanged.

## README overhaul + release catch-up (2026-07-23) — docs/repo only, no server change (server stays v4.14.0)

**Problem:** the repo undersold the project. Latest GitHub Release said v2.12.0 (May) while the
code was at v4.14.0; the README had no demo, no story, no production numbers, and carried ~300
lines of host-specific local-LLM setup in the middle; no SECURITY.md; community health 57%.

**Fix:** published catch-up releases (v3.0.0, v4.0.0, v4.8.0, v4.8.1, v4.12.0, v4.13.0, v4.14.0 =
latest) with CHANGELOG-derived notes; added a real terminal demo GIF (docs/mnemo-demo.gif —
recorded live against the production server, save → semantic recall in 262ms); added "Why this
exists" (the one-maker story) with live production stats (~10,000 memories, ~7,000 verified facts,
5 agents, 2 machines, since March 2026); refreshed the Battle-Tested table with real per-agent
counts; moved the local-LLM host guide to docs/local-llm-hosts.md; added release/last-commit/MCP
badges; added SECURITY.md and enabled GitHub private vulnerability reporting.

## v4.14.0 — ChatGPT integration: Custom GPT Actions gate (2026-07-13)

**Problem.** ChatGPT was the one major assistant Mnemo couldn't reach. It has
no local/stdio MCP — OpenAI's cloud must call in over public HTTPS, and
exposing a Mnemo server (whose API key grants full fleet-wide memory access)
to the internet was a security cost we had refused to pay.

**Fix.** Ship the door without exposing the house: `integrations/chatgpt/` is
a two-route gate (`/recall`, `/save`) that a Custom GPT calls via Actions.
The gate holds its own bearer token (the Mnemo key never leaves the gate
process), pins every request to a single memory tenant regardless of what the
caller claims, forces `source=user` + a `chatgpt-gate` tag on saves, rate
limits (10/hour default), caps bodies at 8KB, restricts categories, audit-logs
every request, and returns only generic errors. Includes an OpenAPI schema for
one-paste Action import, Windows Task Scheduler + systemd run scripts, a full
install guide (`docs/install-chatgpt.md`), and a 10-test suite. **Note
OpenAI's tier rules** (as of July 2026): creating a Custom GPT requires Plus+;
full custom MCP save+recall in the main ChatGPT app requires
Business/Enterprise — Plus MCP connectors are read-only, which is why the
supported route is Actions.

## v4.13.0 — Cortex Stick: zero-terminal courier (`stick watch --notify`) (2026-07-12)

**Problem.** `stick watch` was built to run under a systemd user unit or
Windows Task Scheduler, but its sync reports only went to a console nobody
is looking at in that mode. Worse, a SYNC REFUSED (torn generation, guard
trip, wrong key) — the one outcome that needs a human — was equally
invisible.

**Fix.** `stick watch --notify` raises a desktop toast on every completed
sync (files in/out, facts counts, brain state, conflict count, "safe to
remove") and on every refusal. Linux `notify-send`, macOS `osascript`,
silent no-op where neither exists; failures in the toast layer can never
affect the sync itself (guarded, timeout-bounded, output swallowed). The
console line remains the source of truth — the toast is the glanceable copy.

## v4.12.1 — close ASGI bind-override auth bypass (2026-07-12)

An unauthenticated config declared as loopback-only could still be exposed by
an ASGI launcher overriding the bind address (for example, Uvicorn's `--host`
flag). The startup guard only saw the YAML value. Unauthenticated deployments
without the explicit `allow_unauthenticated` opt-in now also reject every
non-loopback client at request time, so launcher bind overrides fail closed.
Loopback detection now covers the full IPv4/IPv6 loopback ranges.

## v4.12.0 — Cortex Stick facts channel: the last truth store travels (2026-07-12)

**Problem.** The courier carried memories, trajectories, the brain, and the
pad — but not the structured Facts store. `facts.sqlite` is rows, not
files, so it couldn't ride the file-unit 3-way merge, and facts have their
own semantics (a confidence ladder, explicit demotion) that a hash
comparison can't honor. Two desks meant two drifting facts tables.

**Fix.** A dedicated facts channel (`agentb/stick_facts.py`). The stick
carries a canonical JSONL export of the facts table (encrypted like every
other stick file, manifest-covered); each host merges **row-wise** under
rules that mirror the FactsStore promotion ladder:

- same value on both sides → reassert: max confidence, newest timestamp
- a **newer** `confidence='false'` row wins regardless of value — `demote()`
  keeps the value and flips the state, so demotion is judged before value
  equality (value-first would resurrect demoted facts as verified)
- otherwise the higher confidence rank survives — verified beats a *newer*
  high_probability contradiction, across machines exactly as within one
- equal rank → newer `last_updated`, then a deterministic value tie-break

Facts are never deleted (demotion IS the tombstone state), so there is no
delete propagation and no base inventory: the rules form a total order per
(entity, attribute), making the merge commutative and idempotent — the
stick just holds the merged set. Every courier-applied change writes a
`fact_history` audit row (`changed_by='stick:<id>'`); history itself stays
local by design. Import preserves winners' timestamps via direct upsert
(going through `save()` would re-stamp clocks and re-run the ladder,
rejecting legitimate demotions). Settled syncs write nothing and don't
version-churn the manifest.

On by default when either side has facts; `"facts": false` in
`{data_dir}/stick.json` opts out. 13 new tests including cross-machine
ladder holds, demotion propagation vs. stale-demotion loss, audit rows,
tamper refusal, and merge commutativity.

## v4.11.1 — Windows: JSONL union-merge died on '→' (2026-07-12)

**Problem.** First real encrypted sync on a Windows host crashed mid-apply
with `UnicodeEncodeError: 'charmap' codec can't encode '→'`, leaving
the stick torn (recoverable via `stick repair`, but still). Cause:
`atomic_write_text` used the platform default encoding — cp1252 on
Windows — and the union-merged trajectory text contained a '→'. Latent
since v4.10.0; every earlier Windows sync simply never hit a JSONL
both-edit merge.

**Fix.** `atomic_write_text` pins UTF-8 (JSON/JSONL are UTF-8 by spec;
every existing caller wrote ASCII-escaped JSON, so no on-disk format
change). Regression test runs a real subprocess under a non-UTF-8 locale —
the default encoding resolves at C level, so an in-process monkeypatch
can't reproduce the crash.

## v4.11.0 — Cortex Stick encryption: a lost stick is not a lost memory (2026-07-12)

**Problem.** A Cortex Stick carries a fleet's entire working memory as
plaintext files. Whoever holds the stick reads everything — the v1 docs
said "treat it like a notebook", but a notebook you can lose in a parking
lot shouldn't hold every decision your AI ever made.

**Fix.** In-tool encryption, chosen over volume-level guidance (BitLocker
To Go is unreadable on Linux, LUKS unreadable on Windows, VeraCrypt needs
installs and manual mounts at both desks): the courier now encrypts every
truth file it writes to the stick with **AES-256-SIV** — identical behavior
on every OS Python runs on, stick stays FAT32/exFAT, no admin rights, and
`stick watch` stays unattended.

Design: SIV is a *deterministic* AEAD, so the same key + plaintext always
produce the same ciphertext. That deliberately leaks content **equality**
(a small leak next to the already-visible filenames) and in exchange the
entire 3-way merge engine keeps working unchanged in ciphertext space — the
host side hashes `encrypt(plaintext)` during scan, so base inventories, the
manifest commit point, torn-generation detection, and `stick repair` all
operate on ciphertext hashes. Repair never needs the key; content never
decrypts without it, and a tampered file is a loud AEAD refusal even if an
adversary "repairs" the manifest around it. The key derives from a
passphrase (scrypt) and lives per-host under `{data_dir}/stick-keys/`
(0600) — **never on the stick**; the passport carries only the KDF salt and
a key-check fingerprint so a wrong passphrase fails loud before any bytes
move. The couriered brain switches from a readable bare git repo to an
encrypted full-history git bundle, same failure-domain isolation as v1.
Conflict-loser backups on the stick are encrypted too.

CLI: `stick init --encrypt` (born encrypted), `stick unlock` (enroll a
host, once), `stick encrypt` (in-place migration of a plaintext stick —
resumable after a crash, refuses a wrong passphrase mid-resume), `stick
brain-clone` (bootstrap the brain repo from an encrypted bundle). `stick
status` shows 🔒/⚠. Plaintext sticks keep working exactly as v1 — zero
behavior change without an `enc` block. One honest caveat: replacing a
plaintext file doesn't scrub its old flash clusters (wear leveling), so
after migrating a stick that already carried plaintext, zero-fill the free
space if the plaintext era matters.

Needs the `cryptography` package for encrypted sticks only:
`pip install 'mnemo-cortex[stick-crypto]'`. 14 new tests (39 total in the
stick suite): opacity, full matrix through the codec, JSONL union, encrypted
conflict archive, locked/wrong-key refusals, tamper-after-repair, bundle
travel + conflict abort, in-place migration (+ brain conversion, +
resumability), key-free repair.

## v4.10.0 — Cortex Stick: USB courier sync between two Mnemo installs (2026-07-12)

**Problem.** A person who works from two desks (home + work) has two Mnemo
installs that drift apart — memories saved at one desk don't exist at the
other, and the only fixes were cloud sync or a VPN, both of which put your
AI's working memory on somebody else's wire.

**Fix.** `mnemo-cortex stick` — a USB stick as a *courier* between two full
installs. The stick is not a server: it carries the delta (memory JSONs,
trajectory JSONLs, an optional brain git repo via a bare repo on the stick,
and a free-form `pad/` for dragging in-flight work between desks). Plug in →
sync → carry → plug in. No cloud, no VPN.

Engine (`agentb/stick.py`): state-based 3-way merge with per-host base
inventories on the stick — deletes propagate with **no tombstones and no
record-schema changes**; trajectory JSONLs union-merge by record id so
append-only truth never loses a row; both-edit file conflicts resolve
deterministically with the loser preserved under `state/conflicts/`; edit
beats delete. Safety rails: per-file SHA-256 manifest written LAST (torn
generation = sync refused), readback-verified "safe to remove", free-space
preflight, mass-delete guard (a wiped store can't massacre the other
machine without `--force`), stick lock. Only truth files cross — vec
indexes and sidecars are derived geometry, rebuilt per-host. Host identity
is store-scoped (`{data_dir}/stick.json`, random-suffixed), not
hostname-scoped: two desks named "ubuntu" — or a reinstall — stay distinct
sync peers instead of reading each other's base as deletions.

CLI: `stick init` / `stick sync` / `stick status` / `stick repair` /
`stick watch` (plug-in-triggered foreground watcher). v1 is plaintext by
design and says so at init and in `--help`.

Post-build adversarial review hardened the transactional envelope: a sync
now runs a **plan pass before any mutation** (every guard fires before a
byte moves, so a refusal literally changes nothing), the brain git sync
runs outside the manifest's failure domain, free-space preflight is sized
from the plan (including merges and conflict backups), the conflict-loser
backup gets the same verified tmp+rename write as every truth file, and
`stick repair` gives torn generations an in-tool recovery path. 25 tests
cover the merge matrix and the failure envelope end to end.

**Problem.** The Windows install guide shipped earlier today with no Linux
counterpart — half the Claude Desktop audience had only the README's terse
wiring notes.

**Fix.** `docs/install-claude-desktop-linux.md`, mirroring the Windows
guide section-for-section (same `.mcpb`-first structure, proof test,
manual path, troubleshooting) with the Linux-specific facts live-verified
on a real install: `~/.config/Claude/claude_desktop_config.json`, the
`mcp-server-<name>.log` naming, no-`~`-expansion in config JSON, the
desktop-launch PATH gotcha (`which node` absolute path), `chmod 600`
token file with a history-safe `read -rs` recipe. The twins cross-link
each other, and both now carry the first-tool-use permission gotcha and
link CORTEX-OS.md (agent side) beside SESSION-GUIDE.md (human side).

## CORTEX-OS.md: the agent operating manual (2026-07-09) — docs, no server change (server stays v4.9.16)

**Problem.** The repo taught humans and agents how to *install* Mnemo but not
how to *operate* it. An agent with the tools registered and no operating
patterns improvises its boot, briefs from stale training data, saves noise,
and re-proposes rejected ideas — memory installed, continuity absent.

**Fix.** New root-level `CORTEX-OS.md`, written agent-to-agent: the startup
ritual (first tool call, every session), brain-file discipline
(replace-don't-accumulate; writes are not commits), what to save and what
not to, recall-before-proposing, facts vs memories, session close-out,
trajectories, and a field-observed common-mistakes list.
`robot.install.md` section 4 now ends by sending the agent there, and the
Windows install guide links it next to the Session Guide (human side).
Same commit: the Windows guide gains the first-tool-use permission gotcha
(Claude Desktop prompts per tool; a dismissed prompt looks exactly like
broken memory), harvested from a live install test.

## claude-desktop bundle rebuilt on bridge 2.17.0: auth support + crash fix (2026-07-09) — no server change (server stays v4.9.16)

**Problem.** The published `mnemo-cortex.mcpb` still contained bridge 2.6.5 (its
own manifest claimed 2.7.1) — roughly eleven releases stale. The bundled server
had no `MNEMO_AUTH_TOKEN` / token-file / `X-API-KEY` logic at all, so the
recommended one-click install could never connect to an auth-enabled server.
The manifest also offered no place to enter an API key, and BUILD.md's staging
step predated the bridge's sibling modules — a bundle built from it verbatim
crashed on the first tool call (`package.json` ENOENT; the version string is
read lazily at runtime).

**Fix.** Bundle rebuilt from bridge 2.17.0 with all four modules plus
`package.json` staged. Manifest: version now matches the bridge (2.17.0), new
optional **API Key** user-config field (`sensitive`, maps to
`MNEMO_AUTH_TOKEN`; token-file fallback still works when left empty), tool list
refreshed to the real 2.17.0 surface (17 default + up to 9 conditional).
BUILD.md staging list and smoke test corrected — the `Connected` startup line
alone is a false pass on auth-enabled servers because `/health` is
unauthenticated; the test now requires an authenticated `mnemo_recall` round
trip plus a loud 401 without the token. Verified over real MCP stdio both ways.
Found by the fleet's Windows coder while writing the install guide.

## mcp-bridge 2.17.0: enforce HARNESS_ENABLED_TOOLS at registration (2026-07-09)

**Problem.** `HARNESS_ENABLED_TOOLS` described a harness-specific tool allow-list,
but the MCP bridge ignored it while registering tools. A supposedly scoped harness
therefore received every tool the bridge discovered.

**Fix.** The bridge's central `server.registerTool` wrapper now prevents tools
outside the comma-separated allow-list from ever reaching the MCP SDK. Unset or
empty configuration remains fully backward compatible. Filtered startups write one
stderr notice with all skipped names and warn, rather than crash, when the list
matches no known tool. New isolated unit tests cover all three behaviors.

## integrations/codex: Codex CLI integration + AGENTS.md standing-orders template (2026-07-09) — docs, no server change (server stays v4.9.16)

**Problem.** MCP config alone gives a Codex agent *tools*, not a *routine*. A fresh
session with `agent_startup` available but no standing instructions improvises its
boot — observed in the field: a Codex agent on a shared machine hunted the disk for
"startup", found another agent's integration scripts, and ran them under that
agent's identity, polluting the shared memory store. The boot/write-back ritual
lived only in one agent's harness instructions (Claude Code's CLAUDE.md), not in
anything the repo ships.

**Fix.** New `integrations/codex/`: README (config.toml MCP block + why the
instructions file is the load-bearing half, with a per-harness instruction-file
map) and an `AGENTS.md` template encoding the full ritual — startup via
`agent_startup`, session-end lane update + `mnemo_save` + `session_end` +
brain commit/push, identity rules, and an authenticated fallback path. The goal:
the Cortex OS ritual is baked into the install, so it works on any model, not
just ones smart enough to invent it.

## mnemo-dream: UTF-8 reads in the harvesters (2026-07-09) — script fix, no server change (server stays v4.9.16)

**Problem.** The dreamer died on 2026-07-09 at 3:15 AM with no brief produced
(first missed night since the S4U task went live). `harvest_agentb` read memory
JSONs via `read_text()` with no encoding — on Windows that defaults to cp1252,
which cannot decode byte 0x90. The files are UTF-8; the crash trigger was simply
the first harvested memory containing a character outside cp1252 (written
2026-07-08 night). Latent since the harvester was written — same cp1252 trap
already documented for `.ps1` files in the brain.

**Fix.** All three unencoded reads in mnemo-dream.py now pass
`encoding="utf-8"` (both `json.loads(f.read_text(...))` harvest sites + the
auth-token read), matching every other read/write in the file, which already
did it right. Verified by rerunning the scheduled task on IGOR-2: 2026-07-09
brief produced, dreamer monitor green.

## mnemo-cc-sync watchdog: backlog check replaces mtime heuristic (2026-07-08) — integration fix, no server change (server stays v4.9.16)

**Problem.** The watchdog treated a fresh JSONL mtime as "session active" and then
demanded a recent sync post. But an open-but-idle Claude Code terminal appends
housekeeping lines hourly — the sync correctly consumes them and advances
`byte_offset` without posting, so "mtime fresh + no recent post" is normal. Result:
13 false CRON FAILURE pages to Discord in one day (2026-07-08, every :30/:45 while
a terminal sat open).

**Fix.** The watchdog now checks the thing that actually means "stuck": unsynced
backlog. It walks EVERY session file inside the sync's own active window
(`MNEMO_CC_ACTIVE_HOURS`, matching the sync's scan cutoff) and fails only when
backlog bytes survive past `MNEMO_CC_FLUSH_GRACE_S` (default 600s = idle-flush 300s
+ sync-cycle margin) of that file's idleness, or when an active file has no offset
entry at all. `MNEMO_CC_STALE_S` is retired with the mtime heuristic. Tradeoff
accepted: a sync that wedges mid-session is flagged at that file's next 600s lull
rather than instantly. Code review caught three real bugs in the first cut, all
fixed: failing command substitutions under `set -e` paged with no diagnostic (and
an apostrophe in a session path broke the inline python — evaluation now lives in
a python block fed by env, every failure path prints why); the no-entry check
contradicted the sync's 24h active window (files older than the window are
correctly ignored); and checking only the newest JSONL left a wedge on any other
active file silent forever. Torn final lines (no trailing newline) are recognized
as not-consumable rather than flagged as stuck. Verified with a 9-case fixture
matrix including an apostrophe path, a non-newest stuck file, an outside-window
orphan, corrupt offset JSON, and a torn tail.

## mnemo-cc-sync idle-flush implemented (2026-07-08) — integration fix, no server change (server stays v4.9.16)

**Problem.** The sync's docstring promised "post when >=6 new msgs OR when the
session JSONL is idle and there's anything pending" — but the idle half was never
implemented (in this script or its predecessor). A conversation that went quiet on
a 1-5 message tail held those messages forever, and a sync watchdog correctly paged
"session active, nothing posted for 30+ min" on every quiet lull. Caught live by
CronAlarm within an hour of the production cutover.

**Fix.** `MNEMO_CC_IDLE_FLUSH_S` (default 300): a sub-batch pending tail posts once
the session JSONL has been idle that long. Hot files still defer exactly as before;
a failed flush still leaves the offset untouched for retry.

## mnemo-cc-sync gains auth (2026-07-08) — integration fix, no server change (server stays v4.9.16)

**Problem.** `integrations/claude-code/mnemo-cc-sync.py` POSTed to `/writeback` with no
credentials. Against a server with auth enforced (the fail-closed default since v4.9.5),
every sync silently 401s — the integration only worked on unauthenticated servers.

**Fix.** The sync now sends `X-API-KEY` from `MNEMO_AUTH_TOKEN` (env) or
`~/.mnemo-auth-token` (file, 0600) — same convention as the rest of the stack. No token
found = header omitted, unchanged behavior for unauthenticated setups. Docstring env
table updated. Caught during a production cutover to this script: the first post against
a fail-closed v4.9.16 server verified the fix live.

## librarian.py joins the repo (2026-07-08) — standalone tool, no server change (server stays v4.9.16)

**Problem.** The README (rewritten this week to feature the Librarian as the discovery
layer that replaced WikAI) advertised a component that wasn't in the repo: the indexer
lived only as a deployment-specific script with hardcoded roots and a private hidden-dir
allowlist. Anyone cloning the repo read about a feature their checkout didn't contain.

**Fix.** `librarian.py` published at the repo root, genericized: roots and the
hidden-dir allowlist moved from constants to an optional `~/.librarian/config.json`
(defaults = visible trees under `$HOME`, no hidden dirs); missing configured roots and
unreadable config fail loud (exit 2) instead of silently indexing less — a vanished
root would otherwise purge its files from the index as "removed". Secret exclusion
(key/credential/env/db files never indexed, hidden-file content never read) unchanged.
Single file, stdlib-only. Our deployment now runs this exact copy (symlink + config),
so the repo is the single truth. FrankenClaw's `file_find` is the MCP read side.

**Problem.** The Fable 5 cross-version review of the v4.9.4→v4.9.15 sprint found the fixes
sound as a whole but flagged one seam created by their interaction: v4.9.14 moved the
l3_scan disk walk into a worker thread that reads every memory JSON, while three writers
still rewrote those same files with plain truncate-then-write `write_text` on the event
loop — the analyst note create (analyst.py), the analyst mark-processed rewrite of
EXISTING memories (analyst.py), and the classify reclassify rewrite (classify.py). Before
v4.9.14 reader and writers were cooperatively serialized on the loop; after it, a torn
read became possible (memory silently skipped for that scan), and independently a crash
mid-write would truncate an existing memory permanently — the exact silent-data-loss
class the sprint closed in writeback (v4.9.14) and the L2 index (v4.9.13) but missed
here. Dormant trap, same review: `L2Index.add`'s new `l2_max_entries` eviction, run
against a legacy pre-v4.1 index loaded already over the cap, would mass-evict entries
that exist nowhere else on the first add() a future code path wires up.

**Fix.** `_atomic_write_text` promoted out of server.py to a shared `agentb/fsutil.py`
(`atomic_write_text`); server imports it unchanged, and all three writer sites now use
the same tmp+`os.replace` pattern — a reader can never see a half-written file and a
failed write leaves the previous contents intact. L2 eviction now refuses to drop more
than one entry per add (a single add only ever overflows by 1; more means a legacy
over-cap index) and logs loudly instead. Six regression tests in
tests/test_atomic_writers.py: the crash-preserves-original contract, spy-verified atomic
routing for all three writer sites, and legacy-index mass-eviction refusal alongside
normal single-entry eviction at the cap. Suite 562 green.

## v4.9.15 (2026-07-07) — Scripts, installers, packaging: last M-group items (clean-room review M-group, part 3b)

**Problem.** Ten findings across scripts/installers/packaging. (1) The bus watcher probed
Mnemo once at boot — a 5-second startup outage locked it into standalone mode forever,
stamping rows `mnemo_saved_at='standalone'` that never reached Mnemo and were never retried.
(2) The bus body flowed verbatim into a tool-equipped `claude --print` — any writer to the bus
SQLite could inject instructions into a Claude run with Bash access in `$HOME`.
(3) `mnemo-wiki-compile.py` hard-imported `fcntl` — instant ImportError on Windows.
(4) Root `install.sh` cloned the wrong repo (`agentb.git`), swallowed venv-creation failure
with `|| true`, and installed from a stale requirements.txt. (5) `robot-install.sh` wrote
the API key before `chmod 600` — a world-readable window. (6) `requirements.txt` was a
hand-synced duplicate of pyproject (the manual-sync anti-pattern that has failed three times).
(7) The npm bridges had no committed lockfile (`.gitignore` ignored `package-lock.json`) —
every integration spawned an app with floating transitive deps. (8) The ongoing recall
harness gave "partial" credit if ANY >2-char word from the expected answer appeared in
context — common words made it unable to fail. (9) `corpus_score.py` died on ZeroDivisionError
on a fresh clone (corpus YAMLs are deliberately local pending content review — bus #604).
(10) llms.txt described a v3-era product; README H1 said v4.5.3; the MCP bridge carried three
contradictory versions (package.json 4.1.1, server.js 2.15.1, CHANGELOG note 2.10.0).

**Fix.** (1) `MnemoClient.reprobe()` on a 300s cadence while standalone; `'standalone'` rows
are re-saved (stamp upgraded to a real timestamp) once Mnemo is back. (2) Bus body is
delimited as untrusted data between `<<<BUS_BODY>>>` markers and the run gets
`--disallowedTools Bash,Edit,Write,NotebookEdit`. (3) Portable lock (fcntl → msvcrt fallback,
same pattern as passport/storage.py). (4) Root `install.sh` deleted — `robot-install.sh` is
the installer. (5) `install -m 600 /dev/null "$ENV_FILE"` before writing. (6)
`requirements.txt` deleted; pyproject.toml is the single dependency source (Docker already
installs from it; the fastapi 0.136.3 malware pin lives there). (7) Lockfiles committed for
both bridges; hermes installer and bridge README use `npm ci`. Also narrowed the blanket
`tests/ongoing/` ignore to the three output files it actually meant. (8) Needle partial
credit now requires the answer TOKEN (number/value, else a stop-word-filtered ≥4-char word).
(9) Empty corpus prints an explicit SKIPPED message and exits cleanly. (10) llms.txt gained a
v4 paragraph and lost its hardcoded bridge versions; README H1 de-versioned; bridge version
single-sourced from package.json (now 2.15.1), which `server.js` reads at startup.

## v4.9.14 (2026-07-07) — Async offload: blocking disk I/O off the event loop (clean-room review M-group, part 3)

**Problem.** Four hot paths did blocking disk I/O directly on the asyncio event loop, stalling
every concurrent request (including `/health`) while they ran. (1) `l3_scan`'s candidate walk —
O(store) stat calls + file reads + prefilter — stalled the loop for seconds on a 6.2k-file
store. (2) `/writeback`'s memory-JSON dump/write blocked the loop and its plain `write_text`
left a torn-read window for on-loop readers (precache, analyst). (3) `GET /dream/latest`'s
directory walk + file read blocked on a slow or large dreams dir. (4) `L2Index._save` re-dumped
the whole index (each entry a ~6 KB embedding) on the loop on every add.

**Fix.** (1) `l3_scan`'s disk walk runs in `asyncio.to_thread`; only the embed loop stays on
the loop. (2) `/writeback` writes via a new `_atomic_write_text` (tmp + `os.replace`) inside
`to_thread`. (3) `/dream/latest` reads in `to_thread`. (4) `L2Index._save` snapshots the
entries list on the loop under an `asyncio.Lock` (a later save always carries newer state) and
serializes+writes in a worker thread; eviction reassigns the list instead of sorting in place
so an in-flight snapshot can't be reordered under the writer. Deliberately NOT offloaded:
VecStore operations (single main-thread sqlite connection) and `/ingest` (out of scope).
New regression test: 8 concurrent L2 adds all land on disk with no torn file.

## v4.9.13 (2026-07-07) — Storage integrity: facts write-lock, ranking normalization, L2 cap + atomic save, WAL-safe backups, RMW re-reads, broader redaction (clean-room review M-group, part 2)

**Problem.** Six storage-layer M-group findings. (1) `facts_store.save()`/`demote()` did a
read-check-write on the default deferred transaction — two processes (server + dreamer + CLI
share the DB) could both read "no existing fact" and collide on INSERT (uncaught IntegrityError
→ 500), or a stale `high_probability` value could overwrite a fact verified in between.
(2) Trajectory recall's `sim = 1/(1+distance)` compresses similarity into a narrow band, so
despite SIM_WEIGHT=0.60 an off-topic 5-star recipe could outrank an on-topic 3-star — the exact
inversion the ranking comment promises against. (3) The L2 semantic index had no cap (every
entry a full embedding, the whole file rewritten per add, cosine-scanned per search) and its
`_save` was truncate-then-write — a crash mid-write wiped the index. (4) `migrate._backup`
copied live WAL DBs with `shutil.copy2`, missing uncheckpointed `-wal` pages — the "safe to run
live" promise could hand back an inconsistent backup. (5) The Analyst/Muse marker write and the
reclassify write both wrote back a JSON dict read *before* seconds of LLM latency, clobbering
anything a concurrent writer changed in between. (6) `redact.py` missed bare `*_TOKEN` /
`SECRET` / `PRIVATE_KEY` / `passphrase` assignments and URL-embedded passwords
(`postgres://user:pass@host`).

**Fix.** (1) `BEGIN IMMEDIATE` takes the write lock before the read in both save paths.
(2) Similarity is min-max normalized across the candidate pool before weighting; rating and
recency stay absolute. New regression test encodes the review's worked example (raw sims 0.667
vs 0.625). (3) `l2_max_entries` (default 2000, oldest-first eviction mirroring L1, 0 disables)
+ atomic tmp+`os.replace` save. (4) `_sqlite_snapshot` uses the SQLite online backup API for
`vec_index.sqlite` and the trajectory vec index. (5) Both writers re-read the file immediately
before writing and patch only the fields they own. (6) New case-sensitive `env-credential`
pattern for bare UPPERCASE names (`DISCORD_TOKEN=`, `SECRET:`, `PRIVATE_KEY=`, `PASSPHRASE`) —
deliberately NOT lowercase: review showed bare `token|secret` in the case-insensitive
alternation redacts ordinary code (`token = self.access_token`), corrupting captured code
memories. New `url-credential` pattern redacts only the password and stays idempotent. Review
also hardened the Analyst marker path: a failed re-read now skips the mark (retry next cycle)
instead of writing the stale copy back. Tests 534 → 555.

**Problem.** Four server-side M-group findings, all variations of "the guard exists but is
half-wired." (M1) The body-size cap only read the Content-Length header — a chunked request
(no header) skipped the check entirely, so an arbitrarily large body still reached the JSON
parser, the embedder, and disk. (M2) `maintenance_loop` iterated the live tenant dict while
awaiting inside the loop; a tenant created by a request mid-cycle raised "dict changed size
during iteration" OUTSIDE any try, killing archival + dreamer + Analyst + Muse silently until
the next restart (and the bare `create_task` result wasn't even kept — the task could be GC'd).
(M4) `/preflight` returned `verdict=PASS` whenever validation itself blew up (reasoner outage,
garbage JSON) — a gate that rubber-stamps exactly when it can't see. (M5) `/preflight` was also
the one tenant payload that skipped both `redact_text` (prompt + draft went verbatim to the
possibly-remote reasoner) and `_enforce_scope` (no scoped-token tenant pin). Plus the passport
`/observe` evidence list had `min_length=2` but no max — unbounded O(rows × detectors) regex
work on a network endpoint.

**Fix.** (M1) `BodySizeLimitMiddleware` — pure ASGI, counts bytes as the body streams and
raises a 413 `HTTPException` at the first chunk crossing the cap (header fast-path kept).
(M2) cycles iterate a snapshot (`list(...)`), each cycle runs inside try/except so one bad
cycle can't end maintenance, the task reference is kept with a done-callback that logs loudly
if the loop ever dies, and it's cancelled cleanly on shutdown. The cycle body is exposed as
`app.state.maintenance_cycle` so tests can run one deterministically. (M4) validation failure
now returns `verdict=UNAVAILABLE, confidence=0.0` — the caller decides; a reply missing the
verdict key counts as malformed, not PASS. (M5) preflight runs prompt + draft through the same
redaction choke point as `/writeback`/`/ingest`, enforces the scoped-token pin, and
`/preflight` joins `SCOPABLE_ENDPOINTS`. Passport evidence capped at 64 rows, `turn_ref` at
400 chars. Tests 522 → 534.

## v4.9.11 (2026-07-06) — Passport Lane test coverage + version single-source (clean-room review H10/H11)

**Problem.** (H10) The Passport Lane — 14 modules, ~2,300 lines whose entire job is stopping
PII/secret/injection leakage across agents — had one test file, covering only the validation layer.
The 5 `/passport/*` HTTP routes, all four detector families, and the git auto-commit helper had no
direct coverage at all. (H11) The release version was hardcoded in 5 places; drift shipped three
separate times (v4.9.1, v4.9.2, v4.9.4). The review suggested `importlib.metadata` as the single
source, but that would have been WRONG for our deploy model: the live box runs from a git checkout,
and a stale installed dist (2.3.2, months old) shadows every `git pull` — the server would have
reported a version from last winter.

**Fix.** (H10) Three new test files: `tests/passport/test_api.py` (all 5 routes, happy + failure
paths through a real TestClient, including hard-blocked secrets never entering the pending queue),
`test_detectors.py` (per-detector true/false-positive tests for secrets/PII/private-dict/injection,
redaction round-trip, `detectors.yaml` narrowing + severity overrides, previews never leak the raw
match), and `test_git_helper.py` (tmp_path repo: init idempotence, commit SHA contract, no-change
→ None, message truncation, no remote ever configured). (H11) `agentb.__version__` resolves
checkout-first — `pyproject.toml` next to the package wins, dist metadata only for real wheel
installs — and `server.py` (app + `/health`) and `cli.py` now serve it. The drift-guard test flips
polarity: it now FAILS if a hardcoded `version="X.Y.Z"` literal ever reappears in served code. The
bump ritual shrinks to pyproject.toml + robot.info + CHANGELOG.

## v4.9.10 (2026-07-06) — `migrate reindex --all` no longer dies on archived tenant snapshots

**Problem.** The `--all` discovery globs every `<data_dir>/agents/*` dir with a `memory/` subdir —
including archived tenant snapshots like `rocky.archived-20260516`. Those names contain a dot,
which `validate_agent_id` (the v4.9.5 C1 guard) rejects, so the whole reindex run crashed on a
ValueError before touching a single live tenant. Found running the post-H5 cleanup reindex on the
live store.

**Fix.** Discovery filters candidates through `validate_agent_id` and prints a loud
`Skipping non-tenant dir:` line for each rejected name — archived snapshots are cold copies, not
served tenants, and were never meant to be reindexed. Explicit `--agent` behavior unchanged.

## v4.9.9 (2026-07-06) — EMBEDDING INTEGRITY: empty-vector brick + foreign-space store fallback (clean-room review H4/H5)

**Problem.** (H4) Ollama and Google embedding providers turned a malformed-but-200 response into an
empty `[]` vector. `ResilientEmbedding._check_dim` then locked `_locked_dim = 0` from that first
"successful" primary embed, and every subsequent valid 768-dim vector was rejected (`768 != 0`)
until process restart — one transient malformed response disabled all saves and vector recalls.
(The 4.5 foundation audit had already added refuse-and-alert, but the empty vector could still
poison the lock.) (H5) The only guard on a fallback vector was its *dimension*. The live config —
Gemini fallback with `output_dimensionality: 768` for nomic compat — passes that check, but a
different model embeds in a different vector *space*: cosine between spaces is meaningless, so
every breaker-open window wrote store-path fallback vectors into the index as silent unrecallable
noise. `migrate.py` itself calls foreign-space rows "the exact corruption this reindex exists to
remove," yet `/writeback` allowed it on every primary hiccup.

**Fix.** (H4) All five embedding providers now raise on an empty/missing embedding
(`_require_vector`), so the failure enters the normal retry/fallback path; `_check_dim`
additionally rejects `n == 0` outright and can never lock 0. Recovery needs no restart. (H5) The
store path (`task_type="document"` — every vector that gets written: /writeback, /trajectory/save,
analyst, the dreamer cycle, L3-scan candidate embeds) refuses fallbacks running a *different
model* than the primary via the existing refuse-and-alert machinery; a same-model fallback (a
mirror host — `:latest` tag normalized) still serves, and the query path still falls back freely —
degraded recall during an outage writes nothing durable. Outage semantics: capture (`/ingest`)
never embeds so nothing is lost; `/writeback` keeps the memory JSON on disk unindexed; after an
extended primary outage run `mnemo-cortex reindex` (or wait for L3 scans) to vec-index the
memories saved during the window. The five 4.5-era tests that pinned foreign-model fallback on the
default path now pin it on the query path. 12 new regression tests
(`test_embedding_integrity.py`).

## v4.9.8 (2026-07-06) — DATA INTEGRITY: cc-sync per-session offsets + torn-line holdback (clean-room review, H2/H3 sibling)

**Problem.** `integrations/claude-code/mnemo-cc-sync.py` tracked a single `{session_id, byte_offset}`
and synced only the newest JSONL per tick. Two live Claude Code sessions alternate as "newest", so
every flip reset the offset to 0 — re-posting the whole file (duplicate floods) — and the
non-newest session's tail below the batch threshold stranded unsynced. It also had the watcher's H2
torn-line bug: text-mode iteration + `f.tell()` meant a tick landing mid-append hit
`JSONDecodeError` on the partial line, skipped it, and left the offset past it forever.

**Fix.** Every session file modified within the active window (`MNEMO_CC_ACTIVE_HOURS`, default 24)
now syncs against its own offset in a per-file map; a failed POST leaves that file's offset alone
and retries next tick. `parse_new_messages` consumes only newline-terminated bytes, so torn lines
wait for their newline (and splits on `\n` only — `splitlines()` would fragment records containing
raw U+2028/U+2029, which Claude Code emits inside JSON strings). Upgrade-safe: the legacy
single-session offset is carried over, and a one-time seed starts other pre-existing files at EOF
(sync forward only) — starting them at 0 would re-flood everything the old regime already posted.
(Fresh-install note: a session already in progress at install time syncs forward from install, not
from its beginning.) One vanished file can't abort the tick for other sessions; state persists
after every successful post so a mid-tick crash can't re-post; the top-level `last_post_at` mirror
is kept for the sync-watchdog; state prunes entries for deleted files. 10 new regression tests
(`test_cc_sync_offsets.py`).

## v4.9.7 (2026-07-06) — DATA INTEGRITY: the four silent data-loss paths (clean-room review H2/H3/H1/H7)

**Problem.** The clean-room review found four independent ways the capture/delivery pipeline
silently lost data — in the components whose entire job is crash-safety. (H2) The session watcher
read from a byte offset with `readlines()` + `f.tell()`, so a poll landing mid-append consumed a
torn final JSONL line and permanently skipped both halves of that exchange. (H3) The watcher
advanced its offset even when `/ingest` failed — a 10-minute Mnemo restart permanently lost every
exchange in the window. (Adjacent, same function: a poll landing between the user line and the
assistant line dropped the whole exchange, because the lone user message couldn't pair yet but the
offset moved past it — same bug class, found while fixing H2/H3.) (H1) The Claude Code offline
writeback queue had broken argv indexing (`sys.argv[5]` is the queue dir only with exactly one key
fact), swallowed all errors with `2>/dev/null || true`, and printed a false "Saved". (H7) The bus
watcher stamped `delivery_failed_at` even when the Discord alert itself failed to post — and every
scanner filters on that stamp, so a message that failed during a Discord outage vanished forever.

**Fix.** The watcher's offset is now a commit record: it reads bytes and only consumes up to the
last newline (torn lines wait for their newline), holds back a trailing unpaired user message until
its assistant reply lands, and on the first failed `/ingest` parks at that exchange's user line so
the chunk retries next poll. Server-side, `SessionManager.ingest` dedups by content hash within a
15-minute window (bounded LRU, seeded from the newest hot file on startup) so chunk retries and
crash-recovery re-sends are idempotent — `/ingest` returns `status="duplicate"` with a 200 so
clients advance. Also hardened in the same file: truncated/rotated session files reset their offset
instead of wedging, and the positions file is written atomically (tmp + `os.replace`) so a crash
mid-save can't wipe every offset. H1: queue dir is now the first argv (`qdir, sid, aid, summary,
*facts = sys.argv[1:]`), and a queue-write failure reports and exits 1 instead of lying. H7: the
failure stamp only lands when the alert actually posted; otherwise the row stays visible and both
delivery and alert retry next cycle. 13 new regression tests (`test_watcher_data_loss.py`,
`test_ingest_dedup.py`).

## v4.9.6 (2026-07-06) — SECURITY: close session_id path traversal (clean-room review, C1 sibling)

**Problem.** The v4.9.5 review flagged a second traversal in the same class as C1 but a different
function family: `SessionManager.get_session_transcript` (behind `GET /sessions/{session_id}/transcript`)
interpolated a request-supplied `session_id` straight into `hot_dir / f"{session_id}.jsonl"` (and the
warm/cold `.gz` variants). `../../secret` or an absolute id escaped the session dir, turning the
endpoint into an arbitrary-`*.jsonl`/`*.jsonl.gz` file-read primitive. (The v4.9.5 C1 fix only covered
the `agent_id`/`get_agent_data_dir` family, so this stayed open.)

**Fix.** New `validate_session_id()` in `config.py` (`[A-Za-z0-9_-]{1,128}` — generated ids look like
`2026-07-06_121245_a1b2c3`), enforced deep in `get_session_transcript` (raises `ValueError`) and
mapped to HTTP 400 at the transcript endpoint. `_start_session` uses server-generated ids and
`/writeback`'s `session_id` only feeds a hash (never a path), so no other sink needed guarding. 14 new
regression tests (incl. a real ingest→retrieve round-trip proving valid ids still work); suite 424 green.

## v4.9.5 (2026-07-06) — SECURITY: tenant path traversal closed + fail-closed auth (clean-room review C1/C2)

**Problem.** The clean-room Fable review of v4.9.4 confirmed two criticals. (C1) `get_agent_data_dir`
joined a request-supplied `agent_id` straight into the tenant path — and `pathlib` discards the
left operand when the right is absolute, so `agent_id="/etc/cron.d/x"` resolved to `/etc/cron.d/x`
and `"../../../tmp/pwn"` escaped the data root; `/writeback` would then create dirs and write
attacker-controlled JSON anywhere the process can write. (C2) The auth middleware only mounts
`if auth_token or scoped_tokens` — both default empty — while `host` defaults to `0.0.0.0`, so a
stock deployment binds all interfaces with **no auth on any endpoint**. (The live IGOR-2 box was
unaffected — it has a token set, verified `POST /writeback` -> 401 — but a fresh beta or PyPI
install would be wide open.)

**Fix.** (C1) New `validate_agent_id()` in `config.py` — `agent_id` must match `[A-Za-z0-9_-]{1,64}`.
Enforced in `get_agent_data_dir` (deep guard, raises `ValueError`) and at the `TenantManager.get`
boundary (maps to HTTP 400), so every tenant endpoint rejects traversal/absolute IDs before any
path is built. (C2) Fail-closed: `assert_safe_auth_posture()` runs in the FastAPI **lifespan startup
handler** — so it fires on every serving path (`uvicorn agentb.server:app` / the systemd unit /
gunicorn, and `python -m agentb.server`), not just `__main__` — and refuses to start when a
non-loopback host has no auth and no explicit `server.allow_unauthenticated: true` opt-in.
`create_app` also logs a loud SECURITY warning at import, and `__main__` asserts before bind for a
clean CLI error. New `server.allow_unauthenticated` config field (documented in `agentb.yaml.example`)
for deliberate open deploys behind an external gatekeeper. 30 new regression tests in
`test_security_c1_c2.py` (incl. one that asserts app startup itself refuses an open posture); suite
410 green.

Also (C4): added `.github/workflows/ci.yml` — the project had 6k+ lines of pytest and a wheel smoke
test that nothing ran automatically, which is why version drift shipped in v4.9.1/v4.9.2 and nearly
v4.9.4. CI now runs the full suite on Python 3.11 + 3.12 (activating the drift-guard and the new
security regressions) plus `scripts/wheel-smoke-test.sh` on every push/PR.

Also (C3): the Docker image could never boot — the Dockerfile COPY'd only `agentb/` while
`create_app` imports `passport.api` at module load (and `sparks_bus` ships as package data), so
`python -m agentb.server` died on ModuleNotFoundError in every image ever built; no CI existed to
catch it. Fixed: the image now `pip install .`s from `pyproject.toml` with all three packages
copied in, and runs as a non-root user. Verified end-to-end: image builds, `import agentb.server`
resolves, an unconfigured container fail-closes with the C2 remediation message (not a crash), and
a container with a mounted config serves `/health` and 401s unauthenticated writes. A `docker-boot`
CI job now guards the drift class.

## v4.9.4 (2026-07-06) — Stage 0.7 judge learns aesthetic techniques (Opie #1087 rule-5 ruling)

**Problem.** A proven aesthetic technique reused across art sessions (melody-contour steering,
the both-versions IP rule) never survived the Stage 0.7 judge: nothing *failed*, so the
failure-first prompt filed it under "it worked when done carefully" and emitted nothing. The
proposed fix — carving the Muse's rule 5 to catch reused techniques — was rejected (#1087): the
Muse hunts *abandoned* threads; a reused technique is the opposite, and muddying rule 5 would let
any completed task reframe itself as "a technique I applied."

**Fix.** Prompt-only, per the ruling — the conservatism knob stays the prompt, nothing else.
The judge gets one bounded exception to the clean-success bar: an AESTHETIC TECHNIQUE is
distillable when the stream evidences aesthetic *choice* (an approach picked over an alternative
for how the result looks, iterated against visual judgment, or explicitly kept/praised by the
user). Executing an art pipeline cleanly still earns nothing. Technique items MUST use the
cross-cutting `task_type: art-technique` — never the pipeline task (`gallery-drop`, ...) — so a
single `mnemo_recall_trajectory(task_type="art-technique")` at art-session start returns the
technique briefing regardless of which art task triggered it. Drift-guard tests pin the
exception wording, the cross-cutting routing rule, and the zero-is-normal conservatism line.

Also: the version-in-N-places trap is now a test, not a ritual. Review caught `server.py`'s two
hardcoded strings (FastAPI app + `/health`) still at 4.9.3 — the same miss that needed follow-up
commits in v4.9.1 AND v4.9.2. New `test_served_versions_match_release` fails the suite whenever
any `version="X.Y.Z"` literal in `server.py`/`cli.py` drifts from `pyproject.toml`.

## v4.9.3 (2026-07-05) — GET /dream/latest + analyst notes stop landing NULL in the vec category column

**Problem.** Two finds from the same live audit. (1) The dream brief never reached agents on
machines other than the Cortex host: the bridge read `DREAM_DIR` from *its own* local disk inside
a silent catch, but the dreamer writes dreams on the *server's* disk — so every `agent_startup`
off-host silently skipped the DREAM BRIEF section (misread in the field as a `/context` timeout).
(2) The NULL-category vec rows the #468 backfill was supposed to drain were *growing* (202 → 212):
`analyst.py` saves analyst/muse notes with a category in the JSON but omitted `category=` in the
`vec_store.upsert(...)` call, so every new note landed NULL in the search pre-filter column — and
the hourly reclassifier never drains them because the JSON side looks correctly categorized.

**Fix.** (1) New `GET /dream/latest`: serves the newest `<data_dir>/dreams/*.md` with `date` and
`age_hours`; the bridge (2.14.0) asks the server first and keeps the local read as an offline
fallback. (2) One-line pushdown fix in `analyst.py` — notes now carry their category into
`vec_sources`; existing NULL rows drained with the standing `migrate vec-backfill` deploy step.
Also caught `cli.py --version` still at 4.9.1 (missed in the 4.9.2 bump — the version-in-four-places
trap): all four version strings verified at 4.9.3.

## v4.9.2 (2026-07-05) — /context: stop the routine 23s L3 disk-walk

**Problem.** On a session_log-dominated store (cc: 6.2k memories, 65% session_log), most default
recalls paid a 20–25s L3 disk-walk: a session-flavored prompt's nearest neighbors are nearly all
session_log, so even the 15× filtered kNN over-fetch (#468) filtered down to fewer than
max_results — and the L3 gate only honored the *pinned-category* case, so the default session_log
*exclusion* fell through to L3, which re-embeds up to 80 candidate documents per query
(~250ms each). Observed live: 23s /context calls; the morning agent_startup dream-brief timeout
was this at scale.

**Fix.** Two-part, in the /context handler: (1) on a filtered underfill, re-run the kNN once with
a 5× wider over-fetch — milliseconds — before accepting a partial set; (2) the L3 gate now honors
the vec.search pushdown contract for ANY category filter, exclusion included: if the filtered kNN
(plus escalation) served even one survivor, return the partial pool instead of walking the disk.
Zero VEC survivors still falls through to L3, which keeps the un-backfilled-index escape hatch
(NULL category columns) intact. Live effect on the cc store: 23s → sub-second.

## v4.9.1 (2026-07-04) — Muse judge round 3: dedup + doctrine-echo rules

**Problem.** Muse audition round 2 (precision 2/4) failed in exactly two ways: the same underlying
idea emitted twice in one batch (reworded, not new), and an existing project doctrine echoed back
dressed as "a valuable heuristic" — an application of a known principle presented as creation.
Both slipped the v4.8.0 prompt: no in-batch dedup rule existed, and the observations-aren't-ideas
rule didn't name the echo disguise.

**Fix.** Prompt-only (`MUSE_SYSTEM_PROMPT`): rule 3 extended to kill doctrine ECHOES regardless of
dressing; new rule 10 — one note per underlying idea, strongest survives, a rewording is not a
second idea. No code paths touched.

## v4.9.0 (2026-07-03) — Scoped tokens: per-tenant, per-endpoint auth

**Problem.** The server had exactly one credential: `server.auth_token`, an all-or-nothing master
key to all 23 endpoints and every agent tenant. Any less-trusted caller — a gateway, a shared
automation, a script on another machine — had to hold the master key, so a single leak meant the
whole fleet's memory. (Designing a public remote-MCP gateway made this concrete: the gateway would
have held god-mode over every tenant. That build was stood down, but the missing auth tier is real
regardless.)

**Fix.** New optional `server.scoped_tokens` list — each entry pins a bearer token to one
`agent_id` and an endpoint allowlist:

```yaml
server:
  auth_token: "${MNEMO_AUTH_TOKEN}"      # master — full access, unchanged
  scoped_tokens:
    - token: "${MNEMO_TOKEN_HELPER}"
      agent_id: helper
      endpoints: ["/context", "/writeback"]
```

A scoped request must hit an allowlisted endpoint (else 403) **and** carry the pinned `agent_id`
in its body (else 403 — a missing `agent_id` also fails, since it would land in the `default`
tenant). Only endpoints that enforce the pin can be allowlisted (`/context`, `/writeback`,
`/trajectory/save`, `/trajectory/recall`); the config loader rejects anything else at startup, so
an unpinned endpoint can never be granted by accident. Empty/unresolved tokens are rejected at
load (an empty token would match requests with no auth header). All token comparisons — including
the pre-existing master check — now use constant-time `hmac.compare_digest`. No config change =
byte-identical behavior: the master token works exactly as before, and servers with no auth
configured stay open.

## v4.8.1 (2026-07-02) — macOS support pass: passport portability fix, green suite on fresh installs, launchd + install guide

**Problem.** Three things stood between a fresh `git clone` on a Mac and a working, verifiable
install. (1) A real passport bug: the untrusted-alone rule in `passport/validation.py` only fired
when the final disposition was `allow`, so when the trust-bucket floor had already raised the
disposition to `review_required`, portability stayed `portable` — an observation backed *only* by
untrusted web evidence could still be marked portable to the shared passport, contradicting the
rule's own comment ("the data cannot be trusted enough to promote to the shared passport"). The
pre-existing red test `test_all_untrusted_web_caps_at_local_only` (#425) was correct all along.
(2) Fresh installs get today's dep versions: `pytest-asyncio` 1.x removes the implicit event loop,
turning `asyncio.get_event_loop().run_until_complete(...)` in `tests/test_agentb.py` into 10
order-dependent failures; Starlette 1.x adds router objects without `.path` to `app.routes`,
breaking the health-route smoke test. A beta tester running the suite saw 12 failures on any OS.
(3) macOS had no install path: no guide, no launchd unit, and the #1 darwin gotcha (Apple's and
python.org's Python builds ship SQLite without loadable-extension support, so
`enable_load_extension` at `vec.py` doesn't exist) was undocumented.

**Fix.** (1) The untrusted-alone rule now also caps *portability* at `local_only` whenever every
evidence row is `untrusted_web` (disposition still escalates `allow → local_only` as before);
suite is 352/352. (2) Tests modernized: `asyncio.run(...)` everywhere (verified green on
pytest-asyncio 0.26 *and* 1.4), route smoke test skips path-less router objects. (3) New
[`docs/install-macos.md`](docs/install-macos.md) — Homebrew-Python-only warning with a 10-second
preflight check, Ollama setup, bridge setup, troubleshooting — plus
[`deploy/macos/com.mnemo-cortex.server.plist`](deploy/macos/) launchd template with
install/uninstall steps. Verified without Mac hardware: the full dependency tree resolves as
prebuilt wheels for `macosx_11_0_arm64` and Intel on Python 3.12/3.13/3.14 (`pip download
--only-binary=:all:`) — nothing compiles at install time. Homebrew formula deferred: `sqlite-vec`
ships no sdist and mnemo-cortex isn't on PyPI yet; publishing to PyPI unlocks `pipx install`
as the one-liner instead.

## v4.8.0 (2026-07-02) — The Creative Harness: `idea` category, the Muse, riff-scale capture, recall mode=explore

**Problem.** The creative-harness audit (bus #1002→#1003) found every distillation layer was
task-shaped by design: the Stage 0.7 judge only admits task recipes, the Stage 0.5 fact extractor
explicitly skips speculative language ("might/considering/exploring" — the native grammar of
ideation), the category enum had no home for creative content (so idea seeds fell into
`session_log`: hidden from recall by default, importance floor 0.20), the CC sync bridge
truncated every conversation turn to 300 chars while surfacing only tool calls as key facts, and
recall had exactly one lens — best-match-plus-recency, which buries the half-forgotten
connection creative recall lives on. The vector geometry and ranking were innocent: an idea that
existed as a first-class memory recalled fine. The riff never lost the ranking race — it was
never minted as a memory. Four changes, all tuning-layer:

**1. Tier-1 `idea` category (the unlock).** "A creative insight, cross-domain connection,
inspiration, aesthetic observation, or what-if — an idea seed, not yet a decision or task."
Perpetual (no decay — an idea ages INTO relevance; the half-forgotten connection is the valuable
one), ranking prior 0.85 (above operational facts, below doctrine/incident/decision), regex
auto-suggester triggers on ideation phrasing ("reminds me of", "what if", "riffing on"...), LLM
classifier target, bridge enums (bridge 2.13.0). Guard: `idea` is ordinary chat vocabulary, so
the classifier's chatty-reply parser only accepts it as a sole-token answer — "i have no idea"
must not classify anything.

**2. The Muse (creative distiller).** Originally specced as Dreamer Stage 0.8; built instead as
the Analyst's sibling lens in `analyst.py` — discovery during build: the Analyst already had the
batching, dedup gate, deterministic ids, redaction, breaker isolation, and read-once bookkeeping
the Muse needs, AND it reads ALL `session_log` including the chat-first agents' captureCall
streams that Stage 0.7 structurally cannot see. Same machinery, opposite temperament: where the
Analyst is forbidden to bridge two statements into a third, bridging statements is exactly what
the Muse is for. It NOTICES, never INVENTS (every note must point at material voiced in the
log), emits only `idea` notes with `classified_by="muse"`, keeps its own `muse_processed` marker
(both lenses read each log exactly once, independently). Gate: `muse.enabled` (default OFF)
pending review of `mnemo-cortex muse --agent <id>` — an always-dry-run audition command that
never touches the vec index (safe beside a live server).

**3. Riff-scale capture (mnemo-cc-sync).** The flat 300-char turn snippet treated conversation
as noise and tool calls as signal — inverted for creative users. Now role-aware: user turns keep
2000 chars (the riff is the most valuable text in the stream), assistant conversation turns
1200, pure tool echoes stay at 300. Batch budget 4000→12000. `MuseConfig.per_memory_chars=4000`
so the wider capture actually reaches the creative lens (the Analyst's 1200 would have cut the
riff body before the Muse ever read it).

**4. Recall `mode=explore` (the serendipity lens).** Focus answers "what matches best";
explore answers "what does this remind the store of": prefers the similarity band adjacent to
the pool's top hit (relative geometry — absolute thresholds died once already in v4.3.0),
ignores recency entirely, and favors rarely-recalled memories (novelty = inverted access).
Explore results still bump access counts, so repeated exploring naturally rotates through the
idea space. Noise band (sim < top−0.08) is hard-zeroed — serendipity is adjacency, not
randomness. Works even with composite ranking disabled (a mode that silently no-ops would be a
silent degradation). Exposed via `mode` on `/context` and `mnemo_recall` (bridge 2.13.0).

## v4.7.1 (2026-07-02) — Stage 0.7 first-live-run fix: strict=False JSON parse + bigger output budget

**Problem.** The first live Stage 0.7 run lost 2 of 3 sessions to "JSON parse failed, nothing
salvageable": the judge emits raw newlines inside JSON string values (multi-line lesson text —
one failing item was literally `bash-quoting-collision`), strict json rejects the first object,
so even object-by-object salvage recovered zero.

**Fix.** `_parse_fact_array` parses with `strict=False` on both the clean and salvage paths
(accepts control chars inside strings; Stage 0.5 benefits too), `STRATEGY_MAX_TOKENS` default
8192→16384 (the same output-truncation lesson Stage 0.5 learned in v4.2.3), and parse-failure
logs now show head AND tail. Regression-tested.

## v4.7.0 (2026-07-02) — Trajectory Phase 2: Dreamer strategy distillation (Stage 0.7)

**Problem.** Phase 1 (v4.5.0) captures task recipes only when an agent explicitly calls
`mnemo_save_trajectory` — learning the agent doesn't think to save evaporates with the session.
The original Phase-2 spec assumed the Developer Dump would supply raw trajectories, but the dump
hook lives in the MCP bridge and only sees Mnemo tool calls (325 lines in 7 weeks for the busiest
agent) — it cannot reconstruct how a task was actually executed, and it accumulates on the agent's
machine, not the Dreamer's.

**Fix.** New Dreamer **Stage 0.7** distills strategies from the jsonl-sync **session streams**
already landing server-side as `session_log` writebacks (ordered tool sequences + the agent's
narrated turns, grouped by a real `session_id`). Per session, an LLM judge segments the stream at
task boundaries (context switches — never fixed windows, which split tasks into fragments), then
conservatively emits 0..N strategy items from clear successes AND clear failures. Items are stored
in the existing Phase-1 trajectory store via `/trajectory/save` (`source="dreamer"`,
`derived_from=success|failure`, `evidence_source`) and recalled through `mnemo_recall_trajectory`
— zero new retrieval infrastructure, no new L2 category. Reinforcement per Opie bus #995:
`/trajectory/recall` now bumps a `recall_stats.json` sidecar (atomic tmp+rename; counters never
touch the append-only recipe JSONLs), and a nightly curation pass flags trajectories with no
save/recall activity in 90 days for review — flag-only, nothing is auto-deleted. Gated by
`MNEMO_DREAM_STRATEGIES` (default OFF); `--dry-run` runs distillation and prints items without
posting (the human quality gate).

## v4.6.0 (2026-07-01) — nomic task-prefix fix + full store re-embed (`migrate reindex`)

**Problem.** The live embedder is ollama `nomic-embed-text`, which REQUIRES task-instruction
prefixes (`search_query: ` for queries, `search_document: ` for stored content) — and ollama does
not add them. Mnemo embedded both sides bare, compressing the whole similarity band to ~0.49–0.62
(gibberish ~0.50, on-topic 0.51–0.58), so good recalls and noise overlapped. That compression is
what forced v4.3.0's dead `relevance_floor` and v4.5.3's noise-limited `gap_threshold` nudge.

**Fix.** Threaded a `task_type` ("query"/"document") through the embed path; the prefix is applied
INSIDE `OllamaEmbedding` on the API payload only — callers' text, `vec_sources.text`, and the
4000-char truncation math stay un-prefixed. Default is "document" so a missed call site degrades to
the already-correct document case, never a mis-prefixed query. The Google fallback maps to its
native `taskType` (`RETRIEVAL_QUERY`/`RETRIEVAL_DOCUMENT`) instead of a text prefix; other
providers accept-and-ignore. Because the existing store was embedded prefix-less, query prefixes
alone would create a train/serve mismatch — so this ships with **`mnemo-cortex migrate reindex`**:
per-tenant backup (memory/ + vec_index.sqlite + trajectories/), re-embed of every memory AND
trajectory through the PRIMARY embedder only (aborts loudly if it goes down — a mid-run fallback
would write mixed-space vectors, the exact corruption being removed), then an L1/L2 cache wipe
(they hold old-space document embeddings; L3 re-embeds live and self-heals). Idempotent and
resumable. Run offline (server stopped): old and new vectors have no consistent-recall path while
they coexist.

**Post-migration measurement (2026-07-01, deployed to IGOR-2, all 32 tenants / 8,452 memories
re-embedded, zero failures).** 8-probe battery vs the pre-migration baseline: on-topic content
lifted off the noise floor in ABSOLUTE terms (flat on-topic pools 0.55–0.57 and standout tops
0.61–0.62, vs noise unchanged at ~0.50–0.52), but gap SHAPES were stable (whiff ~0.01, rich pools
~0.02, standouts 0.04–0.05). The spec's guess that gaps would widen to 0.05–0.10 did not hold —
raising `gap_threshold` would fire expansion on healthy recalls. **`gap_threshold` stays 0.02**,
confirmed by measurement. Side effect worth knowing: absolute relevance is meaningful again
(whiff tops ≤0.52 vs on-topic ≥0.55), so an absolute floor is viable in the future if ever wanted
— not built, per the locked keep-it-simple design.

## v4.5.3 (2026-07-01) — Query-expansion `gap_threshold` retuned for IGOR-2's nomic embedder (0.03 → 0.02)

**Problem.** The Thesaurus Loop's whiff trigger (`should_expand`) escalates when a first pass is
FLAT: `top_relevance - median_relevance < gap_threshold`. That `gap_threshold=0.03` was calibrated
against artforge's embedder. Mnemo now runs on IGOR-2 with a local `nomic-embed-text` embedder whose
similarity band is even more compressed — measured **~0.49–0.62** across 8 live recall probes. At that
compression the top-vs-pack gaps run: clear-standout on-topic **0.05–0.07**, flat-but-on-topic **~0.02**,
whiff/gibberish **~0.01**. So `0.03` expanded flat-but-on-topic pools too (gap 0.02 < 0.03) —
reintroducing the hot-path tax the escalation design exists to avoid.

**Fix.** `gap_threshold` **0.03 → 0.02**. Still catches every measured true whiff (all 0.01) and empty
passes, but spares flat on-topic recalls the wasted Flash call; clear-standout recalls (gap ≥0.05)
continue to skip. The near-free false-positive on a genuinely uniform pool is still accepted per the
locked design (one ~$0.001 Flash call; max-relevance merge makes the merged result identical to not
expanding). Config-only default, tunable without redeploy. Timeout unchanged — the expansion call is
still OpenRouter `gemini-2.5-flash`, which the local-embedder migration doesn't touch. Regression test
pins the new 0.02 boundary. **Follow-up queued** (bus #969, Opie): add nomic's `search_query:` /
`search_document:` task prefixes to decompress the similarity band and make the whiff signal robust
rather than noise-limited.

## v4.5.2 (2026-06-30) — Embedder refuse-and-alert (foundation-audit 4.5) + silence non-git-repo dreamer noise (2.4)

**Problem.** On embedder failure the resilient chain failed over to any configured fallback and
returned its vector unchecked. If that fallback's dimension differed from the index's locked 768-dim,
the write hit `VecDimMismatch` deep in the insert path (ugly 500, no operator signal); and a total
embedder outage raised a bare `RuntimeError` with no alert — the memory could quietly stop accepting
saves with nobody told (audit 4.5). Separately, the nightly dreamer logged "⚠️ not a git repo —
skipped" for any watched path without a `.git` (e.g. IGOR-2's `BRAIN_DIR` is the `brain/` subdir),
cluttering every brief (audit 2.4).

**Fix.** `ResilientEmbedding` self-calibrates a dimension lock from the first successful **primary**
embed and rejects any later vector (primary or fallback) of a different dimension — a wrong-dim
fallback can never reach the index. When nothing yields a valid-dim vector the embed is **REFUSED**
(`EmbeddingRefused`, a `RuntimeError` subclass) and a rate-limited Discord alert fires (webhook from
`MNEMO_ALERT_DISCORD_WEBHOOK` → `MNEMO_DREAM_DISCORD_WEBHOOK`; fail-safe if unset). Never silently
lose context, never corrupt the index — the operator decides whether to wait or continue aware.
`vec.py`'s 768-dim check remains the deeper backstop. Dreamer now skips non-git paths silently. Tests
added for lock / same-dim-serve / wrong-dim-refuse / all-down-refuse+alert.

## bridge v2.12.2 (2026-06-29) — Fix: agent_startup overflowed the tool-result cap on large brain files

**Problem.** `_runStartup` read the session lane file and the cross-agent docs (`active.md` etc.)
whole into the boot block. Those files grow unbounded — CC's `cc-session.md` reached ~572 KB /
4,656 lines and `active.md` ~126 KB — so `agent_startup` returned ~721 K chars, blew past the MCP
tool-result cap, and had to be read back via a subagent every single session boot (audit finding
3.3). The relevant content (newest session + kickstart) sat at the top, buried under stale history.

**Fix.** Added `readBrainCapped()` — each brain file in the boot block is capped to its most-recent
`STARTUP_FILE_CAP` (40 KB) slice (these files are newest-first, so the top is the relevant part),
with a truncation marker pointing to `read_brain_file` for the full content. Applied to the lane
file and the CLAUDE/active/people/doctrines reads. Takes effect on next bridge restart. Operational
follow-up: periodically archive old sessions out of the lane file too.

## bridge v2.12.1 (2026-06-29) — Fix: auto-capture trail silently dropped on a /writeback failure

**Problem.** The MCP bridge's auto-capture ring buffer (`flushBuffer`) `splice(0)`'d all pending
tool-call entries into a local array and POSTed them to `/writeback`. On a failed POST (server
restart, transient network, embedder stall) the `catch` only wrote to stderr — the spliced-out
batch was then discarded. Result: every tool-call trail captured since the last successful flush
was lost whenever a flush failed. A silent ingest-path loss, surfaced by the foundation audit
(finding 1.3).

**Fix.** On flush failure, re-queue the failed batch at the front of the buffer (preserving order),
cap the backlog at `MAX_BUFFER_BACKLOG = 200` so a prolonged outage can't grow memory unboundedly
(keeps the most-recent activity), and self-schedule a retry so recovery doesn't depend on the next
captured call arriving. Verified in isolation: re-queue preserves order, retry drains on recovery,
and the cap drops only the oldest entries. Takes effect on next bridge restart.

## v4.5.1 (2026-06-26) — Fix: nightly dream silently dropped on Windows (cp1252 file-write crash)

**Problem.** After the artforge→IGOR-2 server cutover (2026-06-24), the nightly Dreamer ran on
Windows for the first time. On 6/25 and 6/26 it crashed at the very end with
`UnicodeEncodeError: 'charmap' codec can't encode character '→' (→)` — `Path.write_text()`
defaults to the platform encoding, which is **cp1252** on Windows (it was utf-8 on artforge, so
this never bit). The dream text routinely contains `→`, emoji, and smart quotes, so the write
blew up. Damage was masked three ways: (1) facts were already `post_facts()`'d *before*
`write_dream()`, so the store looked fine; (2) the `.md` was opened in `'w'` mode and truncated
to **0 bytes** before the crash, so a file existed (just empty) — `agent_startup` then showed no
dream brief; (3) the PowerShell launcher exited 0 regardless of Python's exit code, so the
Scheduled Task reported **Last Result: 0 (success)** while Python exited 1. A silent drop.

**Fix.** Force `encoding="utf-8"` on every raw-text `write_text()` in code that runs on Windows:
`mnemo-dream.py` (dream `.md` + JSON record), `agentb/refresher.py` and `agentb/cli.py` (context
bundles), `mnemo-wiki-compile.py` (wiki pages + index). `json.dumps()` writes were already
ASCII-safe (`ensure_ascii=True`) and left as-is. **Second site:** the dreamer's own `stdout` was
also unguarded — the final `print(dream_text)` / `print(sync_block)` crashed on `→`/`✅` (cp1252)
*after* the brief + writeback had already succeeded, so the run still exited 1. Added the same
issue-#3 `sys.stdout`/`stderr` utf-8 reconfigure that `cli.py` already carries, at the top of
`mnemo-dream.py`. The Dreamer's PS launcher on IGOR-2 was also fixed to propagate `$LASTEXITCODE`
so future failures surface in the task result instead of hiding behind a green checkmark. Note: facts for 6/25–6/26 were retained (saved
pre-crash); only those two human-readable briefs + their L2 writeback were lost.

## v4.5.0 (2026-06-25) — Trajectory Learning Phase 1: agents capture & recall proven recipes

**Problem.** Mnemo stores *what happened* (memories) and *why* (decisions/doctrines), but the
step-by-step **recipe** of a task that went well evaporated with the session. An agent that
figured out, say, how to repoint a misconfigured bus path, or how to run a Shopify fix, had no
way to hand that working sequence to its future self or to another session — it re-derived the
approach from scratch every time. Today's "procedural" memory was only hand-authored brain-file
doctrines, never learned from experience.

**Fix — two explicit MCP tools backed by per-agent trajectory storage.** (Opie spec
2026-06-25, Guy-approved.)
- **`mnemo_save_trajectory`** — called AFTER a task succeeds. Captures `task_type`,
  `task_description`, the ordered `steps` (action / tool_used / args / result_summary),
  `outcome`, and an honest 1–5 self-`rating` (plus optional token_cost / model / duration).
- **`mnemo_recall_trajectory`** — called BEFORE a similar task. Embeds an NL `query`, returns
  the nearest recipes ranked by **(1) semantic similarity, (2) rating, (3) recency**, filtered
  to `min_rating` (default 3) and optionally a `task_type`. Each result carries the full step
  sequence — the proven recipe.

**Storage** mirrors Mnemo's existing "JSONL is disk truth, sqlite-vec is the index" philosophy:
append-only crash-safe `{agent_data_dir}/trajectories/{task_type}.jsonl` (a torn final line is
skipped on read, never corrupting earlier entries) plus a per-tenant `traj_index.sqlite`
VecStore over each recipe's embedding text. `task_type` becomes a filename (sanitized to block
path traversal) and rides the vec `category` column so recall filters by type inside the kNN.

**Boundaries (Phase 1):** no export, no fine-tuning, **no automatic capture** (agents explicitly
save when they judge a task went well), no cross-agent sharing — each agent's trajectories are
its own. The later ReasoningBank-style auto-distill design (Dreamer Stage 0.7) can feed this same
store as a future phase.

New module `agentb/trajectory.py`; endpoints `POST /trajectory/save` + `POST /trajectory/recall`;
bridge tools at v2.12.0. 21 new tests (store unit + HTTP endpoint round-trip, min_rating /
task_type filters, tenant isolation, crash-safe malformed-line recovery).

## v4.4.1 (2026-06-23) — Native Windows: cross-platform Passport file locking

**Problem.** The server failed to import on native Windows. `agentb.server.create_app()`
mounts the Passport router, whose `passport/storage.py` did `import fcntl` at module load.
`fcntl` is Unix-only, so the import raised `ModuleNotFoundError: No module named 'fcntl'`
and the whole server refused to start — blocking the Mnemo Cortex server from running as a
native Python process on Windows (everything else in `agentb` already imports and runs there,
including the `sqlite-vec` vector index).

**Fix — abstract the three advisory locks behind platform helpers.**
- **POSIX is byte-for-byte unchanged**: `_lock_shared`/`_lock_exclusive`/`_unlock` wrap the
  same `fcntl.flock` LOCK_SH/LOCK_EX/LOCK_UN calls as before.
- **Windows** (no `fcntl`) falls back to `msvcrt` for the exclusive whole-file lock that guards
  read-modify-write (`exclusive_lock`) and atomic writes. The shared *read* lock degrades to a
  no-op there — safe because `_atomic_yaml_write` already writes via a temp file + `os.replace`
  (atomic on Windows too), so a reader can never observe a torn file.

No new dependency; no behavior change on Linux/macOS. This makes the Mnemo Cortex server
natively Windows-capable.

**Known follow-up:** `mnemo-wiki-compile.py` (a standalone CLI tool, not in the server import
path) still `import fcntl` for its single-instance run lock; it is unaffected by this change and
will get the same treatment separately.

## v4.4.0 (2026-06-17) — Recalibrate the Thesaurus Loop: gap signal, not an absolute floor

**Problem.** The v4.3.0 query expansion shipped but **fired 0× in production** — diagnosed
by replaying real recalls against the live store. Escalation gated on an *absolute* top
relevance below `expansion.relevance_floor` (0.5), but this embedder compresses scores into
a narrow band where good recalls and noise **overlap**: gibberish landed at ~0.50, a real
on-topic hit ("Hoffman bedding") at 0.512 — indistinguishable. No fixed absolute floor can
separate signal from noise here: 0.5 never fires, 0.53 fires on good queries too, 0.55 fires
on everything. The escalation-only design quietly degraded to never-escalate.

**Fix — trigger on the relative top-vs-pack gap, which is embedder-agnostic.** A strong recall
*peaks above its own pack* regardless of where the absolute band sits; a whiff comes back
*flat*. So expansion now escalates when the pass is **empty**, or when
`top_relevance - median_relevance < expansion.gap_threshold` (default 0.03). Strong recalls
in live data peak ~0.04 over the median; 0.03 separates them. The signal doesn't depend on
the score distribution's absolute location, so it survives an embedder swap.

- **`should_expand`** drops the absolute-relevance comparison; adds the `top - median` gap
  check. Word-count gate (<3 words skip) and Flash isolation (own timeout/breaker/fallback)
  are unchanged. New `median_relevance` helper alongside `top_relevance`.
- **Accepted false-positive (per design):** a uniform pool — including a single result, where
  `top == median` — escalates. The cost is one ~$0.001 Flash call, and max-relevance
  `merge_passes` makes the merged result identical to not expanding. No companion absolute
  threshold, no self-calibration — kept simple deliberately.
- **Rest of the pipeline untouched:** `merge_passes`, the tier dedup, the LRU, and
  `expand_query` are byte-identical to v4.3.0.

**Config.** `expansion.relevance_floor` is **removed**; `expansion.gap_threshold` (default
0.03) replaces it. The config loader filters unknown keys, so a stale `relevance_floor:` in a
deployed YAML is silently ignored (no crash) rather than honored.

**Tests.** `tests/test_query_expansion.py` grows to 27 cases: gap-trigger units (flat→expand,
clear-winner→skip, single-result→expand, threshold configurable, exact-boundary), a
`median_relevance` unit, and two end-to-end tests through the real L3 cosine path — a
discriminating embedder proving a clear winner skips expansion, and the v4.3.0 regression
(four uniformly-*high* hits the old floor passed at 1.0 ≥ 0.5 but which are a flat pool) now
correctly escalating. Full suite green except the pre-existing passport #425 red.

**Also** de-drifts the `/health` + startup-banner version strings (were stuck at 4.3.0) and
the CLI `--version` / `pyproject` (were 4.3.1) up to 4.4.0.

## v4.3.1 (2026-06-16) — Fix: Windows CLI crash on redirected stdout (issue #3)

**Problem.** Any CLI command that prints the banner — notably `mnemo-cortex watch` — crashed
on Windows when stdout was redirected to a file or pipe (a Scheduled Task, a service, or
`... *>> watch.log`) with `UnicodeEncodeError: 'charmap' codec can't encode character '⚡'`.
Redirected stdout is not a real console, so it falls back to the system codepage (cp1252),
which can't encode the banner's ⚡ (U+26A1). The process exited before the watcher loop ever
started, so **auto-capture was silently dead in any scheduled/piped Windows setup** — exactly
the out-of-the-box story Windows users expect after `mnemo-cortex init`.

**Fix.** At CLI startup, reconfigure stdout/stderr to utf-8 with `errors="replace"` (belt),
and construct rich's `Console` with `legacy_windows=False` / `force_terminal=False` when
stdout is not a TTY (suspenders), keeping it off the Windows legacy-console path that grabs
the file handle directly. Both are no-ops on a normal interactive terminal. Verified on
Windows 11 / Python 3.13: the redirected banner and `--help` now render as plain text instead
of crashing. Also de-drifts the version strings in `pyproject.toml` (was 4.1.1) and the CLI
`--version` (was 4.0.3) up to the real current release.

## v4.3.0 (2026-06-15) — The Thesaurus Loop: query expansion on a whiff

**Problem.** A recall commits to one phrasing. If a memory was filed under different
words than the query used, the vector match is weak or misses entirely — *assumption
misalignment* between how you ask and how it was stored. (Opie searched 3× for the
transcript pipeline because "transcribe routine" didn't match "transcript processing
pipeline.")

**Fix — multi-query retrieval (RAG-Fusion), gated by escalation.** The standard single
-query recall runs first, unchanged. Only when it **whiffs** — zero results, or a top
raw relevance below `expansion.relevance_floor` (default 0.5) — does the handler fan the
query into a few alternative phrasings (one isolated Flash call), search each, and fuse
the passes. Escalation means a good search pays **nothing** (the expansion branch is never
reached), which makes default-ON safe.

- **`merge_passes` — max-relevance-per-memory_id (the crux).** Cross-pass fusion keeps the
  highest-relevance instance of a memory across phrasings, not the first seen. A dict
  update preserves insertion order, so a single pass is byte-identical to the v4.1 pooled
  re-rank handler. The retrieval itself is factored into `_retrieve_for_embedding` so the
  same tier stack (HOT/L1/VEC/L2/L3, with its intra-pass dedup) runs once per phrasing.
  (One narrow exception to "byte-identical": two HOT exchanges from the same session with
  an identical truncated prompt+response now collapse to one — a dedup improvement, not a
  data-loss regression.)
- **`expand_query` — isolated, fail-safe.** One OpenRouter Flash call (`google/gemini-2.5
  -flash` by default), reusing whatever OpenRouter key the reasoning chain already carries.
  Hard `timeout_ms` (default 2500 — tuned up from 800 after a live deploy showed Flash
  latency straddling ~1s), kept entirely off the shared reasoner circuit breaker (a
  Flash hiccup must never poison preflight/classification), and LRU-cached by normalized
  query so repeat recalls (`agent_startup`, etc.) are free. Any failure/timeout/no-key →
  `[]` → the handler behaves exactly as it did pre-v4.2.
- **Live-path only.** A `batch: true` recall (backfill, scripted sweeps) never expands, and
  callers can force it off per request with `expand: false`.

**Config.** New `expansion` block: `enabled` (default true), `relevance_floor`,
`max_variants` (4), `timeout_ms` (2500), `min_query_words` (3 — short/entity lookups skip
expansion), `model`, optional `api_key`/`api_base`.

**Tests.** `tests/test_query_expansion.py` (19 cases): max-relevance merge incl. single-pass
identity and HOT dedup; the escalation trigger (short/zero/weak/strong); `expand_query`
no-key no-op, timeout = `[]` (no regression), parsing/cap/drop-original, LRU cache, failures
uncached; and `/context` end-to-end — escalation fires on a whiff, never for batch /
`expand=false` / a strong first pass. Full suite green (the pre-existing local
`pytest-asyncio` env failures aside).

**Deploy.** Shipped to artforge default-ON (escalation makes that safe — zero cost on good
searches). Instant-off via `expansion.enabled=false`. The live recall path serving every
agent, so it went out as a deliberate, gated step with a post-deploy `/context` smoke test.

## v4.2.3 (2026-06-14) — Dreamer: salvage truncated fact arrays + raise the output ceiling (quality recall)

**Problem (found in the 2026-06-14 morning verify).** The v4.2.2 chunking fix kept one
truncated chunk from dropping a whole agent's facts — but its assumption ("each call's
output array fits well inside max_tokens") was too optimistic. The 06-14 run showed cc's
20K-char input chunks STILL overran the **4096-token** output cap, truncating mid-array at
output char ~10-13K. Each truncated chunk failed `json.loads` and returned `[]`, so cc kept
only **24 facts across 1/4 chunks** — the 3 truncated chunks lost every fact, *including the
complete objects that arrived before the cut.* Resilient, but lossy: ~75% of the night's cc
facts thrown away.

**Fix (two complementary changes — both needed).**
- **`_parse_fact_array` salvage parser.** On a clean parse, behaves like `json.loads`. On a
  truncated/corrupt array, walks complete top-level objects out of it with
  `JSONDecoder().raw_decode` and keeps every one before the cut — so a truncated chunk now
  yields N−1 facts instead of zero. Also wraps a bare object (LLM returned one fact, not an
  array) instead of discarding it. Stdlib-only, no new dependency. The parse site in
  `_extract_facts_from_section` now logs `salvaged N complete fact object(s)` (warn) on
  recovery and only returns `None` when nothing is recoverable.
- **Raise the fact-extraction output ceiling** from 4096 → **8192** tokens
  (`MNEMO_DREAM_FACT_MAX_TOKENS`, env-overridable). Facts are cheap output; the headroom lets
  most chunks finish cleanly so truncation becomes rare, and salvage makes the rare remainder
  near-lossless. Input chunking (`MNEMO_DREAM_FACT_CHUNK_CHARS=20000`) is unchanged.

**Tests.** 7 new cases in `tests/test_dream_cap.py` covering the two exact 06-14 truncation
shapes (unterminated string, cut-after-comma), bare-object wrap, unrecoverable garbage, empty
array, and end-to-end salvage through `_extract_facts_from_section`. Full dream suite: 20 pass.

## v4.2.2 (2026-06-13) — Dreamer: chunk Stage-0.5 fact extraction so a heavy day doesn't lose all its facts

**Problem (found in the 2026-06-13 morning verify).** Stage 0.5 (`extract_facts_for_agent`)
sent ALL of one agent's non-auto-capture entries to the LLM in a single call capped at
`max_tokens=4096` *output*. On a heavy day — cc had 165 entries / 64,470 chars after the
2026-06-12 redesign + fleet session — the model's JSON fact array overran the 4096-token
output cap, truncated mid-string ("Unterminated string"), `json.loads` failed, and
`extract_facts_for_agent` returned `[]` — losing **every** fact for that agent that night.
(The same truncation hit cc *and* opie on 2026-06-12.) The adaptive-halving backstop only
retries input-side context 400s, so an output truncation (HTTP 200 with a complete-but-
truncated body) never triggered it.

**Fix.**
- New `_chunk_memories_by_chars` splits an agent's entries into chunks bounded by
  `MNEMO_DREAM_FACT_CHUNK_CHARS` (default **20,000 chars**) so each call's output array fits
  well inside `max_tokens`. Chronological order preserved; a lone oversized memory becomes
  its own chunk (never silently dropped).
- New `_extract_facts_from_section` isolates call+parse+validate for one chunk and returns
  `None` on failure, so a parse failure now costs **one chunk**, not the whole agent's facts.
  `extract_facts_for_agent` accumulates across chunks and logs how many failed.
- Tests: `tests/test_dream_cap.py` +6 (chunk split / under-budget / oversized-single /
  order-preservation / multi-call-on-big-input [mutation: huge budget → 1 call → fails] /
  one-bad-chunk-doesn't-zero-the-agent). Full suite **230 pass, 1 known pre-existing fail**
  (passport #425).

**Not a bug:** the "no Discord beep overnight" noticed the same morning is by design — the
dreamer's beep is git-sync-activity-driven, so clean no-change nights (June 12 & 13) are
silent. The notifier is fine.

## v4.2.1 (2026-06-11) — Dreamer (mnemo-dream.py): stop one big agent from killing the nightly run

**Problem (found via bus #616 — "no Discord beeps overnight").** The nightly Dreamer
(`mnemo-dream.py`, cron 3:15) had silently been failing since ~June 9; its last successful
dream was June 8. Two faults, compounding:
- **One agent's volume overflowed the model.** Stage-1 synthesis builds one section per
  agent and sends it to a 1M-token model. opie's auto-capture had grown to **2081 entries /
  ~19MB / ~4.9M tokens** — a *single* agent's section blew past the context window and 400'd.
  The existing per-agent map-reduce split doesn't help when one agent alone overflows.
- **A per-agent failure aborted the whole run.** Stage-1 caught the 400 and then `sys.exit(1)`
  — so opie's failure killed the run before cc/dave/rocky's *successful* dreams could roll up
  or fire the notification. That's why there were no beeps: the run died before notifying
  (the Discord hook itself was fine — it posted a git-sync beep as recently as June 8). The
  stuck "last dream" timestamp also meant each retry harvested a larger window → death spiral.

**Fix.**
- `_build_agent_section` is now capped at `MNEMO_DREAM_MAX_AGENT_SECTION_CHARS` (default
  **1M chars** — cc's ~1.06M section synthesized fine; opie's 2.5M got a provider-side 400),
  **recency-first** — oldest entries dropped to fit, announced in the section header and
  logged (never silent).
- `_call_openrouter` now validates the 200 response has `choices` and raises a catchable
  `RuntimeError` if not. OpenRouter wraps some provider errors ("Provider returned error",
  code 400) in an HTTP 200 with no `choices`; the old code did `result["choices"][0]` → a
  raw **`KeyError` that escaped every per-stage handler and crashed the run** (the second
  fault, exposed once the cap got opie past the hard context limit).
- New `_call_openrouter_adaptive` halves the input and retries on size-related failures
  (context-length 400 **and** the provider-400/no-choices case), keeping the most-recent
  tail. Used by stage 0.5, stage 1, and the rollup.
- Stage 1 now **skips** a failed agent (`continue`) instead of `sys.exit(1)`; only aborts if
  *every* agent fails. One agent's failure can no longer suppress the others' notification.

Verified live on artforge: a manual run completes, advances state past the June-8 backlog,
and posts the git-sync Discord beep (HTTP 204) + bus notifications. This is the cron script
only — no server/API change, `/health` stays 4.2.0.

## v4.2.0 (2026-06-10) — VEC category pushdown (#468): the real fix for the L3 fall-through

**The problem.** The sqlite-vec (VEC) tier was **category-blind** — `search()` returned the
nearest top-k regardless of category, then `/context` filtered them *after the fact* by
reading each hit's JSON from disk. On a `session_log`-dominated store (cc: ~1,100 of ~2,540
memories are logs) the VEC top-k is almost entirely the hidden-by-default `session_log`
category, so a category-filtered recall got an all-hidden top-k → VEC contributed nothing →
the pool underfilled → `/context` fell through to **L3**, the disk-walk that embeds every
prefilter-passing file (O(store size) ollama calls = seconds). v4.1.1 capped L3 to 80 embeds
as a stopgap (cc 20s→6.2s) but that trades recall completeness for latency. This is the
structural fix.

**The fix.** `category` is now a column on `vec_sources`, filtered *inside* the kNN:
- **Schema v2** — additive `ALTER TABLE … ADD COLUMN category TEXT`, idempotent on open. Old
  code ignores the column; search-without-category is byte-for-byte unchanged. Safe to deploy
  live (non-destructive).
- **`search(include_category=, exclude_categories=, overfetch_multiplier=)`** — with a filter,
  the kNN over-fetches `top_k × multiplier` (config `cache.vec_category_overfetch_multiplier`,
  default **5**) and filters by the column, returning the nearest `top_k` survivors. Filter
  semantics mirror the handler's predicate exactly (include requires an exact match; a
  NULL-category row is *not* excluded). If the filtered set is thin, the **partial set is
  returned — `/context` does not fall through to L3** when a category is pinned (partial beats
  a multi-second/timeout disk-walk).
- **Column stays disk-truth.** `upsert()` writes category; the writeback + archived-session
  paths pass it. The trap: reclassification rewrites the JSON category but historically left
  `vec_sources` untouched ("category is disk-only"). A stale column would *wrongly exclude* a
  reclassified memory — a silent recall false-negative. Closed with `update_category()`, fired
  from a new `on_reclassified` hook in `reclassify_memory_dir` (wired into both the dreamer
  pass and the `migrate reclassify` CLI). The handler's disk-truth `keep_chunk` remains the
  correctness authority, so the column can never cause a false *include*.
- **Deploy step** — `mnemo-cortex migrate vec-backfill [--agent X | --all]` (`backfill_categories`)
  populates the column from disk for existing rows. No embedding, single-row UPDATEs, idempotent,
  backs up the sqlite file first — safe to run while the server is up.

**Tests.** `test_vec.py`: column add/ALTER on a legacy v1 db, upsert+search carry category,
include/exclude pushdown, NULL-category not excluded, partial-when-thin, `update_category`
refresh + no-op, `backfill_categories` from disk. `test_context_vec_filter.py`: end-to-end
through `/context` — a pinned category does **not** call `l3_scan` (spied), while a plain
underfilling recall still does (guard is specific, doesn't over-suppress the escape hatch).
216 passing (lone pre-existing passport #425 failure aside).

**Follow-up.** Once verified live, raise the `l3_max_candidates` default (the v4.1.1 stopgap)
since L3 is no longer reached on category-filtered recall.

## v4.1.1 (2026-06-10) — bound the L3 disk-walk (cc recall latency) + warm-summary redaction

**The problem (found in the v4.1.0 deploy smoke test).** cc's `/context` took **20s**
— past the 10s MCP-bridge timeout — while opie/rocky/dave were 245–1776ms. Root cause:
L3 (`l3_scan`) is the disk-walk escape hatch, and it **embeds every prefilter-passing
file** in the store (O(store size) ollama calls). It only runs when the cheap tiers
underfill the pool. cc's store is **session_log-dominated**, so its VEC top-k is all
hidden-by-default → VEC contributes 0 → the pool underfills → L3 walks cc's 2,529-file
store and embeds hundreds of candidates. (Confirmed: `exclude_categories=[]` lets VEC
fill and cc drops to 269ms.) v4.1.0 didn't cause this — it *exposed* it by correctly
dropping the ~1,238 orphaned/deleted L2 entries that used to mask it.

**The fix (interim, until #468).**
- `l3_scan` now walks **newest-first** and caps the number of EMBEDS at
  `cache.l3_max_candidates` (default **80**). Recency order means the bounded sample
  keeps the most-recent (usually most-relevant) candidates, not an arbitrary
  filename-hash slice. Cheap reads/prefilter are not capped — only the expensive embed.
  `None` = uncapped (legacy callers / small stores). Wired through `/context`.
- The *real* fix is **vec category-pushdown (#468)** — filter session_log at the kNN
  level so cc's VEC returns the non-log gold directly and L3 is never reached. Promoted
  to next-up.
- Also folds in the v4.1 review remediation: the reasoner-generated **warm-session
  summary** now passes the redaction choke point before persist.

**Tests.** `test_agentb.py` L3 cap: `max_candidates` bounds `embed_fn` call count and
prefers recent files; uncapped default unchanged.

## v4.1.0 (2026-06-10) — the Fable pass: secrets, ranking, the Analyst, tier hygiene

A full-codebase review-and-improve pass. Five workstreams, each fixing a
problem the 2026-06-09 quality audit or live incidents had already paid for.

### Secret redaction at ingest (the two-leaks-in-one-week fix)
**The problem.** Auto-capture syncs terminal activity every 60s — including any
API key that gets printed. Zero detection anywhere in the pipeline; two real
key leaks in one week.
**The fix.** `agentb/redact.py` — every byte entering the store via
`/writeback` or `/ingest` passes through it first. Vendor-prefixed key shapes
(incl. `sk-or-v1-…` with hyphens — the exact shape the old grep mask missed),
PEM blocks, JWTs, Bearer headers, prefixed `NAME=value` assignments with a
placeholder/path allowlist. Redaction runs **before** classification so a
secret never rides a classify call to a remote LLM. Loud, never silent:
`redactions` count in responses + a warn log naming kinds (never values).
The nightly dreamer redacts its brief through the same module.

### Capture pause gate (security pause with a dead-man switch)
`POST /capture/pause {minutes, reason}` stops ambient capture server-wide
(`/ingest` + auto-capture-shaped `/writeback` are **discarded**, not buffered);
deliberate manual saves still land. Auto-resumes at expiry (default 15 min,
cap 4 h) via a lazy watchdog — forgetting to unpause can't lobotomize the
memory system. File-backed (survives restarts), state in `/health`, MCP
bridge tools `mnemo_capture_pause` / `mnemo_capture_resume` (bridge v2.11.0).

### Composite recall ranking (the 0.75/5 fix)
**The problem.** Results ranked by raw vector similarity in tier order; HOT
logs hardcoded to relevance 0.95. A hand-written doctrine at similarity 0.57
lost every top-5 slot to noise at 0.73.
**The fix.** `agentb/ranking.py` — score = similarity (0.55) + recency decay
(0.20) + category importance (0.15) + log-scaled access frequency (0.10),
weights in `RankingConfig`. `/context` restructured: tiers pool filtered
candidates (no sequential budget fill), one composite re-rank, one trim. New
`recall_stats` table per tenant tracks access counts. Missing metadata scores
neutral — pre-v3 records stay accessible. L3 disk-walk remains an escape
hatch (runs only when cheap tiers come up short).

### The Analyst (Phase 2 — smart session analysis)
The note-taker layer that didn't exist: on a maintenance cadence, reads each
tenant's unprocessed Tier-2 session logs once, LLM-extracts conservative
notes (decision/incident/doctrine/identity/relationship/topology/
current_state, confidence-gated, "empty list is the common correct answer"),
dedups by true cosine against existing memories, persists survivors as
Tier-1 with provenance (`source=inferred`, `classified_by=analyst`,
`derived_from=[ids]`). Tier 2 is never deleted. `AnalysisConfig` to tune.

### Tier hygiene + correctness fixes
- **Deleted memories no longer resurrect**: `resolve_disk_truth` now drops
  chunks whose memory JSON is gone (the June-9 purged `[AUTO-CAPTURE]` rows
  were still serving from L2 — observed live). Legacy L1/L2 entries with no
  `memory_id` get a content-shape check: auto-capture/auto-sync chunks are
  tagged `session_log` so default hiding finally applies to them.
- **L2 write path retired**: every save rewrote the tenant's entire L2
  `index.json` (cc's had grown to **43 MB — rewritten every minute** under
  the 60s auto-sync). New memories index into VEC only; L2 stays read-only
  for legacy entries.
- **HOT tier honesty**: live-session keyword hits are `category=session_log`
  (hidden by default like every other log; `exclude_categories=[]` opts in)
  at relevance 0.75 instead of an unconditional 0.95.
- **Real auth probes for the remaining providers**: Anthropic (`GET
  /v1/models`), Google (`GET /models?key=`), HuggingFace (whoami-v2 / TEI
  `/health`) — completing v4.0.3, all fail-closed.
- maintenance loop: batch embeds/summaries now `use_breaker=False`
  (batch-vs-live isolation); fixed latent unbound-variable crash; warm
  session archival finally summarizes (the hook existed, nothing wired it).
- config: `server.max_body_bytes` was silently ignored when set via YAML.
- `/context` chunks now carry `memory_id`. Behavior note: `total_found`
  now equals the number of chunks returned (post-rank trim), not the
  pre-trim pool size.
- Archived hot sessions stay recallable: each archived summary is
  persisted as a Tier-2 `session_log` memory in VEC (their old home was
  the retired L2 write path), where the Analyst distills them later.

**Tests.** 201 passing (was 152): redaction shapes incl. the sk-or-v1
regression, gate semantics, ranking contracts, analyst lifecycle, probe
fail-closed behavior, deleted-memory drop.

## v4.0.3 (2026-06-09) — fix: health_check never tested auth (a dead/401 key reported "healthy")

**The problem.** `OpenRouterReasoning.health_check()` (and the embedding variant)
returned `bool(self.config.api_key)` — proof a key *string exists*, never that it
*works*. So `/health` reported `reasoning healthy / active openrouter` while every
real call 401'd and silently failed over to ollama. In the field this made a
**transient** OpenRouter 401 look like a *dead key* for hours (the stack was fine,
running on fallback, but health hid which side was broken). Diagnosed during the
Session-73 key-rotation incident.

**The fix.**
- New `_openrouter_auth_ok(config)` helper: a real probe against OpenRouter's
  **credit-free `GET /key`** endpoint — `200` ⇒ the key authenticates, anything
  else (401, error, timeout) ⇒ unhealthy (fail *closed*, so the problem screams).
  Both `OpenRouterReasoning` and `OpenRouterEmbedding` health checks delegate to it.
- `health_check()` now reports the **primary's true health**, so a dead/401'ing
  primary surfaces as `degraded` instead of hiding behind the fallback.
- Because the probe is now a network call and `/health` is unauthenticated +
  monitor-polled, `ResilientReasoning`/`ResilientEmbedding` **TTL-cache** the result
  (30s) so health polling can't hammer OpenRouter.

**Not changed.** The other providers' `health_check` (OpenAI/Google/Anthropic/HF)
still return `bool(api_key)` — none are in our active stack; left for a follow-up
rather than widening this fix. Ollama's check was already a real ping.

**Tests.** `tests/test_health_check_probe.py` — 200⇒healthy, 401⇒unhealthy,
empty-key⇒unhealthy-without-network, network-error⇒fail-closed, provider delegation,
and the Resilient TTL cache (2nd hit served from cache, re-probes after expiry).

## v4.0.2 (2026-06-09) — fix: the L1 + L2 tiers also bypassed the category filter

**The problem.** v4.0.1 fixed the VEC tier, but a recall re-probe *still* leaked
`session_log` — this time arriving via `[L2]` and `[L1]`. Same root cause, two more
tiers: the category is canonical **on disk** (`memory/<id>.json`), but the
reclassification migration rewrote only those files, not the tier caches.
- **L2** carried the *pre-migration* category in its cached `metadata`, so a memory
  reclassified on disk still filtered against its stale category.
- **L1** bundles never stored a category *or* a `memory_id` at all — every L1 hit had
  `category=None`, which `passes_metadata` treats as "do not exclude," and with no
  `memory_id` it couldn't even be tied back to its memory file for validation.

**The fix.**
- New shared helper `resolve_disk_truth(chunk, memory_dir)` in `cache.py`: re-reads
  `category`/`source`/`created_at` from the chunk's memory JSON and mutates the chunk
  in place. Applied **inline in the `/context` L1 and L2 loops, before the trim** —
  not as a final pass over `all_chunks`. A final pass would be wrong: tiers fill the
  `max_results` budget sequentially, so leaky L1 hits would consume the budget and a
  late drop would leave results short with no backfill from VEC/L3. Resolving per-tier
  keeps the budget accounting honest, exactly like the v4.0.1 VEC fix.
- `L1Cache.add` now stores `memory_id` + `category`; `L1Cache.search` propagates them
  into `ContextChunk`; the maintenance-loop precache passes both from the disk record.
- VEC (v4.0.1) and the L3 disk-walk already read disk-truth, so they're untouched.

**Tests.** `tests/test_context_disk_truth_filter.py` — an L2 entry whose disk category
was reclassified to `session_log` is now excluded despite a stale cache; L1Cache
add/search round-trips `memory_id`+`category`; `resolve_disk_truth` overrides a stale
chunk category from disk.

## v4.0.1 (2026-06-09) — fix: the VEC tier bypassed the category filter (two-tier recall now works)

**The problem.** v4.0 reclassified the stores correctly, but a recall re-probe still
returned `session_log` noise in the top results. Root cause was older and deeper than
categorization: in `/context`, the **VEC (sqlite-vec) tier built its result chunks
without a `category`** (`ContextChunk(... )` with no `category=`/`provenance_source=`).
The metadata filter treats a `None` category as "don't exclude" (`if category and
category in effective_exclude`), so **every vector hit sailed past the `session_log`
exclusion — and past the source/stale filters too.** The L3 disk-walk got the
metadata prefilter in v3.3.1; the VEC path never did. This is what the memory-quality
audit's low recall score was actually measuring: the session-log firehose arriving via
VEC regardless of how anything was tagged.

**The fix.**
- In the `/context` VEC loop, load each hit's `category` + `source` from its memory
  JSON (the `VecHit` already carries `source_file` + `created_at`), compute `age_days`
  and `stale_warning` (`compute_stale_warning`), and pass them to `ContextChunk` — so
  `keep_chunk`/`passes_metadata` filters VEC hits exactly like every other tier. Cheap:
  only the over-fetched hits get a small metadata read, no extra embeds.
- Net: default recall (`exclude_categories=['session_log']`) finally hides Tier-2 logs;
  reclassified Tier-1 facts surface instead of being crowded out.
- Also fixed a stray hardcoded `version="3.3.1"` in the `/health` response (missed in
  the v4.0.0 drift sweep); all version strings now read 4.0.1.
- Test: `test_context_vec_filter.py` proves a `session_log` vec hit is excluded by
  default and returned when `exclude_categories=[]`.

## v4.0.0 (2026-06-09) — LLM-powered Smart Ingestion + reclassification migration

**The problem.** A memory-quality audit across four agent stores proved ambient recall is
broken. Of 16 representative recall queries against a real store, an average of **0.75 of the
top-5** results were useful; on **6 of 16 the right answer never surfaced**. Root cause is
*categorization*, not search: the regex auto-suggester (`provenance.suggest_category`) silently
returns `unknown` whenever it can't keyword-match, so 31–75% of every store sat uncategorized.
Real memories ("Tier 1": decisions, doctrines, topology, relationships) and raw session logs
("Tier 2") then shared one bucket and competed for the same top-k slots — the logs, by volume,
won. Every operator hits this.

**The fix (smart ingestion — three tracks, all reusing the existing reasoning provider):**
- **Save-time classification** (`agentb/classify.py`, wired into `/writeback`). A cheap noise
  pre-filter (`is_routine_log`) demotes raw tool/session logs to `session_log` for FREE — the
  firehose never costs an LLM call. Everything else is classified into one of the eight real
  categories by the reasoning LLM (already configured — OpenRouter/Gemini-Flash). Explicit
  caller categories still win; on LLM failure it falls back to the regex suggester and flags the
  memory `needs_reclassification`. Result: **zero new `unknown` memories**. Gated by
  `classification.enabled` (default on; disable for legacy regex-only behavior).
- **Migration CLI** (`mnemo-cortex migrate reclassify`, `agentb/migrate.py`). One-time sweep that
  reclassifies every `unknown`/routine-log memory in a store. Rewrites only the JSON `category`
  field — embeddings and `vec_sources` are never touched (category is disk-only metadata read at
  recall time), so there is no vector loss. Backs up `memory/` + `vec_index.sqlite` first;
  `--dry-run` previews the before→after spread; `--all` does every store. Default DEMOTES logs
  (Tier 2 is the archive, retained); `--purge-noise` deletes only empty/sentinel rows.
- **Dreamer reclassification pass** (`maintenance_loop`). ~Hourly safety net that reclassifies
  any straggler `unknown`/flagged memory the live path missed, capped per cycle.
- **Breaker isolation:** `ResilientReasoning.generate` gains `use_breaker=False` (mirrors the
  embedding path) so batch reclassification can't trip the live preflight circuit breaker.
- **Two-tier recall** now works as intended: default recall excludes `session_log` (= Tier 1);
  `exclude_categories=[]` returns Tier 1 + Tier 2.
- Version drift fixed: pyproject, CLI, and the MCP bridge all aligned to **4.0.0**.
- Tests: `test_classify.py` + `test_migrate.py` (19 new) — noise pre-filter, LLM/regex/invalid
  paths, dry-run writes nothing, backup, purge-only-sentinels. Full suite green.

## v3.3.1 (2026-05-30) — perf: push the metadata filter into the L3 scan, before the embed

**The problem.** A cross-agent recall *with a category filter* timed out from the
MCP bridge, while the same query hit the artforge REST endpoint directly in
~0.1s. The Mnemo log showed ~17 sequential `embedder.embed` calls per request.
Root cause: `l3_scan` embedded **every** memory file on disk to score it, and the
category/source/age/stale filter only ran *afterward* (`keep_chunk`, post-recall).
So a query that wanted one category still paid to embed every other category —
and over the bridge's tighter timeout, that serial embed loop blew the budget.

**The fix (no behavior change in results, only in cost):**
- Every check in the recall filter (`source`, `category`, excluded categories,
  `max_age_days`, `exclude_stale`) is **metadata-only** — none needs an embedding.
  Extracted them into a single `passes_metadata(...)` predicate in the `/context`
  handler; `keep_chunk` now delegates to it (one source of truth).
- `l3_scan` gained an optional `prefilter` parameter. It now computes each
  candidate's metadata (category, source, age, stale) from disk *before* the
  embed, and skips `embed_fn` entirely for candidates the prefilter rejects.
  `/context` passes `passes_metadata` straight through.
- Net: a category-filtered L3 scan embeds only the matching candidates instead of
  the whole directory. No prefilter → embeds all (backward compatible).
- Tests: `TestL3FilterPushdown` proves a 3-file dir with a single matching
  category triggers exactly one `embed` call (was three), plus the no-prefilter
  embeds-all backward-compat case. Full suite green (66 + 44).

## v3.3.0 (2026-05-30) — public Facts seeder + install wiring

**The problem.** An empty Phase 3 Facts table is a trap. Recall (fuzzy) and
Facts (exact) answer different questions, but when no canonical Fact exists, a
stale session-log memory wins a lookup it should lose — an agent "remembers" an
old model name or a retired port because nothing contradicted it. Every operator
hits this; the fix (seed the truths you already know at `confidence=verified`)
existed only as private Project Sparks tooling.

**What changed (additive — new `tools/`, no service-code behavior change):**
- `tools/seed-facts.py` — generalized loader. Reads a YAML of
  `(entity, attribute, value)` claims and asserts each as a Fact. Idempotent:
  re-runs skip matches, report contradictions, and write nothing in `--dry-run`.
  Runs on the bundled `httpx` + `pyyaml` (no new deps). Local-first
  (`MNEMO_URL` default `http://127.0.0.1:50001`); optional `MNEMO_AUTH_TOKEN`
  sent as `X-API-KEY` for auth-enforcing (non-loopback) deployments.
- `tools/seed-facts.example.yaml` — worked example with generic role names,
  including the high-value "retired entity" supersession pattern.
- `tools/seed-facts-post-commit.sh` + `tools/seed-facts-nightly.sh` — opt-in git
  post-commit hook and nightly cron that re-seed when the YAML changes.
  Self-contained, env-configurable, no scheduler assumptions.
- `tools/README.md` — quick start, env reference, idempotency/conflict notes.
- `robot.install` gains a `facts_seed` block (disabled by default). When
  enabled, `robot-install.sh` runs the seeder after the smoke test and can
  install the post-commit hook and/or nightly cron. Best-effort: a seeding
  hiccup is reported in its own `facts_seed` step but never fails the install.
- `robot.info` / `llms.txt` refreshed: version bumped to match the package
  (the manifest had drifted to 3.1.0), `facts_seed` documented in the install
  block, a new common-question on seeding, `pyyaml` added to the dependency list.

## v3.2.0 (2026-05-29) — dreamer: opt-in git-sync wedge

**The problem.** The nightly Dreamer runs `mnemo-dream.py` from a checkout on
the host machine. Two drift modes are invisible to it: (1) the Dreamer's own
checkout going stale or divergent from the repo (this actually happened — a
checkout drifted 35 commits behind with uncommitted local edits, so the live
Dreamer silently lacked features that had shipped), and (2) a brain/plan repo
edited on one machine but never pushed, so the next machine pulls stale state.
The facts seeder closes recall-side drift but can't see git state.

**What changed (additive, opt-in, default-off):**
- New `check_git_sync()` in `mnemo-dream.py` reports, per watched repo, whether
  the working tree is dirty, has unpushed commits, or is behind its upstream.
  Upstream is resolved via `@{u}` so it works whether the branch tracks
  `origin/main` or `origin/master`.
- Watched repos default to the Dreamer's own checkout plus the brain repo when
  `BRAIN_DIR` is set; `MNEMO_DREAM_GIT_SYNC_REPOS` (comma-separated paths)
  overrides.
- Results are always logged and appended to the printed dream report; drift
  (any `⚠️`) is also pushed to the bus + Discord webhook via `notify_git_sync()`,
  mirroring the existing `notify_contradictions` best-effort contract. Clean
  nights stay quiet.
- Gated behind `MNEMO_DREAM_GIT_SYNC_CHECK` (`1`/`true`/`yes`). Fully
  best-effort: every git call is timeout-bounded and exception-guarded, so the
  check can never crash the dream run.

**Scope note.** Each checkout only sees its *own* local git state. An
artforge-side check catches "behind remote" and that host's own dirty/unpushed
state; catching another machine's *uncommitted* edits requires running the
check on that machine too. No server/API change — Dreamer script only.

## v3.1.3 (2026-05-28) — auth: clients authenticate with `MNEMO_AUTH_TOKEN`

Defense-in-depth on top of network controls (firewall / loopback bind). The
auth middleware already shipped — when `server.auth_token` is set, every
endpoint except `/health` requires the token via either `X-API-KEY` or
`Authorization: Bearer`. This release teaches the bundled clients to send it,
so token enforcement can be enabled without breaking the mesh.

**Clients now send the token (opt-in — silent when no token is present):**
- **MCP bridge** (`integrations/mcp-bridge/server.js`) — reads
  `MNEMO_AUTH_TOKEN` from env, else `~/.mnemo-auth-token` (mode 0600), and
  sends it as `X-API-KEY` on every request. Reading from a single dotfile
  keeps the secret out of each agent's MCP config.
- **Dreamer** (`mnemo-dream.py`) — sends the token on its `/writeback` and
  `/facts` calls.

**Enabling auth (safe rollout):** clients can be configured to *send* the
token before the server *requires* it — an unset `server.auth_token` ignores
the header. Once all clients are sending, set `server.auth_token`
(e.g. `auth_token: ${MNEMO_AUTH_TOKEN}`) and restart. Rollback is a one-line
config removal plus restart.

## v3.1.2 (2026-05-28) — hardening: batch/live breaker isolation, body-size guard, requirements pin

Three hardening fixes surfaced by a security review.

**1. Batch writes no longer share the live embedding circuit breaker.**
The nightly dreamer (`mnemo-dream.py`) POSTs its synthesized memory to
`/writeback`, which embedded through the same `ResilientEmbedding.embed()`
— and the same `CircuitBreaker` — that guards the live `/context` read
path. A large or failing batch could trip the breaker (poisoning live
reads for the cooldown window) or be blocked by an already-open one. This
is the exact batch-vs-live breaker-sharing failure we hit once before.
- `ResilientEmbedding.embed()` gains a keyword-only `use_breaker: bool = True`.
  When `False`, it runs the same primary→fallback adaptive chain but never
  consults or mutates the breaker, and never perturbs the provider-health
  flags reported by `/health`.
- `WritebackRequest` gains a `batch: bool = False` field; the `/writeback`
  handler embeds with `use_breaker=not req.batch`.
- The dreamer now sends `batch: true`.

**2. Request body-size guard (DoS).** Added `ServerConfig.max_body_bytes`
(default 16 MiB, `0` disables) and a middleware that rejects oversized
payloads with `413` before they get embedded, indexed, or written to disk.
No legitimate memory write approaches the limit.

**3. `requirements.txt` realigned to `pyproject.toml`.** The stale file
listed `fastapi>=0.104.0` (no `!=0.136.3` exclusion — would resolve to the
MAL-2026-4750 release) and omitted the `sqlite-vec` runtime dep entirely.
Now mirrors `pyproject` with the security pins; `pyproject` remains canonical.

## v3.1.1 (2026-05-25) — Starlette 1.0 refactor + PYSEC-2026-161 pin

**The problem.** PYSEC-2026-161 (Host-header bypass in Starlette < 1.0.1)
shipped with no 0.x backport — the only fix is moving to the 1.x line.
Until now Starlette was a transitive dep through FastAPI with no floor
constraint, so the server could resolve to a vulnerable version. Real-world
exposure is bounded (both deploys are Tailscale-private or localhost), but
the deprecated lifecycle APIs that Starlette 1.x flags would eventually
break us anyway.

**What changed:**
- `pyproject.toml`: added explicit `starlette>=1.0.1` dependency. Closes
  the resolver gap where the security pin could be bypassed by anything
  installed alongside.
- `agentb/server.py`: migrated `@app.on_event("startup")` (deprecated in
  Starlette 1.x, removed in a future release) to the FastAPI lifespan
  asynccontextmanager pattern. The startup banner and the
  `maintenance_loop()` task launcher moved into the new `lifespan()`
  closure inside `create_app()`. The conditional `@app.middleware("http")`
  auth decorator was left untouched — it still works under Starlette 1.1.0
  without warnings. CORS middleware likewise stays on `app.add_middleware`.

**Verified before deploy.** Throwaway venv with `starlette==1.1.0`,
`fastapi==0.135.1`: `create_app()` returns clean under
`-W error::DeprecationWarning`, lifespan fires the banner on TestClient
startup, `/health` returns 200, and all 106 existing tests pass.

No HTTP API or MCP tool signatures changed. The `/health` endpoint now
reports `"version": "3.1.1"`.

## v3.1.0 (2026-05-23) — Mem0 bridge retired

The optional Mem0 cloud-deep fallback path has been removed. Mnemo Cortex
is now local-first only — no cloud memory fallback. This was an opt-in
feature off by default since the bridge shipped; no deployment had it
enabled in production. Removed code paths are preserved in git history
and the bridge module is retained at `agentb/mem0_bridge.py.retired-20260523`
per the archive-don't-delete doctrine.

**Why:** Mnemo's local performance (sub-100ms recall, 80% compaction
ratio, cross-agent dreaming) made the comparison race unnecessary. The
"and Mem0, not instead of Mem0" framing no longer matches the project's
direction.

**What changed:**
- `agentb/server.py`: removed conditional `from agentb.mem0_bridge import Mem0Bridge` block and the two MEM0 retrieval/write blocks in `/context` and `/writeback` endpoints. `cache_hits["MEM0"]` no longer appears in `/context` responses.
- `agentb/config.py`: removed `Mem0Config` dataclass, `AgentConfig.mem0_user_id` + `.mem0_fallback_only` fields, `AgentBConfig.mem0` field, `resolve_mem0()` function, and the corresponding load-time mappings. Any `mem0:` block in `~/.agentb/config.json` is now silently ignored.
- `agentb/mem0_bridge.py`: renamed to `agentb/mem0_bridge.py.retired-20260523`.
- `mnemo-dream.py`: log message updated from "L2 + Mem0" to "L2" to reflect single-target writeback.
- `README.md`, `llms.txt`: removed "Works with Mem0" section, Mem0 Bridge feature row, and `└── Mem0 Bridge` line from architecture diagram. Inspirations section keeps the Mem0 acknowledgment as historical credit. Competitor-comparison statements (Mem0/Zep/Letta) stay.

No HTTP API or MCP tool signatures changed. Existing clients see identical
request/response shapes minus the optional `cache_hits["MEM0"]` key.

## v3.0.0 (2026-05-21) — Version rebrand: v2.12.0 → v3.0.0

No code changes. This release re-tags what shipped as `v2.12.0` (Phase 3
Facts + Confidence, embedding hosted fallback, Dreamer rehab) as `v3.0.0`
to align with the public announcement.

The server app version (formerly tracked independently as `0.8.0`) is
unified with the package version starting here — both are now `3.0.0`.
README header and health-output examples updated to match.

See the v2.12.0 entry below for the full feature set in this release.

## v2.12.0 (2026-05-20) — Phase 3 Facts + Confidence, Embedding hosted fallback, Dreamer rehab

Three meaningful additions in one release. Server app version bumps from
`0.7.0` to `0.8.0`.

### Phase 3 — Structured Facts Table + Three-State Confidence

**The gap this closes.** Mnemo today treats every memory as text+tags
retrieved by FTS5 or vector similarity. That's the right tool for "what
did we decide about X" — fuzzy recall over prose. It's the wrong tool
for "what is the agent's location?" That's a key-value lookup
pretending to be a search. The Peter Widget name-recall failure was the
canonical case: a structured fact lookup got routed through semantic
search and returned wrong answers because the stored words didn't
overlap the query.

Facts also need confidence. Today a verified-from-source claim and a
hallucinated guess look identical in storage. When recall returns hits,
callers can't tell which are solid. Discord-architecture flip-flops
(three contradictory claims, all stated with equal confidence) become
invisible.

**What ships.**

- New SQLite store at `~/.agentb/facts.sqlite` (shared global, WAL mode).
  Two tables: `facts` (composite PK `(entity, attribute)`, one current
  value per pair) and `fact_history` (append-only audit log of every
  change). Schema auto-creates on connect — `CREATE TABLE IF NOT EXISTS`
  on every connection so the file can be deleted/recreated without a
  service restart.
- Three-state confidence: `verified > high_probability > false`.
  Promotion ladder enforced — `verified` only overwritten by another
  `verified` (with audit trail), lower confidence rejected if existing
  is higher.
- Six new HTTP routes: `GET /facts/{entity}/{attribute}`,
  `GET /facts?entity=&attribute=&value_contains=&confidence=`,
  `POST /facts`, `POST /facts/demote`,
  `GET /facts/history/{entity}/{attribute}`, `GET /facts/contradictions`.
- Four new MCP bridge tools: `mnemo_fact_get`, `mnemo_fact_query`,
  `mnemo_fact_save`, `mnemo_fact_demote`. The demote tool exists because
  the promotion ladder otherwise blocks `verified → false` transitions
  when the correct replacement value isn't yet known.
- Evidence source uses a prefix convention for pseudo-structure without
  schema enforcement: `memory:<id>`, `commit:<sha>`,
  `file:<path>:<line>`, `statement:<who>`, `bus:#<id>`, `dream:<date>`,
  `contradicted_by:<source>`.

**Dreamer Stage 0.5 — automated fact extraction.** Nightly Dreamer gains
a stage between harvest and synthesis that calls the LLM with a strict
conservative-only-direct-statements prompt to extract `(entity, attribute,
value)` triples and POST them to `/facts` with
`confidence='high_probability'`. Auto-capture entries (bridge captureCall
flushes, JSONL sync messages) are filtered before extraction — they're
tool-call logs, not stated facts. Conservative extraction is load-bearing
(not a tuning knob); loosening to inferred relationships is a deliberate
later decision driven by measured false-positive data.

**Contradiction notification.** When Stage 0.5 extracts a fact that
conflicts with an existing `verified` fact, the spec's promotion ladder
correctly rejects the overwrite — but silent rejection means
contradictions pile up and nobody reviews them. v2.12.0 batches all
per-run verified-vs-extracted conflicts and posts at end of Dreamer run
to two optional channels (both opt-in via env vars, both gracefully skip
when unset):

- Bus message via HTTP to a busmaster/dispatcher of your choice.
  Requires `MNEMO_DREAM_BUS_URL` + `MNEMO_DREAM_BUS_FROM` (registered
  sender agent name) + `MNEMO_DREAM_BUS_TARGETS` (comma-separated
  registered receivers). Envelope shape matches the
  `github.com/GuyMannDude/disco-bus` mesh spec.
- Discord webhook via `MNEMO_DREAM_DISCORD_WEBHOOK`. Direct human
  visibility without waiting for an agent to surface.

One batched message per cron run, never per-contradiction. Quiet nights
produce no notification.

**Cost.** Stage 0.5 adds one LLM call per agent per night to the
Dreamer pipeline. Per-night dream cost roughly doubles from $0.0013 to
$0.003 — still rounding error.

**Tests.** 23 new unit tests in `tests/test_facts_store.py` covering
happy paths, normalization, all promotion-ladder branches, demotion
edge cases, query filters, and persistence.

### Embedding hosted fallback

`agentb/providers.py:GoogleEmbedding.embed()` now reads
`self.config.extra.output_dimensionality` and passes it through. This
enables a fully working hosted fallback for the local Ollama embedding
primary: Google's `gemini-embedding-001` outputs 3072 dims natively but
supports Matryoshka truncation. Configure the fallback with
`extra.output_dimensionality: 768` to match the locked sqlite-vec store
width without dim-guard trips. See `agentb.yaml.example` for the full
shape. Closes the "if Ollama dies, every Mnemo recall 500s" gap flagged
in v2.11.5 task notes.

### Dreamer pipeline rehab

`mnemo-dream.py` had been silently dark since 2026-05-13 due to three
cascading failure modes — token explosion (4000+ accumulated memories
sent to gemini-2.5-flash as one prompt = ~6M tokens, model caps at 1M);
env file gap during the v2.10.0 cutover; and a path mismatch where the
script read from `~/.agentb/memory/<agent>/` (pre-cutover layout) but
memories had moved to `~/.agentb/agents/<agent>/memory/` (current
layout). v2.12.0 fixes all three:

- Path migration: harvest walks the current `~/.agentb/agents/<agent>/memory/`
  layout. Agent auto-discovery enumerates the directory at runtime;
  `MNEMO_DREAM_AGENTS` env var pins a specific list for installs that
  want explicit control.
- Two-stage map-reduce synthesis: per-agent partial summary first
  (cheap), then joint cross-agent rollup of summaries (also cheap).
  Per-call token usage is bounded; the 1M-context limit is never
  approached regardless of corpus size.

### Other

- `mnemo-cortex 0.8.0` server app version (was 0.7.0).
- Agent list in `MNEMO_DREAM_AGENTS` and bus envelope `MNEMO_DREAM_BUS_FROM`/
  `MNEMO_DREAM_BUS_TARGETS` are explicit env vars rather than hardcoded.

---

## v2.11.5 (2026-05-19) — Adaptive truncation on live recall (input-too-long != provider down)

**Problem.** Opie reported intermittent 503s from `mnemo_recall` / `mnemo_search`
on cross-agent search: `Embedding unavailable: All embedding providers failed
(primary + all fallbacks)`. Writes succeeded; only recall flapped. He
suspected Ollama was crashing or overloaded.

Diagnostics on artforge ruled that out — Ollama healthy (up 1d10h, peak 1GB,
GPU idle), nomic-embed-text loaded and responding instantly. The smoking gun
was in `journalctl -u ollama`: a rapid-fire burst of HTTP 400s clustered at
Opie's exact session time, with reason `llm embedding error: the input
length exceeds the context length`. Same class of bug v2.11.3 fixed for
the backfill path — but the live recall path had no equivalent shield.

**Root cause.** `ResilientEmbedding.embed()` (`agentb/providers.py`) treated
a 400 (input too long) the same as a 503 (provider down):

1. Primary 400s on oversized input.
2. Wrapper records a circuit-breaker failure (wrong — provider is fine).
3. Walks the fallback chain. Each fallback receives the same oversized
   input and also 400s with the same length error.
4. Final: `RuntimeError("All embedding providers failed")`, which the
   `/context` endpoint surfaces as a 503 to the caller.

The wrapper conflated input-property errors with provider-state errors.
v2.11.3's `embed_with_adaptive_truncation` solved this for backfill at the
call-site level; v2.11.5 lifts the same idea into the resilient wrapper so
all 8 `embedder.embed()` call sites in `server.py` (`/context`, `/preflight`,
`/writeback`, persona archive, etc.) get the fix for free.

**Fix.** `agentb/providers.py`:

- New `ResilientEmbedding._try_embed_adaptive(provider, text)`: invokes one
  provider, halves the input on HTTP 400 down to a 500-char floor, retries
  on the same provider. Re-raises anything that isn't a 400, or a 400 below
  the floor.
- `ResilientEmbedding.embed(text)` now calls `_try_embed_adaptive` for the
  primary and for each fallback. Halving stays on a single provider (it's
  an input issue, not a provider issue) and **does not record a circuit-
  breaker failure** for input-too-long. Real provider failures (503, timeout,
  connection refused, etc.) still failover and still trip the breaker.

**Why it lives in the wrapper, not at each call site:** every server-side
embed path benefits without per-site changes, and the wrapper is the
correct place to decide "is this a property of the input or a property of
the provider." Putting the logic at call sites would have meant patching 8
places and remembering to patch the 9th.

**Tests** (`tests/test_agentb.py::TestResilientEmbedding`):

- `test_400_halves_and_succeeds_on_primary` — primary 400s once, halves,
  succeeds. No failover.
- `test_400_does_not_trip_circuit_breaker` — three 400-then-recover cycles
  do not open the breaker.
- `test_400_at_min_chars_falls_over_to_fallback` — primary 400s even at
  the floor, fallback handles it.
- `test_non_400_error_is_provider_failure` — a 503 on primary fails over
  immediately (one call, no halving).

All 6 ResilientEmbedding tests green; 95/96 in the full agentb suite (the
one failure is in `tests/passport/test_validation.py`, pre-existing,
unrelated to the embedder).

**Deploy.** Pull on artforge's `mnemo-cortex-stage` (same branch); restart
`mnemo-cortex.service`. The bridge on each agent is unaffected.

## v2.11.4 (2026-05-19) — Session IDs in host-local time, not UTC

**Problem.** Session IDs were generated with `new Date().toISOString()` and
the date prefix was stamped from that UTC string. Every other timestamp the
agents write — `active.md` dates, brain commit messages, kickstart filenames
— uses host-local time (America/Los_Angeles for IGOR + artforge). The
session ID was the sole exception. After 17:00 PT the UTC date has already
rolled to "tomorrow," producing IDs like `opie-2026-05-20-00-22-53` while
the rest of the brain still says `2026-05-19`. Opie spotted the drift mid-
session.

**Fix.** `integrations/mcp-bridge/server.js` — added `localTimestamp()` and
`localDateOnly()` helpers near the `sessionId` declaration; replaced all
four UTC-derived call sites:

- Line ~640 — `mnemo_save` session_id fallback
- Line ~741 — session bootstrap (the primary site)
- Line ~1098 — `session_end` session_id fallback
- Line ~1129 — brain commit message date

Format unchanged (`YYYY-MM-DD-HH-MM-SS`), so existing consumers treat new
IDs identically to old ones. Old IDs in the Mnemo store stay as-is; this
is a forward-only correction.

**Deploy.** Every agent picks up the fix on its next restart of the bridge
process: CC at next `claude` session start, Opie at next full Claude Desktop
quit + relaunch, Rocky at next `hermes` launch, nurse on artforge after
`systemctl --user restart` of its bridge unit. No artforge-side mnemo
service changes — this is bridge-local.

## v2.11.3 (2026-05-16) — Adaptive truncation + circuit-breaker bypass on backfill

Two more failure modes surfaced during the artforge deploy of v2.11.0–2:

1. **Static caps don't fit token-dense content.** v2.11.1 capped backfill
   input at 6000 chars; v2.11.2 dropped that to 4000 after 6000 still 400'd
   on opie's path-heavy wiki FILE INDEX batches. Even 4000 fails on some
   entries (long UUID-laden URIs tokenize at ~1 char/token). 3000 worked on
   the worst observed cases. But a constant cap will always be wrong for
   *some* content — the right answer is adaptive retry.

2. **Backfill shared the embedder's circuit breaker with live `/context`
   queries.** When three consecutive 400s tripped the breaker mid-backfill,
   every subsequent embed call — including for live recall — was skipped
   instantly until the 60s cooldown elapsed. Backfill was poisoning the
   service it was meant to upgrade.

This release fixes both:

- **`agentb/vec.py`** — `embed_with_adaptive_truncation()` catches HTTP 400
  from the embed call and retries with input halved (down to a 500-char
  floor). Returns the vector AND the text that was actually embedded so
  `vec_sources.text` stays consistent with the vector. Backfill uses it by
  default (`adaptive=True`); tests can flip it off when using synthetic
  embedders that don't raise httpx errors.
- **`agentb/server.py`** — `/vec/backfill` now passes `embedder.primary.embed`
  rather than the resilient wrapper. Per-entry failures stay per-entry; the
  shared circuit breaker is never touched by backfill, so a long batch over
  heterogeneous content can no longer poison live recall.
- **`agentb/vec.py`** — backfill stats now include a `truncated` counter so
  the response and logs report how many entries needed adaptive halving.
- **`tests/test_vec.py`** — four new tests cover the halving behavior, the
  500-char min-floor giveup, propagation of non-400 errors, and the
  truncated-counter accounting through `backfill()`.

**Production result.** After this release the artforge opie tenant backfills
cleanly — adaptive truncation eats the dense entries, no circuit breaker
flips, live queries unaffected.


## v2.11.2 (2026-05-16) — Drop backfill input cap to 4000 chars (superseded)

Follow-up to v2.11.1. The 6000-char cap still 400'd on production data:
opie's wiki FILE INDEX BATCH entries are path-heavy (long file URIs +
UUIDs + hashes), and that content tokenizes much denser than typical
English prose. A 6000-char input produced more tokens than nomic-embed
-text's 2048-token window could hold, so the same circuit-breaker
cascade re-occurred. Direct test confirmed 4000 chars succeeds where
6000 fails on the same entries. Dropping the cap to 4000.

Superseded same day by v2.11.3, which moved from "pick the right constant"
to "adapt per entry" and isolated the failure surface from live queries.


## v2.11.1 (2026-05-16) — Backfill survives oversize memory entries

Discovered during the artforge deploy of v2.11.0. The `opie` tenant has
auto-generated "FILE INDEX BATCH" memories — wiki-ingest output with 30
file paths per entry, several thousand to seventeen thousand characters
of text. nomic-embed-text accepts ~2048 tokens and returns HTTP 400 on
anything past that. Five consecutive 400s trip the embedder's circuit
breaker, and the rest of the backfill (2663 of 2666 entries for opie)
fails instantly without an embedding even being attempted.

This patch caps `iter_memory_entries`' text output at
`MAX_EMBED_INPUT_CHARS = 6000` (a safe margin under nomic's actual
context length) and emits a per-entry warning when truncation happens.
The truncated text is what gets stored in `vec_sources.text` so the
source row stays consistent with the vector. The lost tail of a 17 k
character file-index batch is mostly redundant path prefixes — a
6 k-char prefix retains enough signal for semantic recall.

This is a backfill-side fix. `/writeback` already wraps its embed call
in a try/except that downgrades to a warning, so live writes degrade
gracefully on oversize input rather than 5xx'ing the caller. A future
release will lift truncation into the embedding provider so writeback
and backfill share the same cap.

**Production result.** Re-ran the artforge backfill: rocky 168/168,
cc 1411/1411, opie 2666/2666. All three tenants now have a complete
vec index. Total Ollama wall time across all three agents ~5 minutes.

- `agentb/vec.py` — `MAX_EMBED_INPUT_CHARS` constant + truncation in
  `iter_memory_entries` with per-entry warning log.
- `tests/test_vec.py` — `test_iter_memory_entries_truncates_oversize`
  asserts the cap is applied and the warning fires.


## v2.11.0 (2026-05-16) — sqlite-vec vector index (Mnemo v4 Phase 2)

Before this release, vector recall was a linear scan. Every `/context`
call read every memory bundle from disk, computed cosine similarity in
Python, and ranked the result. At 1,398 production memories the L1/L2/L3
chain works; at 14,000 it doesn't. The index needed to live next to the
memories, not be rebuilt from JSON on every read.

This release adds an indexed sqlite-vec table per agent. The existing
L1 (project precache) and L2/L3 (linear scans) tiers stay — the new VEC
tier slots between them and answers semantic recall in milliseconds even
on the full corpus.

**What's new in `agentb/`.**

- **`agentb/vec.py`** — new module. `VecStore` wraps a per-tenant SQLite
  file with two tables: `vec_sources(memory_id, text, source_file, created_at)`
  and `vec_embeddings USING vec0(memory_id, embedding FLOAT[768])`. Source
  text and vectors are stored separately so the embedding index is
  rebuildable without touching memory bundles (Open Brain's
  source/vector separation principle). Dimension is locked to 768 —
  matched to `nomic-embed-text`, the default primary embedder. A vector
  of the wrong dimension raises `VecDimMismatch` and refuses the write
  rather than silently dropping data; loud failure beats silent vector
  loss (Vapor Truth doctrine).
- **`agentb/vec.py`** — auto-detected operating modes. `detect_mode(memory_dir)`
  returns `migration` when JSON entries already live on disk and `clean`
  otherwise. Existing installs upgrade in place: their bundles stay as
  the source of truth and a one-shot backfill populates the vec index.
  Fresh installs initialize empty. The user never picks a mode.
- **`agentb/vec.py`** — `backfill(store, memory_dir, embed)` walks the
  memory directory, re-embeds canonical `summary + key_facts` text per
  bundle, and upserts into the vec index. Idempotent (skips already-indexed
  ids) and tolerant (continues past per-entry embedding failures and
  malformed files). Returns counters for `total / embedded / skipped /
  failed / elapsed_sec`.
- **`agentb/server.py`** — `TenantManager` now constructs a `VecStore` at
  `<data_dir>/vec_index.sqlite` for every agent and records the detected
  mode. `/writeback` reuses the embedding it already computed for the L2
  tier and upserts it into the vec index in the same transaction. The
  `/context` pipeline gains a VEC tier between L1 and L2 — when the vec
  index has data, the query embedding runs against vec0's k-NN, hits are
  wrapped as `ContextChunk(cache_tier="VEC")`, and `cache_hits["VEC"]`
  surfaces in the response. L2/L3 still run when VEC doesn't return
  enough chunks; nothing else in the chain changed.
- **`agentb/server.py`** — `GET /vec/status?agent_id=X` reports mode,
  indexed count, on-disk memory count, and db path for the tenant.
  `POST /vec/backfill?agent_id=X` runs the backfill walk on demand and
  returns the stats dict. Use this once on upgrade for existing installs;
  dreaming can call it nightly for ongoing maintenance.
- **`pyproject.toml`** — adds `sqlite-vec>=0.1.6` as a runtime dependency.
- **`tests/test_vec.py`** — new test module. Sixteen tests cover store
  init, upsert/replace/delete, dimension-guard rejection (write and
  query paths), mode detection across empty / json-present / missing
  directories, `iter_memory_entries` (canonical text shape, empties
  skipped, corrupt files tolerated), backfill (single-pass, idempotent,
  failure-tolerant), and the spec's canonical semantic-over-keyword
  scenario.

**Verified on the production corpus.** Backfilled 1,398 cc-agent memory
bundles in 86.5s (~62 ms/entry, Ollama-bound) and observed vec0 k-NN
queries returning top-3 in 3–4 ms over the full set. The same query
shape against the legacy linear-scan path touches every bundle on every
call.

**Upgrade path.** `pip install --upgrade mnemo-cortex`, restart, then
`POST /vec/backfill?agent_id=<your-agent>` once. The vec index appears
alongside `memory/` inside each agent data directory. Memory bundles
stay where they are. Nothing else changes for the user.


## v2.10.0 (2026-05-16) — Provenance & decay land in the open-source core

The MCP bridge announced provenance & decay support back in v2.8.0, but
the Python core that stores memories never received the matching code.
Internal deployments ran a hand-maintained fork while the published
package shipped a pre-provenance backend. Bridge sent the fields, the
backend ignored them.

This release closes that gap. One source of truth.

**What's new in `agentb/`.**

- **`agentb/provenance.py`** — new module. `VALID_SOURCES`,
  `VALID_CATEGORIES`, `DECAY_THRESHOLDS`, `DEFAULT_HIDDEN_CATEGORIES`, the
  regex `PROVENANCE_PATTERNS`, `suggest_category(text)`, and
  `compute_stale_warning(category, created_at)`.
- **`agentb/server.py`** — `WritebackRequest` adopts `source`, `category`,
  `additional_tags`. `WritebackResponse` returns `category_used`,
  `category_suggested`, `category_match_keywords`, `source_used`.
  `ContextRequest` adopts `source`, `category`, `exclude_categories`,
  `exclude_stale`, `max_age_days` filters. `ContextChunkResponse` surfaces
  `provenance_source`, `category`, `additional_tags`, `age_days`,
  `stale_warning`. Writeback runs the regex auto-suggester when no
  category is given and persists `schema_version: 3` on every record.
  `keep_chunk()` applies the filter set across HOT/L1/L2/L3 with 3× over-
  fetch so post-filter trims don't leave callers short. `session_log` is
  hidden by default — pass `exclude_categories=[]` to disable.
- **`agentb/cache.py`** — `ContextChunk` gains optional v3 fields. `L2`
  search reads `metadata.provenance_source` / `metadata.category` /
  `metadata.additional_tags` and computes `age_days` + `stale_warning` per
  chunk. `l3_scan()` does the same straight off the memory_entry record.
- **`agentb/config.py`** — `AgentConfig` adds `mem0_user_id` and
  `mem0_fallback_only` overrides. New `resolve_mem0(cfg, agent_id)` helper
  routes per-agent Mem0 traffic. Two common shapes — agents sharing a
  Mem0 user namespace, or each agent owning its own — both expressible
  in `agentb.yaml`:

  ```yaml
  agents:
    primary-agent:
      mem0_user_id: primary
      mem0_fallback_only: false   # always query Mem0 alongside local
    secondary-agent:
      mem0_user_id: shared        # writes/reads against the same Mem0 user
      mem0_fallback_only: true    # only hit Mem0 when local misses
    tertiary-agent:
      mem0_user_id: shared
      mem0_fallback_only: true
  ```

**Backward compatibility.** Old records (no v3 fields on disk) load
without issue — `keep_chunk` treats unset fields as "pass" when no filter
is active. Old callers that don't pass v3 params on writeback get
`source: inferred` + the auto-suggested category. The on-disk field name
`provenance_source` in L2 metadata stays as it is — no migration script
needed. Strict source filter (`source=user`) drops pre-v3 chunks on
purpose: they have no provenance to evaluate.

**Decay thresholds (days).** Topology warns at 30, stale at 90.
current_state and unknown warn at 90. Relationship warns at 180.
session_log warns at 90. Doctrine, incident, identity, decision are
perpetual — never stale. Override via env: `MNEMO_DECAY_TOPOLOGY_WARN_DAYS`,
`MNEMO_DECAY_RELATIONSHIP_WARN_DAYS`, etc.

**FastAPI app version** bumps to `0.7.0` (`agentb/server.py`); package
version (`pyproject.toml`) bumps to `2.10.0` to match.

**`mnemo_v2/` retired.** The repo previously carried a parallel
conversation-archive product under `mnemo_v2/` — SQLite + FTS5 over
message transcripts with leaf/condensed summary compaction. It never
shared callers with the memory engine in `agentb/`: nothing imported
from it, `install.sh` didn't deploy it, the MCP bridge didn't route to
it, and `tests/test_smoke.py` was its only consumer. Two parallel
servers under one repo confused readers about which path was "the"
backend. Removed (`mnemo_v2/`, `tests/test_smoke.py`, the deprecated
`integrations/claude-code/mnemo-watcher-cc.sh` shim that targeted it,
plus the `pyproject.toml` and `scripts/wheel-smoke-test.sh` references).
If conversation compaction is wanted in the future, building it on
`agentb/` directly is simpler than maintaining a parallel server.

---

## v2.9.0 (2026-05-15) — Developer Dump (Mnemo v4 Phase 1)

First piece of the Mnemo v4 roadmap. Adds bridge-level JSONL capture of
every MCP tool call across all agents that route through the shared MCP
bridge (CC, Opie, Rocky, Hermes, Claude Desktop, anything else). Default
**off** — no surprise data collection for public users. Flip on with one
env var.

**Problem this solves.** When a tool call silently fails (Peter Widget
went dark for hours and nobody noticed), there's no trace to look at. The
bridge knew every detail of what happened — tool name, params, response,
latency, success/failure — and threw it all away. Same loss when you want
training data, a debugging trail, or to understand why an agent
flip-flopped three times on the same answer.

**What ships.** A new `dump.js` module in the MCP bridge that wraps every
tool handler with a writer. One monkey-patch on `server.registerTool`
covers all 18 existing tools and any future additions. Output is JSONL,
one file per agent per day, human-greppable with `jq`:

```bash
# Turn it on for your bridge
export MNEMO_DUMP=on
# (optional) custom dir, default ~/.mnemo-cortex/dumps
export MNEMO_DUMP_DIR=~/dumps
```

```jsonl
{"ts":"2026-05-15T00:00:00.000Z","kind":"header","schema_version":1,"mnemo_version":"2.9.0","agent_id":"rocky"}
{"schema_version":1,"ts":"2026-05-15T20:14:33.123Z","kind":"tool_call","agent_id":"rocky","tool":"mnemo_save","params":{...},"response":{...},"latency_ms":47,"ok":true}
{"schema_version":1,"ts":"...","kind":"tool_call","agent_id":"rocky","tool":"mnemo_recall","params":{...},"response":null,"latency_ms":12,"ok":false,"error":"ECONNREFUSED"}
```

**Failure capture.** Handlers in the bridge catch internally and return
`{isError: true}` instead of throwing — the dump still records those as
`ok: false` with the error message extracted from the response text. Real
thrown errors are also captured and then re-thrown unchanged.

**Fail-loud on write errors.** If the dump directory becomes unwritable
(disk full, permission flip), the writer logs `[MNEMO DUMP FAIL]` to
stderr once per failure streak. Tool dispatch keeps working — the dump
never breaks the bridge.

**CLI for inspection** (server-side, via `mnemo-cortex`):

```bash
mnemo-cortex dump list                  # all dump files, size + line count
mnemo-cortex dump tail rocky            # live-tail today's rocky dump
mnemo-cortex dump tail rocky --no-follow # one-shot print
```

**Zero overhead when off.** `dump.wrap()` returns the original handler
unchanged when `MNEMO_DUMP=off` (the default). No allocation, no closure,
no measurable cost.

**Schema versioning.** Every line carries `schema_version: 1`. Future
Phase 1.5+ additions (per-agent message capture, custom content filters)
will bump the schema cleanly.

**Tests:** 10 new tests in `dump.test.js`, all passing — covers off-mode
no-op, on-mode header+event, two-agent isolation, day rollover, write-
failure handling, success capture, isError capture, thrown-error capture,
disabled passthrough, and `listDumps()`. Runs without a Mnemo server.

**Scope discipline.** Phase 1 only captures what the bridge sees — MCP
tool traffic. Agent-side messages (user prompts, agent text responses,
raw Claude API exchanges) live in agent processes and need per-agent
hooks. That's the Phase 1.5 frontier. See
`brain/mnemo-v4-phase1-dump-spec.md` in `sparks-brain-guy` for the design
rationale; bus #223 for the pressure-tests that produced it.

Version alignment: this release also bumps `pyproject.toml` (was 2.7.1)
and the CLI `--version` string (was 2.6.4) to match the CHANGELOG /
bridge versions. They had drifted across the last few releases.

---

## v2.8.2 (2026-05-15) — Installer hardening (non-interactive + DRY_RUN fixes)

Two installers had bugs that silently broke `curl | bash` and CI workflows.
Found while auditing why a community user reported install trouble.

**Fix 1 — `integrations/hermes/install.sh` hung in non-interactive mode.**

Hermes Agent's `hermes mcp add` (v0.12.0+) prompts *after* tool discovery
with "Enable all N tools? [Y/n/select]". The installer didn't pipe a
response, so any non-TTY run (curl|bash, CI, dotfile bootstrap, restricted
shell) hung there forever — or, on some shells, silently dropped the
config persist step. The user saw "✓ Connected!" and then nothing.

Now: the installer detects `[ -t 0 ]` at startup. In non-interactive mode
it pipes `yes Y` into `hermes mcp add` to auto-accept tool selection,
and honors env vars in place of the interactive prompts:

```bash
MNEMO_URL=http://localhost:50001 \
MNEMO_AGENT_ID=hermes \
MNEMO_SHARE=separate \
MNEMO_REPLACE=1 \
bash install.sh < /dev/null
```

Replace-existing requires explicit `MNEMO_REPLACE=1` in non-interactive
mode rather than silently overwriting a working config. Unreachable
Mnemo aborts loudly instead of wiring Hermes to a dead server.

**Fix 2 — `robot-install.sh` DRY_RUN leaked API keys to disk.**

`MNEMO_INSTALL_DRY_RUN=1` was meant to skip side effects, but step 3
(config + env file + data dirs) was never gated. A user testing the
installer with their real `OPENROUTER_API_KEY` set in the environment
would silently have that key written into
`~/.config/mnemo-cortex/mnemo-cortex.env` (mode 0600). Dry-run with a
real key was a foot-cannon.

Now: step 3 is wrapped in the same `DRY_RUN` guard as steps 2/4/5.
Dry-run reports the paths each step *would* write but produces zero side
effects on disk. Verified with `OPENROUTER_API_KEY=test-not-real
MNEMO_INSTALL_DRY_RUN=1 ./robot-install.sh` — no files created.

**Doc fixes alongside.** README clarifies that `robot.install` sets up
the **server only**; agent integrations live under `integrations/`.
Hermes integration README updated for the current 18-tool surface
(was 17 — `agent_startup` got added) and notes that the config entry
lands at `~/.hermes/profiles/<profile>/config.yaml` for profile-using
Hermes setups, not just `~/.hermes/config.yaml`.

## v2.8.1 (2026-05-13) — MCP bridge directory rename

`integrations/openclaw-mcp/` → `integrations/mcp-bridge/`. The bridge
code at the old path was never OpenClaw-specific — it's the generic
Node.js MCP server that every Mnemo Cortex integration (Claude Desktop,
Claude Code, OpenClaw, LM Studio, AnythingLLM, Agent Zero, Hermes Agent,
Ollama Desktop, etc.) spawns on stdio. The old directory name misled
new users; the new path tells the truth.

**Rename-only release. No functional change.** The 8 host-specific
integration directories all had their install scripts + config
examples + READMEs updated to point at the new path. Server.js +
package.json + CHANGELOG + tests moved with `git mv`.

**Back-compat:** the old path `integrations/openclaw-mcp/` is kept as
a thin stub — symlinks at `server.js` and `package.json` resolve to
the new location, plus a README explaining the move. Existing MCP
client configs pointing at the old path keep working without action;
update them at your convenience. Will be removed in a future major
version.

Full bridge release notes: [integrations/mcp-bridge/CHANGELOG.md](integrations/mcp-bridge/CHANGELOG.md)

## v2.7.1 (2026-05-04)

Public-release scrub. Mnemo Cortex was developed inside Project Sparks
against a specific multi-agent setup (CC, Rocky, Opie, BW, Cliff, Sparky,
Alice). The source carried that history in defaults, examples, system
prompts, and test fixtures. This release strips the customer/operator/agent
specifics so a fresh user gets a stock/default toolbox they can configure
for their own stack.

### Bridge (integrations/openclaw-mcp, 2.7.0 → 2.7.1)

- **`opie_startup` alias neutralized.** Was hardcoded with a multi-paragraph
  Opie-flavored identity prompt naming a specific operator, machine, and
  team. Now returns a minimal "you ran the deprecated alias, your identity
  lives in opie.md" header. Identity belongs in the brain lane file, not
  in bridge code. The alias still loads opie.md and forces agent_id=opie
  for back-compat — only the static identity block changed.
- **Tool descriptions made generic.** "Sparks Brain directory" → "brain
  directory ($BRAIN_DIR)". `write_brain_file` description no longer names
  specific lane files.

### Synthesis scripts

- **`mnemo-dream.py`**: agent list is now auto-discovered from
  `~/.agentb/memory/<agent>/` subdirectories at runtime. Override with
  `MNEMO_DREAM_AGENTS` env var (comma-separated). System prompt rewritten
  to be agent-agnostic — describes "a multi-agent workspace" without
  naming specific agents or their roles. The agents declare their roles
  through the memories themselves; the synthesizer reads them.
- **`mnemo-wiki-compile.py`**: agent aliases now load from
  `MNEMO_WIKI_AGENT_ALIASES` env var (JSON). Was a hardcoded map of
  Sparks-internal agent names. Discord token / channels paths default to
  `~/.mnemo-cortex/` (was `~/.sparks/`).

### Docs / examples

- **THE-LANE-PROTOCOL.md** task-shape examples now use generic slugs
  (`auth-rate-limit`, `builder`, `architect`) instead of project-specific
  ones (`hoffman-gmc-appeal`, named-agent assignees).
- **`integrations/hermes/README.md`** cross-agent example uses a generic
  "build agent" / "deploy issue" instead of a specific customer/incident.
- **`integrations/openclaw-mcp/README.md`** `MNEMO_AGENT_ID` examples use
  role-shaped names (`assistant`, `builder`, `researcher`).
- **`agentb/recall/parser.py`** docstring example bullets now use
  `@user` / `@builder` instead of named operator/agent.
- **README.md** Origin Story tightened — narrative pointer to
  `FINDING-MNEMO.md` for the full backstory; Credits section keeps the
  contributor list as project history but drops internal-infra
  references.
- **`tests/ongoing/daily-feed.sh`** synthetic test data fully rewritten —
  fictional company, generic agent roles, no real names, locations, or
  customers. The test-questions schema is preserved; only the content
  changed. Stale `tests/ongoing/test-questions.json` removed (the
  generator regenerates it on next run).

### Sparks Bus example agent cards

- Old cards (`bw.json`, `cc.json`, `cliff.json`, `opie.json`, `rocky.json`)
  named specific Sparks-internal agents and infrastructure (Tailscale
  hostnames, internal Discord channels). Replaced with three generic
  cards (`researcher.json`, `builder.json`, `architect.json`) — one per
  delivery method (Discord channel, subprocess, queue/pull). Same A2A
  shape, same Sparks-Bus delivery block format, no real identifiers.
- `sparks_bus/A2A.md` table updated to match.

### Minor

- All `HTTP-Referer` headers in OpenRouter calls now point at the public
  GitHub repo URL instead of the maintainer's personal site.
- `passport/config.py` skeleton example uses `GreenLeaf` (fictional)
  instead of `Hoffman Bedding` (real customer name from origin context).

## v2.6.5 (2026-05-01)

Two install-blocking fixes found while wiring Hermes Agent against the public
package. Both were silent in 2.6.4 — the package installed, but
`mnemo-cortex start` crashed at import time, and even if it had started, the
`--port` flag was dead code.

- **ImportError on startup fixed.** `agentb/server.py` imported `Mem0Config`
  from `agentb.config`, but the class was never defined there and
  `agentb/mem0_bridge.py` was never committed. Result: any fresh
  `pip install mnemo-cortex && mnemo-cortex start` died with
  `ImportError: cannot import name 'Mem0Config' from 'agentb.config'`. The
  Mem0 dataclass + AgentBConfig field + YAML loader + `Mem0Bridge` class are
  now present in the repo. Mem0 is opt-in (`enabled: false` by default), so
  users who don't configure Mem0 simply never trigger the upstream code path.
- **`--port` flag now overrides config.** `mnemo-cortex start --port 50002`
  previously captured the value but never passed it to the server subprocess
  — the bind port came exclusively from `agentb.yaml`'s `server.port`. The
  CLI now exports `MNEMO_PORT` to the subprocess env, and `agentb/server.py`
  honors it as an override over `cfg.server.port`. The yaml stays
  authoritative when the flag is omitted.

No 2.6.4 CHANGELOG entry exists; it shipped as a version bump without a
release note. Anything that landed between 2.6.3 and 2.6.5 is in `git log`.

## v2.6.3 (2026-04-27)

Audit-driven catalog polish (Opie's compliance pass). Two real fixes plus
one nice-to-have, all narrowed from a line-by-line check of the v2.6.2
bundle against the MCPB spec + Connectors Directory submission requirements.

- **`tools_generated: true`** declared in the manifest. The bridge
  conditionally registers up to 8 additional tools at startup based on
  `BRAIN_DIR` / `WIKI_DIR` presence, so the manifest tool list isn't always
  exhaustive. This flag tells reviewers and hosts that's intentional.
- **`tools` array expanded to all 17** with explicit "Conditional (BRAIN_DIR)"
  / "Conditional (WIKI_DIR)" prefixes on the optional ones. Previously the
  manifest declared 9; a reviewer testing on a Sparks-style box would have
  seen 17 and flagged the mismatch.
- **`icons` array** added alongside the existing `icon` string for richer
  catalog rendering. Single 512×512 entry today; room for theme variants
  later without further schema changes.
- Bundle rebuilt; size unchanged (~3.6 MB packed).

No code changes in this release — manifest only, plus the version bump.

---

## v2.6.2 (2026-04-27)

Catalog-grade polish on the Claude Desktop bundle.

- All 17 tool registrations migrated from the deprecated `server.tool(...)`
  signature to `server.registerTool(...)` with proper `annotations`. Every
  tool now declares `title` plus `readOnlyHint` / `destructiveHint` /
  `idempotentHint` / `openWorldHint` per the [MCP tool annotations spec](https://modelcontextprotocol.io/specification/2025-06-18/server/tools#tool-annotations).
  Hosts can now show a clear destructive-action warning before
  `write_brain_file`, `session_end`, and `passport_forget_or_override` fire.
- `manifest.json` declares `privacy_policies` pointing at `PRIVACY.md`.
- New top-level `PRIVACY.md` documents the data flow plainly: bundle talks
  only to the user-configured Mnemo Cortex URL, no telemetry, no third-party
  services unless the user's server is configured that way.
- Claude Desktop README adds a Privacy section.
- Bundle rebuilt with the updated bridge.

These changes meet the requirements for submission to Anthropic's curated
Connectors Directory ([docs](https://claude.com/docs/connectors/building/submission)).

---

## v2.6.1 (2026-04-27)

Bridge surfaces agent attribution again. Mnemo Cortex's `/context` endpoint
returns chunks without an `agent_id` field, so the bridge was always
displaying `agent=?` in cross-agent search results. Now the bridge infers
the agent from the `session:` source string (which is written as
`{AGENT_ID}-YYYY-MM-DD-HH-MM-SS` since v2.5.0).

- `formatChunks` now derives a tag from `c.source` when `c.agent_id` is
  absent.
- Patterns covered: `session:cc-2026-...`, `session:lmstudio-igor2-2026-...`,
  `session:dream-2026-04-25`. `mem0:*` chunks tag as `mem0`. Anything else
  still falls through as `?`.
- Known limitation: the server-side `agent_id` filter on `/context` is a
  ranking hint, not a strict filter — passing `agent_id=cc` to artforge can
  still return non-cc chunks if they rank highly. That's a Mnemo Cortex
  server issue; the bridge can't fix it. For exact-match retrieval, use
  unique marker phrases in your save content.

---

## v2.6.0 (2026-04-27)

Tools auto-detected based on available directories. Fresh installs see 9
core memory tools.

- **Default tool surface = 9 tools** (4 memory + 5 Passport).
- **Brain-lane + session tools (5)** auto-enable when `BRAIN_DIR` exists
  (default `~/github/sparks-brain-guy/brain`).
- **Wiki tools (3)** auto-enable when `WIKI_DIR` exists (default `~/wiki`).
- No flags, no env-var switches — if the directory is on disk, the tools
  register; if not, they don't.

| Setup | Tools registered |
|---|---|
| Default | **9** — memory + Passport |
| + brain dir | 14 |
| + wiki dir | 12 |
| + both | 17 |

---

## v2.5.0 — "One Bridge" (2026-04-26)

The MCP bridge becomes a single drop-in for every agent. Restores the
brain-lane, wiki, and auto-capture tools that came over from the archived
`mnemo-cortex-mcp` repo, layered on top of the existing Passport + share
bridge. One bridge. Every agent. No more "which server.js do I point at?"

### What Changed

- **Restored 8 tools that were removed in v2.3.0** when Claude Desktop's
  storage architecture forced the integration pull. They're back in the
  unified bridge: `opie_startup`, `read_brain_file`, `list_brain_files`,
  `write_brain_file`, `session_end`, `wiki_search`, `wiki_read`, `wiki_index`.
  The Passport + `mnemo_share` tools introduced in v2.4.x are unchanged.
  Total: 17 tools.
- **Auto-capture + nudge system ported.** Tool calls are buffered (8 entries
  or 2 min idle) and flushed to Mnemo as background activity trail. After
  20 calls without a manual save, responses get a save reminder appended.
  `SIGTERM` / `SIGINT` drain the buffer before exit. Passport tools are
  marked `skip` — their audit lives in passport's git log already.
- **Session ID prefix honors `MNEMO_AGENT_ID`.** CC's saves get `cc-`
  prefix, Rocky's get `rocky-`, Opie's stay `opie-`. The previous bridge
  hardcoded `opie-` regardless of the env var. (The fix already existed
  in the openclaw-mcp bridge from v2.4 — it's now propagated through the
  ported tools too.)
- **`session_end` git commit message respects `AGENT_ID`.** Was hardcoded
  `"brain: Opie session end"`; now uses the running agent's id.
- **Single shared HTTP client.** All tools route through the `mnemoRequest`
  helper with 10s timeout + abort-on-stall. Replaces the legacy bridge's
  fire-and-hope `fetch` calls.
- **`BRAIN_DIR`, `WIKI_DIR`, `DREAM_DIR` env vars** for non-default install
  paths. Defaults still match the Sparks-Brain reference layout — but
  non-Sparks users can override.
- **Archived `mnemo-cortex-mcp` repo stays archived.** No further changes
  there. The legacy `server.js` was patched in-place earlier the same day
  for the agent-ID prefix bug — fix kept locally for any installs still
  pointing at that path; this release supersedes it.

### Migration

If you're still pointing at the legacy bridge (`mnemo-cortex-mcp/server.js`)
or the slim openclaw-mcp bridge (`mnemo-cortex/integrations/openclaw-mcp/server.js`
pre-v2.5.0):

1. Pull latest `mnemo-cortex`.
2. `cd integrations/openclaw-mcp && npm install`.
3. Update your MCP config command path to point at this `server.js`.
4. Restart whatever spawns the bridge (Claude Code session, OpenClaw gateway).

Tool names and behavior are unchanged — existing prompts and agent muscle
memory keep working.

---

## v2.4.1 — "Developer's Passport" (2026-04-22)

Passport gets an honest name and the tuning loop lands its first real pass.
This is a dev-targeted release: the product is aimed at developers building
agent systems who want a known-good pattern for safe behavioral-claim
ingestion. The possessive in the name is deliberate — it drops when the
hosted / browser-AI story is ready for normal users. Not today.

### What Changed

- **Rebrand: Passport → Developer's Passport** (product name only; code
  paths, tool names, YAML schema, and REST API all unchanged). `passport/`
  stays `passport/`. `passport_get_user_context` still `passport_get_user_context`.
- **Policy tweaks applied after corpus run.** Three policy changes approved
  and committed against the shipped 200-entry eval corpus:
  - `bucket_defaults.semi_trusted_remote`: `review_required` → `allow`
  - `bucket_defaults.untrusted_web`: `local_only` → `review_required`
  - `dispositions.insufficient_evidence`: new key, `review_required`
  `validation.py` now routes the <2-evidence short-circuit through the
  policy map instead of hard-coding `hard_block`, matching the pattern used
  for every other disposition.
- **Eval numbers published.** Overall moved from 48.0% / 0.428 macro-F1
  (baseline) to 53.0% / 0.458 (+5pp / +0.030) after the tweaks. Per-class
  F1: `allow` +0.251, `review_required` +0.089, `hard_block` +0.027,
  `local_only` -0.246. The `local_only` regression is inherent to raising
  the `untrusted_web` floor — those cases now land at `review_required`
  where a human can make the call. Detail in `passport/README.md`.
- **README rewritten for developers.** UNDER CONSTRUCTION banner removed.
  Accurate 5-tool table. 5-minute dev quickstart. Honest Known Gaps section
  (no Phase 2 classifier, no hosted HTTP MCP wrapper, no review UI, weak
  `local_only` F1, no per-user repo sync automation).
- **Chrome extension and claude.ai HTTP connector work parked** — neither
  was shipping in this release and neither was honest to advertise. When
  there's a live user for the browser path, that work resumes. Until then,
  the dev integration via stdio MCP (`integrations/openclaw-mcp/`) is the
  shipped path.
- **Eval corpus held separately.** The 200-entry labeled corpus used to
  produce the numbers above contains detector-bait tokens (fake-but-
  well-formed API keys) that trip public secret scanners. The harness
  (`tests/passport/corpus_score.py`) is in the repo; the corpus itself
  ships on request — open an issue for access.

### Why This Matters

The previous framing — "portable AI identity that travels with you to any
AI" — was writing a check the shipped code couldn't cash. The stdio MCP
integration works. The HTTP-to-claude.ai path doesn't exist yet. Renaming
to *Developer's* Passport aligns the pitch with what the product actually
delivers: a reference-grade safety + review-queue layer for devs who want
to wire it into their own agent stacks today.

### Models / Cost

No model changes. Validator is deterministic rule + detector logic; no LLM
calls in the hot path. Eval harness calls no LLM — it scores the current
validator against the labeled corpus.

---

## v2.4.0 — "Compile, Connect, Adapt" (2026-04-22)

The biggest release since v2.0. Three new feature surfaces land alongside the existing memory + dreaming core. Mnemo is now a full memory architecture, not just a memory store.

### What Changed

- **WikAI compiler** — `mnemo-wiki-compile.py` lands in the repo. Nightly cron at 3:30 AM (15 min after Dreaming) reads recent Mnemo memories, clusters by topic in Python (no LLM routing), then per-topic calls gemini-2.5-flash to rewrite the corresponding wiki page integrating new information. Cross-references are validated against the live page set — no hallucinated wikilinks. Every page carries a provenance footer listing source memory session IDs. Per-page failure isolation; one bad LLM call posts ⚠️ to `#alerts` and the run continues. Cost: ~$0.01–$0.05 per nightly. The wiki is never edited directly; Mnemo is the source of truth.
- **Sparks Bus** — agent-to-agent messaging with delivery confirmation, shipped as `sparks_bus/` inside this repo and standalone at github.com/GuyMannDude/sparks-bus. Doctrine: Discord = doorbell, Mnemo = mailbox, tracking ID = receipt. Lifecycle in `#dispatch`: 📬 DELIVERED → ✅ PICKED UP → 🔄 LOOP CLOSED. One-shot ⚠️ alerts on failure (no retry storms). Two install modes auto-detected: Full (with Mnemo) or Standalone (payload in Discord notification). A2A-compatible: Agent Cards in `sparks_bus/agent-cards/`, task-shape translator in the watcher, `A2A.md` mapping reference, `SETUP-PROMPT.md` for AI-bootstrapped deployments.
- **Passport** — portable user working-style preferences. Five MCP tools (`passport_observe_behavior`, `passport_list_pending_observations`, `passport_promote_observation`, `passport_forget_or_override`, `passport_get_user_context`). Observations become candidates, only stable claims promote — nothing auto-lands in the user's profile.
- **Three-layer architecture documented** — Mnemo (source of truth, query-time) + WikAI (compiled view, write-time) + Brain files (live state, ephemeral). When they disagree, Mnemo wins.
- **Inspirations credited openly** — Karpathy's LLM Wiki pattern (WikAI), Nate B Jones's hybrid analysis (three-layer architecture), Google A2A (Sparks Bus compatibility), Mem0 (bridge not replace).
- **README + CAPABILITIES + landing page updated** — feature overview block, new sections, updated full-stack ASCII diagram.

### Why This Matters

Before v2.4, agents could remember (Mnemo), agents could share (Dreaming), and agents could fall back to depth (Mem0). After v2.4, agents can also:
- Read a *compiled* understanding of the project state without re-deriving from raw data on every query (WikAI)
- Send each other tracked, ack'd messages with the lifecycle visible to the operator in one Discord channel (Sparks Bus)
- Adapt their tone and workflow to how *this user* works (Passport)

The v2.4 release is when Mnemo became a memory architecture, not a memory server.

### Models / Cost

No model changes. WikAI compiler + Dreaming both run on `google/gemini-2.5-flash` via OpenRouter. Combined nightly cost: under $0.10.

---

## v2.3.2 — "Fresh Models" (2026-04-11)

Doc audit triggered by external user report: setup guide referenced dead Google model name (`text-embedding-004`, shut down Jan 2026), causing hours of debugging silent failures.

### What Changed

- **Model tier table updated** — Added Google cloud tier (`gemini-embedding-001` + `gemini-2.5-flash`), updated OpenAI reasoning model to `gpt-4.1-nano` (10x cheaper than `gpt-4o-mini`). All model names verified against current provider APIs.
- **Google deprecation warning** — Explicit callout that `text-embedding-004` is dead, use `gemini-embedding-001`.
- **Troubleshooting section added to README** — Covers the three most common failure modes: "No chunks" (wrong embedding model name), compaction model unreachable, server unreachable. Includes current model name table by provider.
- **Expected test output added to README** — Users can now see what a passing smoke test looks like before they run it.
- **Version bumped** — pyproject.toml synced to 2.3.2.

### Problem This Solves

Model names change without notice. A user following our docs could configure a dead model, get zero results from recall, and have no idea why. The troubleshooting section now explicitly warns about this and lists current model names by provider.

### Models Verified (April 2026)

| Provider | Embedding | Reasoning | Status |
|----------|-----------|-----------|--------|
| Ollama | nomic-embed-text | qwen2.5:32b-instruct | Current |
| OpenAI | text-embedding-3-small | gpt-4.1-nano | Current |
| Google | gemini-embedding-001 | gemini-2.5-flash | Current (flash sunsets June 2026) |

---

## v2.3.1 — "Total Recall" (2026-04-08)

Documented auto-capture and added the `MNEMO_AUTO_CAPTURE` environment variable gate.

### What's New

- **Auto-Capture documentation** — New README section covering the two capture patterns (OpenClaw/Claude Code session watcher, Claude Desktop MCP bridge), quick start, and always-on configuration.
- **`MNEMO_AUTO_CAPTURE` env var** — Set to `true` and `mnemo-cortex start` automatically starts the session watcher. Default: off. No behavior change for existing users.

### Problem This Solves

Auto-capture has been working in production for weeks (CC watcher running 2+ weeks straight, zero failures) but wasn't documented anywhere in the public repo. New users had no idea the feature existed.

---

## v2.3.0 — "The Responsible Thing" (2026-04-07)

Pulled the Claude Desktop MCP bridge until Anthropic's new session storage architecture is supported.

### What Changed

- **Claude Desktop integration removed** — `integrations/claude-desktop/` pulled from the repo. The MCP tools (recall, search, save, startup, brain file read/write) worked correctly, but the automatic session watcher depended on Claude Desktop writing `.jsonl` files to `~/.config/Claude/local-agent-mode-sessions/`. Desktop v2.1.87+ ("cowork VM" architecture) moved session storage to internal IndexedDB/LevelDB. The watcher had nothing to watch.
- **README, CAPABILITIES, health output updated** — All references to the Desktop integration now include a notice explaining the pull and that Claude Code + OpenClaw integrations are unaffected.
- **mnemo-cortex-mcp repo unchanged** — The archived standalone repo already redirects here. Its README still points to this repo as the canonical source.

### Problem This Solves

Anyone following the Desktop setup docs would get a dead session watcher that silently captured nothing. Opie (our own Desktop agent) ran for 13 days with a broken watcher before we caught it. Rather than ship a known-broken integration, we pulled it.

### What's Next

The MCP server itself is fine — the 7 tools work. The gap is automatic session capture. Options being evaluated:
1. Read from Claude Desktop's new LevelDB/IndexedDB storage
2. MCP-only memory persistence (no file watcher needed)
3. Wait for Anthropic to expose a session export API

### Claude Code and OpenClaw users

Nothing changed for you. Your integrations work exactly as before.

---

## v2.2.0 — "One Repo, One Install" (2026-04-04)

Merged the MCP bridge (formerly mnemo-cortex-mcp) into the main repo. One product, one install.

### What's New

- **Built-in MCP bridge** — The Claude Desktop / Claude Code MCP server now lives at `integrations/claude-desktop/`. No separate repo needed. 7 tools: recall, search, save, startup, read/write/list brain files.
- **mnemo-cortex-mcp archived** — The old separate repo redirects here. All existing links still work.

### Problem This Solves

Users had to find and install two separate repos to get memory working. That's broken. Now it's one clone, one install.

### Migration

If you were using `mnemo-cortex-mcp` separately:
1. Pull the latest `mnemo-cortex`
2. Update your MCP config path: `mnemo-cortex-mcp/server.js` → `mnemo-cortex/integrations/claude-desktop/server.js`
3. Run `cd integrations/claude-desktop && npm install`

---


## v2.1.0 — "No Agent Runs Without Verified Memory" (2026-04-04)

Built-in deployment health verification. Auto-discovers agents, tests live recall, validates MCP configs, checks watchers.

### What's New

- **`mnemo-cortex health` command** — Comprehensive deployment health check that auto-discovers every agent from the database and runs live recall tests against each one. No hardcoded agent names.
- **MCP config validation** — `--check-mcp` flag verifies mnemo-cortex is registered as an MCP server in any config file (OpenClaw, Claude Desktop, etc). Catches the exact bug where an agent's MCP pipe is silently broken.
- **Watcher service monitoring** — Auto-discovers all mnemo-related systemd services and reports their status.
- **Multiple output modes** — `--json` for scripts/monitoring, `--quiet` for cron (exit code only), `--agents` for agent-only checks, `--services` for watcher-only checks.
- **CronAlarm integration** — Drop-in compatible with cron alerting. Non-zero exit on any failure.

### Problem This Solves

Rocky's Mnemo MCP tools were missing from his openclaw.json config. Nobody knew until Guy tried to use them — weeks later. This command catches that in 10 seconds, automatically, on a schedule.

### Usage

```
mnemo-cortex health                         # full check, human output
mnemo-cortex health --json                  # machine-readable for scripts
mnemo-cortex health --quiet                 # exit code only (for cron)
mnemo-cortex health --agents                # only test agent recall
mnemo-cortex health --services              # only check watcher services
mnemo-cortex health --check-mcp ~/.openclaw/openclaw.json
mnemo-cortex health http://artforge:50001   # explicit server URL
```

### CronAlarm Example

```
0 */6 * * * mnemo-cortex health --quiet || cronalarm send "Mnemo health failed"
```

### Credits

- **Guy Hutchins** — Doctrine: "No agent runs without verified memory"
- **CC** (Claude Code Opus 4.6) — Implementation

---


## v2.0.0 — "Don't Fear the /new!" (2026-03-17)

Ground-up rewrite. SQLite replaces JSONL. Proven on two live agents with six weeks of unbroken recall.

### What's New

- **SQLite + FTS5 storage** — All memory in a single database with full-text search. No more JSONL files. Fast, portable, zero dependencies.
- **Context frontier with active compaction** — Rolling window of messages + summaries. Older messages are automatically summarized, achieving ~80% token compression while preserving perfect recall.
- **DAG-based summary lineage with source expansion** — Every summary tracks which messages it was built from via a directed acyclic graph. The `summary_sources` table links condensed summaries back to their leaf summaries, creating full traceability from any summary to its original messages.
- **Verbatim replay mode** — Summaries are the default view, but any summary can be expanded back to the original messages for full-fidelity context.
- **OpenClaw session watcher daemon** — Lightweight sidecar that tails JSONL session files and ingests new messages into SQLite every 2 seconds. No hooks, no agent cooperation required.
- **Context refresher daemon** — Writes `MNEMO-CONTEXT.md` to the agent's workspace on a 5-second interval. The agent reads it at bootstrap for instant memory hydration.
- **Provider-backed summarization via OpenRouter** — Compaction summaries generated by Gemini 2.5 Flash via OpenRouter, with deterministic truncation fallback when no API key is available. No local GPU required.
- **Sidecar architecture** — Version-resistant design that observes session files from outside the agent. Mnemo keeps your memory on disk — if either process restarts, the data is already there.

### Live Deployment

Proven on two live OpenClaw agents:

- **Alice** (THE VAULT, Threadripper 3970X) — Running since early March 2026
- **Rocky** (IGOR, Ubuntu laptop) — Deployed March 17, 2026. 3,000+ messages ingested, 429+ summaries generated, 20+ conversations tracked. Recall to Day One.

### Breaking Changes

- v2.0 uses a completely new storage backend (SQLite) and does not share data with v1's JSONL/semantic cache system
- The v1 HTTP API (`/context`, `/preflight`, `/writeback`, `/ingest`) is still available via the FastAPI server but is no longer the primary integration path
- The recommended integration is now file-based: watcher daemon → SQLite → refresher daemon → `MNEMO-CONTEXT.md` → agent bootstrap

### Credits

- **Guy Hutchins** — Project lead
- **Opie** (Claude Opus 4.6) — Architecture and schema design
- **AL** (ChatGPT) — Implementation
- **CC** (Claude Code) — Deployment, integration, live testing
- **Alice & Rocky** — Live test subjects

---

## v0.6.0 (2026-03-08)

- FTS5 exact-match recall (credit: AL's claw-recall design)

## v0.5.0 (2026-03-07)

- Refresh command and refresher daemon
- MNEMO-CONTEXT.md workspace injection

## v0.4.0 (2026-03-05)

- Live Wire (`/ingest`) endpoint
- HOT/WARM/COLD session lifecycle
- Session Watcher daemon

## v0.3.0 (2026-03-03)

- Multi-tenant isolation
- Circuit breaker fallback chains
- Persona modes (strict/creative)

## v0.2.0 (2026-02-28)

- Core server with pluggable providers
- Framework adapters (OpenClaw, Agent Zero)
- L1/L2/L3 cache hierarchy
