// Tests for committing and pushing from a brain clone that is BEHIND its
// remote (snag-checkpoint-push-refused-no-rebase-2026-12-24): the push was
// refused, the clone was left 1 ahead and N behind, and every later
// pull --ff-only failed. No Mnemo server needed: every row builds its own
// bare "remote" and two clones in a scratch folder.
// Run: node brain-git-stale-clone.test.js
//
// What the rows pin:
//   C1-C8   session_checkpoint: pull BEFORE the append, then commit + push
//   S1-S6   session_end: pull before it looks for changes, then commit + push
//   W1-W18  the push step: refused while behind = rebase once, clean tree only,
//           never over an unpushed merge commit (S6 too), nor advised there
//   W19-W31 a push the REMOTE declined: the status gives the remote's own words
//           and says to fix that first (S7 too); a push that git or a local
//           hook refused (W29, W30) and a clone left behind (W31) keep the
//           advice they had
//   W32     our own rebase fails and cannot be undone: said so with git's error
//           line, no pull advised
//   W33     a LOCAL hook refuses the push after our rebase: the old status
//   W34     a LOCAL hook passes with a gate word in its line, the remote
//           declines: git's error line is the reason, not the local line
// Never a stash: other agents' uncommitted work is not moved, not even for a
// moment. That is why the rows compare mtimes as well as contents.
//
// Style matches brain-git.test.js: homemade runner, plain console output.

import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { autoCommitBrainFile, sessionEndCommit } from "./brain-git.js";
import { appendCheckpointToLane } from "./checkpoint.js";

let passed = 0;
let failed = 0;

function test(name, fn) {
  try {
    fn();
    console.log(`  PASS  ${name}`);
    passed++;
  } catch (err) {
    console.log(`  FAIL  ${name}: ${err.message}`);
    failed++;
  }
}

function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}

function assertEq(got, want, what) {
  assert(got === want, `${what}: got ${JSON.stringify(got)} want ${JSON.stringify(want)}`);
}

// Untrimmed: `git status --porcelain` starts with a meaningful space.
function gitRaw(args, cwd) {
  return execFileSync("git", args, {
    cwd,
    encoding: "utf-8",
    stdio: ["ignore", "pipe", "pipe"],
  });
}

const git = (args, cwd) => gitRaw(args, cwd).trim();
// With core.autocrlf=true (Git for Windows' system setting) git checks files
// out with CRLF. The rows compare text, not line endings.
const read = (...parts) => readFileSync(join(...parts), "utf-8").replaceAll("\r\n", "\n");

// ── Fixture: bare "remote", A = the other machine, B = the clone under test ──

const scratch = mkdtempSync(join(tmpdir(), "brain-git-stale-clone-test-"));

/** @param {string} dir brain dir inside the repo: "." or a subdir name */
function fixture(dir = ".") {
  const root = mkdtempSync(join(scratch, "row-"));
  const bare = join(root, "remote.git");
  mkdirSync(bare);
  git(["init", "--bare", "--initial-branch=master", bare], root);
  // A machine-wide core.hooksPath would run its hooks in these repos (their
  // banners land in git's stderr) and would switch a repo's own hooks folder
  // off. So the remote names its own folder, and each clone one that is absent.
  git(["config", "core.hooksPath", join(bare, "hooks")], bare);
  const makeClone = (name) => {
    const clone = join(root, name);
    git(["clone", bare, clone], root);
    git(["config", "user.email", "test@test"], clone);
    git(["config", "user.name", name], clone);
    git(["config", "core.hooksPath", join(root, "no-hooks")], clone);
    // Git's defaults, pinned: other values let W11's push succeed.
    git(["config", "push.default", "simple"], clone);
    git(["config", "push.autoSetupRemote", "false"], clone);
    return clone;
  };

  const A = makeClone("A");
  mkdirSync(join(A, dir), { recursive: true });
  writeFileSync(join(A, dir, "opie.md"), "# opie lane\n");
  writeFileSync(join(A, dir, "cc.md"), "cc 0\n");
  writeFileSync(join(A, dir, "other-agent.md"), "other 0\n");
  writeFileSync(join(A, dir, "old-name.md"), "to be renamed\n");
  git(["add", "."], A);
  git(["commit", "-m", "seed"], A);
  git(["push", "-u", "origin", "master"], A);
  const B = makeClone("B");

  return { root, bare, A, B, dir, brainDir: join(B, dir) };
}

/** The other machine commits and pushes one file. */
function upstream(x, file, text) {
  writeFileSync(join(x.A, x.dir, file), text);
  git(["add", "--", join(x.dir, file)], x.A);
  git(["commit", "-m", `up ${file}`], x.A);
  git(["push"], x.A);
}

/** In A or B: a merge commit of a branch that adds `file`; `handMade` is a file made only in the merge. */
function mergeSideBranch(x, clone, file, handMade) {
  git(["checkout", "-b", `side-${file}`], clone);
  writeFileSync(join(clone, x.dir, file), "side\n");
  git(["add", "--", join(x.dir, file)], clone);
  git(["commit", "-m", `side work ${file}`], clone);
  git(["checkout", "master"], clone);
  git(["merge", "--no-ff", "--no-commit", `side-${file}`], clone);
  if (handMade) {
    writeFileSync(join(clone, x.dir, handMade), "made in the merge\n");
    git(["add", "--", join(x.dir, handMade)], clone);
  }
  git(["commit", "-m", `merge side ${file}`], clone);
}

/** While B commits, the other machine lands one commit on the remote. */
function raceDuringCommit(x) {
  const hooks = join(x.root, "race-hooks");
  mkdirSync(hooks);
  // Git exports GIT_DIR and friends to a hook; without the unset the hook's
  // own git commands would act on B instead of A.
  writeFileSync(
    join(hooks, "pre-commit"),
    "#!/bin/sh\n" +
      "unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE GIT_PREFIX\n" +
      `cd '${x.A}' && echo raced >> '${join(x.dir, "cc.md")}' && git commit -qam 'raced in' && git push -q\n`,
    { mode: 0o755 }
  );
  git(["config", "core.hooksPath", hooks], x.B);
}

/** The remote declines every push; its hook prints these lines first (no quotes in them). */
function remoteDeclines(x, ...lines) {
  mkdirSync(join(x.bare, "hooks"), { recursive: true });
  const print = lines.map((l) => `printf '%s\\n' '${l}' >&2\n`).join("");
  writeFileSync(join(x.bare, "hooks", "pre-receive"), `#!/bin/sh\n${print}exit 1\n`, { mode: 0o755 });
}

/** B's own pre-push hook: prints this line (no quotes in it), then exits with this code. */
function localPrePush(x, line, code) {
  const hooks = join(x.root, "local-hooks");
  mkdirSync(hooks);
  writeFileSync(join(hooks, "pre-push"), `#!/bin/sh\necho '${line}' >&2\nexit ${code}\n`, { mode: 0o755 });
  git(["config", "core.hooksPath", hooks], x.B);
}

// ── The three calls under test ──────────────────────────────────

const DATE = "2026-12-30";

