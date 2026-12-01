"""ORDER #7349: stick schema 2. On the stick, memory and trajectory files
live in 256 sub-folders (memories/<tenant>/<sub>/<2 hex>/<file>, #7303 C1);
the first new-code sync moves a schema-1 stick; the riders Y1 and the facts
read before the plan marker.

A schema-1 stick here is made the way the schema-1 code laid it out: the
same files flat in memories/<tenant>/<sub>/, flat manifest and plan-marker
keys, schema_version 1 in manifest and passport. The REAL schema-1 code
against a schema-2 stick (and a schema-1 stick it made, moved by this code)
is proved outside the suite, on a 0aa782c worktree: READY #7349."""
from __future__ import annotations

import errno
import json
import os
import shutil
from pathlib import Path

import pytest

from agentb import stick as stickmod
from agentb.facts_store import FactsStore
from agentb.stick import (ENC_MAGIC, LAYOUT_MIGRATION, FolderCap,
                          StickApplyError, StickError, init_stick,
                          repair_manifest, shard_of, sync, unlock_stick,
                          verify_manifest)

NOCAP = FolderCap("ext4", None, "test")
PASS = "correct horse battery staple"
FAST_KDF = {"name": "scrypt", "n": 1 << 12, "r": 8, "p": 1}
N_MEM = 40


def _mem(h: Path) -> Path:
    return h / "agents" / "cc" / "memory"


def _traj(h: Path) -> Path:
    return h / "agents" / "cc" / "trajectories"


def _sync(h: Path, stick: Path, hid: str, **kw):
    return sync(h, stick, host_id=hid, **{"pad": False, "facts": True,
                                          "folder_cap": NOCAP, **kw})


def _name(i: int) -> str:
    return f"{i:016x}.json"


def _flat_key(k: str) -> str:
    parts = k.split("/")
    if (len(parts) == 5 and parts[0] == "memories"
            and parts[2] in ("memory", "trajectories")):
        return "/".join(parts[:3] + parts[4:])
    return k


def _to_schema_1(stick: Path) -> None:
    """Lay a schema-2 stick out as the schema-1 code did."""
    for sub in ("memory", "trajectories"):
        for d in sorted((stick / "memories").glob(f"*/{sub}/??")):
            for f in d.iterdir():
                f.rename(d.parent / f.name)
            d.rmdir()
    m = json.loads((stick / "manifest.json").read_text())
    m["files"] = {_flat_key(k): v for k, v in m["files"].items()}
    m["schema_version"] = 1
    (stick / "manifest.json").write_text(json.dumps(m, indent=1, sort_keys=True) + "\n")
    for mk in (stick / "state").glob("apply-*.json"):
        o = json.loads(mk.read_text())
        o["files"] = {_flat_key(k): v for k, v in o["files"].items()}
        mk.write_text(json.dumps(o, sort_keys=True) + "\n")
    pp = json.loads((stick / "passport.json").read_text())
    pp["schema_version"] = 1
    (stick / "passport.json").write_text(json.dumps(pp, indent=1, sort_keys=True) + "\n")


def _world(root: Path, enc: bool = False,
           flat: bool = True) -> tuple[Path, Path, Path]:
    """Hosts A and B in agreement through a SCHEMA-1 stick (or, flat=False,
    the schema-2 stick it was born as): 40 memories, 3 trajectories, a fact."""
    a, b, mount = root / "a", root / "b", root / "usb"
    for p in (a, b, mount):
        p.mkdir(parents=True)
    stick = (init_stick(mount, passphrase=PASS, kdf_params=FAST_KDF) if enc
             else init_stick(mount))
    if enc:
        unlock_stick(stick, a, PASS)
        unlock_stick(stick, b, PASS)
    _mem(a).mkdir(parents=True)
    _traj(a).mkdir(parents=True)
    for i in range(N_MEM):
        (_mem(a) / _name(i)).write_text(json.dumps({"id": i, "v": 1}))
    for t in ("deploy", "review", "x"):
        (_traj(a) / f"{t}.jsonl").write_text(json.dumps({"id": t}) + "\n")
    FactsStore(a / "facts.sqlite").save(
        entity="lab", attribute="base", value="one",
        confidence="high_probability", evidence_source="test")
    for h, hid in ((a, "host-a"), (b, "host-b"), (a, "host-a")):
        _sync(h, stick, hid)
    if flat:
        _to_schema_1(stick)
    verify_manifest(stick)                     # a whole stick
    return a, b, stick


def _host_files(h: Path) -> dict:
    return {f"{d.name}/{p.name}": p.read_bytes()
            for d in (_mem(h), _traj(h)) if d.is_dir()
            for p in sorted(d.iterdir()) if p.is_file()}


def _stick_files(stick: Path) -> dict:
    """memories content whatever the layout: (tenant/sub/name) → bytes."""
    out = {}
    for p in (stick / "memories").rglob("*"):
        if p.is_file():
            parts = p.relative_to(stick / "memories").parts
            out[f"{parts[0]}/{parts[1]}/{p.name}"] = p.read_bytes()
    return out


