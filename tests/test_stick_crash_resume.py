"""ORDER #7307 leg 1: a sync that stops right after any one stick write loses
no memory. Every overwrite or delete the apply pass makes on the stick is one
the finished sync would also have made, so a crashed pass, once recovered,
must end where an uncrashed pass ends.

One world per kind, copied twice: the REFERENCE copy syncs host B cleanly;
the CRASH copy makes B's sync raise an I/O error right after the write that
kind makes on the stick, recovers, and then both copies run the same
follow-up syncs (A, B, A, B). The two copies must end identical on both
hosts and on the stick (memories, trajectories, facts, history, conflict
backups). Recovery: `stick repair` (the only way before #7307), or nothing
at all (#7307 A3: the plan marker lets the next sync resume)."""
from __future__ import annotations

import errno
import json
import os
import shutil
from pathlib import Path

import pytest

from agentb.stick import _sharded_key as _sk
from agentb import stick as stickmod
from agentb.facts_store import FactsStore
from agentb.stick import (ENC_MAGIC, FolderCap, StickApplyError, init_stick,
                          repair_manifest, sync, unlock_stick, verify_manifest)
from agentb.stick_facts import FACTS_REL, HISTORY_REL, dump_facts, dump_history

NOCAP = FolderCap("ext4", None, "test")
MEM = "memories/cc/memory"
TRAJ = "memories/cc/trajectories"
X = "00000000000000a1.json"          # the file every kind acts on
OTHERS = ("00000000000000b2.json", "00000000000000c3.json")


def _sync(host: Path, stick: Path, hid: str):
    return sync(host, stick, host_id=hid, pad=False, facts=True, folder_cap=NOCAP)


def _mem(host: Path) -> Path:
    return host / "agents" / "cc" / "memory"


def _traj(host: Path) -> Path:
    return host / "agents" / "cc" / "trajectories" / "t.jsonl"


def _append(path: Path, rid: str) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"id": rid}) + "\n")


def _fact(host: Path, attribute: str, value: str) -> None:
    FactsStore(host / "facts.sqlite").save(
        entity="lab", attribute=attribute, value=value,
        confidence="high_probability", evidence_source="test")


def _base_world(root: Path) -> tuple[Path, Path, Path]:
    """Hosts A and B in agreement through the stick: three memories, one
    trajectory, one fact."""
    a, b, mount = root / "a", root / "b", root / "usb"
    for p in (a, b, mount):
        p.mkdir(parents=True)
    stick = init_stick(mount)
    _mem(a).mkdir(parents=True)
    for name in (X, *OTHERS):
        (_mem(a) / name).write_text(json.dumps({"id": name, "v": 1}))
    _traj(a).parent.mkdir(parents=True)
    _append(_traj(a), "t1")
    _fact(a, "base", "one")
    _sync(a, stick, "host-a")
    _sync(b, stick, "host-b")
    _sync(a, stick, "host-a")
    return a, b, stick


def _setup(kind: str, a: Path, b: Path, stick: Path):
    """Make the changes so B's next sync performs `kind`; return what B's
    crash follows ('write' | 'unlink') and a predicate on the stick-relative
    path that kind writes."""
    if kind == "to_stick":
        (_mem(b) / X).write_text(json.dumps({"id": X, "v": "b2"}))
        return "write", lambda r: r == _sk(f"{MEM}/{X}")
    if kind == "del_stick":
        (_mem(b) / X).unlink()
        return "unlink", lambda r: r == _sk(f"{MEM}/{X}")
    if kind in ("both_edit_host_wins", "both_edit_stick_wins"):
        (_mem(a) / X).write_text(json.dumps({"id": X, "v": "a2"}))
        _sync(a, stick, "host-a")
        (_mem(b) / X).write_text(json.dumps({"id": X, "v": "b2"}))
        sm_time = (stick / _sk(f"{MEM}/" + X)).stat().st_mtime
        hm = sm_time + 100 if kind == "both_edit_host_wins" else sm_time - 100
        os.utime(_mem(b) / X, (hm, hm))
        if kind == "both_edit_host_wins":       # the winner overwrites the stick copy
            return "write", lambda r: r == _sk(f"{MEM}/{X}")
        # the stick wins: its only stick write is the host loser's backup
        return "write", lambda r: r.startswith("state/conflicts/")
    if kind == "both_edit_jsonl":
        _append(_traj(a), "a2")
        _sync(a, stick, "host-a")
        _append(_traj(b), "b2")
        return "write", lambda r: r == _sk(f"{TRAJ}/t.jsonl")
    if kind == "edit_vs_delete":
        (_mem(a) / X).unlink()
        _sync(a, stick, "host-a")
        (_mem(b) / X).write_text(json.dumps({"id": X, "v": "b2"}))
        return "write", lambda r: r == _sk(f"{MEM}/{X}")
    if kind == "facts":
        _fact(b, "new", "from-b")
        return "write", lambda r: r == FACTS_REL
    if kind == "fact_history":
        _fact(b, "new", "from-b")
        return "write", lambda r: r == HISTORY_REL
    raise AssertionError(kind)


