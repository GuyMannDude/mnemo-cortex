// deployed-head.test.js — the bridge's check that the checkout it serves from
// is the deployed commit. Unit tests run against scratch git repos; the last
// tests spawn the real server.js (needs `npm ci`), with a scratch HOME and a
// dead MNEMO_URL, and read its stdout frame by frame.
import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, rmSync, readdirSync, copyFileSync, symlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import {
  DEFAULT_RECORD_FILE,
  GIT_TIMEOUT_MS,
  gitOptions,
  parseRecord,
  checkDeployedHead,
  stderrLine,
  bootLines,
  createDeployedHead,
} from "./deployed-head.js";

const HERE = dirname(fileURLToPath(import.meta.url));
const OTHER = "a".repeat(40);

function scratch(t) {
  const dir = mkdtempSync(join(tmpdir(), "deployed-head-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

// A real git repo with one commit; returns { repo, head }.
function gitRepo(t) {
  const repo = scratch(t);
  const g = (...args) => execFileSync("git", args, { cwd: repo, encoding: "utf8" }).trim();
  g("init", "-q");
  g("config", "user.email", "t@example.invalid");
  g("config", "user.name", "t");
  writeFileSync(join(repo, "a.txt"), "one\n");
  g("add", "a.txt");
  g("commit", "-q", "-m", "one");
  return { repo, head: g("rev-parse", "HEAD") };
}

function recordAt(t, text) {
  const file = join(scratch(t), "deployed-head");
  writeFileSync(file, text);
  return file;
}

// ── record parse ─────────────────────────────────────────────

test("parse: a bare sha with a newline", () => {
  assert.equal(parseRecord(Buffer.from(OTHER + "\n")), OTHER);
});

test("parse: UTF-8 BOM, CRLF and surrounding whitespace", () => {
  assert.equal(parseRecord(Buffer.from("\uFEFF  " + OTHER + "\r\n\r\n")), OTHER);
});

test("parse: UTF-16LE with its FF FE mark (PowerShell 5 Out-File)", () => {
  const buf = Buffer.concat([Buffer.from([0xff, 0xfe]), Buffer.from(OTHER + "\r\n", "utf16le")]);
  assert.equal(parseRecord(buf), OTHER);
});

test("parse: upper-case hex reads as the lower-case sha git prints", () => {
  assert.equal(parseRecord(Buffer.from("ABCDEF" + "0".repeat(34))), "abcdef" + "0".repeat(34));
});

test("parse: the first 40-hex run wins, with text around it", () => {
  const b = "b".repeat(40);
  assert.equal(parseRecord(Buffer.from(`deployed ${OTHER} then ${b}\n`)), OTHER);
});

test("parse: a 64-hex run (a sha256) is not a commit", () => {
  assert.equal(parseRecord(Buffer.from("c".repeat(64))), null);
});

test("parse: no sha at all is null", () => {
  assert.equal(parseRecord(Buffer.from("not a sha\n")), null);
  assert.equal(parseRecord(Buffer.alloc(0)), null);
});

// ── the five verdicts, against a scratch repo ────────────────

test("MATCH: record = HEAD, clean tree", async (t) => {
  const { repo, head } = gitRepo(t);
  const file = recordAt(t, head + "\n");
  const r = await checkDeployedHead({ serverDir: repo, env: { MNEMO_DEPLOYED_HEAD_FILE: file }, home: scratch(t) });
  assert.equal(r.verdict, "MATCH");
  assert.equal(r.head, head);
  assert.equal(r.record, head);
  assert.equal(r.tracked, 0);
  assert.equal(r.recordFile, file);
});

test("MATCH from a sub-folder: the checkout is the git toplevel", async (t) => {
  const { repo, head } = gitRepo(t);
  const sub = join(repo, "integrations", "mcp-bridge");
  mkdirSync(sub, { recursive: true });
  const file = recordAt(t, head);
  const r = await checkDeployedHead({ serverDir: sub, env: { MNEMO_DEPLOYED_HEAD_FILE: file }, home: scratch(t) });
  assert.equal(r.verdict, "MATCH");
});

test("MISMATCH: record names another commit", async (t) => {
  const { repo, head } = gitRepo(t);
  const file = recordAt(t, OTHER);
  const r = await checkDeployedHead({ serverDir: repo, env: { MNEMO_DEPLOYED_HEAD_FILE: file }, home: scratch(t) });
  assert.equal(r.verdict, "MISMATCH");
  assert.equal(r.head, head);
  assert.equal(r.record, OTHER);
});

test("DIRTY: record = HEAD but a tracked file is changed", async (t) => {
  const { repo, head } = gitRepo(t);
  writeFileSync(join(repo, "a.txt"), "two\n");
  const file = recordAt(t, head);
  const r = await checkDeployedHead({ serverDir: repo, env: { MNEMO_DEPLOYED_HEAD_FILE: file }, home: scratch(t) });
  assert.equal(r.verdict, "DIRTY");
  assert.equal(r.tracked, 1);
});

test("an untracked file alone is not DIRTY", async (t) => {
  const { repo, head } = gitRepo(t);
  writeFileSync(join(repo, "new.txt"), "x\n");
  const r = await checkDeployedHead({ serverDir: repo, env: { MNEMO_DEPLOYED_HEAD_FILE: recordAt(t, head) }, home: scratch(t) });
  assert.equal(r.verdict, "MATCH");
});

test("MISMATCH outranks DIRTY", async (t) => {
  const { repo } = gitRepo(t);
  writeFileSync(join(repo, "a.txt"), "two\n");
  const r = await checkDeployedHead({ serverDir: repo, env: { MNEMO_DEPLOYED_HEAD_FILE: recordAt(t, OTHER) }, home: scratch(t) });
  assert.equal(r.verdict, "MISMATCH");
  assert.equal(r.tracked, 1);
});

test("NO-RECORD: env names a file that is not there", async (t) => {
  const { repo, head } = gitRepo(t);
  const file = join(scratch(t), "missing");
  const r = await checkDeployedHead({ serverDir: repo, env: { MNEMO_DEPLOYED_HEAD_FILE: file }, home: scratch(t) });
  assert.equal(r.verdict, "NO-RECORD");
  assert.equal(r.head, head);
  assert.equal(r.recordFile, file);
  assert.match(r.reason, /no record file/);
});

test("NO-RECORD: a record with no sha is an unreadable record", async (t) => {
  const { repo } = gitRepo(t);
  const r = await checkDeployedHead({ serverDir: repo, env: { MNEMO_DEPLOYED_HEAD_FILE: recordAt(t, "garbage\n") }, home: scratch(t) });
  assert.equal(r.verdict, "NO-RECORD");
  assert.equal(r.reason, "unreadable record");
});

test("GIT-FAILED: the server folder is not in a git checkout", async (t) => {
  const r = await checkDeployedHead({ serverDir: scratch(t), env: { MNEMO_DEPLOYED_HEAD_FILE: recordAt(t, OTHER) }, home: scratch(t) });
  assert.equal(r.verdict, "GIT-FAILED");
  assert.ok(r.reason);
});

test("GIT-FAILED outranks NO-RECORD", async (t) => {
  const r = await checkDeployedHead({ serverDir: scratch(t), env: { MNEMO_DEPLOYED_HEAD_FILE: join(scratch(t), "missing") }, home: scratch(t) });
  assert.equal(r.verdict, "GIT-FAILED");
});

test("GIT-FAILED when a git call itself fails", async (t) => {
  const git = async () => { throw new Error("spawn git ENOENT"); };
  const r = await checkDeployedHead({ serverDir: "/x", env: { MNEMO_DEPLOYED_HEAD_FILE: "/r" }, home: "/h", git });
  assert.equal(r.verdict, "GIT-FAILED");
  assert.match(r.reason, /ENOENT/);
});

test("status takes no optional lock in the checkout it reads", async () => {
  const calls = [];
  const git = async (args) => { calls.push(args); return args.includes("--show-toplevel") ? "/repo\n" : "x\n"; };
  await checkDeployedHead({ serverDir: "/repo", env: { MNEMO_DEPLOYED_HEAD_FILE: "/missing" }, home: "/h", git });
  const status = calls.find((a) => a.includes("status"));
  assert.ok(status, "status was called");
  assert.deepEqual(status.slice(0, 2), ["--no-optional-locks", "status"], status.join(" "));
});

test("the module makes no Sync call (git and the record are read async)", () => {
  const src = readFileSync(join(HERE, "deployed-head.js"), "utf8");
  assert.doesNotMatch(src, /Sync\b/);
});

test("git calls carry a ~10 s timeout and the folder as cwd", () => {
  assert.equal(GIT_TIMEOUT_MS, 10_000);
  const o = gitOptions("/some/dir");
  assert.equal(o.timeout, GIT_TIMEOUT_MS);
  assert.equal(o.cwd, "/some/dir");
});

// ── opt-in by presence ───────────────────────────────────────

test("OFF: env unset and no file at the default path = no git call at all", async (t) => {
  let calls = 0;
  const git = async () => { calls++; return ""; };
  const r = await checkDeployedHead({ serverDir: "/x", env: {}, home: scratch(t), git });
  assert.equal(r.verdict, "OFF");
  assert.equal(calls, 0);
});

test("OFF: an empty env value counts as unset", async (t) => {
  let calls = 0;
  const git = async () => { calls++; return ""; };
  const r = await checkDeployedHead({ serverDir: "/x", env: { MNEMO_DEPLOYED_HEAD_FILE: "" }, home: scratch(t), git });
  assert.equal(r.verdict, "OFF");
  assert.equal(calls, 0);
});

test("ON by presence: env unset, a record at the default path is read", async (t) => {
  const { repo, head } = gitRepo(t);
  const home = scratch(t);
  const file = DEFAULT_RECORD_FILE(home);
  assert.equal(file, join(home, ".config", "agentb-server", "deployed-head"));
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, head + "\r\n");
  const r = await checkDeployedHead({ serverDir: repo, env: {}, home });
  assert.equal(r.verdict, "MATCH");
  assert.equal(r.recordFile, file);
});

// ── what the seat and the log see ────────────────────────────

const R = (over) => ({
  verdict: "MISMATCH", head: "1".repeat(40), record: "2".repeat(40),
  tracked: 0, recordFile: "/r/deployed-head", reason: "", ...over,
});

test("stderr line: one line for every verdict but MATCH and OFF", () => {
  assert.equal(
    stderrLine(R()),
    `DEPLOYED-HEAD MISMATCH head=${"1".repeat(40)} record=${"2".repeat(40)} tracked_changes=0 record_file=/r/deployed-head\n`
  );
  assert.match(stderrLine(R({ verdict: "DIRTY", tracked: 3 })), /^DEPLOYED-HEAD DIRTY .* tracked_changes=3 /);
  const nr = stderrLine(R({ verdict: "NO-RECORD", record: "", reason: "unreadable record" }));
  assert.match(nr, /^DEPLOYED-HEAD NO-RECORD head=1{40} record=none tracked_changes=0 record_file=\/r\/deployed-head reason=unreadable record\n$/);
  const gf = stderrLine(R({ verdict: "GIT-FAILED", head: "", record: "", reason: "not a git repository" }));
  assert.match(gf, /^DEPLOYED-HEAD GIT-FAILED head=unknown record=none /);
  assert.equal(stderrLine(R({ verdict: "MATCH" })), null);
  assert.equal(stderrLine({ verdict: "OFF" }), null);
});

test("boot: MATCH = one short bullet, nothing on top", () => {
  const b = bootLines(R({ verdict: "MATCH", record: "1".repeat(40) }));
  assert.equal(b.bullet, "- **Deployed head:** MATCH 1111111\n");
  assert.equal(b.top, "");
});

const SERVING = " — this bridge is serving code that is not the deployed commit: tell whoever deploys this server.";
const UNCONFIRMED = " — could not confirm this bridge is serving the deployed commit: tell whoever deploys this server.";

test("boot: every other verdict = one loud line on top, no bullet", () => {
  for (const verdict of ["MISMATCH", "DIRTY", "NO-RECORD", "GIT-FAILED", "CHECK-FAILED"]) {
    const b = bootLines(R({ verdict, reason: verdict === "NO-RECORD" ? "no record file" : "" }));
    assert.equal(b.bullet, "", verdict);
    assert.equal(b.top.split("\n").filter(Boolean).length, 1, verdict);
    assert.ok(b.top.includes(verdict), verdict);
    assert.ok(b.top.includes("1".repeat(40)), `${verdict}: head sha`);
    assert.ok(b.top.includes("2".repeat(40)), `${verdict}: record sha`);
    assert.ok(b.top.includes("/r/deployed-head"), `${verdict}: record file`);
    const ending = verdict === "MISMATCH" || verdict === "DIRTY" ? SERVING : UNCONFIRMED;
    assert.ok(b.top.endsWith(ending + "\n\n"), `${verdict}: ${b.top}`);
  }
});

test("boot: OFF prints nothing; a check still running says so", () => {
  assert.deepEqual(bootLines({ verdict: "OFF" }), { top: "", bullet: "" });
  assert.deepEqual(bootLines({ verdict: "RUNNING" }), { top: "", bullet: "- **Deployed head:** check still running\n" });
});

// ── the per-process runner ───────────────────────────────────

function sink() {
  const lines = [];
  return { lines, write: (s) => { lines.push(s); return true; } };
}

test("runner: checks once per process and screams once", async (t) => {
  const { repo } = gitRepo(t);
  const stderr = sink();
  let checks = 0;
  const dh = createDeployedHead({
    serverDir: repo, env: { MNEMO_DEPLOYED_HEAD_FILE: recordAt(t, OTHER) }, home: scratch(t), stderr,
    check: (o) => { checks++; return checkDeployedHead(o); },
  });
  dh.start();
  dh.start();
  assert.equal((await dh.forBoot()).verdict, "MISMATCH");
  assert.equal((await dh.forBoot()).verdict, "MISMATCH");
  assert.equal(checks, 1);
  assert.equal(stderr.lines.length, 1);
  assert.match(stderr.lines[0], /^DEPLOYED-HEAD MISMATCH /);
});

test("runner: a check that rejects resolves CHECK-FAILED and screams once", async () => {
  const stderr = sink();
  const check = async () => { throw new Error("boom\nsecond line"); };
  const dh = createDeployedHead({ serverDir: "/x", env: {}, home: "/h", stderr, check });
  const r = await dh.forBoot();
  assert.equal(r.verdict, "CHECK-FAILED");
  assert.equal(r.reason, "boom");
  assert.equal(stderr.lines.length, 1);
  assert.match(stderr.lines[0], /^DEPLOYED-HEAD CHECK-FAILED head=unknown record=none .* reason=boom\n$/);
  assert.ok(bootLines(r).top.startsWith("🛑 **DEPLOYED HEAD CHECK-FAILED**"));
});

test("runner: a check that throws before returning a promise is CHECK-FAILED too", async () => {
  const check = () => { throw new Error("sync boom"); };
  const dh = createDeployedHead({ serverDir: "/x", env: {}, home: "/h", stderr: sink(), check });
  assert.equal((await dh.forBoot()).verdict, "CHECK-FAILED");
});

test("runner: a stderr whose write throws cannot reject the check", async (t) => {
  const { repo } = gitRepo(t);
  const stderr = { write: () => { throw new Error("EPIPE"); } };
  const dh = createDeployedHead({ serverDir: repo, env: { MNEMO_DEPLOYED_HEAD_FILE: recordAt(t, OTHER) }, home: scratch(t), stderr });
  assert.equal((await dh.forBoot()).verdict, "MISMATCH");
  const failing = createDeployedHead({ serverDir: "/x", env: {}, home: "/h", stderr, check: async () => { throw new Error("boom"); } });
  assert.equal((await failing.forBoot()).verdict, "CHECK-FAILED");
});

test("runner: MATCH and OFF write nothing", async (t) => {
  const { repo, head } = gitRepo(t);
  for (const env of [{ MNEMO_DEPLOYED_HEAD_FILE: recordAt(t, head) }, {}]) {
    const stderr = sink();
    const dh = createDeployedHead({ serverDir: repo, env, home: scratch(t), stderr });
    await dh.forBoot();
    assert.deepEqual(stderr.lines, []);
  }
});

test("runner: forBoot starts the check if the handshake never did", async (t) => {
  const { repo } = gitRepo(t);
  const dh = createDeployedHead({ serverDir: repo, env: { MNEMO_DEPLOYED_HEAD_FILE: recordAt(t, OTHER) }, home: scratch(t), stderr: sink() });
  assert.equal((await dh.forBoot()).verdict, "MISMATCH");
});

test("runner: a check slower than the boot wait reads as RUNNING, then lands", async () => {
  let release;
  const gate = new Promise((r) => { release = r; });
  const check = async () => { await gate; return { verdict: "MATCH", head: OTHER, record: OTHER, tracked: 0, recordFile: "/r", reason: "" }; };
  const dh = createDeployedHead({ serverDir: "/x", env: {}, home: "/h", stderr: sink(), check });
  const t0 = Date.now();
  assert.equal((await dh.forBoot(50)).verdict, "RUNNING");
  assert.ok(Date.now() - t0 < 1000);
  release();
  assert.equal((await dh.forBoot(50)).verdict, "MATCH");
});

test("runner: the default boot wait is 3 s", async () => {
  const check = () => new Promise(() => {});
  const dh = createDeployedHead({ serverDir: "/x", env: {}, home: "/h", stderr: sink(), check });
  const t0 = Date.now();
  assert.equal((await dh.forBoot()).verdict, "RUNNING");
  const waited = Date.now() - t0;
  assert.ok(waited >= 2900 && waited < 4000, `waited ${waited} ms`);
});

// ── the real server.js over stdio ────────────────────────────

// A copy of this bridge in a scratch folder (node_modules linked in), as its
// own git repo when asked, so every verdict can be set up on purpose instead
// of depending on the state of the checkout the tests run from.
function bridgeCopy(t, { git }) {
  const dir = scratch(t);
  for (const f of readdirSync(HERE)) {
    if (f.endsWith(".js") || f === "package.json") copyFileSync(join(HERE, f), join(dir, f));
  }
  symlinkSync(join(HERE, "node_modules"), join(dir, "node_modules"), "dir");
  if (!git) return { dir, head: "" };
  const g = (...args) => execFileSync("git", args, { cwd: dir, encoding: "utf8" }).trim();
  g("init", "-q");
  g("config", "user.email", "t@example.invalid");
  g("config", "user.name", "t");
  writeFileSync(join(dir, ".gitignore"), "node_modules\n");
  g("add", ".");
  g("commit", "-q", "-m", "bridge copy");
  return { dir, head: g("rev-parse", "HEAD") };
}

// Starts server.js like a client does, sealed off from this machine's Mnemo,
// brain, bus and home. Returns every stdout line, stderr, and the reply to an
// agent_startup call made after the initialize handshake.
async function bootServer(t, serverDir, extraEnv, { startup = true, quietMs = 0, tool = "agent_startup" } = {}) {
  const home = scratch(t);
  const brain = join(home, "brain");
  mkdirSync(brain);
  writeFileSync(join(brain, "headcheck.md"), "# lane\n");
  const env = {
    PATH: process.env.PATH,
    HOME: home,
    USERPROFILE: home,
    MNEMO_URL: "http://127.0.0.1:9",
    MNEMO_AGENT_ID: "headcheck",
    BRAIN_DIR: brain,
    WIKI_DIR: join(home, "no-wiki"),
    DREAM_DIR: join(home, "no-dreams"),
    MNEMO_TRANSCRIPT_WATCH: "off",
    ...extraEnv,
  };
  const child = spawn(process.execPath, [join(serverDir, "server.js")], { env, stdio: ["pipe", "pipe", "pipe"] });
  t.after(() => child.kill());
  let pending = "";
  let stderr = "";
  const frames = [];
  child.stderr.on("data", (d) => { stderr += d; });
  child.stdout.on("data", (d) => {
    pending += d;
    let nl;
    while ((nl = pending.indexOf("\n")) >= 0) {
      frames.push(pending.slice(0, nl));
      pending = pending.slice(nl + 1);
    }
  });
  const send = (m) => child.stdin.write(JSON.stringify(m) + "\n");
  const reply = async (id) => {
    const deadline = Date.now() + 20_000;
    for (;;) {
      for (const f of frames) {
        try { const m = JSON.parse(f); if (m.id === id) return m; } catch { /* onlyFrames reports it */ }
      }
      if (Date.now() > deadline) throw new Error(`no reply ${id}; stderr:\n${stderr}`);
      await new Promise((r) => setTimeout(r, 50));
    }
  };
  // Before the handshake the check must not have run (nor screamed).
  if (quietMs) {
    await new Promise((r) => setTimeout(r, quietMs));
    assert.doesNotMatch(stderr, /DEPLOYED-HEAD/, "the check ran before the initialize handshake");
  }
  send({ jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "t", version: "0" } } });
  const init = await reply(1);
  assert.ok(init.result, "handshake completed");
  send({ jsonrpc: "2.0", method: "notifications/initialized" });
  const out = { frames: () => frames.concat(pending ? [pending] : []), stderr: () => stderr };
  if (!startup) return out;
  send({ jsonrpc: "2.0", id: 2, method: "tools/call", params: { name: tool, arguments: {} } });
  const boot = await reply(2);
  return { ...out, boot: boot.result.content[0].text };
}

