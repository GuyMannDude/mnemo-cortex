"""ORDER #7307: the stick's plan marker (#7303 A3), the part-way state line
read from the stick (#7302 findings 1 and 2), facts readback errors as
StickError, the adopted-files line (#7303 B1), and tests for the 9 mutants
#7302 left alive (M3 to M11).

The marker: before its first apply write, a sync writes
state/apply-<generation + 1>.json with every manifest key it will change,
{"from": stick hash now, "to": planned hash or null}. While the manifest is
still at <generation>, a listed file passes at either hash; every commit
removes the marker; a marker that cannot be read is no marker."""
from __future__ import annotations

import io
import json
import re
import os
from pathlib import Path

import pytest

from agentb.stick import _sharded_key as _sk
from agentb import stick as stickmod
from agentb.facts_store import FactsStore
from agentb.stick import (ENC_MAGIC, FolderCap, StickApplyError, StickError,
                          init_stick, repair_manifest, sync, unlock_stick,
                          verify_manifest)
from agentb.stick_facts import FACTS_REL, HISTORY_REL

NOCAP = FolderCap("ext4", None, "test")
MEM = "memories/cc/memory"
TRAJ = "memories/cc/trajectories"
KW = dict(host_id="host-a", pad=False, facts=False, folder_cap=NOCAP)


def _stick(tmp_path: Path) -> Path:
    mount = tmp_path / "usb"
    mount.mkdir()
    return init_stick(mount)


def _host(tmp_path: Path, n: int, name: str = "host") -> Path:
    mem = tmp_path / name / "agents" / "cc" / "memory"
    mem.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        (mem / f"{i:016x}.json").write_text(json.dumps({"id": i}))
    return tmp_path / name


def _gen(stick: Path) -> int:
    return json.loads((stick / "manifest.json").read_text())["generation"]


def _fail_on_nth_transfer(monkeypatch, n: int):
    real, calls = stickmod._transfer, []

    def transfer(src, dst, *a, **kw):
        calls.append(dst)
        if len(calls) == n:
            raise PermissionError(13, "Permission denied", str(dst) + ".tmp")
        return real(src, dst, *a, **kw)
    monkeypatch.setattr(stickmod, "_transfer", transfer)
    return calls


def _edited_and_stopped(tmp_path, monkeypatch, n: int = 3) -> tuple[Path, Path]:
    """3 listed memories edited on the host; the 2nd write is refused, so
    one listed file sits at its planned hash."""
    stick = _stick(tmp_path)
    host = _host(tmp_path, n)
    sync(host, stick, **KW)
    for p in (host / "agents/cc/memory").iterdir():
        p.write_text(json.dumps({"id": p.stem, "v": 2}))
    _fail_on_nth_transfer(monkeypatch, 2)
    with pytest.raises(StickApplyError):
        sync(host, stick, **KW)
    monkeypatch.undo()
    return host, stick


# ── the marker ──

def _wr(p: Path, text: str) -> None:
    """Write a stick file by hand: its schema-2 sub-folder may not exist yet."""
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def test_the_marker_holds_stick_paths_and_hashes_only(tmp_path, monkeypatch):
    """#7306 condition 4: no host paths, no names beyond the manifest's."""
    host, stick = _edited_and_stopped(tmp_path, monkeypatch)
    marker = stick / "state" / "apply-2.json"
    text = marker.read_text()
    assert str(tmp_path) not in text and "host" not in text
    obj = json.loads(text)
    assert set(obj) == {"generation", "files"} and obj["generation"] == 2
    assert sorted(obj["files"]) == sorted(_sk(f"{MEM}/{i:016x}.json") for i in range(3))
    for v in obj["files"].values():
        assert set(v) == {"from", "to"} and v["from"] != v["to"]


@pytest.mark.parametrize("bad", ["{not json", '{"generation": 2, "files": []}',
                                 '{"generation": 2, "files": {"x": {"to": null}}}',
                                 '{"generation": "2", "files": {}}'])
def test_a_marker_that_cannot_be_read_is_no_marker(tmp_path, monkeypatch, bad):
    """#7306 condition 2: never 'accept'. TORN, as before the marker."""
    host, stick = _edited_and_stopped(tmp_path, monkeypatch)
    verify_manifest(stick)                               # the real marker: fine
    (stick / "state" / "apply-2.json").write_text(bad)
    with pytest.raises(StickError, match="TORN GENERATION"):
        verify_manifest(stick)


@pytest.mark.parametrize("spoil", ["generation", "entry_shape"])
def test_the_real_marker_spoiled_in_one_way_is_no_marker(tmp_path, monkeypatch, spoil):
    """Start from the real marker (it would let verify pass) and break one
    thing: a generation that is not the file name's, or an entry without
    its "from". Either is no marker: TORN."""
    host, stick = _edited_and_stopped(tmp_path, monkeypatch)
    path = stick / "state" / "apply-2.json"
    obj = json.loads(path.read_text())
    if spoil == "generation":
        obj["generation"] = 3
    else:
        for v in obj["files"].values():
            del v["from"]
    path.write_text(json.dumps(obj))
    with pytest.raises(StickError, match="TORN GENERATION"):
        verify_manifest(stick)


def test_a_third_hash_still_refuses_torn(tmp_path, monkeypatch):
    host, stick = _edited_and_stopped(tmp_path, monkeypatch)
    (stick / _sk(f"{MEM}/" + f"{0:016x}.json")).write_text('{"bit": "rot"}')
    with pytest.raises(StickError, match=f"hash mismatch: {_sk(f'{MEM}/{0:016x}.json')}"):
        verify_manifest(stick)