def _tree(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


def _manifest(stick: Path) -> dict:
    return json.loads((stick / "manifest.json").read_text())


def _assert_schema_2(stick: Path) -> None:
    m = _manifest(stick)
    assert m["schema_version"] == 2 and LAYOUT_MIGRATION not in m
    assert json.loads((stick / "passport.json").read_text())["schema_version"] == 2
    for sub in ("memory", "trajectories"):
        for p in (stick / "memories").glob(f"*/{sub}/*"):
            assert p.is_dir() and p.name == p.name.lower() and len(p.name) == 2, p
            for f in p.iterdir():
                assert shard_of(f.name) == p.name, f
    keys = {k for k in m["files"] if k.startswith("memories/")}
    on_disk = {p.relative_to(stick).as_posix()
               for p in (stick / "memories").rglob("*") if p.is_file()}
    assert keys == on_disk
    verify_manifest(stick)


# ── the layout ──

def test_a_new_stick_is_born_schema_2_with_every_file_in_its_sub_folder(tmp_path):
    a, mount = tmp_path / "a", tmp_path / "usb"
    mount.mkdir()
    stick = init_stick(mount)
    _mem(a).mkdir(parents=True)
    _traj(a).mkdir(parents=True)
    for i in range(20):
        (_mem(a) / _name(i)).write_text("{}")
    (_traj(a) / "t.jsonl").write_text('{"id": "1"}\n')
    rep = _sync(a, stick, "host-a")
    assert len(rep.to_stick) == 21 and not rep.warnings
    _assert_schema_2(stick)
    assert (stick / "memories/cc/memory" / shard_of(_name(0)) / _name(0)).is_file()
    assert (stick / "memories/cc/trajectories" / shard_of("t.jsonl") / "t.jsonl").is_file()
    assert not list((stick / "memories/cc/memory").glob("*.json"))
    # 20 names spread: more than one sub-folder
    assert len(list((stick / "memories/cc/memory").iterdir())) > 1


def test_the_shard_is_the_first_2_hex_of_sha256_of_the_name():
    import hashlib
    for name in ("61d90f56fbd4eef7.json", "m1.json", "deploy.jsonl", "é.json"):
        assert shard_of(name) == hashlib.sha256(name.encode()).hexdigest()[:2]


def test_a_file_outside_its_sub_folder_is_left_alone(tmp_path):
    """Schema 2 reads only <shard_of(name)>/<name>: a file loose in memory/
    or in the wrong sub-folder is not the channel's (never pulled, never
    listed, never deleted)."""
    a, b, mount = tmp_path / "a", tmp_path / "b", tmp_path / "usb"
    mount.mkdir()
    stick = init_stick(mount)
    _mem(a).mkdir(parents=True)
    (_mem(a) / _name(1)).write_text("{}")
    _sync(a, stick, "host-a")
    mem = stick / "memories/cc/memory"
    loose = mem / _name(7)
    loose.write_text('{"loose": 1}')
    wrong = next(s for s in ("00", "01") if s != shard_of(_name(8)))
    (mem / wrong).mkdir(exist_ok=True)
    stray = mem / wrong / _name(8)
    stray.write_text('{"stray": 1}')
    rep = _sync(b, stick, "host-b")
    assert rep.to_host == ["memories/cc/memory/" + _name(1)]
    assert loose.is_file() and stray.is_file()
    assert not (_mem(b) / _name(7)).exists() and not (_mem(b) / _name(8)).exists()
    keys = _manifest(stick)["files"]
    assert not any(_name(7) in k or _name(8) in k for k in keys)


# ── the move from schema 1 ──

def test_the_first_sync_moves_a_schema_1_stick_and_both_hosts_carry_on(tmp_path):
    a, b, stick = _world(tmp_path)
    content = _stick_files(stick)
    invs = {p.name: p.read_bytes() for p in (stick / "state").glob("inventory-*.json")}
    gen = _manifest(stick)["generation"]
    rep = _sync(b, stick, "host-b")
    assert any("moved to the new folder layout (schema 2): 43 memory and "
               "trajectory file(s)" in w for w in rep.warnings), rep.warnings
    assert not (rep.to_host or rep.to_stick or rep.deleted_on_host
                or rep.deleted_on_stick or rep.conflicts or rep.adopted)
    _assert_schema_2(stick)
    assert _stick_files(stick) == content            # moved, not changed
    # inventories are keyed by the host file name: the move leaves them as
    # they were, byte for byte (B's own is rewritten by its commit, equal)
    assert {p.name: p.read_bytes()
            for p in (stick / "state").glob("inventory-*.json")} == invs
    assert _manifest(stick)["generation"] == gen + 1
    rep = _sync(a, stick, "host-a")
    assert not rep.changed and not any("layout" in w for w in rep.warnings)
    (_mem(a) / _name(99)).write_text('{"new": 1}')
    (_mem(a) / _name(3)).unlink()
    _sync(a, stick, "host-a")
    rep = _sync(b, stick, "host-b")
    assert rep.to_host == ["memories/cc/memory/" + _name(99)]
    assert rep.deleted_on_host == ["memories/cc/memory/" + _name(3)]
    assert _host_files(a) == _host_files(b)


def _moves(monkeypatch, fail_at: int):
    """os.replace of a memory/trajectory file into its sub-folder raises EIO
    on call `fail_at` (1-based); every other os.replace runs."""
    real, n = os.replace, [0]

    def replace(src, dst, *a, **kw):
        s = str(src)
        if "memories" in s and not s.endswith(".tmp") and Path(dst).parent.name \
                == shard_of(Path(dst).name):
            n[0] += 1
            if n[0] == fail_at:
                raise OSError(errno.EIO, "injected yank", s)
        return real(src, dst, *a, **kw)
    monkeypatch.setattr(stickmod.os, "replace", replace)


def _fail_write_json(monkeypatch, pred):
    real = stickmod._write_json

    def write(path, obj):
        if pred(Path(path), obj):
            raise OSError(errno.EIO, "injected yank", str(path))
        return real(path, obj)
    monkeypatch.setattr(stickmod, "_write_json", write)


STOPS = ["before_the_first_move", "mid_moves", "after_the_moves",
         "after_the_passport"]


def _inject(monkeypatch, stop: str) -> None:
    if stop == "before_the_first_move":
        _moves(monkeypatch, 1)
    elif stop == "mid_moves":
        _moves(monkeypatch, 20)
    elif stop == "after_the_moves":
        _fail_write_json(monkeypatch, lambda p, o: p.name == "passport.json")
    else:  # the last step: the manifest with its new keys
        _fail_write_json(monkeypatch, lambda p, o: p.name == "manifest.json"
                         and LAYOUT_MIGRATION not in o)


@pytest.mark.parametrize("resumer", ["same_host", "other_host"])
@pytest.mark.parametrize("stop", STOPS)
def test_a_yank_mid_move_resumes_and_ends_where_an_unbroken_move_ends(
        tmp_path, monkeypatch, stop, resumer):
    """(a) B's move stops at `stop`; then the same host (or the other one)
    syncs and finishes it. The crashed world must end exactly where an
    unbroken world ends after the same follow-up syncs: both hosts and the
    stick, file for file, and the stick's layout."""
    a, b, stick = _world(tmp_path / "crash")
    shutil.copytree(tmp_path / "crash", tmp_path / "ref")
    ra, rb, rstick = (tmp_path / "ref" / x for x in ("a", "b", "usb/cortex"))
    for h, s, hid in ((rb, rstick, "host-b"), (ra, rstick, "host-a"),
                      (rb, rstick, "host-b"), (ra, rstick, "host-a")):
        _sync(h, s, hid)

    content = _stick_files(stick)
    _inject(monkeypatch, stop)
    with pytest.raises(StickApplyError, match="LAYOUT MOVE STOPPED PART-WAY") as ei:
        _sync(b, stick, "host-b")
    monkeypatch.undo()
    assert "No memory was lost" in str(ei.value)
    assert not (stick / "state" / "lock").exists()
    assert _stick_files(stick) == content            # every file whole, once
    m = _manifest(stick)
    assert m["schema_version"] == 2 and m.get(LAYOUT_MIGRATION)
    before = _tree(stick)
    for check in (lambda: _sync(a, stick, "host-a", dry_run=True),
                  lambda: verify_manifest(stick),
                  lambda: repair_manifest(stick)):
        with pytest.raises(StickError, match="was interrupted"):
            check()
    assert _tree(stick) == before                    # none of them wrote

    first = (b, "host-b") if resumer == "same_host" else (a, "host-a")
    rep = _sync(first[0], stick, first[1])
    assert any("moved to the new folder layout" in w for w in rep.warnings)
    _assert_schema_2(stick)
    rest = ([(a, "host-a"), (b, "host-b"), (a, "host-a")] if resumer == "same_host"
            else [(b, "host-b"), (a, "host-a"), (b, "host-b"), (a, "host-a")])
    for h, hid in rest:
        _sync(h, stick, hid)
    assert _host_files(a) == _host_files(ra) and _host_files(b) == _host_files(rb)
    assert _stick_files(stick) == _stick_files(rstick)
    assert set(_manifest(stick)["files"]) == set(_manifest(rstick)["files"])
    assert ({p.relative_to(stick).as_posix() for p in (stick / "memories").rglob("*")}
            == {p.relative_to(rstick).as_posix() for p in (rstick / "memories").rglob("*")})


@pytest.mark.parametrize("migrator", ["the_other_host", "the_deleting_host"])
def test_deletes_made_before_the_move_still_propagate_and_nothing_comes_back(
        tmp_path, migrator):
    """(b) A deletes 3 memories; then a sync moves the stick (B's, or A's own
    in the same pass). The deletes reach B and stay deleted everywhere: the
    move keeps every base inventory, so no host reads 'on the stick, not
    here' as new (the base-None trap, snag-stick-fat32-dir-entry-limit)."""
    a, b, stick = _world(tmp_path)
    gone = [_name(i) for i in (2, 5, 11)]
    for n in gone:
        (_mem(a) / n).unlink()
    reports = []
    order = ([(b, "host-b"), (a, "host-a"), (b, "host-b")]
             if migrator == "the_other_host" else [(a, "host-a"), (b, "host-b")])
    for h, hid in order + [(a, "host-a"), (b, "host-b"), (a, "host-a"), (b, "host-b")]:
        reports.append(_sync(h, stick, hid))
    assert any("moved to the new folder layout" in w for w in reports[0].warnings)
    _assert_schema_2(stick)
    want = {f"memories/cc/memory/{n}" for n in gone}
    assert want == {x for r in reports for x in r.deleted_on_stick}
    assert want == {x for r in reports for x in r.deleted_on_host}
    assert not {x for r in reports for x in r.to_host + r.to_stick} & want
    for n in gone:
        assert not (_mem(a) / n).exists() and not (_mem(b) / n).exists()
        assert not any(p.name == n for p in (stick / "memories").rglob("*"))
    assert len(list(_mem(b).iterdir())) == N_MEM - 3


def test_an_encrypted_schema_1_stick_moves_as_ciphertext_and_both_hosts_sync(tmp_path):
    """(c) Our own stick's case: born schema 1, encrypted, both hosts
    enrolled. The move renames ciphertext (never decrypts or rewrites it),
    and both hosts go on syncing through it."""
    a, b, stick = _world(tmp_path, enc=True)
    before = sorted(_stick_files(stick).values())
    assert before and all(x.startswith(ENC_MAGIC) for x in before)
    rep = _sync(b, stick, "host-b")
    assert any("moved to the new folder layout" in w for w in rep.warnings)
    _assert_schema_2(stick)
    after = sorted(_stick_files(stick).values())
    assert after == before                           # the same bytes, moved
    assert not _sync(a, stick, "host-a").changed
    (_mem(a) / _name(77)).write_text('{"secret": "new"}')
    (_mem(a) / _name(4)).unlink()
    _sync(a, stick, "host-a")
    assert all(p.read_bytes().startswith(ENC_MAGIC)
               for p in (stick / "memories").rglob("*") if p.is_file())
    rep = _sync(b, stick, "host-b")
    assert rep.to_host == ["memories/cc/memory/" + _name(77)]
    assert json.loads((_mem(b) / _name(77)).read_text()) == {"secret": "new"}
    assert not (_mem(b) / _name(4)).exists()
    assert _host_files(a) == _host_files(b)
    raw = (stick / "memories/cc/memory" / shard_of(_name(77)) / _name(77)).read_bytes()
    assert raw.startswith(ENC_MAGIC) and b"secret" not in raw


def test_encrypting_a_schema_1_stick_keeps_it_schema_1_and_the_move_then_runs(tmp_path):
    """`stick encrypt` run by the new code on a stick still in the flat
    layout encrypts it IN that layout (no move, no shard folder), and the
    next sync moves the ciphertext; both hosts then sync through it."""
    a, b, stick = _world(tmp_path)
    stickmod.encrypt_stick(stick, PASS, kdf_params=FAST_KDF)
    m = _manifest(stick)
    assert m["schema_version"] == 1 and LAYOUT_MIGRATION not in m
    assert not list((stick / "memories").glob("*/*/??"))       # still flat
    flat = sorted(_stick_files(stick).values())
    assert len(flat) == N_MEM + 3 and all(x.startswith(ENC_MAGIC) for x in flat)
    verify_manifest(stick)
    for h in (a, b):
        unlock_stick(stick, h, PASS)
    rep = _sync(b, stick, "host-b")
    assert any("moved to the new folder layout" in w for w in rep.warnings)
    _assert_schema_2(stick)
    assert sorted(_stick_files(stick).values()) == flat         # same ciphertext, moved
    assert not _sync(a, stick, "host-a").changed
    (_mem(a) / _name(77)).write_text('{"secret": "new"}')
    _sync(a, stick, "host-a")
    assert _sync(b, stick, "host-b").to_host == ["memories/cc/memory/" + _name(77)]
    assert _host_files(a) == _host_files(b)


def test_a_dry_run_on_a_schema_1_stick_says_the_move_is_coming_and_writes_nothing(tmp_path):
    """(d)"""
    a, b, stick = _world(tmp_path)
    (_mem(a) / _name(50)).write_text("{}")
    before = _tree(stick)
    rep = _sync(a, stick, "host-a", dry_run=True)
    assert rep.to_stick == ["memories/cc/memory/" + _name(50)]   # still plans
    msg = " ".join(rep.warnings)
    assert "old folder layout (schema 1)" in msg
    assert "the next real sync first moves its 43 memory and trajectory file(s)" in msg
    assert "older Mnemo refuse the stick until they are updated" in msg
    assert _tree(stick) == before and _manifest(stick)["schema_version"] == 1


def test_the_move_carries_a_stopped_syncs_plan_marker_and_the_sync_resumes(tmp_path, monkeypatch):
    """A schema-1 sync stopped part-way left a plan marker with flat keys;
    the move gives it the new keys, so verify still accepts the landed write
    and the sync resumes (no TORN, no repair)."""
    a, b, stick = _world(tmp_path)
    for i in range(3):
        (_mem(a) / _name(i)).write_text(json.dumps({"id": i, "v": 2}))
    # stop A's sync after its first stick write, on the schema-2 layout,
    # then lay the stopped stick out as schema 1 (marker keys included)
    stickmod.migrate_layout(stick)
    real, calls = stickmod._transfer, []

    def transfer(src, dst, *x, **kw):
        calls.append(dst)
        if len(calls) == 2:
            raise PermissionError(13, "Permission denied", str(dst) + ".tmp")
        return real(src, dst, *x, **kw)
    monkeypatch.setattr(stickmod, "_transfer", transfer)
    with pytest.raises(StickApplyError, match="1 of 3 planned"):
        _sync(a, stick, "host-a")
    monkeypatch.undo()
    _to_schema_1(stick)
    marker = next((stick / "state").glob("apply-*.json"))
    assert all(len(k.split("/")) == 4 for k in json.loads(marker.read_text())["files"]
               if k.startswith("memories/"))
    rep = _sync(a, stick, "host-a")
    assert any("moved to the new folder layout" in w for w in rep.warnings)
    assert any("resuming" in w for w in rep.warnings)
    _assert_schema_2(stick)
    assert not list((stick / "state").glob("apply-*.json"))
    _sync(b, stick, "host-b")
    for i in range(3):
        assert json.loads((_mem(b) / _name(i)).read_text())["v"] == 2


def test_a_file_on_the_stick_twice_stops_the_move_by_name_and_deletes_nothing(tmp_path):
    """A rename cut short on FAT can leave two entries over one file: the
    move refuses to pick one (deleting either could free the other's data)."""
    a, b, stick = _world(tmp_path)
    src = stick / "memories/cc/memory" / _name(6)
    dup = src.parent / shard_of(_name(6)) / _name(6)
    dup.parent.mkdir()
    shutil.copy2(src, dup)
    with pytest.raises(StickError, match="is on the stick twice") as ei:
        _sync(b, stick, "host-b")
    assert not isinstance(ei.value, StickApplyError)
    assert "Nothing was deleted" in str(ei.value)
    assert str(ei.value).endswith("then run the sync again.")   # sync's next step
    assert src.is_file() and dup.is_file()
    assert not (stick / "state" / "lock").exists()
    src.unlink()                          # what the message tells the human to do
    _sync(b, stick, "host-b")
    _assert_schema_2(stick)
    assert _host_files(a) == _host_files(b)


def test_repair_keeps_each_layout(tmp_path):
    a, b, stick = _world(tmp_path)
    m = repair_manifest(stick)                       # schema 1: flat keys
    assert m["schema_version"] == 1
    assert ("memories/cc/memory/" + _name(0)) in m["files"]
    _sync(b, stick, "host-b")
    m = repair_manifest(stick)                       # schema 2: sub-folder keys
    assert f"memories/cc/memory/{shard_of(_name(0))}/{_name(0)}" in m["files"]
    assert not any(len(k.split("/")) == 4 for k in m["files"] if k.startswith("memories/"))
    verify_manifest(stick)


def test_a_newer_schema_is_still_refused(tmp_path):
    a, b, stick = _world(tmp_path)
    m = _manifest(stick)
    m["schema_version"] = 3
    (stick / "manifest.json").write_text(json.dumps(m))
    before = _tree(stick)
    with pytest.raises(StickError, match="schema is newer"):
        _sync(b, stick, "host-b")
    assert _tree(stick) == before


# ── Y1 (#7338): no raw OSError between the plan and the plan marker ──

needs_chmod = pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                                 reason="chmod 000 is not a read denial here")


