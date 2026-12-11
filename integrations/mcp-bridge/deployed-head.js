// deployed-head.js — is the checkout this bridge serves from the deployed
// commit? (bridge 2.44.0, snag-mnemo-bridge-no-deployed-head-check)
//
// Every seat launches `node <live checkout>/integrations/mcp-bridge/server.js`,
// so a branch checked out in the live checkout is served to every agent on the
// next client start. The deploy step writes the commit it deployed to a record
// file; this compares that record with the checkout's HEAD once per process.
//
// Rules this module keeps:
// - OPT-IN BY PRESENCE. No env and no file at the default path = OFF: no git
//   call, no output (a customer never set this up). Env set and no file =
//   NO-RECORD, loudly.
// - START + SCREAM, NEVER REFUSE. No verdict stops, delays or refuses the
//   bridge; the check runs after the stdio handshake, async only.
// - A check that throws resolves to a sixth verdict, CHECK-FAILED: the guard
//   can never take an agent's boot away.
// - NEVER STDOUT. stdout is the MCP protocol channel. The scream goes to one
//   stderr line and to the agent_startup boot block.
import { execFile } from "node:child_process";
import { readFile, access } from "node:fs/promises";
import { join } from "node:path";

export const DEFAULT_RECORD_FILE = (home) =>
  join(home, ".config", "agentb-server", "deployed-head");
export const GIT_TIMEOUT_MS = 10_000;
const BOOT_WAIT_MS = 3_000;

export const gitOptions = (cwd) => ({ cwd, timeout: GIT_TIMEOUT_MS, windowsHide: true });

function runGit(args, cwd) {
  return new Promise((resolve, reject) => {
    execFile("git", args, gitOptions(cwd), (err, stdout, stderr) => {
      if (err) reject(new Error(String(stderr || "").trim() || err.message));
      else resolve(stdout);
    });
  });
}

// The record may be written by PowerShell on Windows, so its encoding is not
// assumed: UTF-16LE with an FF FE mark, else UTF-8. The first run of exactly
// 40 hex digits is the commit (a UTF-8 BOM, CRLF and spaces around it are
// skipped by the search itself); null if there is none.
export function parseRecord(buf) {
  const text = buf.length >= 2 && buf[0] === 0xff && buf[1] === 0xfe
    ? buf.subarray(2).toString("utf16le")
    : buf.toString("utf8");
  const m = text.match(/(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])/i);
  return m ? m[0].toLowerCase() : null;
}

// Which record file to read, or null when the check is OFF.
async function recordFileFor(env, home) {
  if (env.MNEMO_DEPLOYED_HEAD_FILE) return env.MNEMO_DEPLOYED_HEAD_FILE;
  const file = DEFAULT_RECORD_FILE(home);
  try {
    await access(file);
    return file;
  } catch {
    return null;
  }
}

// Verdicts, first hit wins: GIT-FAILED, NO-RECORD, MISMATCH, DIRTY, MATCH.
export async function checkDeployedHead({ serverDir, env, home, git = runGit }) {
  const recordFile = await recordFileFor(env, home);
  if (!recordFile) return { verdict: "OFF" };
  const r = { verdict: "", head: "", record: "", tracked: 0, recordFile, reason: "" };

  try {
    const top = (await git(["rev-parse", "--show-toplevel"], serverDir)).trim();
    r.head = (await git(["rev-parse", "HEAD"], top)).trim();
    // --no-optional-locks: status must never take .git/index.lock in the live
    // checkout, or a deploy running at the same moment can fail on it.
    const status = await git(["--no-optional-locks", "status", "--porcelain", "--untracked-files=no"], top);
    r.tracked = status.split("\n").filter((l) => l.trim()).length;
  } catch (e) {
    return { ...r, verdict: "GIT-FAILED", reason: e.message.split("\n")[0] };
  }

  let buf;
  try {
    buf = await readFile(recordFile);
  } catch (e) {
    return { ...r, verdict: "NO-RECORD", reason: e.code === "ENOENT" ? "no record file" : e.message };
  }
  r.record = parseRecord(buf) || "";
  if (!r.record) return { ...r, verdict: "NO-RECORD", reason: "unreadable record" };

  if (r.head !== r.record) return { ...r, verdict: "MISMATCH" };
  if (r.tracked > 0) return { ...r, verdict: "DIRTY" };
  return { ...r, verdict: "MATCH" };
}

const SERVING = "this bridge is serving code that is not the deployed commit";
const UNCONFIRMED = "could not confirm this bridge is serving the deployed commit";

const quiet = (r) => r.verdict === "OFF" || r.verdict === "MATCH" || r.verdict === "RUNNING";

// The one stderr line, or null when there is nothing to scream.
export function stderrLine(r) {
  if (quiet(r)) return null;
  return `DEPLOYED-HEAD ${r.verdict} head=${r.head || "unknown"} record=${r.record || "none"} ` +
    `tracked_changes=${r.tracked} record_file=${r.recordFile}` +
    (r.reason ? ` reason=${r.reason}` : "") + "\n";
}

// What agent_startup shows: `top` leads the boot block, `bullet` sits with the
// header bullets. MATCH stays one short bullet (boot budget); OFF is nothing.
export function bootLines(r) {
  if (r.verdict === "OFF") return { top: "", bullet: "" };
  if (r.verdict === "RUNNING") return { top: "", bullet: "- **Deployed head:** check still running\n" };
  if (r.verdict === "MATCH") return { top: "", bullet: `- **Deployed head:** MATCH ${r.head.slice(0, 7)}\n` };
  return {
    top: `🛑 **DEPLOYED HEAD ${r.verdict}** head=${r.head || "unknown"} record=${r.record || "none"} ` +
      `record_file=${r.recordFile}` +
      (r.verdict === "DIRTY" ? ` tracked_changes=${r.tracked}` : "") +
      (r.reason ? ` (${r.reason})` : "") +
      ` — ${r.verdict === "MISMATCH" || r.verdict === "DIRTY" ? SERVING : UNCONFIRMED}: ` +
      `tell whoever deploys this server.\n\n`,
    bullet: "",
  };
}

// One check per process. start() after the handshake; forBoot() starts it if
// nothing has, then waits at most waitMs before answering RUNNING. The
// promise never rejects: any throw (in the check or in the stderr write)
// becomes CHECK-FAILED or is dropped, so awaiting it cannot fail a boot.
export function createDeployedHead({ serverDir, env, home, stderr, check = checkDeployedHead }) {
  let running = null;
  const start = () => {
    if (!running) {
      running = Promise.resolve()
        .then(() => check({ serverDir, env, home }))
        .catch((e) => ({
          verdict: "CHECK-FAILED", head: "", record: "", tracked: 0, recordFile: "unknown",
          reason: String(e && e.message || e).split("\n")[0],
        }))
        .then((r) => {
          const line = stderrLine(r);
          try {
            if (line) stderr.write(line);
          } catch {
            // Nowhere left to report it; the boot line still carries the verdict.
          }
          return r;
        });
    }
    return running;
  };
  const forBoot = (waitMs = BOOT_WAIT_MS) => {
    let timer;
    const wait = new Promise((resolve) => {
      timer = setTimeout(() => resolve({ verdict: "RUNNING" }), waitMs);
    });
    return Promise.race([start(), wait]).finally(() => clearTimeout(timer));
  };
  return { start, forBoot };
}