def test_a_marker_for_another_generation_is_stale(tmp_path, monkeypatch):
    """After `stick repair` (generation + 1) the old marker names the
    generation the manifest is at: ignored, and the next sync removes it."""
    host, stick = _edited_and_stopped(tmp_path, monkeypatch)
    repair_manifest(stick)
    assert _gen(stick) == 2 and (stick / "state" / "apply-2.json").exists()
    resume: dict = {}
    verify_manifest(stick, resume)
    assert resume == {}                                  # no live marker
    (stick / _sk(f"{MEM}/" + f"{1:016x}.json")).write_text('{"bit": "rot"}')
    with pytest.raises(StickError, match="TORN"):        # it grants nothing
        verify_manifest(stick)


def test_the_next_sync_resumes_and_the_commit_removes_the_marker(tmp_path, monkeypatch):
    host, stick = _edited_and_stopped(tmp_path, monkeypatch)
    rep = sync(host, stick, **KW)
    assert any("interrupted at generation 1, resuming" in w for w in rep.warnings)
    assert _gen(stick) == 2
    assert not list((stick / "state").glob("apply-*.json"))
    assert all(json.loads(p.read_text())["v"] == 2 for p in (stick / MEM).rglob("*.json"))


def test_a_second_crash_while_resuming_is_still_resumable(tmp_path, monkeypatch):
    """The resumed pass's marker must still cover the file the first pass
    landed (its stick hash already equals its planned one, but the manifest
    still lists the old hash)."""
    host, stick = _edited_and_stopped(tmp_path, monkeypatch)    # 1 of 3 landed
    _fail_on_nth_transfer(monkeypatch, 1)                       # land nothing
    with pytest.raises(StickApplyError, match="None of the 2 planned"):
        sync(host, stick, **KW)
    monkeypatch.undo()
    verify_manifest(stick)                                      # not TORN
    sync(host, stick, **KW)
    assert _gen(stick) == 2


# review finding 1: a resumed pass that SKIPS a file the stopped pass landed
@pytest.mark.parametrize("why", ["server_wrote_it", "unreadable"])
def test_a_skip_while_resuming_lists_what_is_on_the_stick(tmp_path, monkeypatch, why):
    """The skip must not commit the old hash for a file whose stick copy is
    already the new one: that commit would be TORN on the next sync."""
    if why == "unreadable" and (os.name == "nt" or os.geteuid() == 0):
        pytest.skip("chmod 000 is not a read denial here")
    host, stick = _edited_and_stopped(tmp_path, monkeypatch)    # f0 landed
    f0 = host / "agents/cc/memory" / f"{0:016x}.json"
    k0 = _sk(f"{MEM}/{0:016x}.json")
    v0 = json.loads((stick / "manifest.json").read_text())["files"][k0]["version"]
    if why == "server_wrote_it":
        real = stickmod._write_marker

        def server_writes(path, obj):
            real(path, obj)
            f0.write_text('{"v": "late"}')
        monkeypatch.setattr(stickmod, "_write_marker", server_writes)
    else:
        os.chmod(f0, 0)
        if os.access(f0, os.R_OK):              # vfat: chmod is a no-op
            os.chmod(f0, 0o644)
            pytest.skip("chmod 000 is not a read denial on this filesystem")
    try:
        rep = sync(host, stick, **KW)
    finally:
        monkeypatch.undo()
        os.chmod(f0, 0o644)
    assert rep.skipped == [f"{MEM}/{0:016x}.json"] and _gen(stick) == 2
    verify_manifest(stick)                                      # not TORN
    # the repaired entry is a new version of the file (review n14, #7338)
    entry = json.loads((stick / "manifest.json").read_text())["files"][k0]
    assert entry["sha256"] == stickmod.sha256_file(stick / k0)
    assert entry["version"] == v0 + 1
    rep = sync(host, stick, **KW)                               # carries it
    assert rep.skipped == [] and _gen(stick) == 3
    want = '{"v": "late"}' if why == "server_wrote_it" else None
    got = (stick / _sk(f"{MEM}/" + f"{0:016x}.json")).read_text()
    assert got == (want or f0.read_text())


def test_x1_a_plan_time_skip_of_a_landed_file_then_a_second_stop(tmp_path, monkeypatch):
    """Review X1 (#7334): f0 landed, then on the resume f0's HOST copy is
    unreadable, so the PLAN pass skips it too. The resumed pass stops
    before its commit. Its marker must still name f0, or the stick is TORN;
    the state line counts f0 as no write; a later sync loses nothing."""
    if os.name == "nt" or os.geteuid() == 0:
        pytest.skip("chmod 000 is not a read denial here")
    host, stick = _edited_and_stopped(tmp_path, monkeypatch)    # f0 landed
    f0 = host / "agents/cc/memory" / f"{0:016x}.json"
    os.chmod(f0, 0)
    try:
        if os.access(f0, os.R_OK):              # vfat: chmod is a no-op
            pytest.skip("chmod 000 is not a read denial on this filesystem")
        _fail_on_nth_transfer(monkeypatch, 1)                   # land nothing
        with pytest.raises(StickApplyError, match="None of the 2 planned"):
            sync(host, stick, **KW)
    finally:
        monkeypatch.undo()
        os.chmod(f0, 0o644)
    verify_manifest(stick)                                      # not TORN
    rep = sync(host, stick, **KW)
    assert not rep.skipped and _gen(stick) == 2
    assert not list((stick / "state").glob("apply-*.json"))
    for i in range(3):
        name = f"{i:016x}.json"
        assert ((stick / _sk(f"{MEM}/" + name)).read_text()
                == (host / "agents/cc/memory" / name).read_text())
        assert json.loads((stick / _sk(f"{MEM}/" + name)).read_text())["v"] == 2