const checkpoint = (x, line = "did things", ts = "2026-12-30 17:00") =>
  appendCheckpointToLane({ brainDir: x.brainDir, ownedLanes: ["opie.md"], line, ts, agentId: "opie", dateStr: DATE });

const sessionEnd = (x) => sessionEndCommit({ brainDir: x.brainDir, agentId: "opie", dateStr: DATE });

/** write_brain_file's commit. No pull runs before it at this level. */
function writeLane(x) {
  writeFileSync(join(x.brainDir, "opie.md"), "# opie lane\nnew line\n");
  return autoCommitBrainFile({ brainDir: x.brainDir, filename: "opie.md", agentId: "opie", dateStr: DATE });
}

// ── What the rows look at ───────────────────────────────────────

const FAILED = "committed locally; push FAILED";
const CHECKPOINT = "## CHECKPOINT 2026-12-30 17:00";
const GIT_LINE = "error: failed to push some refs to '";
// The quote closes the path in git's own line: the remote's words come right after it.
const DECLINED = "'; the remote declined it (pre-receive hook declined)";
const FIX_FIRST =
  " — fix what the remote names, then push manually (a pull or a rebase onto the remote helps only if the remote has moved)";
const FIX_FIRST_MERGE =
  " — fix what the remote names, then push manually (do NOT rebase, a rebase drops the merge commit; git pull --no-rebase helps only if the remote has moved)";
const OR_SESSION_END = ", or session_end will report it";

const status = (x) => gitRaw(["status", "--porcelain"], x.B);
const headSubject = (x) => git(["log", "-1", "--format=%s"], x.B);
const remoteLog = (x, branch = "master") => git(["log", "--format=%s", branch], x.bare);
const remoteHead = (x) => git(["rev-parse", "--short", "master"], x.bare);
const gitPath = (x, name) => resolve(x.B, git(["rev-parse", "--git-path", name], x.B));
const rebaseInProgress = (x) => ["rebase-merge", "rebase-apply"].some((n) => existsSync(gitPath(x, n)));

function aheadBehind(x) {
  git(["fetch", "--quiet"], x.B);
  return git(["rev-list", "--left-right", "--count", "HEAD...@{u}"], x.B).replace(/\s+/, " ");
}

/**
 * The remote holds OUR text and still holds THEIRS. "0 0" alone is also what
 * a build gets that drops the local commit, or one that force-pushes.
 */
function assertRemoteHas(x, texts, branch = "master") {
  for (const [file, want] of Object.entries(texts)) {
    const path = x.dir === "." ? file : `${x.dir}/${file}`;
    const got = git(["show", `${branch}:${path}`], x.bare);
    assert(got.includes(want), `${file} on the remote lacks ${JSON.stringify(want)}: ${JSON.stringify(got)}`);
  }
  assert(!rebaseInProgress(x), "a rebase is still in progress");
}

/**
 * Remember when these files were last written; the returned check fails if
 * anything wrote them since. A stash that is popped again restores contents
 * and leaves no stash entry, but it does write the files.
 */
function watchUntouched(x, ...files) {
  const mtime = (f) => String(statSync(join(x.brainDir, f), { bigint: true }).mtimeNs);
  const before = files.map(mtime);
  return () => files.forEach((f, i) => assertEq(mtime(f), before[i], `${f} was rewritten, mtime`));
}

/** Four kinds of other agents' uncommitted work; returns the check that it survived. */
function othersAtWork(x) {
  writeFileSync(join(x.brainDir, "other-agent.md"), "other DIRTY\n");
  writeFileSync(join(x.brainDir, "notes.txt"), "untracked\n");
  writeFileSync(join(x.brainDir, "staged.md"), "staged new\n");
  git(["add", "staged.md"], x.brainDir);
  git(["mv", "old-name.md", "new-name.md"], x.brainDir);
  const before = status(x);
  const assertUntouched = watchUntouched(x, "other-agent.md", "notes.txt", "staged.md", "new-name.md");
  return () => {
    assertEq(status(x), before, "git status --porcelain, before vs after");
    assertEq(read(x.brainDir, "other-agent.md"), "other DIRTY\n", "modified file");
    assertEq(read(x.brainDir, "notes.txt"), "untracked\n", "untracked file");
    assertEq(read(x.brainDir, "staged.md"), "staged new\n", "staged file");
    assert(
      existsSync(join(x.brainDir, "new-name.md")) && !existsSync(join(x.brainDir, "old-name.md")),
      "staged rename"
    );
    assertEq(git(["stash", "list"], x.B), "", "stash list");
    assertUntouched();
  };
}

/** The push failed for good: said why, 1 ahead and 1 behind, nothing half done. */
function assertStuck(x, line, { prefix, why }) {
  assert(line.startsWith(prefix), `status: ${line}`);
  for (const w of why) assert(w.test(line), `status lacks ${w}: ${line}`);
  assertEq(aheadBehind(x), "1 1", "ahead behind");
  assert(!rebaseInProgress(x), "a rebase is still in progress");
  assertEq(git(["stash", "list"], x.B), "", "stash list");
}

/** The whole status but the path in git's line; `end` starts at the quote that closes the path. */
function assertStatus(st, start, end) {
  assert(st.startsWith(start), `status does not start ${JSON.stringify(start)}: ${st}`);
  assert(st.endsWith(end), `status does not end ${JSON.stringify(end)}: ${st}`);
  assert(!st.includes("pull/rebase"), `status advises a rebase: ${st}`);
}

// ── session_checkpoint: up to date BEFORE the append ────────────

console.log("\n── brain-git.js + checkpoint.js on a stale clone ──\n");

test("C1 checkpoint, clone 2 behind, four kinds of other agents' uncommitted work → pushed, their work exactly as it was", () => {
  const x = fixture();
  upstream(x, "cc.md", "cc 1\n");
  upstream(x, "cc.md", "cc 2\n");
  const assertOthersIntact = othersAtWork(x);
  const r = checkpoint(x);
  assertEq(r.git, "auto-committed + pushed", "git");
  assertEq(aheadBehind(x), "0 0", "ahead behind");
  assertEq(read(x.brainDir, "cc.md"), "cc 2\n", "upstream file arrived");
  assertEq(r.commit_sha, remoteHead(x), "commit_sha vs the remote's head");
  assertOthersIntact();
  assertRemoteHas(x, { "opie.md": CHECKPOINT, "cc.md": "cc 2" });
  // Raw, not read(): the pull came first, so these bytes are the bridge's own.
  const raw = readFileSync(join(x.brainDir, "opie.md"), "utf-8");
  assert(raw.includes(CHECKPOINT), `no checkpoint block in the lane: ${JSON.stringify(raw)}`);
  assert(!raw.slice(raw.indexOf(CHECKPOINT)).includes("\r"), `the block holds a CR: ${JSON.stringify(raw)}`);
});