function onlyFrames(frames) {
  assert.ok(frames.length >= 1, "the replies are on stdout");
  for (const f of frames) {
    let m;
    assert.doesNotThrow(() => { m = JSON.parse(f); }, `non-protocol stdout: ${f.slice(0, 200)}`);
    assert.equal(m.jsonrpc, "2.0", `non-protocol stdout: ${f.slice(0, 200)}`);
  }
}

const LOUD = (v) => `🛑 **DEPLOYED HEAD ${v}**`;

test("server.js MISMATCH: handshake, protocol-only stdout, loud boot, stderr scream", async (t) => {
  const { dir, head } = bridgeCopy(t, { git: true });
  const s = await bootServer(t, dir, { MNEMO_DEPLOYED_HEAD_FILE: recordAt(t, OTHER + "\n") });
  onlyFrames(s.frames());
  assert.ok(s.boot.startsWith(LOUD("MISMATCH")), s.boot.slice(0, 300));
  assert.ok(s.boot.includes(`head=${head}`) && s.boot.includes(`record=${OTHER}`));
  assert.ok(!s.boot.includes("- **Deployed head:**"));
  assert.match(s.stderr(), new RegExp(`^DEPLOYED-HEAD MISMATCH head=${head} record=${OTHER} tracked_changes=0 record_file=`, "m"));
});