def test_x1_a_landed_delete_then_an_unreadable_host_copy(tmp_path, monkeypatch):
    """X1's delete twin: the stopped pass removed f0 from the stick, then
    the host grows an unreadable f0. The plan skips it; the resumed pass
    stops; the stick is still resumable and f0's new words survive."""
    if os.name == "nt" or os.geteuid() == 0:
        pytest.skip("chmod 000 is not a read denial here")
    stick = _stick(tmp_path)
    host = _host(tmp_path, 3)
    sync(host, stick, **KW)
    mem = host / "agents/cc/memory"
    f0 = mem / f"{0:016x}.json"
    f0.unlink()                                                 # delete lands first
    for i in (1, 2):
        (mem / f"{i:016x}.json").write_text(json.dumps({"id": i, "v": 2}))
    _fail_on_nth_transfer(monkeypatch, 1)
    with pytest.raises(StickApplyError):
        sync(host, stick, **KW)
    monkeypatch.undo()
    assert not (stick / _sk(f"{MEM}/" + f0.name)).exists()
    f0.write_text('{"v": "new"}')
    os.chmod(f0, 0)
    try:
        if os.access(f0, os.R_OK):
            pytest.skip("chmod 000 is not a read denial on this filesystem")
        _fail_on_nth_transfer(monkeypatch, 1)
        with pytest.raises(StickApplyError, match="None of the 2 planned"):
            sync(host, stick, **KW)
    finally:
        monkeypatch.undo()
        os.chmod(f0, 0o644)
    verify_manifest(stick)                                      # not TORN
    sync(host, stick, **KW)
    sync(host, stick, **KW)
    assert (stick / _sk(f"{MEM}/" + f0.name)).read_text() == '{"v": "new"}'
    assert not list((stick / "state").glob("apply-*.json"))


def _lose_after(monkeypatch, fn_name: str, path: Path) -> None:
    """chmod 000 `path` right after stickmod.<fn_name> returns."""
    real = getattr(stickmod, fn_name)

    def then_lose_it(*a, **kw):
        out = real(*a, **kw)
        os.chmod(path, 0)
        return out
    monkeypatch.setattr(stickmod, fn_name, then_lose_it)


def _chmod_denies(path: Path) -> bool:
    os.chmod(path, 0)
    denied = not os.access(path, os.R_OK)       # vfat: chmod is a no-op
    os.chmod(path, 0o644)
    return denied


@pytest.mark.parametrize("when", ["after_verify", "after_the_plan"])
def test_a_landed_listed_file_unreadable_mid_sync_stops_by_name(tmp_path, monkeypatch, when):
    """#7334 leg 3: f0 landed; it reads at verify, then not at a scan (the
    plan's, or the apply's). Skipped, the commit would keep the old hash for
    a file that holds the landed one (TORN). It stops by name instead, and
    the stick stays resumable."""
    if os.name == "nt" or os.geteuid() == 0:
        pytest.skip("chmod 000 is not a read denial here")
    host, stick = _edited_and_stopped(tmp_path, monkeypatch)    # f0 landed
    s0 = stick / _sk(f"{MEM}/" + f"{0:016x}.json")
    if not _chmod_denies(s0):
        pytest.skip("chmod 000 is not a read denial on this filesystem")
    before = {q.relative_to(stick).as_posix(): q.read_bytes()
              for q in stick.rglob("*") if q.is_file()}
    _lose_after(monkeypatch, "verify_manifest" if when == "after_verify"
                else "_write_marker", s0)
    want = StickError if when == "after_verify" else StickApplyError
    try:
        with pytest.raises(want, match=re.escape(f"cannot be read on the stick: {_sk(f'{MEM}/{0:016x}.json')}")) as ei:
            sync(host, stick, **KW)
    finally:
        monkeypatch.undo()
        os.chmod(s0, 0o644)
    # #7349 rider: the refusal says what the human does next, and says
    # "nothing was changed" only where that is true (the dry plan pass)
    nxt = "Nothing was changed: make the file readable"
    if when == "after_verify":                  # refused before any write
        assert type(ei.value) is StickError
        assert nxt in str(ei.value) and "run the sync again" in str(ei.value)
        assert {q.relative_to(stick).as_posix(): q.read_bytes()
                for q in stick.rglob("*") if q.is_file()} == before
    else:
        assert "SYNC STOPPED PART-WAY" in str(ei.value)
        assert nxt not in str(ei.value)
    verify_manifest(stick)                                      # not TORN
    sync(host, stick, **KW)
    assert _gen(stick) == 2
    assert all(json.loads(q.read_text())["v"] == 2 for q in (stick / MEM).rglob("*.json"))


def test_a_listed_file_unreadable_mid_sync_on_a_whole_stick_is_skipped(tmp_path, monkeypatch):
    """The control: no stopped sync, so verify proved the stick copy is the
    listed one; a moment's lock (antivirus, say) is a skip, never a stop."""
    if os.name == "nt" or os.geteuid() == 0:
        pytest.skip("chmod 000 is not a read denial here")
    stick = _stick(tmp_path)
    host = _host(tmp_path, 3)
    sync(host, stick, **KW)
    s0 = stick / _sk(f"{MEM}/" + f"{0:016x}.json")
    if not _chmod_denies(s0):
        pytest.skip("chmod 000 is not a read denial on this filesystem")
    (host / "agents/cc/memory" / f"{1:016x}.json").write_text('{"v": 2}')
    _lose_after(monkeypatch, "verify_manifest", s0)
    try:
        rep = sync(host, stick, **KW)
    finally:
        monkeypatch.undo()
        os.chmod(s0, 0o644)
    assert rep.skipped == [f"{MEM}/{0:016x}.json"] and _gen(stick) == 2
    verify_manifest(stick)