test("C2 checkpoint, the SAME lane changed on the other machine → pushed, block lands after the other machine's line", () => {
  const x = fixture();
  upstream(x, "opie.md", "# opie lane\nfrom the other machine\n");
  const r = checkpoint(x);
  assertEq(r.git, "auto-committed + pushed", "git");
  assertEq(aheadBehind(x), "0 0", "ahead behind");
  const lane = git(["show", "master:opie.md"], x.bare);
  const theirs = lane.indexOf("from the other machine");
  assert(theirs > 0 && lane.indexOf(CHECKPOINT) > theirs, `lane on the remote: ${JSON.stringify(lane)}`);
  assert(r.before.includes("from the other machine"), "before is not the pulled lane");
});

test("C3 checkpoint, a file changed here (uncommitted) AND upstream → not rebased, said so, file untouched", () => {
  const x = fixture();
  upstream(x, "cc.md", "cc 1\n");
  writeFileSync(join(x.brainDir, "cc.md"), "cc LOCAL\n");
  const assertUntouched = watchUntouched(x, "cc.md");
  const r = checkpoint(x);
  assertStuck(x, r.git, { prefix: FAILED, why: [/1 behind/, /NOT rebased/] });
  assertEq(read(x.brainDir, "cc.md"), "cc LOCAL\n", "dirty file");
  assertEq(r.commit_sha, git(["rev-parse", "--short", "HEAD"], x.B), "commit_sha is the local commit");
  assertUntouched();
});

test("C4 checkpoint, the remote moves WHILE it commits, clean tree → rebased, pushed, commit_sha is the pushed commit", () => {
  const x = fixture();
  raceDuringCommit(x);
  const r = checkpoint(x);
  assertEq(r.git, "auto-committed + pushed (rebased onto 1 upstream commit first)", "git");
  assertEq(aheadBehind(x), "0 0", "ahead behind");
  assertEq(r.commit_sha, remoteHead(x), "commit_sha vs the remote's head");
  const log = remoteLog(x);
  assert(log.includes("raced in") && log.includes("opie checkpoint"), `remote log: ${log}`);
  assertRemoteHas(x, { "opie.md": CHECKPOINT, "cc.md": "raced" });
});

test("C5 checkpoint, the remote moves while it commits, another agent's tracked file is modified → NOT rebased, file untouched", () => {
  const x = fixture();
  writeFileSync(join(x.brainDir, "other-agent.md"), "other DIRTY\n");
  const assertUntouched = watchUntouched(x, "other-agent.md");
  raceDuringCommit(x);
  const r = checkpoint(x);
  assertStuck(x, r.git, { prefix: FAILED, why: [/1 behind/, /NOT rebased/] });
  assertEq(read(x.brainDir, "other-agent.md"), "other DIRTY\n", "dirty file");
  assertEq(status(x), " M other-agent.md\n", "status");
  assertUntouched();
});

test("C6 checkpoint returns sync; remote unreachable → sync says the pull failed, the block is still appended and committed", () => {
  const x = fixture();
  const first = checkpoint(x);
  assert(typeof first.sync === "string" && !first.sync.startsWith("pull --ff-only FAILED"), `sync: ${first.sync}`);
  git(["remote", "set-url", "origin", join(x.root, "gone.git")], x.B);
  const r = checkpoint(x, "second", "2026-12-30 18:00");
  assert(r.sync.startsWith("pull --ff-only FAILED"), `sync: ${r.sync}`);
  assert(r.git.startsWith(FAILED), `git: ${r.git}`);
  assert(read(x.brainDir, "opie.md").includes("## CHECKPOINT 2026-12-30 18:00"), "block not on disk");
  assert(git(["show", "HEAD:opie.md"], x.B).includes("## CHECKPOINT 2026-12-30 18:00"), "block not committed");
});

test("C7 checkpoint, brain dir is a SUBDIR of the repo, clone 2 behind, other work in the subdir → pushed, work as it was", () => {
  const x = fixture("brain");
  upstream(x, "cc.md", "cc 1\n");
  upstream(x, "cc.md", "cc 2\n");
  const assertOthersIntact = othersAtWork(x);
  const r = checkpoint(x);
  assertEq(r.git, "auto-committed + pushed", "git");
  assertEq(aheadBehind(x), "0 0", "ahead behind");
  assertOthersIntact();
  assertRemoteHas(x, { "opie.md": CHECKPOINT, "cc.md": "cc 2" });
});

test("C8 checkpoint, clone 2 behind, pull.autoStash, merge.autoStash and rebase.autoStash all set true in the clone → pushed, other agents' work exactly as it was", () => {
  const x = fixture();
  upstream(x, "cc.md", "cc 1\n");
  upstream(x, "cc.md", "cc 2\n");
  for (const k of ["pull", "merge", "rebase"]) git(["config", `${k}.autoStash`, "true"], x.B);
  const assertOthersIntact = othersAtWork(x);
  const r = checkpoint(x);
  assertEq(r.git, "auto-committed + pushed", "git");
  assertEq(aheadBehind(x), "0 0", "ahead behind");
  assertOthersIntact();
  assertRemoteHas(x, { "opie.md": CHECKPOINT, "cc.md": "cc 2" });
});

// ── session_end: up to date BEFORE the commit ───────────────────

test("S1 session_end, clone 1 behind, another agent's file modified → pushed, that file reported and untouched", () => {
  const x = fixture();
  upstream(x, "cc.md", "cc 1\n");
  writeFileSync(join(x.brainDir, "other-agent.md"), "other DIRTY\n");
  writeFileSync(join(x.brainDir, "opie-s1.md"), "archive\n");
  const assertUntouched = watchUntouched(x, "other-agent.md");
  const lines = sessionEnd(x);
  assertEq(lines[0], "Brain commit + push: OK (opie-s1.md)", "line 0");
  assertEq(aheadBehind(x), "0 0", "ahead behind");
  assert(lines[1].includes("other-agent.md"), `line 1: ${lines[1]}`);
  assertEq(read(x.brainDir, "other-agent.md"), "other DIRTY\n", "dirty file");
  assertUntouched();
  assertRemoteHas(x, { "opie-s1.md": "archive", "cc.md": "cc 1" });
});

test("S2 session_end, the remote moves while it commits, clean tree → rebased and pushed", () => {
  const x = fixture();
  writeFileSync(join(x.brainDir, "opie-s1.md"), "archive\n");
  raceDuringCommit(x);
  const lines = sessionEnd(x);
  assertEq(lines[0], "Brain commit + push: OK (opie-s1.md) — rebased onto 1 upstream commit first", "line 0");
  assertEq(aheadBehind(x), "0 0", "ahead behind");
  assertRemoteHas(x, { "opie-s1.md": "archive", "cc.md": "raced" });
});

test("S3 session_end, own lane edited here and changed upstream → rebase undone, lane as written, no conflict markers", () => {
  const x = fixture();
  upstream(x, "opie.md", "# opie lane\nfrom the other machine\n");
  writeFileSync(join(x.brainDir, "opie.md"), "# opie lane\nmine\n");
  const lines = sessionEnd(x);
  assertStuck(x, lines[0], {
    prefix: "Brain commit: OK (opie.md); push FAILED",
    why: [/1 behind/, /rebase FAILED and was undone/],
  });
  assertEq(read(x.brainDir, "opie.md"), "# opie lane\nmine\n", "lane");
  assert(headSubject(x).includes("opie session end"), "HEAD is not the local commit");
  assertEq(status(x), "", "status");
});

