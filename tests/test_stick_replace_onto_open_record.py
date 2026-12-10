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

import os
import sys
import threading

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
    os.replace onto it that Windows refuses closes the reader 50 ms later.
    Returns (reader, refusals)."""
    reader = open(path, "rb")
    refusals = []
    real_replace = os.replace

    def replace(src, dst, *a, **k):
        try:
            return real_replace(src, dst, *a, **k)
        except PermissionError:
            if os.path.normcase(os.fspath(dst)) == os.path.normcase(os.fspath(path)):
                if not refusals:
                    threading.Timer(0.05, reader.close).start()
                refusals.append(dst)
            raise

    monkeypatch.setattr(os, "replace", replace)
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