def test_a_landed_new_file_unreadable_on_the_stick_is_skipped_harmlessly(tmp_path, monkeypatch):
    """#7334 leg 3: a NEW file the stopped pass landed is not in the
    manifest, so verify does not read it and its unreadable stick copy is
    skipped as unknown. The commit leaves it unlisted (not TORN) and the
    next sync lists it."""
    if os.name == "nt" or os.geteuid() == 0:
        pytest.skip("chmod 000 is not a read denial here")
    stick = _stick(tmp_path)
    host = _host(tmp_path, 2)
    sync(host, stick, **KW)
    mem = host / "agents/cc/memory"
    new = mem / ("0" * 15 + "0.new.json")                       # sorts first
    new.write_text('{"v": "new"}')
    (mem / f"{1:016x}.json").write_text('{"v": 2}')
    _fail_on_nth_transfer(monkeypatch, 2)
    with pytest.raises(StickApplyError):
        sync(host, stick, **KW)
    monkeypatch.undo()
    sn = stick / _sk(f"{MEM}/" + new.name)
    assert sn.read_text() == '{"v": "new"}'                     # it landed
    os.chmod(sn, 0)
    try:
        if os.access(sn, os.R_OK):
            pytest.skip("chmod 000 is not a read denial on this filesystem")
        rep = sync(host, stick, **KW)
    finally:
        os.chmod(sn, 0o644)
    assert rep.skipped == [f"{MEM}/{new.name}"] and _gen(stick) == 2
    verify_manifest(stick)
    sync(host, stick, **KW)
    listed = json.loads((stick / "manifest.json").read_text())["files"]
    assert _sk(f"{MEM}/{new.name}") in listed and _gen(stick) == 3


def test_m13_the_first_marker_names_the_fact_files(tmp_path, monkeypatch):
    """M13: the plan pass records the facts AND fact-history entries a real
    run writes, so the marker names both before the first write and is
    written once (without it the drift hook rewrites it mid-apply)."""
    stick = _stick(tmp_path)
    host = _host(tmp_path, 1)
    sync(host, stick, **dict(KW, facts=True))
    FactsStore(host / "facts.sqlite").save(
        entity="lab", attribute="new", value="v", confidence="high_probability",
        evidence_source="test")
    real, seen = stickmod._write_marker, []

    def record(path, obj):
        seen.append(sorted(obj["files"]))
        real(path, obj)
    monkeypatch.setattr(stickmod, "_write_marker", record)
    sync(host, stick, **dict(KW, facts=True))
    assert seen == [sorted([FACTS_REL, HISTORY_REL])]


# ── the same stops on an ENCRYPTED stick (ours is one; review of #7307) ──

PASS = "correct horse battery staple"
FAST_KDF = {"name": "scrypt", "n": 1 << 12, "r": 8, "p": 1}


def _enc_world(tmp_path):
    a, b, mount = tmp_path / "a", tmp_path / "b", tmp_path / "usb"
    for q in (a, b, mount):
        q.mkdir()
    stick = init_stick(mount, passphrase=PASS, kdf_params=FAST_KDF)
    for h in (a, b):
        unlock_stick(stick, h, PASS)
    _host(tmp_path, 3, "a")
    return a, b, stick


def _all_ciphertext(stick: Path) -> int:
    files = [q for q in (stick / "memories").rglob("*") if q.is_file()]
    assert all(q.read_bytes().startswith(ENC_MAGIC) for q in files), files
    return len(files)


def test_encrypted_two_stops_then_the_other_host_resumes(tmp_path, monkeypatch):
    a, b, stick = _enc_world(tmp_path)
    kb = dict(KW, host_id="host-b")
    sync(a, stick, **KW)
    sync(b, stick, **kb)
    for q in (a / "agents/cc/memory").iterdir():
        q.write_text(json.dumps({"id": q.stem, "v": 2}))
    _fail_on_nth_transfer(monkeypatch, 2)
    with pytest.raises(StickApplyError):
        sync(a, stick, **KW)
    monkeypatch.undo()
    (a / "agents/cc/memory" / f"{0:016x}.json").write_text(json.dumps({"id": 0, "v": 3}))
    _fail_on_nth_transfer(monkeypatch, 1)
    with pytest.raises(StickApplyError):
        sync(a, stick, **KW)
    monkeypatch.undo()
    verify_manifest(stick)                                      # resumable after two stops
    rb = sync(b, stick, **kb)                                   # the OTHER host resumes
    assert any("resuming" in w for w in rb.warnings)
    sync(a, stick, **KW)
    sync(b, stick, **kb)
    ra = sync(a, stick, **KW)
    assert not (ra.to_stick or ra.to_host or ra.conflicts or ra.skipped)
    got = sorted(json.loads(q.read_text())["v"] for q in (b / "agents/cc/memory").iterdir())
    assert got == [2, 2, 3]
    assert _all_ciphertext(stick) == 3
    assert not list((stick / "state").glob("apply-*.json"))


