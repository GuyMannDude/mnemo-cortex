"""#7620: the redaction walk hands the GIL over on purpose.

A big transcript upload is redacted in a worker thread. Without a
deliberate hand-off every GIL request from the event loop waits out a full
switch interval, so /health crawled during uploads. These tests pin the
hand-off RATE (one to two per redact_text call off the loop, none on a
loop thread) by spying on the yield point, with no timing assert, and pin that
the redaction output did not change.

#7637: the hand-off is OFF on Windows (it measured slower on the live
Windows host). Each rate test pins sys.platform, so the file passes on a
real Windows box too.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import threading

import pytest

import agentb.redact as redact
import agentb.transcripts as transcripts
from agentb.transcripts import parse_transcript

_B = "AbCdEfGh" + "IjKlMnOp" + "QrStUvWx" + "Yz012345"
_HEX = "9f86" + "d081" + "884c" + "7d65" + "9a2f" + "eaa0" + "c55a" + "d015"
_PEM = "MIIEow" + "IBAAKCAQEA" + _B * 2

# One synthetic sample per pattern kind (assembled at runtime so no
# key-shaped literal sits in the file).
SAMPLES = [
    "sk-or-" + "v1-" + _HEX + _HEX,
    "sk-ant-" + "api03-" + _B + "_-" + _B[:8],
    "sk-ant-" + "admin01-" + _B + _B,
    "sk-proj-" + _B,
    "sk-" + _B,
    "ghp_" + _B + "6789",
    "github_pat_" + "11ABCDEFG0_" + _B + _B[:10],
    "AKIA" + "IOSFODNN" + "7EXAMPLE",
    "AIza" + "SyA-" + _B + "9",
    "ya29." + _B + _B,
    "xoxb-" + "1234567890-" + "1234567890123-" + _B[:16],
    "https://hooks.slack.com/" + "services/T0000AAAA/B0000BBBB/" + _B[:24],
    "https://discord.com/api/" + "webhooks/123456789012345678/" + _B + _B,
    "sk_live_" + _B,
    "tskey-" + "auth-" + "kFGiAS5CNTRL-" + _B[:16],
    "hf_" + _B + "6789",
    "npm_" + _B + "6789",
    "shpat_" + _HEX,
    "-----BEGIN " + "RSA PRIVATE KEY-----\n" + _PEM + "\n-----END " + "RSA PRIVATE KEY-----",
    "eyJ" + "hbGciOiJIUzI1NiJ9" + "." + "eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0" + "." + _B + _B[:11],
    "api_key = '" + _B + "'",
    "set MNEMO_AUTH_" + "TOKEN=" + "Zx9kQp3v" + "Tn8wRy2mLb6cHd4f" + " then restart",
    "Cookie: sid=" + _B + "; theme=dark",
    "password=" + _B,
    '{"password": "' + _B + '"}',
    "postgres://mnemo:" + "sup3rs3cret@db.internal/cortex",
    "Authorization: Bearer " + _B,
    "connect(host=h, password=pw_var1, port=5432)",
    'x = "' + "_KEY: " + _B + '"',
    "AIzaSy" + "Ab12Cd34Ef",
    "sk-ant-" + "api03-" + "Ab12Cd34Ef",
    "sk-ant-" + "api03-" + _B[:16] + " " + _B[16:] + _B,      # split key
]


def _corpus() -> bytes:
    sid = "0f8fad5b-d9cb-469f-a165-70867728950e"
    lines = []
    for i, s in enumerate(SAMPLES):
        lines.append(json.dumps({"type": "user", "sessionId": sid, "uuid": f"u{i}",
                                 "message": {"role": "user", "content": "note " + s}}))
        lines.append(json.dumps({"type": "assistant", "sessionId": sid, "uuid": f"a{i}",
                                 "message": {"role": "assistant", "content": [
                                     {"type": "tool_use", "id": f"t{i}", "name": "Bash",
                                      "input": {s: 1, "password": s, "cmd": "echo " + s}}]}}))
        lines.append("not json " + s)
    # A duplicated key (raw text: a dict literal would keep only one), so
    # the parser's dropped-value path runs too.
    lines.append('{"type":"user","sessionId":"' + sid + '","uuid":"d",'
                 '"message":{"content":"x"},"token":"sk-' + _B + '","token":"b"}')
    return ("\n".join(lines) + "\n").encode()


# sha256 of parse_transcript(_corpus()) lines + sorted counts on master
# ea2f928, before the hand-off existed. If this moves, redaction output moved.
MASTER_SHA = "8d6d78b1a4359acb84bfb5a3337802d8fee3e12962de59a538593e9d180f8d54"


def _fingerprint(p) -> str:
    blob = json.dumps({"lines": p.lines, "counts": sorted(p.redactions.items())},
                      ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def test_corpus_hits_every_pattern_kind():
    p = parse_transcript(_corpus())
    kinds = {k for k, _ in redact.SECRET_PATTERNS} | {"credential-field"}
    assert kinds <= set(p.redactions), sorted(kinds - set(p.redactions))


def test_redaction_output_identical_to_master():
    assert _fingerprint(parse_transcript(_corpus())) == MASTER_SHA


def _spy(monkeypatch):
    yields, calls = [], []
    monkeypatch.setattr(redact, "_yield_gil", lambda: yields.append(1))
    real = redact.redact_text

    def counting(text):
        if text:
            calls.append(1)
        return real(text)
    monkeypatch.setattr(redact, "redact_text", counting)
    monkeypatch.setattr(transcripts, "redact_text", counting)
    return yields, calls


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_walk_in_a_worker_thread_yields_at_least_once_per_redact_text_call(monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    yields, calls = _spy(monkeypatch)
    t = threading.Thread(target=parse_transcript, args=(_corpus(),))
    t.start()
    t.join()
    assert len(calls) > 100
    # more than one per call: reruns after a hit, and the walk's own counter
    assert len(calls) <= len(yields) <= 2 * len(calls)


def test_walk_in_a_worker_thread_on_windows_never_yields(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    yields, calls = _spy(monkeypatch)
    t = threading.Thread(target=parse_transcript, args=(_corpus(),))
    t.start()
    t.join()
    assert len(calls) > 100
    assert yields == []


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_redaction_on_an_event_loop_thread_never_yields(monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    yields, calls = _spy(monkeypatch)

    async def on_loop():
        parse_transcript(_corpus())
        redact.redact_text("password=" + _B)
    asyncio.run(on_loop())
    assert len(calls) > 100
    assert yields == []


def test_the_yield_is_sleep_zero(monkeypatch):
    """A non-zero sleep can round up to a 15.6 ms timer tick on Windows:
    tens of thousands of them would stall an upload for minutes."""
    monkeypatch.setattr(sys, "platform", "linux")
    slept = []
    monkeypatch.setattr(redact.time, "sleep", lambda s: slept.append(s))
    t = threading.Thread(target=redact.redact_text, args=("password=" + _B,))
    t.start()
    t.join()
    assert slept == [0]



def test_long_embedded_walk_hands_off_too(monkeypatch):
    """REDACTION_VERSION 8: a string leaf holding a big JSON array of
    numbers runs no redact_text call while it is walked, so the walk hands
    the GIL over every _EMBEDDED_YIELD_EVERY nodes itself."""
    monkeypatch.setattr(sys, "platform", "linux")
    yields = []
    monkeypatch.setattr(redact, "_yield_gil", lambda: yields.append(1))
    n = 50_000
    leaf = json.dumps(list(range(n)))
    t = threading.Thread(target=redact.redact_obj, args=({"content": leaf},))
    t.start()
    t.join()
    assert len(yields) >= n // redact._EMBEDDED_YIELD_EVERY
