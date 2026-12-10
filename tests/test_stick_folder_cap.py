"""ORDER #7233: the stick refuses BEFORE any write when a folder would pass
its file system's per-folder entry cap (FAT: 65,536 entries, 3 per memory
file), a write the OS refuses mid-apply is a StickError naming what the OS
said (never a Traceback), and the CLI escapes StickError text so Rich
markup cannot eat a bracketed name (snag-stick-fat32-dir-entry-limit,
snag-stick-refusal-rich-eats-channel-name). The real-FAT32 control is
tests/fat32_probe.py (needs a mounted vfat volume)."""
from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path

import pytest

from agentb import stick as stickmod
from agentb.stick import (FAT_MAX_DIR_ENTRIES, FolderCap, StickApplyError, StickError,
                          detect_folder_cap, fat_entries_for_name, init_stick, shard_of,
                          sync)

CAP30 = FolderCap("vfat", 30, "test")
NOCAP = FolderCap("ext4", None, "test")
MEM = "memories/cc/memory"
# Schema 2 spreads files over 256 sub-folders; these tests fill ONE folder
# with a tiny cap, so every test name sits in the sub-folder of the first
# (21-character names, 3 FAT entries each, as before).
_ALL = (f"{j:016x}.json" for j in range(1 << 20))
SHARD = shard_of(f"{0:016x}.json")
NAMES = [n for n, _ in zip((n for n in _ALL if shard_of(n) == SHARD), range(64))]


def _host(tmp_path: Path, n: int, tenant: str = "cc", name: str = "host") -> Path:
    host = tmp_path / name
    mem = host / "agents" / tenant / "memory"
    mem.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        (mem / NAMES[i]).write_text(json.dumps({"id": NAMES[i][:-5]}))
    return host


def _stick(tmp_path: Path) -> Path:
    mount = tmp_path / "usb"
    mount.mkdir()
    return init_stick(mount)