def test_encrypted_merged_jsonl_is_the_same_bytes_and_does_not_bounce(tmp_path):
    a, b, stick = _enc_world(tmp_path)
    kb = dict(KW, host_id="host-b")
    ta = a / "agents/cc/trajectories/t.jsonl"
    ta.parent.mkdir(parents=True)
    ta.write_bytes(b'{"id": "t1"}\n')
    sync(a, stick, **KW)
    sync(b, stick, **kb)
    tb = b / "agents/cc/trajectories/t.jsonl"
    with open(ta, "ab") as f:
        f.write(b'{"id": "from-a"}\n')
    with open(tb, "ab") as f:
        f.write(b'{"id": "from-b"}\n')
    sync(a, stick, **KW)
    sync(b, stick, **kb)                                        # the merge
    sp = stick / _sk(f"{TRAJ}/" + "t.jsonl")
    merged = sp.read_bytes()
    assert merged.startswith(ENC_MAGIC) and b"from-b" not in merged
    host_bytes = tb.read_bytes()
    assert b"\r" not in host_bytes
    assert {json.loads(l)["id"] for l in host_bytes.decode().splitlines()} == {
        "t1", "from-a", "from-b"}
    assert stickmod.codec_for_stick(stick, b).encode(host_bytes) == merged
    r2 = sync(b, stick, **kb)                                   # no bounce
    assert not (r2.to_stick or r2.to_host) and sp.read_bytes() == merged
    sync(a, stick, **KW)
    assert ta.read_bytes() == host_bytes and sp.read_bytes() == merged
    r3 = sync(a, stick, **KW)
    assert not (r3.to_stick or r3.to_host)


def test_a_second_stop_with_a_new_plan_for_a_landed_file(tmp_path, monkeypatch):
    """Review finding 2: f0 landed (stick X, manifest L), then edited again;
    the resumed pass plans X -> Y and stops before writing it. The stick
    holds X, the new marker's "from": still resumable, and the message is
    true."""
    host, stick = _edited_and_stopped(tmp_path, monkeypatch)
    f0 = host / "agents/cc/memory" / f"{0:016x}.json"
    f0.write_text('{"v": 3}')
    _fail_on_nth_transfer(monkeypatch, 1)
    with pytest.raises(StickApplyError, match="None of the 3 planned"):
        sync(host, stick, **KW)
    monkeypatch.undo()
    verify_manifest(stick)
    sync(host, stick, **KW)
    assert json.loads((stick / _sk(f"{MEM}/" + f"{0:016x}.json")).read_text()) == {"v": 3}


def test_a_marker_that_reads_back_wrong_stops_before_any_memory_write(tmp_path, monkeypatch):
    stick = _stick(tmp_path)
    host = _host(tmp_path, 2)
    real = stickmod.atomic_write_bytes

    def flaky(path, data):
        real(path, data)
        if Path(path).name.startswith("apply-"):
            Path(path).write_bytes(data + b" ")
    monkeypatch.setattr(stickmod, "atomic_write_bytes", flaky)
    with pytest.raises(StickApplyError) as ei:
        sync(host, stick, **KW)
    assert "Readback verify FAILED writing the plan marker" in str(ei.value)
    assert "No memory file was written" in str(ei.value)
    assert not (stick / MEM).is_dir() or not list((stick / MEM).rglob("*.json"))


def test_a_clean_sync_leaves_no_marker_and_a_dry_run_writes_none(tmp_path, monkeypatch):
    stick = _stick(tmp_path)
    host = _host(tmp_path, 2)
    seen = []
    real = stickmod._write_marker
    monkeypatch.setattr(stickmod, "_write_marker",
                        lambda p, o: (seen.append(p.name), real(p, o)))
    sync(host, stick, dry_run=True, **KW)
    assert seen == []
    sync(host, stick, **KW)
    assert seen == ["apply-1.json"]
    assert not list((stick / "state").glob("apply-*.json"))


def test_the_folder_cap_check_counts_the_marker(tmp_path, monkeypatch):
    stick = _stick(tmp_path)
    host = _host(tmp_path, 1)
    seen = []
    monkeypatch.setattr(stickmod, "_folder_cap_check", lambda w, c: seen.extend(w))
    sync(host, stick, **KW)
    assert stick / "state" / "apply-1.json" in seen


def test_a_host_file_written_between_plan_and_apply_is_skipped(tmp_path, monkeypatch):
    """The apply pass writes only what the plan (and so the marker and the
    folder-cap check) counted: a file the server wrote after the plan waits
    for the next sync."""
    stick = _stick(tmp_path)
    host = _host(tmp_path, 2)
    sync(host, stick, **KW)
    mem = host / "agents/cc/memory"
    real = stickmod._write_marker

    def server_writes(path, obj):
        real(path, obj)
        (mem / f"{0:016x}.json").write_text('{"v": "late"}')
        (mem / "00000000000000ff.json").write_text('{"v": "new"}')
    monkeypatch.setattr(stickmod, "_write_marker", server_writes)
    rep = sync(host, stick, **KW)
    monkeypatch.undo()
    assert sorted(rep.skipped) == [f"{MEM}/{0:016x}.json", f"{MEM}/00000000000000ff.json"]
    assert all("changed since the plan" in rep.skip_reasons[k] for k in rep.skipped)
    assert not (stick / _sk(f"{MEM}/" + "00000000000000ff.json")).exists()
    rep = sync(host, stick, **KW)                        # the next sync carries both
    assert sorted(rep.to_stick) == [f"{MEM}/{0:016x}.json", f"{MEM}/00000000000000ff.json"]