test("S4 session_end, own new file STAGED here, the same file already upstream → nothing left to commit, no BLOCKED line", () => {
  const x = fixture();
  upstream(x, "opie-s1.md", "archive\n");
  writeFileSync(join(x.brainDir, "opie-s1.md"), "archive\n");
  git(["add", "opie-s1.md"], x.brainDir);
  const lines = sessionEnd(x);
  assert(!lines.some((l) => /BLOCKED|FAILED/.test(l)), `lines: ${JSON.stringify(lines)}`);
  assertEq(lines[0], "Brain commit: no changes to commit", "line 0");
  assertEq(aheadBehind(x), "0 0", "ahead behind");
  assertEq(status(x), "", "status");
  assertRemoteHas(x, { "opie-s1.md": "archive" });
});

test("S5 session_end, own lane RENAMED and staged here, the same rename already upstream → nothing left to commit, no BLOCKED line", () => {
  const x = fixture();
  git(["mv", "opie.md", "opie-b.md"], x.A);
  git(["commit", "-m", "renamed upstream"], x.A);
  git(["push"], x.A);
  git(["mv", "opie.md", "opie-b.md"], x.brainDir);
  const lines = sessionEnd(x);
  assert(!lines.some((l) => /BLOCKED|FAILED/.test(l)), `lines: ${JSON.stringify(lines)}`);
  assertEq(lines[0], "Brain commit: no changes to commit", "line 0");
  assertEq(aheadBehind(x), "0 0", "ahead behind");
  assertEq(status(x), "", "status");
  assertRemoteHas(x, { "opie-b.md": "# opie lane" });
});

test("S6 session_end, clone 1 behind and holding an unpushed MERGE commit with a file made only in the merge → own file committed, NOT rebased, the status warns against a rebase", () => {
  const x = fixture();
  mergeSideBranch(x, x.B, "side.md", "hand.md");
  const merge = git(["rev-parse", "HEAD"], x.B);
  upstream(x, "cc.md", "cc 1\n");
  writeFileSync(join(x.brainDir, "opie-s6.md"), "archive\n");
  const assertUntouched = watchUntouched(x, "hand.md", "side.md", "cc.md", "other-agent.md");
  const lines = sessionEnd(x);
  const line = lines.find((l) => l.startsWith("Brain commit: OK ("));
  assert(line, `no "Brain commit: OK (" line: ${JSON.stringify(lines)}`);
  assert(line.includes("merge commit") && line.includes("NOT rebased"), `line: ${line}`);
  assertEq(read(x.brainDir, "hand.md"), "made in the merge\n", "file made in the merge");
  assert(!rebaseInProgress(x), "a rebase is still in progress");
  // The local commit sits right on the same merge commit.
  assertEq(git(["rev-parse", "HEAD~1"], x.B), merge, "the commit under ours");
  assertEq(git(["show", "--format=", "--name-only", "HEAD"], x.B), "opie-s6.md", "files in our commit");
  assertEq(aheadBehind(x), "3 1", "ahead behind");
  assertUntouched();
  assert(line.includes("do NOT rebase"), `line does not warn against a rebase: ${line}`);
  assert(!line.includes("pull/rebase"), `line advises a rebase: ${line}`);
});

test("S7 session_end, clone NOT behind, the remote declines the push → own file committed, the remote's words, no pull or rebase advised", () => {
  const x = fixture();
  remoteDeclines(x, "NO PUSHES TODAY");
  writeFileSync(join(x.brainDir, "opie-s7.md"), "archive\n");
  const lines = sessionEnd(x);
  const line = lines.find((l) => l.startsWith("Brain commit: OK ("));
  assert(line, `no "Brain commit: OK (" line: ${JSON.stringify(lines)}`);
  assert(line.includes(`; push FAILED (${GIT_LINE}`), `line: ${line}`);
  // Ends there: session_end itself never says "session_end will report it".
  assertStatus(line, "Brain commit: OK (", `${DECLINED}: NO PUSHES TODAY)${FIX_FIRST}`);
  assertEq(git(["show", "--format=", "--name-only", "HEAD"], x.B), "opie-s7.md", "files in our commit");
  assertEq(aheadBehind(x), "1 0", "ahead behind");
});

// ── The push step itself, through autoCommitBrainFile ───────────

test("W1 write, clone 2 behind, clean tree → rebased and pushed", () => {
  const x = fixture();
  upstream(x, "cc.md", "cc 1\n");
  upstream(x, "cc.md", "cc 2\n");
  assertEq(writeLane(x), "auto-committed + pushed (rebased onto 2 upstream commits first)", "status");
  assertEq(aheadBehind(x), "0 0", "ahead behind");
  assertEq(git(["show", "master:opie.md"], x.bare), "# opie lane\nnew line", "lane on the remote");
  assertEq(read(x.brainDir, "cc.md"), "cc 2\n", "upstream file");
  assertRemoteHas(x, { "cc.md": "cc 2" });
});

test("W2 write, an older unpushed commit sits in the clone → both commits reach the remote", () => {
  const x = fixture();
  writeFileSync(join(x.brainDir, "opie-old.md"), "left behind\n");
  git(["add", "opie-old.md"], x.brainDir);
  git(["commit", "-m", "stranded earlier"], x.brainDir);
  upstream(x, "cc.md", "cc 1\n");
  const st = writeLane(x);
  assert(st.startsWith("auto-committed + pushed (rebased"), `status: ${st}`);
  assertEq(aheadBehind(x), "0 0", "ahead behind");
  const log = remoteLog(x);
  assert(log.includes("stranded earlier") && log.includes("updated opie.md"), `remote log: ${log}`);
  assertRemoteHas(x, { "opie-old.md": "left behind", "opie.md": "new line", "cc.md": "cc 1" });
});

test("W3 write, an UNTRACKED file that upstream does not touch → still rebased and pushed, file untouched", () => {
  const x = fixture();
  upstream(x, "cc.md", "cc 1\n");
  writeFileSync(join(x.brainDir, "notes.txt"), "untracked\n");
  const assertUntouched = watchUntouched(x, "notes.txt");
  assertEq(writeLane(x), "auto-committed + pushed (rebased onto 1 upstream commit first)", "status");
  assertEq(read(x.brainDir, "notes.txt"), "untracked\n", "untracked file");
  assertEq(status(x), "?? notes.txt\n", "status");
  assertUntouched();
  assertRemoteHas(x, { "opie.md": "new line", "cc.md": "cc 1" });
});

test("W4 write, an untracked file here that upstream ADDS → rebase undone, file untouched", () => {
  const x = fixture();
  upstream(x, "fresh.md", "from upstream\n");
  writeFileSync(join(x.brainDir, "fresh.md"), "mine, untracked\n");
  const assertUntouched = watchUntouched(x, "fresh.md");
  const st = writeLane(x);
  assertStuck(x, st, { prefix: FAILED, why: [/1 behind/, /rebase FAILED and was undone/] });
  assertEq(read(x.brainDir, "fresh.md"), "mine, untracked\n", "untracked file");
  assert(headSubject(x).includes("updated opie.md"), `HEAD: ${headSubject(x)}`);
  assertEq(read(x.brainDir, "opie.md"), "# opie lane\nnew line\n", "lane");
  assertUntouched();
});