def _denies(p: Path) -> bool:
    os.chmod(p, 0)
    ok = not os.access(p, os.R_OK)
    os.chmod(p, 0o644)
    return ok


@needs_chmod
def test_y1_a_stick_copy_lost_between_the_plan_and_the_marker_is_no_raw_error(tmp_path, monkeypatch):
    """CC's P3 seed: X1 state (a landed file whose host copy is unreadable, so
    the plan skips it), then the STICK copy turns unreadable after the plan.
    The marker takes the plan's stick hash; the stop that follows is a
    StickError by name, and the stick stays resumable."""
    from tests import test_stick_plan_marker as T
    host, stick = T._edited_and_stopped(tmp_path, monkeypatch)
    f0 = host / "agents/cc/memory" / _name(0)
    s0 = stick / "memories/cc/memory" / shard_of(_name(0)) / _name(0)
    if not _denies(s0):
        pytest.skip("chmod 000 is not a read denial on this file system")
    os.chmod(f0, 0)
    T._lose_after(monkeypatch, "_plan_need_bytes", s0)
    try:
        with pytest.raises(StickError) as ei:
            sync(host, stick, **T.KW)
    finally:
        monkeypatch.undo()
        os.chmod(f0, 0o644)
        os.chmod(s0, 0o644)
    assert "cannot be read on the stick" in str(ei.value)
    assert not (stick / "state" / "lock").exists()
    verify_manifest(stick)
    sync(host, stick, **T.KW)
    assert T._gen(stick) == 2


