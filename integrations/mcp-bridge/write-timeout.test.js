// write-timeout.test.js — the bridge must wait for a /writeback longer than the
// server waits for a record lock (#7525). A client that aborts first does not
// stop the server: the write still lands when the lock frees, and the capture
// buffer's retry lands a second copy. Reads both source constants as text; it
// never imports server.js (that would connect to a Mnemo).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const src = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const bridge = src("./server.js");
const fsutil = src("../../agentb/fsutil.py");

function constant(text, re, label) {
  const m = text.match(re);
  assert.ok(m, `${label} not found`);
  return Number(m[1].replace(/_/g, ""));
}

test("the bridge's write timeout is above the server's record-lock deadline", () => {
  const writeMs = constant(bridge, /^const WRITE_TIMEOUT_MS = ([\d_]+);$/m, "WRITE_TIMEOUT_MS");
  const lockS = constant(fsutil, /^LOCK_DEADLINE_S = ([\d.]+)$/m, "LOCK_DEADLINE_S");
  assert.ok(writeMs > lockS * 1000,
    `WRITE_TIMEOUT_MS ${writeMs} must exceed LOCK_DEADLINE_S ${lockS} s`);
});

test("every /writeback the bridge sends uses the write timeout", () => {
  const calls = bridge.match(/mnemoRequest\("POST", "\/writeback"[^\n]*/g) || [];
  assert.ok(calls.length >= 3, `expected the writeback, capture post and resend calls, found ${calls.length}`);
  for (const c of calls) assert.match(c, /WRITE_TIMEOUT_MS\)/, c);
});
