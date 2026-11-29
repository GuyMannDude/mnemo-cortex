"""Real FAT32 probe for the stick's per-folder entry cap (ORDER #7233 leg 4).

Not a pytest file: it needs a real, mounted, EMPTY vfat volume, e.g.

    truncate -s 128M fat32.img
    mkfs.vfat -F 32 -s 1 -n CORTEXPROBE fat32.img
    udisksctl loop-setup -f fat32.img          # automounts on most desktops
    python tests/fat32_probe.py /run/media/$USER/CORTEXPROBE <scratch dir>

What it measures, each in its own folder on the volume:
  A. plain creates of 16-hex-char .json names until the OS refuses;
  B. the stick's own write path (name.tmp, then os.replace onto the name)
     until the OS refuses;
  C. a real `sync` (no injected cap: the file system is detected) onto a
     stick at <mount>/lab/cortex, one level deeper than `stick watch` looks,
     so a live watcher never finds it: B's count of memories must sync, one
     more must be refused before any write (tree hash and generation equal).

Prints one JSON object. Exit 0 = every expectation held.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import sys
from pathlib import Path


def fill(folder: Path, via_tmp: bool) -> dict:
    folder.mkdir()
    n = 0
    while True:
        name = f"{n:016x}.json"
        try:
            if via_tmp:
                tmp = folder / (name + ".tmp")
                tmp.write_bytes(b"{}")
                os.replace(tmp, folder / name)
            else:
                (folder / name).write_bytes(b"{}")
        except OSError as e:
            return {"files": n, "errno": e.errno,
                    "errname": errno.errorcode.get(e.errno, "?"),
                    "failed_on": os.path.basename(e.filename or "?"),
                    "leftover_tmp": sorted(p.name for p in folder.glob("*.tmp"))}
        n += 1


def tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        h.update(p.relative_to(root).as_posix().encode() + b"\0")
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()


def main(mount: Path, scratch: Path) -> int:
    from agentb.stick import StickError, detect_folder_cap, init_stick, sync

    out: dict = {"mount": str(mount), "detected": repr(detect_folder_cap(mount))}
    out["A_plain_create"] = fill(mount / "probe-a", via_tmp=False)
    out["B_tmp_then_replace"] = fill(mount / "probe-b", via_tmp=True)
    fits = out["B_tmp_then_replace"]["files"]

    host = scratch / "host"
    mem = host / "agents" / "cc" / "memory"
    mem.mkdir(parents=True)
    for i in range(fits):
        (mem / f"{i:016x}.json").write_text(json.dumps({"id": f"{i:016x}"}))
    (mount / "lab").mkdir()
    stick = init_stick(mount / "lab")
    kw = dict(host_id="probe-host", tenants=["cc"], pad=False, facts=False)
    rep = sync(host, stick, **kw)
    gen = json.loads((stick / "manifest.json").read_text())["generation"]
    out["C_sync_at_fit"] = {"memories": fits, "to_stick": len(rep.to_stick),
                            "generation": gen}

    (mem / f"{fits:016x}.json").write_text(json.dumps({"id": "one-more"}))
    before = tree_hash(stick)
    try:
        sync(host, stick, **kw)
        out["C_sync_one_more"] = {"refused": False}
    except StickError as e:
        out["C_sync_one_more"] = {"refused": True, "error": str(e)}
    out["C_sync_one_more"]["tree_unchanged"] = tree_hash(stick) == before
    out["C_sync_one_more"]["generation"] = json.loads(
        (stick / "manifest.json").read_text())["generation"]

    ok = (out["C_sync_at_fit"]["to_stick"] == fits
          and out["C_sync_one_more"]["refused"]
          and "FOLDER FULL" in out["C_sync_one_more"].get("error", "")
          and out["C_sync_one_more"]["tree_unchanged"]
          and out["C_sync_one_more"]["generation"] == gen)
    out["ok"] = ok
    print(json.dumps(out, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