@needs_chmod
def test_a_facts_file_unreadable_before_the_marker_refuses_by_name(tmp_path, monkeypatch):
    """The other key the marker build read fresh: a facts file. Unreadable
    there = a StickError naming it, before any write."""
    from agentb.stick_facts import FACTS_REL
    a, b, stick = _world(tmp_path)
    _sync(b, stick, "host-b")                        # move first
    FactsStore(a / "facts.sqlite").save(
        entity="lab", attribute="new", value="two",
        confidence="high_probability", evidence_source="test")
    sf = stick / FACTS_REL
    if not _denies(sf):
        pytest.skip("chmod 000 is not a read denial on this file system")
    real = stickmod._plan_need_bytes

    def then_lose(*x, **kw):
        out = real(*x, **kw)
        os.chmod(sf, 0)
        return out
    monkeypatch.setattr(stickmod, "_plan_need_bytes", then_lose)
    before = None
    try:
        before = {k: v for k, v in _tree(stick).items() if k != FACTS_REL}
        with pytest.raises(StickError, match=f"cannot read {FACTS_REL} on the stick") as ei:
            _sync(a, stick, "host-a")
    finally:
        monkeypatch.undo()
        os.chmod(sf, 0o644)
    assert type(ei.value) is StickError and "Nothing was changed" in str(ei.value)
    assert {k: v for k, v in _tree(stick).items() if k != FACTS_REL} == before
    assert not (stick / "state" / "lock").exists()
    assert _sync(a, stick, "host-a").facts_to_stick