test("W5 write, another agent's tracked file is modified (upstream did not touch it) → NOT rebased, file untouched", () => {
  const x = fixture();
  upstream(x, "cc.md", "cc 1\n");
  writeFileSync(join(x.brainDir, "other-agent.md"), "other DIRTY\n");
  const assertUntouched = watchUntouched(x, "other-agent.md");
  const st = writeLane(x);
  assertStuck(x, st, { prefix: FAILED, why: [/1 behind/, /NOT rebased/] });
  assertEq(read(x.brainDir, "other-agent.md"), "other DIRTY\n", "dirty file");
  assertEq(status(x), " M other-agent.md\n", "status");
  assertUntouched();
});

test("W6 write, a file STAGED by another agent → NOT rebased, still staged", () => {
  const x = fixture();
  upstream(x, "cc.md", "cc 1\n");
  writeFileSync(join(x.brainDir, "staged.md"), "staged new\n");
  git(["add", "staged.md"], x.brainDir);
  const assertUntouched = watchUntouched(x, "staged.md");
  const st = writeLane(x);
  assertStuck(x, st, { prefix: FAILED, why: [/NOT rebased/] });
  assertEq(status(x), "A  staged.md\n", "status");
  assertUntouched();
});

test("W7 write, the same lane changed upstream, clean tree → rebase undone, lane as written, no conflict markers", () => {
  const x = fixture();
  upstream(x, "opie.md", "# opie lane\nfrom the other machine\n");
  const st = writeLane(x);
  assertStuck(x, st, { prefix: FAILED, why: [/1 behind/, /rebase FAILED and was undone/] });
  assertEq(read(x.brainDir, "opie.md"), "# opie lane\nnew line\n", "lane");
  assertEq(status(x), "", "status");
  assert(headSubject(x).includes("updated opie.md"), "HEAD is not the local commit");
});

test("W8 write, push refused by the remote, clone NOT behind → FAILED with git's own error line, not a hook's banner; no word of a rebase", () => {
  const x = fixture();
  const hooks = join(x.root, "banner-hooks");
  mkdirSync(hooks);
  writeFileSync(join(hooks, "pre-push"), "#!/bin/sh\necho 'guard banner: nothing to scan' >&2\nexit 0\n", { mode: 0o755 });
  git(["config", "core.hooksPath", hooks], x.B);
  mkdirSync(join(x.bare, "hooks"), { recursive: true });
  writeFileSync(join(x.bare, "hooks", "pre-receive"), "#!/bin/sh\necho 'NO PUSHES TODAY' >&2\nexit 1\n", { mode: 0o755 });
  const st = writeLane(x);
  assert(st.startsWith(FAILED), `status: ${st}`);
  assertEq(aheadBehind(x), "1 0", "ahead behind");
  assert(!st.includes("push FAILED (guard banner"), `the banner is given as the reason: ${st}`);
  assert(st.includes("failed to push"), `git's error line missing: ${st}`);
  // Only the reason: today's advice after the dash says "pull/rebase". Git's
  // line quotes the remote's path, and a temp folder may be named anything:
  // out with it first, before the split, as it may hold a dash too.
  assert(!/rebase|behind/i.test(st.replaceAll(x.root, "").split(" — ")[0]), `talks of a rebase: ${st}`);
});

test("W9 write, clone up to date → the status is exactly the old one", () => {
  const x = fixture();
  assertEq(writeLane(x), "auto-committed + pushed", "status");
});

test("W10 write, brain dir is a SUBDIR, clone 2 behind, clean → rebased and pushed", () => {
  const x = fixture("brain");
  upstream(x, "cc.md", "cc 1\n");
  upstream(x, "cc.md", "cc 2\n");
  assertEq(writeLane(x), "auto-committed + pushed (rebased onto 2 upstream commits first)", "status");
  assertEq(aheadBehind(x), "0 0", "ahead behind");
  assertRemoteHas(x, { "opie.md": "new line", "cc.md": "cc 2" });
});

test("W11 write on a branch with no upstream → FAILED as before, never throws, nothing rebased", () => {
  const x = fixture();
  git(["checkout", "-q", "-b", "side"], x.B);
  const st = writeLane(x);
  assert(st.startsWith(FAILED), `status: ${st}`);
  assert(!rebaseInProgress(x), "rebase in progress");
  assert(!/rebased/.test(st), `status: ${st}`);
});

test("W12 write on a branch that is not master, clone 1 behind → rebased onto ITS upstream and pushed", () => {
  const x = fixture();
  git(["checkout", "-q", "-b", "trunk"], x.A);
  git(["push", "-q", "-u", "origin", "trunk"], x.A);
  git(["fetch", "-q"], x.B);
  git(["checkout", "-q", "-b", "trunk", "--track", "origin/trunk"], x.B);
  upstream(x, "cc.md", "cc on trunk\n");
  assertEq(writeLane(x), "auto-committed + pushed (rebased onto 1 upstream commit first)", "status");
  assertEq(aheadBehind(x), "0 0", "ahead behind");
  assert(remoteLog(x, "trunk").includes("updated opie.md"), "not on the remote's trunk");
  assert(!remoteLog(x).includes("updated opie.md"), "landed on master");
  assertRemoteHas(x, { "opie.md": "new line", "cc.md": "cc on trunk" }, "trunk");
});

test("W13 write, clone 1 behind, somebody's unfinished rebase folder is in the clone → left alone, the folder untouched", () => {
  // Git names the folder after the rebase backend in use; both count.
  for (const name of ["rebase-merge", "rebase-apply"]) {
    const x = fixture();
    upstream(x, "cc.md", "cc 1\n");
    const folder = gitPath(x, name);
    mkdirSync(folder);
    writeFileSync(join(folder, "theirs"), "not ours\n");
    const st = writeLane(x);
    assert(st.startsWith(FAILED), `status: ${st}`);
    assert(/1 behind/.test(st) && /already in progress/.test(st), `status: ${st}`);
    assert(st.includes("do NOT pull, rebase or abort"), `status does not say hands off: ${st}`);
    assert(!st.includes("pull/rebase and push manually"), `status advises a rebase: ${st}`);
    assertEq(read(folder, "theirs"), "not ours\n", "their rebase folder");
    assert(headSubject(x).includes("updated opie.md"), "HEAD is not the local commit");
    assertEq(read(x.brainDir, "opie.md"), "# opie lane\nnew line\n", "lane");
  }
});