def test_a_fact_saved_between_plan_and_apply_reaches_the_marker_first(tmp_path, monkeypatch):
    """The facts file is one file: when its sha moved since the plan, the
    marker is rewritten before the write, so a crash right after it is
    still resumable, not TORN."""
    stick = _stick(tmp_path)
    host = _host(tmp_path, 1)
    db = FactsStore(host / "facts.sqlite")
    db.save(entity="lab", attribute="a", value="1", confidence="high_probability",
            evidence_source="test")
    kw = dict(KW, facts=True)
    sync(host, stick, **kw)
    db.save(entity="lab", attribute="b", value="2", confidence="high_probability",
            evidence_source="test")
    real_marker, real_replace, calls = stickmod._write_marker, os.replace, []

    def marker(path, obj):
        calls.append(json.loads(json.dumps(obj)))
        real_marker(path, obj)
        if len(calls) == 1:                              # after the plan
            db.save(entity="lab", attribute="c", value="3",
                    confidence="high_probability", evidence_source="test")

    def replace(src, dst, *a, **k):
        real_replace(src, dst, *a, **k)
        if Path(dst) == stick / FACTS_REL:
            raise OSError(5, "Input/output error", str(dst))
    monkeypatch.setattr(stickmod, "_write_marker", marker)
    monkeypatch.setattr(os, "replace", replace)
    with pytest.raises(StickApplyError, match="resumes"):
        sync(host, stick, **kw)
    monkeypatch.undo()
    assert len(calls) == 2                               # the rewrite happened
    assert calls[0]["files"][FACTS_REL]["to"] != calls[1]["files"][FACTS_REL]["to"]
    verify_manifest(stick)                               # resumable
    sync(host, stick, **kw)
    assert _gen(stick) == 2                              # 1 clean + the resumed one


# ── leg 3: the part-way line is read from the stick ──

def _both_edit_jsonl(tmp_path) -> tuple[Path, Path, Path]:
    a, b = tmp_path / "a", tmp_path / "b"
    stick = _stick(tmp_path)
    ta = a / "agents/cc/trajectories"
    ta.mkdir(parents=True)
    (a / "agents/cc/memory").mkdir(parents=True)
    (ta / "t.jsonl").write_text(json.dumps({"id": "1"}) + "\n")
    kw = dict(pad=False, facts=False, folder_cap=NOCAP)
    sync(a, stick, host_id="host-a", **kw)
    sync(b, stick, host_id="host-b", **kw)
    with open(ta / "t.jsonl", "a") as f:
        f.write(json.dumps({"id": "a2"}) + "\n")
    sync(a, stick, host_id="host-a", **kw)
    with open(b / "agents/cc/trajectories/t.jsonl", "a") as f:
        f.write(json.dumps({"id": "b2"}) + "\n")
    return a, b, stick


def test_f1_a_merged_file_that_reads_back_wrong_is_torn_by_name(tmp_path, monkeypatch):
    """#7302 finding 1: the union lands, the media hands back other bytes.
    The line said '0 new file(s)... still matches its manifest' while verify
    refused it; now the line names it TORN, as verify does."""
    a, b, stick = _both_edit_jsonl(tmp_path)
    sp = stick / _sk(f"{TRAJ}/" + "t.jsonl")
    real = stickmod.atomic_write_bytes

    def flaky(path, data):
        real(path, data)
        if Path(path) == sp:
            Path(path).write_bytes(data[:-2] + b"X\n")  # what the media kept
    monkeypatch.setattr(stickmod, "atomic_write_bytes", flaky)
    with pytest.raises(StickApplyError) as ei:
        sync(b, stick, host_id="host-b", pad=False, facts=False, folder_cap=NOCAP)
    monkeypatch.undo()
    msg = str(ei.value)
    assert "Readback verify FAILED on merged" in msg
    assert f"neither their old nor their planned version ({_sk(TRAJ + '/t.jsonl')})" in msg
    assert "TORN" in msg and "stick repair" in msg
    with pytest.raises(StickError, match=f"hash mismatch: {_sk(TRAJ + '/t.jsonl')}"):
        verify_manifest(stick)


def test_f2_an_agreeing_unlisted_file_is_not_counted_as_written(tmp_path, monkeypatch):
    """#7302 finding 2: a stick file the manifest does not list, equal to
    the host's, is not a write of this pass."""
    stick = _stick(tmp_path)
    host = _host(tmp_path, 0)
    mem = host / "agents/cc/memory"
    (mem / "5000000000000000.json").write_text('{"id": "seed"}')
    sync(host, stick, **KW)
    (mem / "0000000000000000.json").write_text('{"id": "stray"}')
    _wr(stick / _sk(f"{MEM}/" + "0000000000000000.json"), '{"id": "stray"}')
    for i in (1, 2, 3):
        (mem / f"{i:016x}.json").write_text(json.dumps({"id": i}))
    _fail_on_nth_transfer(monkeypatch, 3)
    with pytest.raises(StickApplyError) as ei:
        sync(host, stick, **KW)
    assert "2 of 3 planned stick write(s) had landed (2 of them new file(s))" in str(ei.value)


# ── leg 4: a facts readback failure is a StickError ──

@pytest.mark.parametrize("rel", ["facts/facts.jsonl", "facts/fact_history.jsonl"])
def test_a_facts_readback_failure_says_part_way_never_a_traceback(tmp_path, monkeypatch, rel):
    from agentb import stick_facts
    stick = _stick(tmp_path)
    host = _host(tmp_path, 1)
    FactsStore(host / "facts.sqlite").save(
        entity="lab", attribute="a", value="1", confidence="high_probability",
        evidence_source="test")
    real = stick_facts.atomic_write_bytes

    def flaky(path, data):
        real(path, data)
        if Path(path) == stick / rel:
            Path(path).write_bytes(b"garbled\n")
    monkeypatch.setattr(stick_facts, "atomic_write_bytes", flaky)
    with pytest.raises(StickApplyError) as ei:
        sync(host, stick, **dict(KW, facts=True))
    msg = str(ei.value)
    assert msg.startswith("SYNC STOPPED PART-WAY: Readback verify FAILED writing")
    assert f"({rel})" in msg and "TORN" in msg


