"""atomic_write_* onto a record a reader holds open (Windows)
(snag-mnemo-windows-replace-onto-open-record).

Python's open() on Windows never asks for FILE_SHARE_DELETE, so while any
reader holds a record open (the stick's _scan via sha256_file / read_bytes,
_copy_verified, the server's own reads), os.replace onto it is refused with
PermissionError. Readers hold a record for milliseconds, so the write now
retries the replace for a bounded time on Windows and raises the original
error after the deadline.
"""
from __future__ import annotations

import subprocess
import sys
import threading
import time

import pytest

from agentb import fsutil
from agentb.fsutil import atomic_write_bytes, atomic_write_text

win_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows share-mode semantics")


def _record(tmp_path):
    p = tmp_path / "memory" / "rec.json"
    p.parent.mkdir()
    atomic_write_text(p, '{"v": "old"}')
    return p


@pytest.mark.parametrize("writer", ["text", "bytes"])
def test_a_reader_holding_the_record_briefly_does_not_fail_the_write(tmp_path, writer):
    p = _record(tmp_path)
    f = open(p, "rb")                                   # as sha256_file / read_bytes do
    threading.Timer(0.15, f.close).start()             # a reader done in 150 ms
    try:
        if writer == "text":
            atomic_write_text(p, '{"v": "new"}')
        else:
            atomic_write_bytes(p, b'{"v": "new"}')
    finally:
        time.sleep(0.2)
        f.close()
    assert p.read_text(encoding="utf-8") == '{"v": "new"}'
    assert not p.with_suffix(".json.tmp").exists()


_HOLDER = r"""
import sys, time
f = open(sys.argv[1], "rb")
print("open", flush=True)
time.sleep(float(sys.argv[2]))
f.close()
"""


def test_another_process_holding_the_record_briefly_does_not_fail_the_write(tmp_path):
    p = _record(tmp_path)
    holder = subprocess.Popen([sys.executable, "-c", _HOLDER, str(p), "0.2"],
                              stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "open"
        atomic_write_text(p, '{"v": "new"}')
    finally:
        holder.wait(timeout=10)
    assert p.read_text(encoding="utf-8") == '{"v": "new"}'


@win_only
def test_a_reader_holding_past_the_deadline_still_raises(tmp_path):
    p = _record(tmp_path)
    t0 = time.monotonic()
    with open(p, "rb"):
        with pytest.raises(PermissionError):
            atomic_write_text(p, '{"v": "new"}')
    waited = time.monotonic() - t0
    deadline = getattr(fsutil, "REPLACE_RETRY_DEADLINE_S", 0.0)
    assert waited >= deadline, "gave up before the deadline"
    assert waited < deadline + 1.0, "retried well past the deadline"
    assert p.read_text(encoding="utf-8") == '{"v": "old"}'   # previous contents intact


def test_control_a_replace_that_succeeds_is_called_once_with_no_sleep(tmp_path, monkeypatch):
    # The replace is faked to succeed, so a virus scanner holding the fresh
    # file cannot turn this control into a retry: it pins the retry logic.
    p = _record(tmp_path)
    replaces, sleeps = [], []
    monkeypatch.setattr(fsutil.os, "replace", lambda a, b: replaces.append(b))
    monkeypatch.setattr(fsutil.time, "sleep", lambda s: sleeps.append(s))
    atomic_write_text(p, '{"v": "new"}')
    assert len(replaces) == 1 and sleeps == []


def test_control_other_os_errors_are_not_retried(tmp_path, monkeypatch):
    p = _record(tmp_path)
    calls = []

    def refuse(a, b):
        calls.append(b)
        raise FileNotFoundError(2, "gone")

    monkeypatch.setattr(fsutil.os, "replace", refuse)
    with pytest.raises(FileNotFoundError):
        atomic_write_text(p, '{"v": "new"}')
    assert len(calls) == 1


# ── unlink_with_retry: the delete twin (CC #8014) ──

def test_unlink_with_retry_rides_out_a_brief_reader(tmp_path, monkeypatch):
    p = _record(tmp_path)
    refusals, real_unlink = [], fsutil.os.unlink

    def unlink(target, *a, **k):
        try:
            return real_unlink(target, *a, **k)
        except PermissionError:
            refusals.append(target)
            raise

    monkeypatch.setattr(fsutil.os, "unlink", unlink)
    f = open(p, "rb")
    threading.Timer(0.15, f.close).start()             # a reader done in 150 ms
    try:
        fsutil.unlink_with_retry(p)
    finally:
        time.sleep(0.2)
        f.close()
    assert not p.exists()
    if sys.platform == "win32":
        assert refusals, "the reader never blocked the delete; the test proved nothing"


def test_control_unlink_missing_ok_and_other_errors_are_not_retried(tmp_path, monkeypatch):
    gone = tmp_path / "never-there.json"
    fsutil.unlink_with_retry(gone, missing_ok=True)    # no error, as Path.unlink
    sleeps = []
    monkeypatch.setattr(fsutil.time, "sleep", lambda s: sleeps.append(s))
    with pytest.raises(FileNotFoundError):
        fsutil.unlink_with_retry(gone)
    assert sleeps == []