test("server.js MATCH: one short bullet in the header, nothing on stderr", async (t) => {
  const { dir, head } = bridgeCopy(t, { git: true });
  const s = await bootServer(t, dir, { MNEMO_DEPLOYED_HEAD_FILE: recordAt(t, head) });
  onlyFrames(s.frames());
  assert.ok(s.boot.startsWith("# AGENT BOOT"), s.boot.slice(0, 200));
  assert.ok(s.boot.includes(`\n- **Deployed head:** MATCH ${head.slice(0, 7)}\n`), s.boot.slice(0, 1200));
  assert.ok(!/DEPLOYED-HEAD/.test(s.stderr()));
});

test("server.js MATCH by presence: no env, the default path under HOME", async (t) => {
  const { dir, head } = bridgeCopy(t, { git: true });
  const home = scratch(t);
  mkdirSync(join(home, ".config", "agentb-server"), { recursive: true });
  writeFileSync(join(home, ".config", "agentb-server", "deployed-head"), head + "\r\n");
  const s = await bootServer(t, dir, { HOME: home, USERPROFILE: home });
  assert.ok(s.boot.includes(`- **Deployed head:** MATCH ${head.slice(0, 7)}`), s.boot.slice(0, 1200));
});

test("server.js DIRTY: loud line on top", async (t) => {
  const { dir, head } = bridgeCopy(t, { git: true });
  writeFileSync(join(dir, "latency.js"), readFileSync(join(dir, "latency.js"), "utf8") + "\n// edited\n");
  const s = await bootServer(t, dir, { MNEMO_DEPLOYED_HEAD_FILE: recordAt(t, head) });
  onlyFrames(s.frames());
  assert.ok(s.boot.startsWith(LOUD("DIRTY")), s.boot.slice(0, 300));
  assert.match(s.stderr(), /^DEPLOYED-HEAD DIRTY .* tracked_changes=1 /m);
});