# ── ORDER C (#7384) ──

def _passport(stick: Path) -> dict:
    return json.loads((stick / "passport.json").read_text())


def _flat_to_sharded(k: str) -> str:
    """The schema-2 key for a schema-1 key, worked out here (not by stick.py)."""
    parts = k.split("/")
    if (len(parts) == 4 and parts[0] == "memories"
            and parts[2] in ("memory", "trajectories")):
        return "/".join(parts[:3] + [shard_of(parts[3]), parts[3]])
    return k


def test_c1_encrypt_refuses_a_stick_whose_move_stopped_and_writes_nothing(tmp_path, monkeypatch):
    """F2: a plaintext stick stopped mid-move, then `stick encrypt`, must
    refuse before its first write (else: files rewritten, passport
    'migrating', and no command gets out). Then sync finishes the move,
    encrypt runs, and both hosts sync."""
    a, b, stick = _world(tmp_path)
    _inject(monkeypatch, "mid_moves")
    with pytest.raises(StickApplyError, match="LAYOUT MOVE STOPPED"):
        _sync(b, stick, "host-b")
    monkeypatch.undo()
    assert _manifest(stick).get(LAYOUT_MIGRATION)
    before = _tree(stick)
    with pytest.raises(StickError, match="was interrupted"):
        stickmod.encrypt_stick(stick, PASS, kdf_params=FAST_KDF)
    assert _tree(stick) == before                    # byte for byte
    assert "enc" not in _passport(stick)

    _sync(b, stick, "host-b")                        # finishes the move
    _assert_schema_2(stick)
    stickmod.encrypt_stick(stick, PASS, kdf_params=FAST_KDF)
    assert _passport(stick)["enc"]["state"] == "ready"
    assert all(x.startswith(ENC_MAGIC) for x in _stick_files(stick).values())
    for h in (a, b):
        unlock_stick(stick, h, PASS)
    for h, hid in ((a, "host-a"), (b, "host-b"), (a, "host-a")):
        _sync(h, stick, hid)
    _assert_schema_2(stick)
    assert _host_files(a) == _host_files(b) and len(_host_files(a)) == N_MEM + 3