# ── leg 5 (B1): files the manifest did not list are adopted, and said ──

def test_adopted_on_the_host_that_has_them(tmp_path):
    stick = _stick(tmp_path)
    host = _host(tmp_path, 1)
    sync(host, stick, **KW)
    name = "00000000000000aa.json"
    (host / "agents/cc/memory" / name).write_text('{"id": "aa"}')
    _wr(stick / _sk(f"{MEM}/" + name), '{"id": "aa"}')     # landed, not listed
    rep = sync(host, stick, **KW)
    assert rep.adopted == {MEM: 1} and rep.to_stick == []
    files = json.loads((stick / "manifest.json").read_text())["files"]
    assert _sk(f"{MEM}/{name}") in files


def test_adopted_on_another_host_is_imported(tmp_path):
    stick = _stick(tmp_path)
    sync(_host(tmp_path, 1, "a"), stick, **KW)
    _wr(stick / _sk(f"{MEM}/" + "00000000000000aa.json"), '{"id": "aa"}')
    b = tmp_path / "b"
    rep = sync(b, stick, **dict(KW, host_id="host-b"))
    assert rep.adopted == {MEM: 1}
    assert (b / "agents/cc/memory/00000000000000aa.json").read_text() == '{"id": "aa"}'
    rep = sync(b, stick, **dict(KW, host_id="host-b"))
    assert rep.adopted == {}                             # listed from now on


def test_the_adopted_line_in_the_report(monkeypatch):
    from rich.console import Console
    from agentb import cli
    buf = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buf, width=1000, color_system=None))
    cli._stick_report(stickmod.SyncReport(adopted={MEM: 4398}))
    out = buf.getvalue()
    assert f"adopted: {MEM}: 4398 file(s) on the stick were not in the manifest: adopted" in out
    assert "nothing to carry" not in out


# ── leg 6: the 9 mutants #7302 left alive ──

def test_m3_a_volume_root_has_no_dot_entries(tmp_path, monkeypatch):
    (tmp_path / "A").write_text("")                      # 8.3 upper case: 1 entry
    assert stickmod._folder_entries(tmp_path) == 3       # . and .. + 1
    monkeypatch.setattr(os.path, "ismount", lambda p: True)
    assert stickmod._folder_entries(tmp_path) == 1


def _tree(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file()}


def test_m4_to_m7_the_planned_writes_cover_what_the_sync_writes(tmp_path, monkeypatch):
    """Every stick file a real sync creates or changes is in the list the
    folder-cap check counted: both-edit winner + loser backup (M4),
    edit-vs-delete restore (M5), union merge (M6), facts (M7). The conflict
    backup's name carries a timestamp: matched by folder and suffix."""
    a, b = tmp_path / "a", tmp_path / "b"
    stick = _stick(tmp_path)
    for h in (a, b):
        (h / "agents/cc/memory").mkdir(parents=True)
        (h / "agents/cc/trajectories").mkdir(parents=True)
    ma, mb = a / "agents/cc/memory", b / "agents/cc/memory"
    for n in ("both", "evd", "keep"):
        (ma / f"{n}.json").write_text(json.dumps({"id": n, "v": 1}))
    (a / "agents/cc/trajectories/t.jsonl").write_text('{"id": "1"}\n')
    kw = dict(pad=False, facts=True, folder_cap=NOCAP)
    sync(a, stick, host_id="host-a", **kw)
    sync(b, stick, host_id="host-b", **kw)
    (ma / "both.json").write_text(json.dumps({"id": "both", "v": "a2"}))
    (ma / "evd.json").unlink()
    with open(a / "agents/cc/trajectories/t.jsonl", "a") as f:
        f.write('{"id": "a2"}\n')
    sync(a, stick, host_id="host-a", force=True, **kw)
    (mb / "both.json").write_text(json.dumps({"id": "both", "v": "b2"}))
    t = (stick / _sk(f"{MEM}/" + "both.json")).stat().st_mtime + 100
    os.utime(mb / "both.json", (t, t))                   # b wins the tie
    (mb / "evd.json").write_text(json.dumps({"id": "evd", "v": "b2"}))
    with open(b / "agents/cc/trajectories/t.jsonl", "a") as f:
        f.write('{"id": "b2"}\n')
    FactsStore(b / "facts.sqlite").save(
        entity="lab", attribute="a", value="1", confidence="high_probability",
        evidence_source="test")
    planned: list[Path] = []
    real = stickmod._folder_cap_check
    monkeypatch.setattr(stickmod, "_folder_cap_check",
                        lambda w, c: (planned.extend(w), real(w, c)))
    before = _tree(stick)
    rep = sync(b, stick, host_id="host-b", **kw)
    assert rep.conflicts and rep.merged_jsonl and rep.facts_to_stick
    written = {k for k, v in _tree(stick).items() if before.get(k) != v}
    rel = {p.relative_to(stick).as_posix() for p in planned}
    conflict_dirs = {r.rsplit("/", 1)[0] for r in rel if "/conflicts/" in f"/{r}"}
    missing = [w for w in written if w not in rel
               and not (w.rsplit("/", 1)[0] in conflict_dirs
                        and any(r.endswith(w.split("-", 2)[-1]) for r in rel))]
    assert written >= {_sk(f"{MEM}/both.json"), _sk(f"{MEM}/evd.json"), _sk(f"{TRAJ}/t.jsonl"),
                       FACTS_REL}
    assert any("/conflicts/" in f"/{w}" for w in written)
    assert missing == []