test("server.js NO-RECORD: env set, no file", async (t) => {
  const { dir } = bridgeCopy(t, { git: true });
  const s = await bootServer(t, dir, { MNEMO_DEPLOYED_HEAD_FILE: join(scratch(t), "missing") });
  onlyFrames(s.frames());
  assert.ok(s.boot.startsWith(LOUD("NO-RECORD")), s.boot.slice(0, 300));
  assert.match(s.stderr(), /^DEPLOYED-HEAD NO-RECORD /m);
});

test("server.js GIT-FAILED: the bridge is not in a git checkout (a bundle), and still serves", async (t) => {
  const { dir } = bridgeCopy(t, { git: false });
  const s = await bootServer(t, dir, { MNEMO_DEPLOYED_HEAD_FILE: recordAt(t, OTHER) });
  onlyFrames(s.frames());
  assert.ok(s.boot.startsWith(LOUD("GIT-FAILED")), s.boot.slice(0, 300));
  assert.match(s.stderr(), /^DEPLOYED-HEAD GIT-FAILED /m);
});

test("server.js OFF: no record anywhere = nothing about a deployed head, anywhere", async (t) => {
  const { dir } = bridgeCopy(t, { git: false });
  const s = await bootServer(t, dir, {});
  onlyFrames(s.frames());
  assert.ok(s.boot.startsWith("# AGENT BOOT"), s.boot.slice(0, 200));
  assert.ok(!/deployed head/i.test(s.boot));
  assert.ok(!/DEPLOYED-HEAD/.test(s.stderr()));
});