KINDS = ["to_stick", "del_stick", "both_edit_host_wins", "both_edit_stick_wins",
         "both_edit_jsonl", "edit_vs_delete", "facts", "fact_history"]


def _crash_after(monkeypatch, stick: Path, how: str, hit) -> list[Path]:
    """Raise EIO right after the real write (the os.replace that landed it)
    or the real unlink of the matching stick path. Fires once."""
    fired: list[Path] = []
    real_replace, real_unlink = os.replace, Path.unlink

    def on_stick(p: Path) -> bool:
        try:
            return hit(Path(p).relative_to(stick).as_posix())
        except ValueError:
            return False

    def boom(p: Path):
        fired.append(p)
        raise OSError(errno.EIO, "Input/output error", str(p))

    def replace(src, dst, *args, **kwargs):
        real_replace(src, dst, *args, **kwargs)
        if how == "write" and not fired and on_stick(Path(dst)):
            boom(Path(dst))

    def unlink(self, *args, **kwargs):
        real_unlink(self, *args, **kwargs)
        if how == "unlink" and not fired and on_stick(self):
            boom(self)

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(Path, "unlink", unlink)
    return fired


def _snapshot(a: Path, b: Path, stick: Path) -> dict:
    def files(root: Path) -> dict:
        return ({p.relative_to(root).as_posix(): p.read_bytes()
                 for p in sorted(root.rglob("*")) if p.is_file()}
                if root.is_dir() else {})

    def conflicts() -> list:
        # name = <unix time>-<sha8>-<rel>: the time differs run to run
        d = stick / "state" / "conflicts"
        return sorted({(p.name.split("-", 1)[1], p.read_bytes())
                       for p in d.iterdir()}) if d.is_dir() else []

    out = {"stick_memories": files(stick / "memories"),
           "stick_conflicts": conflicts()}
    for name, h in (("a", a), ("b", b)):
        # the memory and trajectory folders (not .record-locks/: empty lock
        # files named by a hash of the absolute path, which differs per copy)
        out[f"{name}_agents"] = {**{f"cc/memory/{k}": v for k, v in
                                    files(h / "agents" / "cc" / "memory").items()},
                                 **{f"cc/trajectories/{k}": v for k, v in
                                    files(h / "agents" / "cc" / "trajectories").items()}}
        out[f"{name}_facts"] = sorted(json.dumps(r, sort_keys=True)
                                      for r in dump_facts(h / "facts.sqlite"))
        out[f"{name}_history"] = sorted(json.dumps(r, sort_keys=True)
                                        for r in dump_history(h / "facts.sqlite"))
    return out


def _follow_up(a: Path, b: Path, stick: Path) -> None:
    for host, hid in ((a, "host-a"), (b, "host-b"), (a, "host-a"), (b, "host-b")):
        _sync(host, stick, hid)


# The kinds whose crash write replaces or removes a file the manifest lists.
LISTED_WRITE = {"to_stick", "del_stick", "both_edit_host_wins",
                "both_edit_jsonl", "facts", "fact_history"}


