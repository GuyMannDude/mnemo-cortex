"""A folder the stick sync cannot LIST must never read as its files deleted.

glob and rglob drop such a folder without an error, so every file below it
was missing from the scan, and a missing file is what a delete looks like:
the sync removed the other side's copies
(snag-stick-scan-unreadable-subdir-reads-as-delete). The scan now names the
folder, and everything known below it is skipped as unknown.

The denial is a real one on every OS: chmod 000 on POSIX, an icacls deny
entry on Windows. Each test first proves the folder really refuses a
listing; where it cannot be made to (root on Linux), the test skips.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from agentb.stick import (
    StickError, _scan, _spread_unreadable, init_stick, repair_manifest,
    shard_of, sync, verify_manifest,
)


@contextlib.contextmanager
def unlistable(d: Path):
    """Deny listing of d for the length of the block."""
    if os.name == "nt":
        who = os.environ["USERNAME"]
        subprocess.run(["icacls", str(d), "/deny", f"{who}:(RD)"],
                       check=True, capture_output=True)
        undo = lambda: subprocess.run(["icacls", str(d), "/remove:d", who],
                                      check=True, capture_output=True)
    else:
        mode = d.stat().st_mode & 0o777
        d.chmod(0)
        undo = lambda: d.chmod(mode)
    try:
        try:
            os.listdir(d)
        except OSError:
            pass
        else:
            pytest.skip("cannot make a folder unlistable here (running as root?)")
        yield
    finally:
        undo()


def _pad_host(tmp_path):
    """A host whose pad holds open/a.md, locked/b.md and locked/deep/c.md,
    all carried to a fresh stick."""
    host, mount = tmp_path / "host", tmp_path / "usb"
    host.mkdir()
    mount.mkdir()
    stick = init_stick(mount)
    for rel in ("open/a.md", "locked/b.md", "locked/deep/c.md"):
        f = host / "pad" / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(rel)
    r = sync(host, stick, host_id="host-a")
    assert sorted(r.to_stick) == ["pad/locked/b.md", "pad/locked/deep/c.md",
                                  "pad/open/a.md"], r
    return host, stick


BELOW = ["pad/locked/b.md", "pad/locked/deep/c.md"]


def _pad_files(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix()
                  for p in (root / "pad").rglob("*") if p.is_file())


ALL = ["pad/locked/b.md", "pad/locked/deep/c.md", "pad/open/a.md"]


def test_scan_names_a_folder_it_cannot_list(tmp_path):
    host, _ = _pad_host(tmp_path)
    bad: dict[str, str] = {}
    with unlistable(host / "pad" / "locked"):
        seen = _scan(host / "pad", "**/*", unreadable=bad)
        assert list(seen) == ["open/a.md"]
        assert list(bad) == ["locked/"] and "Error" in bad["locked/"], bad
        with pytest.raises(OSError):                # no dict: it raises, loudly
            _scan(host / "pad", "**/*")


def test_unlistable_host_folder_deletes_nothing_off_the_stick(tmp_path):
    host, stick = _pad_host(tmp_path)
    with unlistable(host / "pad" / "locked"):
        r = sync(host, stick, host_id="host-a")
    assert r.deleted_on_stick == [] and r.deleted_on_host == [], r
    assert r.to_stick == [] and r.to_host == [], r
    assert r.skipped == ["pad/locked/"] + BELOW, r
    assert r.skip_reasons["pad/locked/"].startswith("unreadable on the host ("), r
    assert r.skip_reasons["pad/locked/b.md"].endswith(", below locked/)"), r
    assert _pad_files(stick) == ALL                 # the stick kept every copy
    verify_manifest(stick)
    r = sync(host, stick, host_id="host-a")         # readable again: a clean pass
    assert r.skipped == [] and r.deleted_on_stick == [] and r.to_stick == [], r
    assert _pad_files(stick) == ALL and _pad_files(host) == ALL


def _verify_passed(monkeypatch):
    """The stick turned unlistable just AFTER the sync's opening verify (which
    refuses a stick it cannot read): verify hands back the manifest as is."""
    import agentb.stick as st
    monkeypatch.setattr(st, "verify_manifest", lambda stick, resume=None:
                        json.loads((stick / "manifest.json").read_text()))


def test_unlistable_stick_folder_never_costs_the_host_its_files(tmp_path):
    """POSIX: the files below cannot be opened either, so the sync's opening
    verify refuses the stick. Windows: a folder that denies listing still
    opens its files by name, verify passes, and the scan is what stands
    between that folder and a delete on the host."""
    host, stick = _pad_host(tmp_path)
    r = None
    with unlistable(stick / "pad" / "locked"):
        try:
            r = sync(host, stick, host_id="host-a")
        except StickError:
            pass
    if r is not None:
        assert r.deleted_on_host == [] and r.deleted_on_stick == [], r
        assert r.skipped == ["pad/locked/"] + BELOW, r
    assert _pad_files(host) == ALL
    r = sync(host, stick, host_id="host-a")
    assert r.skipped == [] and r.deleted_on_host == [], r


def test_stick_folder_unlistable_after_verify_deletes_nothing_on_the_host(tmp_path, monkeypatch):
    host, stick = _pad_host(tmp_path)
    _verify_passed(monkeypatch)
    with unlistable(stick / "pad" / "locked"):
        r = sync(host, stick, host_id="host-a")
    assert r.deleted_on_host == [] and r.deleted_on_stick == [], r
    assert r.to_stick == [] and r.to_host == [], r   # nothing written into it either
    assert r.skipped == ["pad/locked/"] + BELOW, r
    assert r.skip_reasons["pad/locked/b.md"].startswith("unreadable on the stick ("), r
    assert _pad_files(host) == ALL                  # the host kept every file
    monkeypatch.undo()
    verify_manifest(stick)
    r = sync(host, stick, host_id="host-a")
    assert r.skipped == [] and r.deleted_on_host == [], r


def _mem(host: Path, mid: str) -> Path:
    return host / "agents" / "cc" / "memory" / f"{mid}.json"


def _mem_host(tmp_path):
    host, mount = tmp_path / "host", tmp_path / "usb"
    host.mkdir()
    mount.mkdir()
    stick = init_stick(mount)
    _mem(host, "m1").parent.mkdir(parents=True)
    _mem(host, "m1").write_text(json.dumps({"id": "m1", "summary": "v1"}))
    r = sync(host, stick, host_id="host-a", pad=False)
    assert r.to_stick == ["memories/cc/memory/m1.json"], r
    return host, stick


def _stick_mem(stick: Path) -> Path:
    return stick / "memories" / "cc" / "memory" / shard_of("m1.json") / "m1.json"


def test_unlistable_host_memory_folder_deletes_nothing_off_the_stick(tmp_path):
    """The memory channels scan one folder, not a tree: the folder itself."""
    host, stick = _mem_host(tmp_path)
    assert _stick_mem(stick).is_file()
    with unlistable(_mem(host, "m1").parent):
        r = sync(host, stick, host_id="host-a", pad=False)
    assert r.deleted_on_stick == [] and r.to_host == [], r
    assert "memories/cc/memory/m1.json" in r.skipped, r
    assert r.skip_reasons["memories/cc/memory/m1.json"].endswith(", the folder itself)"), r
    assert _stick_mem(stick).is_file()
    r = sync(host, stick, host_id="host-a", pad=False)
    assert r.skipped == [] and r.deleted_on_stick == [], r


def test_unlistable_stick_shard_folder_stops_sync_and_repair_by_name(tmp_path, monkeypatch):
    """Records in a shard folder share no path prefix to skip by, so a shard
    folder that cannot be listed stops the pass. Repair too: rebuilt without
    them, the manifest would drop records the stick still holds."""
    host, stick = _mem_host(tmp_path)
    before = (stick / "manifest.json").read_text()
    with unlistable(_stick_mem(stick).parent):
        with pytest.raises(StickError, match="cannot be listed"):
            repair_manifest(stick)
        _verify_passed(monkeypatch)
        with pytest.raises(StickError, match="cannot be listed"):
            sync(host, stick, host_id="host-a", pad=False)
    monkeypatch.undo()
    assert (stick / "manifest.json").read_text() == before
    assert _mem(host, "m1").is_file() and _stick_mem(stick).is_file()
    r = sync(host, stick, host_id="host-a", pad=False)
    assert r.skipped == [] and r.deleted_on_host == [], r


def test_repair_keeps_the_entries_below_a_folder_it_cannot_list(tmp_path):
    host, stick = _pad_host(tmp_path)
    before = json.loads((stick / "manifest.json").read_text())["files"]
    bad: dict[str, str] = {}
    with unlistable(stick / "pad" / "locked"):
        repair_manifest(stick, unreadable=bad)
    after = json.loads((stick / "manifest.json").read_text())["files"]
    for rel in BELOW:
        assert after[rel] == before[rel], rel       # kept, not dropped
        assert rel in bad
    assert "pad/locked/" in bad
    verify_manifest(stick)


def test_spread_marks_only_what_lies_below():
    bad = {"locked/": "PermissionError errno 13", "own.md": "its own reason",
           "sub": "PermissionError errno 13"}
    known = ["locked/b.md", "locked/deep/c.md", "locked2/x.md", "open/a.md",
             "own.md", "sub/y.md", "subway.md"]
    out = _spread_unreadable(bad, known)
    assert out["locked/b.md"] == "PermissionError errno 13, below locked/"
    assert out["locked/deep/c.md"] == "PermissionError errno 13, below locked/"
    assert out["sub/y.md"] == "PermissionError errno 13, below sub"
    assert out["own.md"] == "its own reason"
    for untouched in ("locked2/x.md", "open/a.md", "subway.md"):
        assert untouched not in out
    assert bad == {"locked/": "PermissionError errno 13", "own.md": "its own reason",
                   "sub": "PermissionError errno 13"}           # input not mutated
    root = _spread_unreadable({"/": "PermissionError errno 13"}, known)
    assert set(root) == set(known) | {"/"}
    assert root["open/a.md"] == "PermissionError errno 13, the folder itself"
