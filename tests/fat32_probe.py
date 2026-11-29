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
     so a live watcher never finds it: B's count + 1 memories (one more than
     a single folder holds) must sync, because the stick spreads them over
     shard folders. Every file is checked by hash in its shard, nothing is
     left loose, and no shard folder comes near the cap.

Prints one JSON object. Exit 0 = every expectation held.
"""
from __future__ import annotations

import errno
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


def main(mount: Path, scratch: Path) -> int:
    from agentb.stick import (STICK_SCHEMA_VERSION, _folder_entries,
                              detect_folder_cap, init_stick, sha256_file,
                              shard_of, sync, verify_manifest)

    out: dict = {"mount": str(mount), "detected": repr(detect_folder_cap(mount))}
    out["A_plain_create"] = fill(mount / "probe-a", via_tmp=False)
    out["B_tmp_then_replace"] = fill(mount / "probe-b", via_tmp=True)
    n = out["B_tmp_then_replace"]["files"] + 1  # one more than a folder holds

    host = scratch / "host"
    mem = host / "agents" / "cc" / "memory"
    mem.mkdir(parents=True)
    for i in range(n):
        (mem / f"{i:016x}.json").write_text(json.dumps({"id": f"{i:016x}"}))
    (mount / "lab").mkdir()
    stick = init_stick(mount / "lab")
    rep = sync(host, stick, host_id="probe-host", tenants=["cc"],
               pad=False, facts=False)
    verify_manifest(stick)
    m = json.loads((stick / "manifest.json").read_text())
    smem = stick / "memories" / "cc" / "memory"
    shards = [d for d in smem.iterdir() if d.is_dir()]
    out["C_sync_fits_plus_one"] = {
        "memories": n, "to_stick": len(rep.to_stick),
        "schema": m["schema_version"], "generation": m["generation"],
        "hashes_match": all(
            sha256_file(p) == sha256_file(smem / shard_of(p.name) / p.name)
            for p in mem.iterdir()),
        "loose_left": sum(1 for p in smem.iterdir() if p.is_file()),
        "shard_folders": len(shards),
        "max_shard_entries": max(_folder_entries(d) for d in shards)}

    c = out["C_sync_fits_plus_one"]
    ok = (c["to_stick"] == n and c["schema"] == STICK_SCHEMA_VERSION == 2
          and c["hashes_match"] and c["loose_left"] == 0
          and c["max_shard_entries"] < out["B_tmp_then_replace"]["files"] // 4)
    out["ok"] = ok
    print(json.dumps(out, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