@pytest.mark.parametrize("flag", [False, True], ids=["no_flag", "with_move_flag"])
def test_c1_encrypt_refuses_a_newer_schema_and_writes_nothing(tmp_path, flag):
    a, b, stick = _world(tmp_path, flat=False)
    m = _manifest(stick)
    m["schema_version"] = stickmod.STICK_SCHEMA_VERSION + 1
    if flag:
        m[LAYOUT_MIGRATION] = True
    (stick / "manifest.json").write_text(json.dumps(m))
    before = _tree(stick)
    with pytest.raises(StickError, match="schema is newer"):
        stickmod.encrypt_stick(stick, PASS, kdf_params=FAST_KDF)
    assert _tree(stick) == before
    assert "enc" not in _passport(stick)


@pytest.mark.parametrize("how", ["born_schema_2", "moved"])
def test_c1_encrypt_works_on_a_schema_2_stick_and_both_hosts_sync(tmp_path, how):
    a, b, stick = _world(tmp_path, flat=(how == "moved"))
    if how == "moved":
        rep = _sync(b, stick, "host-b")
        assert any("moved to the new folder layout" in w for w in rep.warnings)
        _sync(a, stick, "host-a")
    _assert_schema_2(stick)
    plain = _host_files(a)
    stickmod.encrypt_stick(stick, PASS, kdf_params=FAST_KDF)
    assert _passport(stick)["enc"]["state"] == "ready"
    assert all(x.startswith(ENC_MAGIC) for x in _stick_files(stick).values())
    for h in (a, b):
        unlock_stick(stick, h, PASS)
    for h, hid in ((b, "host-b"), (a, "host-a"), (b, "host-b")):
        _sync(h, stick, hid)
    (_mem(a) / _name(77)).write_text('{"secret": "new"}')
    _sync(a, stick, "host-a")
    assert _sync(b, stick, "host-b").to_host == ["memories/cc/memory/" + _name(77)]
    _assert_schema_2(stick)
    assert _host_files(a) == _host_files(b)
    assert {k: v for k, v in _host_files(a).items() if _name(77) not in k} == plain


def test_c1_an_interrupted_encrypt_on_a_schema_1_stick_has_a_way_out(tmp_path, monkeypatch):
    """A schema-1 stick left 'migrating' by an interrupted encrypt meets an
    updated host. Sync refuses and writes nothing; `stick encrypt` again,
    same passphrase, finishes; the next sync moves the ciphertext; both
    hosts sync."""
    a, b, stick = _world(tmp_path)
    real, n = stickmod.atomic_write_bytes, [0]

    def write(p, data, *x, **kw):
        n[0] += 1
        if n[0] == 10:
            raise OSError(errno.EIO, "injected yank", str(p))
        return real(p, data, *x, **kw)
    monkeypatch.setattr(stickmod, "atomic_write_bytes", write)
    with pytest.raises(OSError, match="injected yank"):
        stickmod.encrypt_stick(stick, PASS, kdf_params=FAST_KDF)
    monkeypatch.undo()
    assert _passport(stick)["enc"]["state"] == "migrating"
    assert _manifest(stick)["schema_version"] == 1

    for h in (a, b):
        unlock_stick(stick, h, PASS)
    before = _tree(stick)
    with pytest.raises(StickError, match="run `mnemo-cortex stick encrypt` again"):
        _sync(b, stick, "host-b")                      # the refusal names the way out
    assert _tree(stick) == before

    stickmod.encrypt_stick(stick, PASS, kdf_params=FAST_KDF)   # the way out
    assert _passport(stick)["enc"]["state"] == "ready"
    assert _manifest(stick)["schema_version"] == 1
    rep = _sync(b, stick, "host-b")
    assert any("moved to the new folder layout" in w for w in rep.warnings)
    _assert_schema_2(stick)
    assert all(x.startswith(ENC_MAGIC) for x in _stick_files(stick).values())
    for h, hid in ((a, "host-a"), (b, "host-b"), (a, "host-a")):
        _sync(h, stick, hid)
    assert _host_files(a) == _host_files(b) and len(_host_files(a)) == N_MEM + 3