def _tree(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        h.update(p.relative_to(root).as_posix().encode() + b"\0")
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()


def _says_full(msg: str, tmp_path: Path) -> bool:
    """Does the error call anything full? The message names the file the OS
    refused, under tmp_path, so the test's own folder names (a basetemp such
    as 'btfull', or a long test name) are cut out before looking."""
    return "full" in msg.replace(str(tmp_path), "<tmp>").lower()


def _gen(stick: Path) -> int:
    return json.loads((stick / "manifest.json").read_text())["generation"]


KW = dict(host_id="host-a", pad=False, facts=False)


# ── the entry math ──

@pytest.mark.parametrize("name,cost", [
    ("61d90f56fbd4eef7.json", 3),        # a memory file: 21 chars = 2 long + 1 short
    ("61d90f56fbd4eef7.json.tmp", 3),    # its temp name: 25 chars
    ("README.TXT", 1),                   # upper-case 8.3: the short entry only
    ("lock", 2),                         # lower case: Linux vfat adds a long entry
    ("a" * 13, 2), ("a" * 14, 3), ("a" * 26, 3), ("a" * 27, 4),
    ("é" * 13, 2),                       # counted in UTF-16 units, not bytes
])
def test_fat_entries_for_name(name, cost):
    assert fat_entries_for_name(name) == cost


def test_winstons_count_is_the_cap():
    """IGOR-2 11-27: 21,844 memory files filled a FAT32 folder. 2 (. and ..)
    + 3 per file = 65,534; one more file (3) passes 65,536."""
    per = fat_entries_for_name("61d90f56fbd4eef7.json")
    assert 2 + per * 21844 <= FAT_MAX_DIR_ENTRIES < 2 + per * 21845


# ── leg 1: refuse before any write ──

def test_fits_exactly_then_one_more_is_refused_with_nothing_written(tmp_path):
    """cap 30, new folder: 2 + 3 per file + 3 for the .tmp. 8 files = 29
    fits; 9 = 32 does not."""
    stick = _stick(tmp_path)
    host = _host(tmp_path, 8)
    rep = sync(host, stick, folder_cap=CAP30, **KW)
    assert len(rep.to_stick) == 8                   # the boundary: no false refusal
    gen, before = _gen(stick), _tree(stick)
    _host(tmp_path, 9)                              # one more memory on the host
    host_before = _tree(host)
    with pytest.raises(StickError, match="FOLDER FULL") as ei:
        sync(host, stick, folder_cap=CAP30, **KW)
    msg = str(ei.value)
    assert f"folder={stick / MEM / SHARD})" in msg and "vfat" in msg and "30" in msg
    assert "26 now" in msg and "1 new file" in msg  # 2 + 8*3 on disk, +1 planned
    assert "exFAT" in msg and "split-folder" in msg
    assert not isinstance(ei.value, StickApplyError)
    assert _tree(stick) == before and _gen(stick) == gen
    assert _tree(host) == host_before
    assert not (stick / "state" / "lock").exists()


def test_exactly_at_the_cap_fits(tmp_path):
    """The cap is a size the folder may REACH (65,536 x 32 bytes): a folder
    landing on exactly 30 of 30 syncs. An upper-case 8.3 stray (1 entry)
    makes it 2 + 1 + 8 x 3 + 3 = 30."""
    stick = _stick(tmp_path)
    folder = stick / MEM / SHARD
    folder.mkdir(parents=True)
    (folder / "X").write_text("")
    rep = sync(_host(tmp_path, 8), stick, folder_cap=CAP30, **KW)
    assert len(rep.to_stick) == 8


@pytest.mark.parametrize("how", ["force", "dry_run"])
def test_force_does_not_override_and_dry_run_reports_it(tmp_path, how):
    stick = _stick(tmp_path)
    host = _host(tmp_path, 9)
    before = _tree(stick)
    with pytest.raises(StickError, match="FOLDER FULL"):
        sync(host, stick, folder_cap=CAP30, **{how: True}, **KW)
    assert _tree(stick) == before and _gen(stick) == 0


def test_only_the_full_folder_is_named(tmp_path):
    """Two tenants: 'cc' fits, 'big' does not; the refusal names 'big'."""
    stick = _stick(tmp_path)
    host = _host(tmp_path, 3)
    _host(tmp_path, 9, tenant="big")
    with pytest.raises(StickError, match="FOLDER FULL") as ei:
        sync(host, stick, folder_cap=CAP30, **KW)
    assert f"folder={stick / 'memories' / 'big' / 'memory' / SHARD})" in str(ei.value)


def test_a_new_tenant_folder_counts_in_its_parent(tmp_path):
    """Each new memories/<tenant> name costs entries in memories/: 10 new
    tenants with 14-char names (3 entries each) = 2 + 30 > 30 there, while
    each tenant's own folder holds one file."""
    stick = _stick(tmp_path)
    host = tmp_path / "host"
    for i in range(10):
        _host(tmp_path, 1, tenant=f"tenant-{i:07d}")
    with pytest.raises(StickError, match="FOLDER FULL") as ei:
        sync(host, stick, folder_cap=CAP30, **KW)
    assert f"folder={stick / 'memories'})" in str(ei.value)
    assert "+30 for 0 new file(s)" in str(ei.value)


def test_no_cap_and_unknown(tmp_path):
    """A file system with no per-folder cap: nothing said. Unknown: one plain
    warning line, never a refusal."""
    stick = _stick(tmp_path)
    host = _host(tmp_path, 40)
    rep = sync(host, stick, folder_cap=FolderCap("ext4", None, "test"), **KW)
    assert len(rep.to_stick) == 40 and not rep.warnings
    _host(tmp_path, 41)
    rep = sync(host, stick, folder_cap=FolderCap("unknown", None, "no probe"), **KW)
    assert len(rep.to_stick) == 1
    assert rep.warnings == ["stick file system unknown (no probe): the per-folder "
                            "entry check was skipped"]


@pytest.mark.parametrize("fs,cap", [("vfat", FAT_MAX_DIR_ENTRIES), ("FAT32", FAT_MAX_DIR_ENTRIES),
                                    ("FAT", FAT_MAX_DIR_ENTRIES), ("msdos", FAT_MAX_DIR_ENTRIES),
                                    ("exFAT", None), ("NTFS", None), ("ext4", None)])
def test_cap_for_names(fs, cap):
    got = stickmod._cap_for(fs, "test")
    assert got.max_entries == cap and got.fs == fs


def test_cap_for_an_unknown_name_is_unknown():
    got = stickmod._cap_for("weirdfs", "test")
    assert got.fs == "unknown" and got.max_entries is None and "weirdfs" in got.how


@pytest.mark.skipif(not (sys.platform.startswith("linux") or sys.platform == "win32"),
                    reason="detection is Linux and Windows only")
def test_detection_names_a_real_file_system(tmp_path):
    """Presence check on the runner's real disk: Linux reads mountinfo,
    Windows calls GetVolumeInformationW; either must name a known file
    system (ext4/tmpfs/btrfs, NTFS/ReFS), not 'unknown'."""
    got = detect_folder_cap(tmp_path)
    assert got.fs != "unknown", got
    assert got.max_entries is None, got             # no runner disk is FAT


@pytest.mark.skipif(sys.platform == "win32", reason="_linux_fs reads POSIX mount points")
def test_linux_mountinfo_longest_mount_and_escaped_space(tmp_path, monkeypatch):
    mp = tmp_path / "MY STICK"
    (mp / "cortex").mkdir(parents=True)
    esc = str(mp).replace(" ", "\\040")
    info = tmp_path / "mountinfo"
    info.write_text(
        "22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw\n"
        f"99 22 8:17 / {esc} rw,nosuid - vfat /dev/sdb1 rw,shortname=mixed\n")
    real_open = open
    monkeypatch.setattr("builtins.open", lambda p, *a, **k: real_open(
        info if p == "/proc/self/mountinfo" else p, *a, **k))
    assert stickmod._linux_fs(mp / "cortex") == "vfat"
    assert stickmod._linux_fs(tmp_path) == "ext4"


# ── leg 2: a write the OS refuses mid-apply ──

def _fail_on_third(monkeypatch, err, before_raise=None):
    real, calls = stickmod._transfer, []

    def transfer(src, dst, *a, **kw):
        calls.append(dst)
        if len(calls) == 3:
            if before_raise:
                before_raise(dst)
            raise err(13, "Permission denied", str(dst) + ".tmp")
        return real(src, dst, *a, **kw)
    monkeypatch.setattr(stickmod, "_transfer", transfer)


def test_mid_apply_os_error_is_a_stick_error_saying_what_the_os_said(tmp_path, monkeypatch):
    """5 listed files, all edited on the host; the 3rd write is denied. The
    error says the OS reason and that 2 of the 5 planned writes landed, and
    does NOT call it a full folder: counting says it is not. Since #7307 the
    2 landed files are not TORN: the next sync resumes and finishes."""
    stick = _stick(tmp_path)
    host = _host(tmp_path, 5)
    sync(host, stick, folder_cap=CAP30, **KW)
    for p in (host / "agents/cc/memory").iterdir():
        p.write_text(json.dumps({"id": p.stem, "v": 2}))
    _fail_on_third(monkeypatch, PermissionError)
    with pytest.raises(StickApplyError) as ei:
        sync(host, stick, folder_cap=CAP30, **KW)
    msg = str(ei.value)
    assert "PermissionError errno 13" in msg and "Permission denied" in msg
    assert "2 of 5 planned stick write(s) had landed (0 of them new file(s))" in msg
    assert "still generation 1" in msg and "resumes" in msg
    assert "TORN" not in msg and "stick repair" not in msg
    assert not _says_full(msg, tmp_path)
    assert _gen(stick) == 1 and not (stick / "state" / "lock").exists()
    monkeypatch.undo()
    rep = sync(host, stick, folder_cap=CAP30, **KW)     # resumes, no repair
    assert any("interrupted at generation 1, resuming" in w for w in rep.warnings)
    assert _gen(stick) == 2
    assert all(json.loads(p.read_text())["v"] == 2
               for p in (stick / MEM).rglob("*.json"))


def test_mid_apply_new_files_only_is_not_torn(tmp_path, monkeypatch):
    stick = _stick(tmp_path)
    host = _host(tmp_path, 5)
    _fail_on_third(monkeypatch, PermissionError)
    with pytest.raises(StickApplyError) as ei:
        sync(host, stick, folder_cap=CAP30, **KW)
    msg = str(ei.value)
    assert "2 of 5 planned stick write(s) had landed (2 of them new file(s))" in msg
    assert "TORN" not in msg and "generation 0" in msg


def test_mid_apply_folder_that_filled_says_so(tmp_path, monkeypatch):
    """Another writer fills the folder between the pre-flight and the 3rd
    write: the OS reason stays, and the count adds that the folder is full."""
    stick = _stick(tmp_path)
    host = _host(tmp_path, 5)

    def racer(dst):
        for i in range(8):
            (dst.parent / f"zz-racer-{i:010d}.json").write_text("{}")
    _fail_on_third(monkeypatch, PermissionError, racer)
    with pytest.raises(StickApplyError) as ei:
        sync(host, stick, folder_cap=CAP30, **KW)
    msg = str(ei.value)
    assert "errno 13" in msg
    # 2 + 2 landed x 3 + 8 racers x 3 = 32
    assert "That folder holds 32 of the 30 directory entries a vfat folder allows: it is full." in msg


# ── leg 3: Rich does not eat bracketed text ──

def _cli_console(monkeypatch):
    from rich.console import Console
    from agentb import cli
    buf = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buf, width=1000, color_system=None))
    return cli, buf