def test_m8_the_later_of_two_equal_mount_points_wins(tmp_path, monkeypatch):
    """An over-mount: the same mount point twice in mountinfo, the later
    line is the one on top."""
    if os.name == "nt":
        pytest.skip("_linux_fs reads POSIX mount points")
    mp = tmp_path / "stick"
    mp.mkdir()
    info = tmp_path / "mountinfo"
    info.write_text(f"22 1 8:1 / / rw - ext4 /dev/sda1 rw\n"
                    f"98 22 8:17 / {mp} rw - ext4 /dev/sdb1 rw\n"
                    f"99 98 8:18 / {mp} rw - vfat /dev/sdc1 rw\n")
    real_open = open
    monkeypatch.setattr("builtins.open", lambda p, *a, **k: real_open(
        info if p == "/proc/self/mountinfo" else p, *a, **k))
    assert stickmod._linux_fs(mp) == "vfat"


def test_m9_a_failed_passport_write_says_the_manifest_was_written(tmp_path, monkeypatch):
    stick = _stick(tmp_path)
    host = _host(tmp_path, 1)
    real = stickmod._write_json

    def write_json(path, obj):
        if path.name == "passport.json":
            raise OSError(28, "No space left on device", str(path))
        return real(path, obj)
    monkeypatch.setattr(stickmod, "_write_json", write_json)
    with pytest.raises(StickApplyError) as ei:
        sync(host, stick, **KW)
    assert ("The manifest was written (generation 1); only the passport "
            "last-sync line was not.") in str(ei.value)


BRACKETS = "refused at [bold]x[/bold] for [cc]"


@pytest.mark.parametrize("cmd,args,fn", [
    ("stick_init_cmd", ["{mount}"], "init_stick"),
    ("stick_unlock_cmd", [], "unlock_stick"),
    ("stick_brain_clone_cmd", ["{dest}"], "clone_brain_from_stick"),
    ("stick_repair_cmd", [], "repair_manifest"),
    ("stick_encrypt_cmd", [], "encrypt_stick"),
])
def test_m10_m11_stick_commands_keep_bracketed_text(tmp_path, monkeypatch, cmd, args, fn):
    """Rich markup must not eat a bracketed name in a StickError (M10: init,
    unlock, brain-clone, repair; M11: ENCRYPT REFUSED)."""
    from click.testing import CliRunner
    from rich.console import Console
    import agentb.config
    from agentb import cli

    class Cfg:
        data_dir = str(tmp_path)

    def boom(*a, **kw):
        raise StickError(BRACKETS)
    monkeypatch.setattr(agentb.config, "load_config", lambda: Cfg())
    monkeypatch.setattr(stickmod, "load_host_config", lambda d: {})
    monkeypatch.setattr(stickmod, fn, boom)
    monkeypatch.setattr(cli, "_stick_locate", lambda m, h: tmp_path)
    monkeypatch.setattr(cli, "_stick_passphrase", lambda f, confirm: "pw")
    buf = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buf, width=1000, color_system=None))
    argv = [a.format(mount=tmp_path, dest=tmp_path / "dest") for a in args]
    result = CliRunner().invoke(getattr(cli, cmd), argv)
    assert result.exit_code == 1, (result.output, result.exception)
    assert BRACKETS in buf.getvalue()


def test_a_stale_marker_that_will_not_go_never_stops_a_sync(tmp_path, monkeypatch):
    stick = _stick(tmp_path)
    host = _host(tmp_path, 1)
    sync(host, stick, **KW)                              # generation 1
    stale = stick / "state" / "apply-1.json"
    stale.write_text("{}")
    real = Path.unlink

    def unlink(self, *a, **k):
        if self == stale:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "unlink", unlink)
    _host(tmp_path, 2)
    rep = sync(host, stick, **KW)
    assert _gen(stick) == 2
    assert any("stale plan marker apply-1.json" in w for w in rep.warnings)


# ── #7315: a merged JSONL is the same bytes on every OS ──

def test_a_merged_jsonl_is_the_same_bytes_on_host_and_stick(tmp_path):
    """#7315: the union lands on the stick as bytes; the host copy must be
    the same bytes, or the next sync reads the host as edited and copies a
    second version up (on Windows: CRLF, from text-mode newline translation)."""
    a, b = tmp_path / "a", tmp_path / "b"
    stick = _stick(tmp_path)
    ta, tb = a / "agents/cc/trajectories", b / "agents/cc/trajectories"
    ta.mkdir(parents=True)
    (a / "agents/cc/memory").mkdir(parents=True)
    (ta / "t.jsonl").write_bytes(b'{"id": "1"}\n')
    kw = dict(pad=False, facts=False, folder_cap=NOCAP)
    sync(a, stick, host_id="host-a", **kw)
    sync(b, stick, host_id="host-b", **kw)
    (ta / "t.jsonl").write_bytes(b'{"id": "1"}\n{"id": "a2"}\n')
    sync(a, stick, host_id="host-a", **kw)
    (tb / "t.jsonl").write_bytes(b'{"id": "1"}\n{"id": "b2"}\n')
    sync(b, stick, host_id="host-b", **kw)          # both-edit: union merge
    merged = (stick / _sk(f"{TRAJ}/" + "t.jsonl")).read_bytes()
    assert b'"a2"' in merged and b'"b2"' in merged  # a real union
    assert b"\r" not in merged
    assert (tb / "t.jsonl").read_bytes() == merged
    sync(b, stick, host_id="host-b", **kw)          # nothing left to copy up
    assert (stick / _sk(f"{TRAJ}/" + "t.jsonl")).read_bytes() == merged
    verify_manifest(stick)