def test_c4_m14_a_newer_stick_with_a_move_flag_is_refused_not_moved(tmp_path):
    """A newer tool's stick carrying the move flag (its own move in
    progress) must be refused 'newer', never 'moved' down to schema 2."""
    a, b, stick = _world(tmp_path)                     # flat files on it
    m = _manifest(stick)
    m["schema_version"] = 3
    m[LAYOUT_MIGRATION] = True
    (stick / "manifest.json").write_text(json.dumps(m))
    before = _tree(stick)
    with pytest.raises(StickError, match="schema is newer"):
        _sync(b, stick, "host-b")
    assert _tree(stick) == before                      # schema 3, flag, flat
    assert not stickmod.layout_migration_pending(stick)


def test_c4_m10_sharded_key_of_a_sharded_key_is_itself():
    for k in ("memories/cc/memory/ab/" + _name(1),
              "memories/cc/trajectories/0f/deploy.jsonl"):
        assert stickmod._sharded_key(k) == k
    flat = "memories/cc/memory/" + _name(1)
    assert stickmod._sharded_key(flat) == _flat_to_sharded(flat) != flat


def test_c4_m09_a_key_under_another_sub_folder_is_unchanged():
    for k in ("memories/cc/notes/" + _name(1), "memories/cc/other/x.jsonl"):
        assert stickmod._sharded_key(k) == k


def test_c4_m10_a_move_stopped_before_its_last_manifest_write_reruns_its_keys_exactly(
        tmp_path, monkeypatch):
    """A stopped sync's plan marker on a schema-1 stick; the move stops
    AFTER the marker rewrite and BEFORE the final manifest write; the rerun
    must leave marker and manifest keys exactly sharded once."""
    a, b, stick = _world(tmp_path)
    for i in range(3):
        (_mem(a) / _name(i)).write_text(json.dumps({"id": i, "v": 2}))
    stickmod.migrate_layout(stick)
    real, calls = stickmod._transfer, []

    def transfer(src, dst, *x, **kw):
        calls.append(dst)
        if len(calls) == 2:
            raise PermissionError(13, "Permission denied", str(dst) + ".tmp")
        return real(src, dst, *x, **kw)
    monkeypatch.setattr(stickmod, "_transfer", transfer)
    with pytest.raises(StickApplyError, match="1 of 3 planned"):
        _sync(a, stick, "host-a")
    monkeypatch.undo()
    _to_schema_1(stick)
    marker = next((stick / "state").glob("apply-*.json"))
    flat_marker = set(json.loads(marker.read_text())["files"])
    flat_manifest = set(_manifest(stick)["files"])
    assert any(k.startswith("memories/") for k in flat_marker)

    _inject(monkeypatch, "after_the_passport")
    with pytest.raises(StickApplyError, match="LAYOUT MOVE STOPPED"):
        _sync(a, stick, "host-a")
    monkeypatch.undo()
    assert set(json.loads(marker.read_text())["files"]) == {
        _flat_to_sharded(k) for k in flat_marker}      # step 3 landed

    stickmod.migrate_layout(stick)                     # the rerun
    assert set(json.loads(marker.read_text())["files"]) == {
        _flat_to_sharded(k) for k in flat_marker}
    assert set(_manifest(stick)["files"]) == {_flat_to_sharded(k) for k in flat_manifest}
    _assert_schema_2(stick)
    rep = _sync(a, stick, "host-a")
    assert any("resuming" in w for w in rep.warnings)
    assert not list((stick / "state").glob("apply-*.json"))
    _sync(b, stick, "host-b")
    for i in range(3):
        assert json.loads((_mem(b) / _name(i)).read_text())["v"] == 2


def test_c4_m12_a_directory_named_like_a_memory_file_stays_where_it_is(tmp_path):
    a, b, stick = _world(tmp_path)
    odd = stick / "memories" / "cc" / "memory" / ("f" * 16 + ".json")
    odd.mkdir()
    (odd / "inside.txt").write_text("keep me")
    _sync(b, stick, "host-b")
    m = _manifest(stick)
    assert m["schema_version"] == 2 and LAYOUT_MIGRATION not in m
    assert odd.is_dir() and (odd / "inside.txt").read_text() == "keep me"
    assert not (odd.parent / shard_of(odd.name) / odd.name).exists()


# ── ORDER D (#7386): F4, a resumed encrypt finishes a half-done move ──

def _f4(tmp_path, monkeypatch):
    """F4's stick: a plaintext move stopped part-way, then an OLDER host's
    `stick encrypt` (no layout check before its first write; its commit
    refuses the schema-2 manifest). Mimicked with this module: the
    layout refusal skipped and repair_manifest refusing 'newer'. Leaves
    files rewritten as ciphertext, passport 'migrating', the move flag set."""
    a, b, stick = _world(tmp_path)
    plain = _host_files(a)
    _inject(monkeypatch, "mid_moves")
    with pytest.raises(StickApplyError, match="LAYOUT MOVE STOPPED"):
        _sync(b, stick, "host-b")
    monkeypatch.undo()

    def old_repair(s):
        raise StickError("Stick schema is newer than this host's Cortex "
                         "Stick tool")
    monkeypatch.setattr(stickmod, "_refuse_mid_migration", lambda m: None)
    monkeypatch.setattr(stickmod, "repair_manifest", old_repair)
    with pytest.raises(StickError, match="schema is newer"):
        stickmod.encrypt_stick(stick, PASS, kdf_params=FAST_KDF)
    monkeypatch.undo()
    m = _manifest(stick)
    assert m["schema_version"] == 2 and m.get(LAYOUT_MIGRATION)
    assert _passport(stick)["enc"]["state"] == "migrating"
    files = _stick_files(stick)
    assert any(x.startswith(ENC_MAGIC) for x in files.values())
    loose = [p for p in (stick / "memories" / "cc" / "memory").iterdir()
             if p.is_file()]
    assert loose, "the move must still be half done"
    return a, b, stick, plain