@pytest.mark.parametrize("recover", ["repair", "resume"])
@pytest.mark.parametrize("kind", KINDS)
def test_a_crash_after_any_one_stick_write_loses_nothing(tmp_path, monkeypatch,
                                                         kind, recover):
    world = tmp_path / "world"
    a, b, stick = _base_world(world)
    how, hit = _setup(kind, a, b, stick)
    ref, crash = tmp_path / "ref", tmp_path / "crash"
    shutil.copytree(world, ref)
    shutil.copytree(world, crash)

    def at(root: Path):
        return root / "a", root / "b", root / stick.relative_to(world)

    # the reference: B's sync runs clean
    ra, rb, rs = at(ref)
    _sync(rb, rs, "host-b")
    _follow_up(ra, rb, rs)
    want = _snapshot(ra, rb, rs)

    # the crash: B's sync stops right after the write this kind makes
    ca, cb, cs = at(crash)
    fired = _crash_after(monkeypatch, cs, how, hit)
    with pytest.raises(StickApplyError):
        _sync(cb, cs, "host-b")
    monkeypatch.undo()
    assert len(fired) == 1, "the crash never fired: the kind made no such write"
    if recover == "repair":                          # the path before #7307
        repair_manifest(cs)
    else:
        resume: dict = {}
        verify_manifest(cs, resume)                  # resumable, never TORN
        # fact history lands after facts.jsonl: two listed files by then
        want_landed = (2 if kind == "fact_history"
                       else 1 if kind in LISTED_WRITE else 0)
        assert resume["landed"] == want_landed
        rep = _sync(cb, cs, "host-b")                # the next sync resumes
        assert any("interrupted at generation" in w for w in rep.warnings)
    _follow_up(ca, cb, cs)
    got = _snapshot(ca, cb, cs)

    assert got == want
    verify_manifest(cs)                              # and the stick is whole
    assert not list((cs / "state").glob("apply-*.json"))


# Review of #7307 (#7334): our own stick is encrypted, so the whole matrix
# runs again on a stick born encrypted with both hosts enrolled.
PASS = "correct horse battery staple"
FAST_KDF = {"name": "scrypt", "n": 1 << 12, "r": 8, "p": 1}


def _encrypted_init(mount: Path) -> Path:
    stick = stickmod.init_stick(mount, passphrase=PASS, kdf_params=FAST_KDF)
    for host in ("a", "b"):                      # _base_world's two hosts
        unlock_stick(stick, mount.parent / host, PASS)
    return stick


def _all_ciphertext(stick: Path) -> int:
    n = 0
    for sub in ("memories", "facts", "state/conflicts"):
        for p in (stick / sub).rglob("*"):
            if p.is_file():
                assert p.read_bytes().startswith(ENC_MAGIC), p
                n += 1
    return n


@pytest.mark.parametrize("recover", ["repair", "resume"])
@pytest.mark.parametrize("kind", KINDS)
def test_an_encrypted_crash_after_any_one_stick_write_loses_nothing(
        tmp_path, monkeypatch, kind, recover):
    monkeypatch.setitem(globals(), "init_stick", _encrypted_init)
    test_a_crash_after_any_one_stick_write_loses_nothing(
        tmp_path, monkeypatch, kind, recover)
    for root in ("ref", "crash"):
        stick = tmp_path / root / "usb" / "cortex"
        assert json.loads((stick / "passport.json").read_text()).get("enc")
        assert _all_ciphertext(stick) >= 5      # 3 memories, t.jsonl, facts


def test_the_reference_runs_do_what_each_kind_says(tmp_path):
    """Presence control: the reference end state of each kind is the kind's
    promise, so equality with it means something."""
    seen = {}
    for kind in KINDS:
        a, b, stick = _base_world(tmp_path / kind)
        _setup(kind, a, b, stick)
        _sync(b, stick, "host-b")
        _follow_up(a, b, stick)
        seen[kind] = _snapshot(a, b, stick)
    x = f"cc/memory/{X}"
    v = lambda snap, side: json.loads(snap[f"{side}_agents"][x])["v"] if x in snap[f"{side}_agents"] else None
    assert v(seen["to_stick"], "a") == "b2"
    assert v(seen["del_stick"], "a") is None and v(seen["del_stick"], "b") is None
    assert v(seen["both_edit_host_wins"], "a") == "b2"
    assert v(seen["both_edit_host_wins"], "b") == "b2"
    assert len(seen["both_edit_host_wins"]["stick_conflicts"]) == 1
    assert v(seen["both_edit_stick_wins"], "b") == "a2"
    assert len(seen["both_edit_stick_wins"]["stick_conflicts"]) == 1
    t = "cc/trajectories/t.jsonl"
    for side in "ab":
        lines = seen["both_edit_jsonl"][f"{side}_agents"][t].decode().splitlines()
        assert sorted(json.loads(l)["id"] for l in lines) == ["a2", "b2", "t1"]
    assert v(seen["edit_vs_delete"], "a") == "b2"
    for kind in ("facts", "fact_history"):
        for side in "ab":
            assert any('"from-b"' in r for r in seen[kind][f"{side}_facts"])
            assert len(seen[kind][f"{side}_history"]) == 2
