"""A stick pull onto a HOST record a reader holds open (Windows)
(snag-mnemo-windows-replace-onto-open-record, the stick half).

The server half was fixed at e422140 (fsutil._replace, now
fsutil.replace_with_retry). The stick lands a pulled record with its own
tmp + swap: _copy_verified (plain stick) and _transfer (encrypted stick),
which called os.replace with no retry. Python's open() on Windows never
asks for FILE_SHARE_DELETE, so while the server (or anything) is reading
that host record, the swap is refused with PermissionError and the pull
aborts.

The reader here is released 50 ms after the first swap is refused, so
the test is deterministic: it proves the collision happened (on Windows) and
that the pull rides it out instead of aborting.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time

import pytest

from agentb import fsutil
from agentb.stick import StickApplyError
from tests.test_stick import (
    FAST_KDF,
    PASS,
    courier,
    mem_path,
    read_mem,
    write_mem,
)
from agentb.stick import init_stick, unlock_stick


def _hold_until_refused(monkeypatch, path):
    """Open `path` as a reader does (plain open, no share-delete). The first
    os.replace onto it, or os.unlink of it (Path.unlink calls os.unlink),
    that Windows refuses closes the reader 50 ms later.
    Returns (reader, refusals)."""
    reader = open(path, "rb")
    refusals = []
    real_replace, real_unlink = os.replace, os.unlink

    def refused(target):
        if os.path.normcase(os.fspath(target)) == os.path.normcase(os.fspath(path)):
            if not refusals:
                threading.Timer(0.05, reader.close).start()
            refusals.append(target)

    def replace(src, dst, *a, **k):
        try:
            return real_replace(src, dst, *a, **k)
        except PermissionError:
            refused(dst)
            raise

    def unlink(target, *a, **k):
        try:
            return real_unlink(target, *a, **k)
        except PermissionError:
            refused(target)
            raise

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(os, "unlink", unlink)
    return reader, refusals


def _pull_onto_open_record(a, b, stick, monkeypatch):
    write_mem(a, "cc", "m1", "v1")
    courier(a, stick, "host-a")
    courier(b, stick, "host-b")
    write_mem(a, "cc", "m1", "v2 from A")
    courier(a, stick, "host-a")
    reader, refusals = _hold_until_refused(monkeypatch, mem_path(b, "cc", "m1"))
    try:
        r = courier(b, stick, "host-b")                 # the pull onto B's open record
    finally:
        reader.close()
    assert "memories/cc/memory/m1.json" in r.to_host
    assert read_mem(b, "cc", "m1")["summary"] == "v2 from A"
    assert not mem_path(b, "cc", "m1").with_suffix(".json.tmp").exists()
    if sys.platform == "win32":
        # Presence check: the reader really was in the way at the swap.
        assert refusals, "the reader never blocked the swap; the test proved nothing"


def test_plain_stick_pull_onto_an_open_host_record(tmp_path, monkeypatch):
    """_copy_verified (stick.py, the plain-stick landing)."""
    a, b, mount = tmp_path / "host_a", tmp_path / "host_b", tmp_path / "usb"
    a.mkdir(); b.mkdir(); mount.mkdir()
    stick = init_stick(mount)
    _pull_onto_open_record(a, b, stick, monkeypatch)


def test_encrypted_stick_pull_onto_an_open_host_record(tmp_path, monkeypatch):
    """_transfer (stick.py, the decrypt-and-land path)."""
    a, b, mount = tmp_path / "host_a", tmp_path / "host_b", tmp_path / "usb"
    a.mkdir(); b.mkdir(); mount.mkdir()
    stick = init_stick(mount, passphrase=PASS, kdf_params=FAST_KDF)
    unlock_stick(stick, a, PASS)
    unlock_stick(stick, b, PASS)
    _pull_onto_open_record(a, b, stick, monkeypatch)


# ── a pull that DELETES a host record a reader holds open (CC #8014) ──────
# The stick deleted on A, so B's sync deletes B's copy (del_host,
# hp.unlink). Windows refuses to delete a file another handle has open
# (WinError 32), and the sync stopped part-way.

def _two_records_on_both(tmp_path, encrypted):
    a, b, mount = tmp_path / "host_a", tmp_path / "host_b", tmp_path / "usb"
    a.mkdir(); b.mkdir(); mount.mkdir()
    if encrypted:
        stick = init_stick(mount, passphrase=PASS, kdf_params=FAST_KDF)
        unlock_stick(stick, a, PASS)
        unlock_stick(stick, b, PASS)
    else:
        stick = init_stick(mount)
    write_mem(a, "cc", "m1", "doomed")
    write_mem(a, "cc", "m2", "stays")       # 1 of 2 deleted: under the mass-delete guard's size
    courier(a, stick, "host-a")
    courier(b, stick, "host-b")
    mem_path(a, "cc", "m1").unlink()
    courier(a, stick, "host-a")              # the delete is now on the stick
    return a, b, stick


@pytest.mark.parametrize("encrypted", [False, True], ids=["plain", "encrypted"])
def test_pull_that_deletes_an_open_host_record(tmp_path, monkeypatch, encrypted):
    a, b, stick = _two_records_on_both(tmp_path, encrypted)
    doomed = mem_path(b, "cc", "m1")
    reader, refusals = _hold_until_refused(monkeypatch, doomed)
    try:
        r = courier(b, stick, "host-b")                 # deletes B's open record
    finally:
        reader.close()
    assert "memories/cc/memory/m1.json" in r.deleted_on_host
    assert not doomed.exists()
    assert read_mem(b, "cc", "m2")["summary"] == "stays"
    if sys.platform == "win32":
        assert refusals, "the reader never blocked the delete; the test proved nothing"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows share-mode semantics")
def test_control_a_reader_held_past_the_deadline_still_stops_the_delete(tmp_path, monkeypatch):
    """The retry is bounded: a handle that never lets go still stops the sync,
    loudly, after the deadline, leaving the record and the stick as they
    were, and the next sync (reader gone) finishes the delete."""
    a, b, stick = _two_records_on_both(tmp_path, encrypted=False)
    doomed = mem_path(b, "cc", "m1")
    gen_before = json.loads((stick / "manifest.json").read_text())["generation"]
    refused_at, real_unlink = [], os.unlink

    def unlink(target, *x, **k):          # time the delete attempts themselves
        try:
            return real_unlink(target, *x, **k)
        except PermissionError:
            refused_at.append(time.monotonic())
            raise

    monkeypatch.setattr(os, "unlink", unlink)
    with open(doomed, "rb"):
        with pytest.raises(StickApplyError) as ei:
            courier(b, stick, "host-b")
    monkeypatch.undo()
    msg = str(ei.value)
    deadline = fsutil.REPLACE_RETRY_DEADLINE_S
    span = refused_at[-1] - refused_at[0]
    assert len(refused_at) > 1, "the delete was never retried"
    assert span >= deadline - 0.05, "gave up before the deadline"
    assert span < deadline + 1.0, "retried well past the deadline"
    assert "SYNC STOPPED PART-WAY" in msg and "winerror 32" in msg
    assert "the stick still matches its manifest" in msg and "next sync carries on" in msg
    assert doomed.exists()                                  # nothing half-deleted
    assert json.loads((stick / "manifest.json").read_text())["generation"] == gen_before
    assert not (stick / "state" / "lock").exists()
    r = courier(b, stick, "host-b")                         # reader gone
    assert "memories/cc/memory/m1.json" in r.deleted_on_host and not doomed.exists()