def _finish_and_sync(a, b, stick, plain):
    _assert_schema_2(stick)
    assert _passport(stick)["enc"]["state"] == "ready"
    assert all(x.startswith(ENC_MAGIC) for x in _stick_files(stick).values())
    for h in (a, b):
        unlock_stick(stick, h, PASS)
    for h, hid in ((a, "host-a"), (b, "host-b"), (a, "host-a")):
        _sync(h, stick, hid)
    _assert_schema_2(stick)
    assert _host_files(a) == _host_files(b) == plain   # an unbroken run's end
    (_mem(a) / _name(77)).write_text('{"secret": "new"}')
    _sync(a, stick, "host-a")
    assert _sync(b, stick, "host-b").to_host == ["memories/cc/memory/" + _name(77)]


def test_d_f4_a_resumed_encrypt_finishes_a_half_moved_stick(tmp_path, monkeypatch):
    a, b, stick, plain = _f4(tmp_path, monkeypatch)
    for h in (a, b):
        unlock_stick(stick, h, PASS)
    with pytest.raises(StickError, match="run `mnemo-cortex stick encrypt` again"):
        _sync(b, stick, "host-b")                      # sync names the way out
    stickmod.encrypt_stick(stick, PASS, kdf_params=FAST_KDF)   # ... and it works
    _finish_and_sync(a, b, stick, plain)


def test_d_f4_a_wrong_passphrase_refuses_before_anything_moves(tmp_path, monkeypatch):
    a, b, stick, plain = _f4(tmp_path, monkeypatch)
    before = _tree(stick)
    with pytest.raises(StickError, match="Wrong passphrase"):
        stickmod.encrypt_stick(stick, "not the passphrase", kdf_params=FAST_KDF)
    assert _tree(stick) == before                    # byte for byte, no file moved
    stickmod.encrypt_stick(stick, PASS, kdf_params=FAST_KDF)
    _finish_and_sync(a, b, stick, plain)


def test_d_f4_a_move_cut_again_inside_encrypt_is_a_stick_error_and_reruns(
        tmp_path, monkeypatch):
    a, b, stick, plain = _f4(tmp_path, monkeypatch)
    _moves(monkeypatch, 3)
    with pytest.raises(StickError, match="LAYOUT MOVE STOPPED PART-WAY") as ei:
        stickmod.encrypt_stick(stick, PASS, kdf_params=FAST_KDF)
    monkeypatch.undo()
    assert "stick encrypt` again, with the same passphrase" in str(ei.value)
    assert isinstance(ei.value.__cause__, OSError)
    assert _manifest(stick).get(LAYOUT_MIGRATION)
    assert _passport(stick)["enc"]["state"] == "migrating"
    stickmod.encrypt_stick(stick, PASS, kdf_params=FAST_KDF)   # the same command
    _finish_and_sync(a, b, stick, plain)


def test_d_f4_a_file_on_the_stick_twice_stops_encrypts_move_and_deletes_nothing(
        tmp_path, monkeypatch):
    a, b, stick, plain = _f4(tmp_path, monkeypatch)
    mem = stick / "memories" / "cc" / "memory"
    src = sorted(p for p in mem.iterdir() if p.is_file())[0]
    twin = mem / shard_of(src.name) / src.name
    twin.parent.mkdir(exist_ok=True)
    shutil.copy2(src, twin)
    before = _tree(stick)
    with pytest.raises(StickError, match=f"{src.name} is on the stick twice") as ei:
        stickmod.encrypt_stick(stick, PASS, kdf_params=FAST_KDF)
    msg = str(ei.value)                              # sync refuses this stick:
    assert msg.endswith("then run the same `mnemo-cortex stick encrypt` again, "
                        "with the same passphrase.") and "sync" not in msg
    assert "Nothing was deleted" in msg and "chkdsk" in msg
    assert isinstance(ei.value.__cause__, StickError)
    assert _tree(stick) == before                    # nothing moved or deleted
    assert _passport(stick)["enc"]["state"] == "migrating"
    src.unlink()                                     # what the message says to do
    stickmod.encrypt_stick(stick, PASS, kdf_params=FAST_KDF)
    _finish_and_sync(a, b, stick, plain)


def test_d_a_newer_schema_is_refused_before_already_encrypted(tmp_path):
    a, b, stick = _world(tmp_path, enc=True, flat=False)
    m = _manifest(stick)
    m["schema_version"] = stickmod.STICK_SCHEMA_VERSION + 1
    (stick / "manifest.json").write_text(json.dumps(m))
    before = _tree(stick)
    with pytest.raises(StickError, match="schema is newer"):
        stickmod.encrypt_stick(stick, PASS, kdf_params=FAST_KDF)
    assert _tree(stick) == before