test("server.js checks only after the handshake, and even if agent_startup is never called", async (t) => {
  const { dir } = bridgeCopy(t, { git: true });
  const s = await bootServer(t, dir, { MNEMO_DEPLOYED_HEAD_FILE: recordAt(t, OTHER) }, { startup: false, quietMs: 2_000 });
  const deadline = Date.now() + 15_000;
  while (!/^DEPLOYED-HEAD MISMATCH /m.test(s.stderr()) && Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 50));
  }
  assert.match(s.stderr(), /^DEPLOYED-HEAD MISMATCH /m);
  onlyFrames(s.frames());
});

test("server.js opie_startup MATCH: the bullet sits in its header", async (t) => {
  const { dir, head } = bridgeCopy(t, { git: true });
  const s = await bootServer(t, dir, { MNEMO_DEPLOYED_HEAD_FILE: recordAt(t, head) }, { tool: "opie_startup" });
  onlyFrames(s.frames());
  assert.ok(s.boot.startsWith("# OPIE STARTUP"), s.boot.slice(0, 200));
  assert.ok(s.boot.includes(`\n- **Deployed head:** MATCH ${head.slice(0, 7)}\nToday:`), s.boot.slice(0, 1200));
});

test("server.js opie_startup MISMATCH: the loud line leads its boot", async (t) => {
  const { dir } = bridgeCopy(t, { git: true });
  const s = await bootServer(t, dir, { MNEMO_DEPLOYED_HEAD_FILE: recordAt(t, OTHER) }, { tool: "opie_startup" });
  onlyFrames(s.frames());
  assert.ok(s.boot.startsWith(LOUD("MISMATCH")), s.boot.slice(0, 300));
  assert.ok(s.boot.includes("\n# OPIE STARTUP"));
});