test("W14 write, clone 1 behind, the remote refuses the push that follows the rebase → FAILED, says rebased and second push FAILED, commit kept on top of upstream", () => {
  const x = fixture();
  upstream(x, "cc.md", "cc 1\n");
  mkdirSync(join(x.bare, "hooks"), { recursive: true });
  writeFileSync(join(x.bare, "hooks", "pre-receive"), "#!/bin/sh\necho 'NO PUSHES TODAY' >&2\nexit 1\n", { mode: 0o755 });
  const st = writeLane(x);
  assert(st.startsWith(FAILED), `status: ${st}`);
  assert(st.includes("rebased onto 1 upstream commit; second push FAILED ("), `status: ${st}`);
  assert(st.includes("failed to push"), `git's error line missing: ${st}`);
  assertEq(aheadBehind(x), "1 0", "ahead behind");
  assert(!rebaseInProgress(x), "a rebase is still in progress");
  assert(headSubject(x).includes("updated opie.md"), "HEAD is not the local commit");
  assertEq(read(x.brainDir, "opie.md"), "# opie lane\nnew line\n", "lane");
  assertEq(read(x.brainDir, "cc.md"), "cc 1\n", "upstream file");
});

test("W15 write, clone 1 behind and holding an unpushed MERGE commit with a file made only in the merge → NOT rebased, said so, that file kept", () => {
  const x = fixture();
  mergeSideBranch(x, x.B, "side.md", "hand.md");
  const merge = git(["rev-parse", "HEAD"], x.B);
  upstream(x, "cc.md", "cc 1\n");
  const assertUntouched = watchUntouched(x, "hand.md", "side.md", "cc.md", "other-agent.md");
  const st = writeLane(x);
  assert(st.startsWith(FAILED), `status: ${st}`);
  assert(/1 behind/.test(st) && /merge commit/.test(st) && /NOT rebased/.test(st), `status: ${st}`);
  assert(st.includes("do NOT rebase"), `status does not warn against a rebase: ${st}`);
  assert(!st.includes("pull/rebase"), `status advises a rebase: ${st}`);
  assertEq(read(x.brainDir, "hand.md"), "made in the merge\n", "file made in the merge");
  assertEq(git(["rev-list", "--count", "--merges", "@{u}..HEAD"], x.B), "1", "merge commits kept");
  assert(!rebaseInProgress(x), "a rebase is still in progress");
  assertEq(read(x.brainDir, "opie.md"), "# opie lane\nnew line\n", "lane");
  // Not undone either: the local commit sits right on the same merge commit.
  assertEq(git(["rev-parse", "HEAD~1"], x.B), merge, "the commit under ours");
  assert(headSubject(x).includes("updated opie.md"), "HEAD is not the local commit");
  assertEq(aheadBehind(x), "3 1", "ahead behind");
  assertEq(git(["stash", "list"], x.B), "", "stash list");
  assertUntouched();
});

test("W16 write, the only merge commits are ALREADY PUSHED, in the shared history or among the commits the clone lacks → rebased and pushed as usual", () => {
  const x = fixture();
  mergeSideBranch(x, x.A, "side.md");
  git(["push"], x.A);
  git(["pull", "--ff-only"], x.B);
  upstream(x, "cc.md", "cc 1\n");
  const assertUntouched = watchUntouched(x, "side.md", "other-agent.md");
  assertEq(writeLane(x), "auto-committed + pushed (rebased onto 1 upstream commit first)", "status");
  assertEq(aheadBehind(x), "0 0", "ahead behind");
  assert(remoteLog(x).includes("merge side side.md"), "the pushed merge is gone from the remote");
  assertEq(read(x.brainDir, "side.md"), "side\n", "file from the merged branch");
  assertRemoteHas(x, { "opie.md": "new line", "cc.md": "cc 1", "side.md": "side" });
  assertUntouched();

  // The clone lacks a merge commit: theirs, already pushed, nothing to guard.
  const y = fixture();
  mergeSideBranch(y, y.A, "side.md");
  git(["push"], y.A);
  assertEq(writeLane(y), "auto-committed + pushed (rebased onto 2 upstream commits first)", "status, merge upstream");
  assertEq(aheadBehind(y), "0 0", "ahead behind, merge upstream");
  assert(remoteLog(y).includes("merge side side.md"), "the upstream merge is gone from the remote");
  assertEq(read(y.brainDir, "side.md"), "side\n", "file from the upstream merge");
  assertRemoteHas(y, { "opie.md": "new line", "side.md": "side" });
});

test("W17 write, clone 1 behind, an unpushed MERGE commit AND another agent's modified tracked file → names the uncommitted changes, warns against a rebase, nothing touched", () => {
  const x = fixture();
  mergeSideBranch(x, x.B, "side.md", "hand.md");
  const merge = git(["rev-parse", "HEAD"], x.B);
  upstream(x, "cc.md", "cc 1\n");
  writeFileSync(join(x.brainDir, "other-agent.md"), "other DIRTY\n");
  const assertUntouched = watchUntouched(x, "hand.md", "side.md", "cc.md", "other-agent.md");
  const st = writeLane(x);
  assert(st.startsWith(FAILED), `status: ${st}`);
  assert(/1 behind/.test(st) && /uncommitted changes/.test(st) && /NOT rebased/.test(st), `status: ${st}`);
  assertEq(git(["rev-parse", "HEAD~1"], x.B), merge, "the commit under ours");
  assertEq(read(x.brainDir, "hand.md"), "made in the merge\n", "file made in the merge");
  assertEq(status(x), " M other-agent.md\n", "git status --porcelain");
  assert(!rebaseInProgress(x), "a rebase is still in progress");
  assertUntouched();
  assert(st.includes("do NOT rebase"), `status does not warn against a rebase: ${st}`);
  assert(!st.includes("pull/rebase"), `status advises a rebase: ${st}`);
});

test("W18 write, clone NOT behind, an unpushed MERGE commit, the remote refuses the push → warns against a rebase, merge commit kept", () => {
  const x = fixture();
  mergeSideBranch(x, x.B, "side.md", "hand.md");
  const merge = git(["rev-parse", "HEAD"], x.B);
  mkdirSync(join(x.bare, "hooks"), { recursive: true });
  writeFileSync(join(x.bare, "hooks", "pre-receive"), "#!/bin/sh\nexit 1\n", { mode: 0o755 });
  const st = writeLane(x);
  assert(st.startsWith(FAILED), `status: ${st}`);
  assertEq(aheadBehind(x), "3 0", "ahead behind");
  assertEq(git(["rev-parse", "HEAD~1"], x.B), merge, "the commit under ours");
  assert(st.includes("do NOT rebase"), `status does not warn against a rebase: ${st}`);
  assert(!st.includes("pull/rebase"), `status advises a rebase: ${st}`);
});

// ── The remote itself declines: its words, and advice that can help ──

test("W19 write, clone NOT behind, the remote declines with one line → git's error line, then the remote's words; no pull or rebase advised", () => {
  const x = fixture();
  remoteDeclines(x, "NO PUSHES TODAY");
  // Holds "remote:", but not at its start: not the remote's words.
  localPrePush(x, "local guard: remote: origin looks fine", 0);
  const st = writeLane(x);
  assertStatus(st, `${FAILED} (${GIT_LINE}`, `${DECLINED}: NO PUSHES TODAY)${FIX_FIRST}${OR_SESSION_END}`);
  assertEq(aheadBehind(x), "1 0", "ahead behind");
});