def _cli_env(monkeypatch, tmp_path, raise_exc):
    import agentb.config
    import agentb.stick

    class Cfg:
        data_dir = str(tmp_path)

    monkeypatch.setattr(agentb.config, "load_config", lambda: Cfg())
    monkeypatch.setattr(agentb.stick, "load_host_config", lambda d: {})

    def boom(*a, **kw):
        raise raise_exc
    monkeypatch.setattr(agentb.stick, "sync", boom)
    cli, buf = _cli_console(monkeypatch)
    monkeypatch.setattr(cli, "_stick_locate", lambda m, h: tmp_path)
    toasts = []
    monkeypatch.setattr(cli, "_notify_desktop", lambda t, b: toasts.append((t, b)))
    return cli, buf, toasts


def test_refusal_keeps_bracketed_text(monkeypatch, tmp_path):
    cli, buf, toasts = _cli_env(monkeypatch, tmp_path,
                                StickError("GUARD [dreamer] at [bold]x[/bold]"))
    assert cli._stick_run_sync(None, (), None, False, False, notify=True) is False
    out = buf.getvalue()
    assert "SYNC REFUSED GUARD [dreamer] at [bold]x[/bold]" in out, out
    assert toasts == [("Cortex Stick — SYNC REFUSED", "GUARD [dreamer] at [bold]x[/bold]")]