test("W20 write, the remote declines and prints nothing → the reason ends at git's own words for it, no colon after them", () => {
  const x = fixture();
  remoteDeclines(x);
  assertStatus(writeLane(x), `${FAILED} (${GIT_LINE}`, `${DECLINED})${FIX_FIRST}${OR_SESSION_END}`);
});

test("W21 write, the remote declines with four lines, one empty, one indented → joined by a bar, trimmed, the empty one dropped", () => {
  const x = fixture();
  remoteDeclines(x, "rule broken", "", "   secret in lane.md:3", "ask the owner");
  const said = "rule broken | secret in lane.md:3 | ask the owner";
  assertStatus(writeLane(x), `${FAILED} (${GIT_LINE}`, `${DECLINED}: ${said})${FIX_FIRST}${OR_SESSION_END}`);
});

// Two lines each: the bar between them counts, and no single line is over 400.
test("W22 write, the remote's words are exactly 400 characters → shown whole, no marker", () => {
  const x = fixture();
  const said = ["a".repeat(199), "b".repeat(198)];
  assertEq(said.join(" | ").length, 400, "length of the remote's words");
  remoteDeclines(x, ...said);
  const end = `${DECLINED}: ${said.join(" | ")})${FIX_FIRST}${OR_SESSION_END}`;
  assertStatus(writeLane(x), `${FAILED} (${GIT_LINE}`, end);
});

test("W23 write, the remote's words are 401 characters → the first 400, then how many more", () => {
  const x = fixture();
  const said = ["a".repeat(199), "b".repeat(199)];
  assertEq(said.join(" | ").length, 401, "length of the remote's words");
  remoteDeclines(x, ...said);
  const end = `${DECLINED}: ${said.join(" | ").slice(0, 400)} […1 more characters])${FIX_FIRST}${OR_SESSION_END}`;
  assertStatus(writeLane(x), `${FAILED} (${GIT_LINE}`, end);
});

test("W24 write, the remote's line holds the word FAIL → git's error line still comes first, the remote's line shows once", () => {
  const x = fixture();
  const said = "push-guard FAIL: secret found";
  remoteDeclines(x, said);
  const st = writeLane(x);
  assertStatus(st, `${FAILED} (${GIT_LINE}`, `${DECLINED}: ${said})${FIX_FIRST}${OR_SESSION_END}`);
  assertEq(st.split(said).length - 1, 1, "times the remote's line shows");
});

test("W25 write, clone 1 behind, the remote declines the push that follows the rebase → the remote's words, no pull or rebase advised, commit kept on top of upstream", () => {
  const x = fixture();
  upstream(x, "cc.md", "cc 1\n");
  remoteDeclines(x, "NO PUSHES TODAY");
  const start = `${FAILED} (rebased onto 1 upstream commit; second push FAILED (${GIT_LINE}`;
  assertStatus(writeLane(x), start, `${DECLINED}: NO PUSHES TODAY))${FIX_FIRST}${OR_SESSION_END}`);
  assertEq(aheadBehind(x), "1 0", "ahead behind");
  assert(!rebaseInProgress(x), "a rebase is still in progress");
  assert(headSubject(x).includes("updated opie.md"), "HEAD is not the local commit");
  assertEq(read(x.brainDir, "opie.md"), "# opie lane\nnew line\n", "lane");
  assertEq(read(x.brainDir, "cc.md"), "cc 1\n", "upstream file");
});

test("W26 write, clone NOT behind, an unpushed MERGE commit, the remote declines → the remote's words, warns against a rebase, merge commit kept", () => {
  const x = fixture();
  mergeSideBranch(x, x.B, "side.md", "hand.md");
  const merge = git(["rev-parse", "HEAD"], x.B);
  remoteDeclines(x, "NO PUSHES TODAY");
  const end = `${DECLINED}: NO PUSHES TODAY)${FIX_FIRST_MERGE}${OR_SESSION_END}`;
  assertStatus(writeLane(x), `${FAILED} (${GIT_LINE}`, end);
  assertEq(aheadBehind(x), "3 0", "ahead behind");
  assertEq(git(["rev-parse", "HEAD~1"], x.B), merge, "the commit under ours");
});

test("W27 write, clone 1 behind, the remote moves DURING the push that follows the rebase → the remote's reason, and the same advice as after any other decline", () => {
  const x = fixture();
  upstream(x, "cc.md", "cc 1\n");
  git(["checkout", "-b", "other"], x.A);
  writeFileSync(join(x.A, "raced.md"), "raced in\n");
  git(["add", "raced.md"], x.A);
  git(["commit", "-m", "raced in"], x.A);
  git(["push", "origin", "other"], x.A);
  mkdirSync(join(x.bare, "hooks"), { recursive: true });
  // Git has read the old master by now; this moves it before git writes ours.
  writeFileSync(
    join(x.bare, "hooks", "update"),
    '#!/bin/sh\n[ "$1" = refs/heads/master ] && git update-ref refs/heads/master refs/heads/other\nexit 0\n',
    { mode: 0o755 }
  );
  const st = writeLane(x);
  assert(st.startsWith(`${FAILED} (rebased onto 1 upstream commit; second push FAILED (${GIT_LINE}`), `status: ${st}`);
  assertEq(aheadBehind(x), "1 1", "ahead behind");
  assert(!rebaseInProgress(x), "a rebase is still in progress");
  assert(st.endsWith(`${FIX_FIRST}${OR_SESSION_END}`), `advice: ${st}`);
  assert(st.includes("'; the remote declined it (incorrect old value provided)"), `the remote's reason is missing: ${st}`);
});

test("W28 write, the remote's line holds control characters → each run of them is one space", () => {
  const x = fixture();
  mkdirSync(join(x.bare, "hooks"), { recursive: true });
  writeFileSync(
    join(x.bare, "hooks", "pre-receive"),
    "#!/bin/sh\nprintf 'a\\033[31mb\\t\\tc\\177d\\n' >&2\nexit 1\n",
    { mode: 0o755 }
  );
  const st = writeLane(x);
  assert(!/[\u0000-\u001f\u007f]/.test(st), `control character in the status: ${JSON.stringify(st)}`);
  assert(st.includes(`${DECLINED}: a`), `the remote's words are missing: ${st}`);
  // Not the exact text: a git may itself turn ESC and DEL into visible signs.
  assert(/: a.{1,2}\[31mb c.{1,2}d\) — /.test(st), `the remote's words: ${st}`);
});

test("W29 write, clone 1 behind, another agent's staged file, git itself refuses the push → no word of the remote declining, today's advice", () => {
  const x = fixture();
  upstream(x, "cc.md", "cc 1\n");
  writeFileSync(join(x.brainDir, "staged.md"), "staged new\n");
  git(["add", "staged.md"], x.brainDir);
  const st = writeLane(x);
  assertStuck(x, st, { prefix: `${FAILED} (${GIT_LINE}`, why: [/1 behind/, /NOT rebased/] });
  assert(!st.includes("the remote declined"), `status blames the remote: ${st}`);
  assert(st.endsWith(` — pull/rebase and push manually${OR_SESSION_END}`), `advice: ${st}`);
  assertEq(status(x), "A  staged.md\n", "git status --porcelain");
});