def test_part_way_failure_says_failed(monkeypatch, tmp_path):
    cli, buf, toasts = _cli_env(monkeypatch, tmp_path,
                                StickApplyError("SYNC STOPPED PART-WAY: [cc]"))
    assert cli._stick_run_sync(None, (), None, False, False, notify=True) is False
    assert "SYNC FAILED SYNC STOPPED PART-WAY: [cc]" in buf.getvalue()
    assert toasts[0][0] == "Cortex Stick — SYNC FAILED"


def test_mass_delete_guard_names_the_channel_outside_brackets(tmp_path):
    stick = _stick(tmp_path)
    host = _host(tmp_path, 10)
    sync(host, stick, folder_cap=NOCAP, **KW)
    for p in list((host / "agents/cc/memory").iterdir())[:5]:
        p.unlink()
    with pytest.raises(StickError, match=r"MASS-DELETE GUARD \(channel=memories/cc/memory\)"):
        sync(host, stick, folder_cap=NOCAP, **KW)


def test_windows_toast_doubles_single_quotes(monkeypatch):
    """The toast XML rides inside a PowerShell single-quoted string; a bare
    ' in the body ended it early and the toast never showed."""
    import os
    import subprocess
    from agentb import cli
    seen = []
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: seen.append(argv))
    cli._notify_desktop("Cortex Stick — SYNC FAILED", "the OS said 'no'")
    ps = seen[0][-1]
    xml = ps.split("$x.LoadXml('", 1)[1].split("'); ", 1)[0]
    assert "''no''" in xml and "'no'" not in xml.replace("''", "")
    seen.clear()
    cli._notify_desktop("t", "it\u2019s")              # PowerShell ends on a curly one too
    xml = seen[0][-1].split("$x.LoadXml('", 1)[1].split("'); ", 1)[0]
    assert "it\u2019\u2019s" in xml


# ── review findings (#7233): the state line and the hint tell the truth ──

def _fail_write_json_on(monkeypatch, name):
    real = stickmod._write_json

    def write_json(path, obj):
        if path.name.startswith(name):
            raise OSError(28, "No space left on device", str(path))
        return real(path, obj)
    monkeypatch.setattr(stickmod, "_write_json", write_json)


def test_listed_file_replaced_then_commit_fails_resumes(tmp_path, monkeypatch):
    """Was TORN until #7307: the replaced file sits at its planned hash, so
    the stick verifies under the plan marker and the next sync finishes."""
    stick = _stick(tmp_path)
    host = _host(tmp_path, 3)
    sync(host, stick, folder_cap=NOCAP, **KW)
    (host / "agents/cc/memory" / f"{0:016x}.json").write_text('{"v": 2}')
    _fail_write_json_on(monkeypatch, "inventory-")
    with pytest.raises(StickApplyError) as ei:
        sync(host, stick, folder_cap=NOCAP, **KW)
    assert "1 of 1 planned stick write(s) had landed" in str(ei.value)
    monkeypatch.undo()
    resume: dict = {}
    stickmod.verify_manifest(stick, resume)            # and it really does
    assert resume == {"generation": 1, "landed": 1, "planned": 1}
    sync(host, stick, folder_cap=NOCAP, **KW)
    assert _gen(stick) == 2 and not list((stick / "state").glob("apply-*.json"))


def test_a_host_only_conflict_restore_is_not_torn(tmp_path, monkeypatch):
    """delete-vs-edit writes only the host: the stick still verifies, so the
    message must not send the human to `stick repair`."""
    a, b = tmp_path / "a", tmp_path / "b"
    stick = _stick(tmp_path)
    _host(tmp_path, 1, name="a")
    sync(a, stick, host_id="host-a", pad=False, facts=False, folder_cap=NOCAP)
    sync(b, stick, host_id="host-b", pad=False, facts=False, folder_cap=NOCAP)
    m = f"{0:016x}.json"
    (a / "agents/cc/memory" / m).write_text('{"v": "a2"}')
    sync(a, stick, host_id="host-a", pad=False, facts=False, folder_cap=NOCAP)
    (b / "agents/cc/memory" / m).unlink()               # b deleted, a edited
    _fail_write_json_on(monkeypatch, "inventory-")
    with pytest.raises(StickApplyError) as ei:
        sync(b, stick, host_id="host-b", pad=False, facts=False, folder_cap=NOCAP)
    assert "TORN" not in str(ei.value) and "still matches its manifest" in str(ei.value)
    stickmod.verify_manifest(stick)                     # it really does