test("W30 write, clone NOT behind, a LOCAL pre-push hook refuses, its line holds the word remote: → the status is exactly the old one", () => {
  const x = fixture();
  localPrePush(x, "local guard: remote: origin looks wrong", 1);
  const st = writeLane(x);
  const start = `${FAILED} (${GIT_LINE}`;
  const end = `') — pull/rebase and push manually${OR_SESSION_END}`;
  assert(st.startsWith(start) && st.endsWith(end), `status: ${st}`);
  // Between the two there is the remote's path and nothing else.
  assert(!st.slice(start.length, -end.length).includes("'"), `more than a path in git's line: ${st}`);
  assert(!st.includes("the remote declined it"), `status blames the remote: ${st}`);
  assert(!st.includes("helps only if"), `advice for a decline: ${st}`);
  assertEq(aheadBehind(x), "1 0", "ahead behind");
});

test("W31 write, the remote moves AND declines the push, another agent's staged file → the remote's words, NOT rebased, the advice for a clone that is behind", () => {
  const x = fixture();
  git(["checkout", "-b", "other"], x.A);
  writeFileSync(join(x.A, "raced.md"), "raced in\n");
  git(["add", "raced.md"], x.A);
  git(["commit", "-m", "raced in"], x.A);
  git(["push", "origin", "other"], x.A);
  mkdirSync(join(x.bare, "hooks"), { recursive: true });
  writeFileSync(
    join(x.bare, "hooks", "update"),
    '#!/bin/sh\n[ "$1" = refs/heads/master ] && git update-ref refs/heads/master refs/heads/other\necho "rule 7 says no" >&2\nexit 1\n',
    { mode: 0o755 }
  );
  writeFileSync(join(x.brainDir, "staged.md"), "staged new\n");
  git(["add", "staged.md"], x.brainDir);
  const st = writeLane(x);
  assertStuck(x, st, {
    prefix: `${FAILED} (${GIT_LINE}`,
    why: [
      /'; the remote declined it \(hook declined\): rule 7 says no.*; clone is 1 behind its upstream and has uncommitted changes to tracked files, so it was NOT rebased\)/,
    ],
  });
  assert(st.endsWith(` — pull/rebase and push manually${OR_SESSION_END}`), `advice: ${st}`);
  assert(!st.includes("helps only if"), `advice for a clone that is not behind: ${st}`);
  assertEq(status(x), "A  staged.md\n", "git status --porcelain");
});

test("W32 write, clone 1 behind, the rebase fails and so does its undo → the status says so and warns against a pull; the rebase folder is left there", () => {
  const x = fixture();
  upstream(x, "cc.md", "cc 1\n");
  // The rebase runs this hook once it has checked out upstream. The lock then
  // stops the pick, and the abort after it.
  const hooks = join(x.root, "lock-hooks");
  mkdirSync(hooks);
  writeFileSync(join(hooks, "post-checkout"), '#!/bin/sh\n: > "$(git rev-parse --git-path index.lock)"\n', { mode: 0o755 });
  git(["config", "core.hooksPath", hooks], x.B);
  const st = writeLane(x);
  assert(rebaseInProgress(x), `no rebase folder: the abort was meant to fail: ${st}`);
  assert(st.startsWith(`${FAILED} (${GIT_LINE}`), `status: ${st}`);
  assert(st.includes("could NOT be undone"), `status hides the failed undo: ${st}`);
  // Git ends its progress text with a CR, right before the error line.
  assert(!st.includes("hint:"), `a hint line as the reason: ${st}`);
  assert(st.includes("needs a hand (error: "), `git's error line missing: ${st}`);
  const advice =
    " — do NOT pull or start another rebase; run git rebase --abort by hand before anything else is written there, then pull/rebase and push manually";
  assert(st.endsWith(`${advice}${OR_SESSION_END}`), `advice: ${st}`);
  // What the advice says must work, once whatever made the lock is gone.
  rmSync(join(hooks, "post-checkout"));
  rmSync(gitPath(x, "index.lock"));
  git(["rebase", "--abort"], x.B);
  assert(!rebaseInProgress(x), "the rebase folder outlived the abort by hand");
  assertEq(read(x.brainDir, "opie.md"), "# opie lane\nnew line\n", "own lane after the abort by hand");
  assertEq(aheadBehind(x), "1 1", "ahead behind");
});

test("W33 write, clone 1 behind, a LOCAL pre-push hook refuses the push that follows the rebase → the status is exactly the old one", () => {
  const x = fixture();
  upstream(x, "cc.md", "cc 1\n");
  // The hook runs on the first push too, which git then refuses as behind; the
  // push after the rebase is its second run.
  const hooks = join(x.root, "second-look-hooks");
  mkdirSync(hooks);
  writeFileSync(
    join(hooks, "pre-push"),
    '#!/bin/sh\nruns="$(dirname "$0")/runs"\necho run >> "$runs"\n[ "$(wc -l < "$runs")" -lt 2 ] && exit 0\necho "local guard: second look says no" >&2\nexit 1\n',
    { mode: 0o755 }
  );
  git(["config", "core.hooksPath", hooks], x.B);
  const st = writeLane(x);
  const start = `${FAILED} (rebased onto 1 upstream commit; second push FAILED (${GIT_LINE}`;
  const end = `')) — pull/rebase and push manually${OR_SESSION_END}`;
  assert(st.startsWith(start) && st.endsWith(end), `status: ${st}`);
  // Between the two there is the remote's path and nothing else.
  assert(!st.slice(start.length, -end.length).includes("'"), `more than a path in git's line: ${st}`);
  assert(!st.includes("the remote declined"), `status blames the remote: ${st}`);
  assert(!st.includes("helps only if"), `advice for a decline: ${st}`);
  assertEq(read(hooks, "runs"), "run\nrun\n", "runs of the hook");
  assertEq(aheadBehind(x), "1 0", "ahead behind");
  assert(!rebaseInProgress(x), "a rebase is still in progress");
});

test("W34 write, clone NOT behind, a LOCAL pre-push hook passes and prints a gate word, the remote declines → git's error line and the remote's words, not the local line", () => {
  const x = fixture();
  remoteDeclines(x, "secret in lane.md");
  localPrePush(x, "lint: 12 ok, 0 FAIL", 0);
  const st = writeLane(x);
  assertStatus(st, `${FAILED} (${GIT_LINE}`, `${DECLINED}: secret in lane.md)${FIX_FIRST}${OR_SESSION_END}`);
  assert(!st.includes("lint:"), `a local check that passed, as the reason: ${st}`);
  assertEq(aheadBehind(x), "1 0", "ahead behind");
});

// ── Cleanup + summary ───────────────────────────────────────────

rmSync(scratch, { recursive: true, force: true });
console.log(`\n${passed} passed, ${failed} failed\n`);
process.exit(failed ? 1 : 0);