def test_a_denied_host_write_never_reads_as_a_full_stick_folder(tmp_path, monkeypatch):
    """The cap is the stick's: a host folder with more entries than it is
    not 'full', and a denied host write says only what the OS said."""
    a, b = tmp_path / "a", tmp_path / "b"
    stick = _stick(tmp_path)
    _host(tmp_path, 20, name="b")                       # b's folder: 62 entries > 30
    kw = dict(pad=False, facts=False, folder_cap=NOCAP)
    sync(b, stick, host_id="host-b", **kw)
    sync(a, stick, host_id="host-a", **kw)
    (a / "agents/cc/memory" / f"{0:016x}.json").write_text('{"v": "a2"}')
    sync(a, stick, host_id="host-a", **kw)              # b's next sync pulls it
    real = stickmod._transfer

    def transfer(src, dst, *x, **kw):
        if not kw.get("encrypting"):                    # stick -> host
            raise PermissionError(13, "Permission denied", str(dst) + ".tmp")
        return real(src, dst, *x, **kw)
    monkeypatch.setattr(stickmod, "_transfer", transfer)
    with pytest.raises(StickApplyError) as ei:
        sync(b, stick, host_id="host-b", pad=False, facts=False, folder_cap=CAP30)
    assert "errno 13" in str(ei.value) and not _says_full(str(ei.value), tmp_path)


def test_a_readback_failure_mid_apply_says_failed_with_the_state(tmp_path, monkeypatch):
    stick = _stick(tmp_path)
    host = _host(tmp_path, 3)
    calls = []

    def transfer(*a, **kw):
        calls.append(1)
        raise StickError("Readback verify FAILED copying x")
    monkeypatch.setattr(stickmod, "_transfer", transfer)
    with pytest.raises(StickApplyError) as ei:
        sync(host, stick, folder_cap=NOCAP, **KW)
    assert str(ei.value).startswith("SYNC STOPPED PART-WAY: Readback verify FAILED")
    assert "still matches its manifest (generation 0)" in str(ei.value)


def test_a_read_only_stick_is_a_stick_error_not_a_traceback(tmp_path, monkeypatch):
    stick = _stick(tmp_path)
    host = _host(tmp_path, 1)
    real = Path.write_text

    def write_text(self, *a, **kw):
        if self.name == "lock":
            raise OSError(30, "Read-only file system", str(self))
        return real(self, *a, **kw)
    monkeypatch.setattr(Path, "write_text", write_text)
    with pytest.raises(StickError, match="Cannot write to the stick.*errno 30.*Nothing was changed"):
        sync(host, stick, folder_cap=NOCAP, **KW)


def test_a_folder_the_preflight_cannot_count_is_a_stick_error(tmp_path, monkeypatch):
    stick = _stick(tmp_path)
    host = _host(tmp_path, 1)
    sync(host, stick, folder_cap=CAP30, **KW)
    _host(tmp_path, 2)

    def boom(folder):
        raise PermissionError(13, "Permission denied", str(folder))
    monkeypatch.setattr(stickmod, "_folder_entries", boom)
    with pytest.raises(StickError, match="Cannot count the stick folder.*Nothing was changed") as ei:
        sync(host, stick, folder_cap=CAP30, **KW)
    assert not isinstance(ei.value, StickApplyError)


def test_full_hint_after_a_failed_rename_counts_the_target_name(tmp_path):
    """A failed os.replace leaves name.tmp on disk (already counted): what
    did not fit is the target. 'abcdefg.json' costs 2, its .tmp 3; with
    2 + 3 on disk and cap 7, the target fits, so no 'full'."""
    stick = tmp_path / "cortex"
    folder = stick / "memories"
    folder.mkdir(parents=True)
    tmp = folder / "abcdefg.json.tmp"
    tmp.write_text("{}")
    cap7 = FolderCap("vfat", 7, "test")
    assert stickmod._fat_full_hint(str(tmp), cap7, stick) == ""
    assert "it is full" in stickmod._fat_full_hint(str(tmp), FolderCap("vfat", 6, "t"), stick)
