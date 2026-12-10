"""Cortex Stick — USB courier sync between two full Mnemo installations.

The stick is NOT a server. Both machines run full Mnemo; the stick carries
the delta between them: memory JSONs, trajectory JSONLs, the brain git repo,
and a free-form project pad. Plug in → sync; pull out → carry → plug in →
the other machine catches up. No cloud, no VPN.

Constitutional principles (brain/cortex-stick-spec.md, carried over):
  P2 — sync the facts, not the geometry. Only truth files cross the stick.
       Vec indexes, caches, and sidecars are derived and rebuilt per-host.
  F-4 — data files → manifest LAST. The manifest write is the commit point;
        a torn generation is detected on mount and refused loudly.
  F-2/F-5 — per-host base inventories make every sync a 3-way merge; no
        silent overwrite, and "safe to remove" fires only after readback-
        verified hashes.
  #1121 — conflicts resolve deterministically, but the LOSER is preserved
        under state/conflicts/ on the stick, never silently destroyed.

Design note: this is a STATE-BASED sync. The stick keeps, per host, the
inventory both sides agreed on at last sync (relpath → sha256 + version).
Deletes are detected against that base — no tombstones, no record-schema
changes, works against any existing install.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import logging
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from agentb.fsutil import (atomic_write_bytes, atomic_write_text, locked_record,
                           replace_with_retry, unlink_with_retry)

log = logging.getLogger("agentb.stick")

STICK_DIRNAME = "cortex"          # <mount>/cortex/ — human-findable by eye
STICK_SCHEMA_VERSION = 2
# Schema 2 (#7349): on the STICK only, memory and trajectory files live one
# folder down, memories/<tenant>/<sub>/<2 hex>/<file>, the folder named by
# the first 2 hex of sha256(file name). A FAT32 folder holds about 21,843 of
# our files (snag-stick-fat32-dir-entry-limit); 256 folders hold ~5.6 million
# a tenant. Host folders stay flat. Manifest keys are stick paths; base
# inventories are keyed by the host file name, so they never change.
SHARDED_SUBS = ("memory", "trajectories")
_SHARD_DIR = re.compile(r"[0-9a-f]{2}")
# Set in manifest.json while a schema-1 stick is being moved to schema 2.
# It lives IN the manifest, written with schema_version 2 before the first
# move, because the manifest is what an older host reads before acting: from
# that write on, an older host refuses the stick instead of reading the
# moved files as deleted.
LAYOUT_MIGRATION = "layout_migration"
MASS_DELETE_FRACTION = 0.25       # refuse if a sync would delete more than this
MASS_DELETE_MIN_FILES = 8         # ...but only guard channels at least this big
FREE_SPACE_MARGIN = 4 * 1024 * 1024  # keep 4MB headroom on the stick

# Truth patterns per channel. Everything else in those dirs (traj_index.sqlite,
# recall_stats.json, vec dbs, caches) is derived geometry and never crosses.
MEMORY_GLOB = "*.json"
TRAJECTORY_GLOB = "*.jsonl"

DEFAULT_MOUNT_ROOTS = [
    "/media/{user}", "/run/media/{user}",   # Linux automounts
    "/Volumes",                              # macOS
]


# ── small helpers ──────────────────────────────────────────────────────────

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, OSError) as e:
        raise StickError(f"Unreadable JSON at {path}: {e}") from e


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(obj, indent=1, sort_keys=True) + "\n")


def default_host_id() -> str:
    """Lowercase hostname, exFAT-safe (used in on-stick filenames)."""
    raw = socket.gethostname().split(".")[0].lower()
    return "".join(c if c.isalnum() or c in "-_" else "-" for c in raw) or "host"


class StickError(RuntimeError):
    """Loud failure — sync refuses rather than guessing."""


class StickApplyError(StickError):
    """The apply pass stopped part-way: some files landed, the manifest did
    not. Not a refusal; the CLI says FAILED, not REFUSED."""


def _rmtree_writable(path: Path) -> None:
    """Remove a tree even when Windows Git objects are read-only."""
    def _clear_readonly_and_retry(func, failed_path, exc_info):
        exc = exc_info[1]
        if not isinstance(exc, PermissionError):
            raise exc
        os.chmod(failed_path, stat.S_IWRITE)
        func(failed_path)

    # onerror works on every supported Python (3.10+); onexc arrived in 3.12.
    shutil.rmtree(path, onerror=_clear_readonly_and_retry)


# ── encryption (v1.1) ──────────────────────────────────────────────────────
#
# A lost stick must not be a lost fleet memory. Encryption is IN-TOOL, not
# volume-level: AES-256-SIV file crypto works identically on every OS Python
# runs on, keeps the stick FAT32/exFAT, needs no admin rights or drivers,
# and `stick watch` stays unattended. (BitLocker To Go can't be read on
# Linux, LUKS can't be read on Windows, VeraCrypt needs installs + manual
# mounts on both ends.)
#
# SIV mode is DETERMINISTIC: same key + same plaintext → same ciphertext.
# That is a deliberate trade — it leaks content *equality* (an acceptable
# leak next to the visible filenames), and in exchange the whole 3-way merge
# engine keeps working unchanged in ciphertext space: the host side hashes
# encrypt(plaintext) during scan, so host↔stick comparison, base inventories,
# the manifest, torn-generation detection, and `stick repair` all operate on
# ciphertext hashes. Repair and verify never need the key.
#
# The key is scrypt-derived from a passphrase and stored per-host under
# {data_dir}/stick-keys/ (0600) — NEVER on the stick. The stick's passport
# carries only the KDF salt/params and a key-check fingerprint so a wrong
# passphrase fails loud instead of writing garbage.

ENC_MAGIC = b"CSTK\x01"           # header on every encrypted stick file
ENC_OVERHEAD = len(ENC_MAGIC) + 16  # magic + SIV synthetic-IV tag
SCRYPT_PARAMS = {"name": "scrypt", "n": 1 << 15, "r": 8, "p": 1}


class PlainCodec:
    """v1 behavior: bytes pass through untouched."""
    encrypted = False

    def encode(self, data: bytes) -> bytes:
        return data

    def decode(self, data: bytes) -> bytes:
        return data


class SivCodec:
    """AES-256-SIV, deterministic AEAD (RFC 5297) via `cryptography`."""
    encrypted = True

    def __init__(self, key: bytes):
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESSIV
        except ImportError as e:
            raise StickError(
                "Encrypted stick support needs the 'cryptography' package — "
                "pip install 'mnemo-cortex[stick-crypto]' (or: pip install "
                "cryptography)."
            ) from e
        self._siv = AESSIV(key)

    def encode(self, data: bytes) -> bytes:
        return ENC_MAGIC + self._siv.encrypt(data, None)

    def decode(self, data: bytes) -> bytes:
        if not data.startswith(ENC_MAGIC):
            raise StickError(
                "Stick file is not encrypted (missing CSTK header) on an "
                "encrypted stick — was a plaintext file dropped in by hand? "
                "Run `stick encrypt` again to finish an interrupted migration."
            )
        from cryptography.exceptions import InvalidTag
        try:
            return self._siv.decrypt(data[len(ENC_MAGIC):], None)
        except InvalidTag as e:
            raise StickError(
                "DECRYPT FAILED — wrong key or tampered stick file. "
                "Nothing was written."
            ) from e


def _derive_key(passphrase: str, kdf: dict) -> bytes:
    if kdf.get("name") != "scrypt":
        raise StickError(f"Unsupported stick KDF: {kdf.get('name')!r} — "
                         "update mnemo-cortex on this machine.")
    return hashlib.scrypt(
        passphrase.encode(), salt=bytes.fromhex(kdf["salt"]),
        n=kdf["n"], r=kdf["r"], p=kdf["p"], dklen=64,
        maxmem=256 * 1024 * 1024,
    )


def _key_check(key: bytes) -> str:
    """Fingerprint stored in the passport so a wrong passphrase/key fails
    loud before any decrypt is attempted. Domain-separated from the key."""
    return hashlib.sha256(b"cortex-stick-key-check:" + key).hexdigest()[:16]


def make_enc_block(passphrase: str, kdf_params: Optional[dict] = None) -> tuple[dict, bytes]:
    """Fresh enc block for a passport + the derived key. kdf_params override
    is for tests (small n) — production always uses SCRYPT_PARAMS."""
    kdf = dict(kdf_params or SCRYPT_PARAMS, salt=os.urandom(16).hex())
    key = _derive_key(passphrase, kdf)
    return ({"alg": "aes-256-siv", "state": "ready", "kdf": kdf,
             "key_check": _key_check(key)}, key)


def stick_key_path(data_dir: Path, stick_id: str) -> Path:
    return data_dir / "stick-keys" / f"{stick_id}.key"


def save_stick_key(data_dir: Path, stick_id: str, key: bytes) -> Path:
    p = stick_key_path(data_dir, stick_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    # O_CREAT with 0600 from birth — create-then-chmod would leave a window
    # where the key sits umask-readable. (Mode is advisory on Windows.)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key.hex() + "\n")
    return p


def load_stick_key(data_dir: Path, stick_id: str) -> Optional[bytes]:
    p = stick_key_path(data_dir, stick_id)
    try:
        return bytes.fromhex(p.read_text(encoding="utf-8").strip())
    except FileNotFoundError:
        return None
    except ValueError as e:
        raise StickError(f"Corrupt stick key file {p}: {e}") from e


def codec_for_stick(stick: Path, data_dir: Path):
    """Resolve the codec this host must use for this stick — loud when the
    stick is encrypted and this host holds no (or the wrong) key."""
    passport = _load_json(stick / "passport.json", {})
    enc = passport.get("enc")
    if not enc:
        return PlainCodec()
    if enc.get("alg") != "aes-256-siv":
        raise StickError(f"Unsupported stick encryption {enc.get('alg')!r} — "
                         "update mnemo-cortex on this machine.")
    if enc.get("state") != "ready":
        raise StickError(
            "Stick encryption migration was interrupted — run "
            "`mnemo-cortex stick encrypt` again (same passphrase) to finish "
            "it. Sync is refused until then."
        )
    key = load_stick_key(data_dir, passport.get("stick_id", ""))
    if key is None:
        raise StickError(
            "Stick is ENCRYPTED and this host holds no key for it — run "
            "`mnemo-cortex stick unlock` and enter the stick passphrase "
            "(one time per host)."
        )
    if _key_check(key) != enc.get("key_check"):
        raise StickError(
            "This host's stored key does not match the stick (key_check "
            "mismatch) — re-run `mnemo-cortex stick unlock`."
        )
    return SivCodec(key)


def unlock_stick(stick: Path, data_dir: Path, passphrase: str) -> Path:
    """Enroll this host on an encrypted stick: derive the key from the
    passphrase, verify it against the passport, persist it (0600)."""
    passport = _load_json(stick / "passport.json", None)
    if passport is None:
        raise StickError(f"No passport.json at {stick} — not a Cortex Stick.")
    enc = passport.get("enc")
    if not enc:
        raise StickError("This stick is not encrypted — nothing to unlock.")
    key = _derive_key(passphrase, enc["kdf"])
    if _key_check(key) != enc.get("key_check"):
        raise StickError("Wrong passphrase for this stick.")
    SivCodec(key)   # probe: surface a missing 'cryptography' now, not at sync
    return save_stick_key(data_dir, passport.get("stick_id", ""), key)


# ── stick discovery / provisioning ─────────────────────────────────────────

def candidate_mount_roots(extra: Optional[list[str]] = None) -> list[Path]:
    user = os.environ.get("USER") or os.environ.get("USERNAME") or ""
    roots = [Path(r.format(user=user)) for r in DEFAULT_MOUNT_ROOTS]
    # Windows drive letters — cheap probe, no psutil dependency.
    if os.name == "nt":
        roots += [Path(f"{c}:/") for c in "DEFGHIJKLMNOPQRSTUVWXYZ"]
    for r in extra or []:
        roots.insert(0, Path(r).expanduser())
    return roots


def _is_file_quiet(p: Path) -> bool:
    """is_file() that treats an unreadable path as absent. A sibling mount
    owned by root (a drive mid-mount, an autofs stub) raises PermissionError
    from stat(); the watcher must skip it, not die."""
    try:
        return p.is_file()
    except OSError:
        return False


def _is_dir_quiet(p: Path) -> bool:
    try:
        return p.is_dir()
    except OSError:
        return False


def find_stick(extra_roots: Optional[list[str]] = None) -> Optional[Path]:
    """Locate a provisioned stick: a cortex/passport.json under a mount root
    (or the root itself being the stick dir). Returns the cortex/ dir.
    Unreadable candidates are skipped — the stick is never the only thing
    plugged into a machine."""
    for root in candidate_mount_roots(extra_roots):
        if root.name == STICK_DIRNAME and _is_file_quiet(root / "passport.json"):
            return root
        if not _is_dir_quiet(root):
            continue
        direct = root / STICK_DIRNAME
        if _is_file_quiet(direct / "passport.json"):
            return direct
        try:
            children = list(root.iterdir())
        except OSError:
            continue
        for mount in children:
            cand = mount / STICK_DIRNAME
            if _is_file_quiet(cand / "passport.json"):
                return cand
    return None


def init_stick(mount: Path, name: str = "cortex-stick",
               passphrase: Optional[str] = None,
               kdf_params: Optional[dict] = None) -> Path:
    """Provision <mount>/cortex/. Idempotent-hostile on purpose: refuses to
    re-init an existing stick (that would orphan host inventories).

    With a passphrase the stick is born encrypted; enroll each host with
    unlock_stick (the caller does this for the initializing host too — the
    key itself never touches the stick)."""
    stick = mount / STICK_DIRNAME if mount.name != STICK_DIRNAME else mount
    if (stick / "passport.json").exists():
        raise StickError(f"Already a Cortex Stick: {stick}")
    for sub in ("memories", "brain", "pad", "state/conflicts"):
        (stick / sub).mkdir(parents=True, exist_ok=True)
    passport = {
        "stick_id": hashlib.sha256(
            f"{name}:{time.time_ns()}".encode()
        ).hexdigest()[:16],
        "name": name,
        "schema_version": STICK_SCHEMA_VERSION,
        "created_at": time.time(),
        "hosts": {},
    }
    if passphrase is not None:
        passport["enc"], key = make_enc_block(passphrase, kdf_params)
        SivCodec(key)   # probe: missing 'cryptography' must fail HERE, not
                        # at the first sync of an already-provisioned stick
    _write_json(stick / "passport.json", passport)
    _write_json(stick / "manifest.json",
                {"schema_version": STICK_SCHEMA_VERSION, "generation": 0,
                 "files": {}})
    return stick


# ── manifest (the commit point) ────────────────────────────────────────────

def _marker_path(stick: Path, generation: int) -> Path:
    return stick / "state" / f"apply-{generation}.json"


_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


def _load_marker(path: Path) -> Optional[dict]:
    """The plan marker a sync wrote before its first apply write, or None.
    A marker that cannot be read or is not the exact shape sync writes is
    NO marker (#7306 condition 2): the stick is then judged as before."""
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(obj, dict) or type(obj.get("generation")) is not int:
        return None
    files = obj.get("files")
    if not isinstance(files, dict):
        return None
    for v in files.values():
        if not (isinstance(v, dict) and set(v) == {"from", "to"}
                and all(x is None or (isinstance(x, str)
                                      and _SHA256_HEX.fullmatch(x))
                        for x in v.values())):
            return None
    return obj


def _write_marker(path: Path, obj: dict) -> None:
    """tmp + rename + readback, like every truth write on the stick."""
    data = (json.dumps(obj, sort_keys=True) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(path, data)
    if sha256_file(path) != hashlib.sha256(data).hexdigest():
        raise StickError(f"Readback verify FAILED writing the plan marker {path}")


def _stick_sha(path: Path) -> Optional[str]:
    return sha256_file(path) if path.is_file() else None


def shard_of(name: str) -> str:
    """The schema-2 sub-folder for a stick file: the first 2 hex of the
    sha256 of its name (names that are not hex still spread evenly)."""
    return hashlib.sha256(name.encode("utf-8")).hexdigest()[:2]


def _sharded_key(key: str) -> str:
    """A schema-1 manifest key in its schema-2 form; any other key (pad,
    facts, a key already sharded) unchanged, so it can run twice."""
    parts = key.split("/")
    if len(parts) == 4 and parts[0] == "memories" and parts[2] in SHARDED_SUBS:
        return f"{parts[0]}/{parts[1]}/{parts[2]}/{shard_of(parts[3])}/{parts[3]}"
    return key


def _refuse_mid_migration(manifest: dict) -> None:
    if manifest.get(LAYOUT_MIGRATION):
        raise StickError(
            "This stick's move to the new folder layout (schema 2) was "
            "interrupted. Nothing is lost: every memory file is in its old "
            "folder or its new one. Run `mnemo-cortex stick sync` (not a dry "
            "run) to finish the move; nothing else can read the stick until then.")


def verify_manifest(stick: Path, resume: Optional[dict] = None) -> dict:
    """Check every manifest hash against the stick's actual files.

    A mismatch means a torn generation (yank mid-sync, bit rot, tampering) —
    refuse to sync rather than merge from a lying base. The manifest is
    written LAST during sync, so a clean manifest = a complete generation.

    A sync that stopped part-way left its plan marker
    (state/apply-<generation + 1>.json): a listed file then also passes at
    the hash that sync planned for it (a planned delete may be missing),
    because every apply write is one the finished sync would have made, or
    at the stick hash that sync's plan read ("from": after a second stop,
    a write the first stopped pass landed).
    `resume`, when given, is filled with what the marker says. A file at a
    third hash still refuses TORN.
    """
    manifest = _load_json(stick / "manifest.json", None)
    if manifest is None:
        raise StickError(f"No manifest.json on stick {stick} — not provisioned?")
    if manifest.get("schema_version", 0) > STICK_SCHEMA_VERSION:
        raise StickError(
            "Stick schema is newer than this host's Cortex Stick tool — "
            "update mnemo-cortex on this machine before syncing."
        )
    _refuse_mid_migration(manifest)
    gen = manifest.get("generation", 0)
    marker = _load_marker(_marker_path(stick, gen + 1))
    if marker is not None and marker["generation"] != gen + 1:
        marker = None
    planned = marker["files"] if marker else {}
    bad = []
    landed = 0
    for rel, meta in manifest.get("files", {}).items():
        sha = meta.get("sha256") if isinstance(meta, dict) else None
        p = stick / rel
        if sha is None:
            bad.append(f"malformed manifest entry: {rel}")
            continue
        try:
            now = _stick_sha(p)
            if now == sha:
                continue
            if rel in planned and now in (planned[rel]["to"],
                                           planned[rel]["from"]):
                # "to": this marker's write landed. "from": the stick hash
                # this marker's plan read after verify had accepted it (a
                # write an earlier stopped pass landed).
                landed += now == planned[rel]["to"]
                continue
            bad.append(f"missing: {rel}" if now is None
                       else f"hash mismatch: {rel}")
        except OSError as e:
            # a stick file nobody can read cannot be verified: refuse by name
            # (a clean StickError the watcher toasts), never a traceback
            bad.append(f"unreadable: {rel} ({_os_reason(e)})")
    if bad:
        detail = "\n  ".join(bad[:10])
        more = f"\n  … and {len(bad) - 10} more" if len(bad) > 10 else ""
        raise StickError(
            f"TORN GENERATION on stick — manifest disagrees with contents:\n"
            f"  {detail}{more}\n"
            f"Sync refused. Run `mnemo-cortex stick repair` to accept the "
            f"stick's current contents as truth and rebuild the manifest — "
            f"the next sync then 3-way-merges from the repaired state."
        )
    if marker is not None and resume is not None:
        resume.update(generation=gen, landed=landed,
                      planned=sum(1 for v in planned.values()
                                  if v["from"] != v["to"]))
    return manifest


def repair_manifest(stick: Path,
                    unreadable: Optional[dict[str, str]] = None) -> dict:
    """Rebuild manifest.json from what is actually on the stick.

    The escape hatch after a mid-write yank or bit rot: accepts the stick's
    current contents as truth and re-hashes everything. Per-host base
    inventories are kept — they still describe the last state each host
    agreed on, so the next sync 3-way-merges from the repaired state
    (partially-carried files simply look like "changed on the stick").
    Also clears a stale lock left by a killed sync.

    A file the repair cannot read keeps its old manifest entry (never
    dropped: unread is not gone) and is named in `unreadable` when given."""
    bad: dict[str, str] = {}
    manifest = _load_json(stick / "manifest.json", None)
    if manifest is None:
        raise StickError(f"No manifest.json at {stick} — not a Cortex Stick.")
    if manifest.get("schema_version", 0) > STICK_SCHEMA_VERSION:
        raise StickError(
            "Stick schema is newer than this host's Cortex Stick tool — "
            "update mnemo-cortex on this machine before repairing."
        )
    _refuse_mid_migration(manifest)
    sharded = manifest.get("schema_version", 0) >= 2
    old_files = manifest.get("files", {})
    files: dict[str, dict] = {}

    def add(rel: str, sha: str) -> None:
        prev = old_files.get(rel)
        prev = prev if isinstance(prev, dict) else None
        if prev and prev.get("sha256") == sha:
            files[rel] = prev
        else:
            files[rel] = {"sha256": sha,
                          "version": (prev or {}).get("version", 0) + 1}

    mems = stick / "memories"
    if mems.is_dir():
        for tenant in sorted(d for d in mems.iterdir() if d.is_dir()):
            for sub, pat in (("memory", MEMORY_GLOB),
                             ("trajectories", TRAJECTORY_GLOB)):
                miss: dict[str, str] = {}
                sr = (lambda r: f"{shard_of(r)}/{r}") if sharded else (lambda r: r)
                for rel, sha in _scan_stick(tenant / sub, pat, sharded,
                                            unreadable=miss).items():
                    add(f"memories/{tenant.name}/{sub}/{sr(rel)}", sha)
                bad.update({f"memories/{tenant.name}/{sub}/"
                            f"{'' if r == '/' else sr(r)}": w
                            for r, w in miss.items()})
    for prefix in ("pad", "facts"):
        miss = {}
        for rel, sha in _scan(stick / prefix, "**/*", unreadable=miss).items():
            add(f"{prefix}/{rel}", sha)
        bad.update({f"{prefix}/{'' if r == '/' else r}": w
                    for r, w in miss.items()})
    # a folder the repair could not list hides every entry filed below it
    bad = _spread_unreadable(bad, old_files)
    for rel, why in bad.items():
        if isinstance(old_files.get(rel), dict):
            files[rel] = old_files[rel]
        log.warning("stick repair: %s unreadable (%s); old manifest entry kept",
                    rel, why)
    if unreadable is not None:
        unreadable.update(bad)

    manifest["files"] = files
    manifest["generation"] = manifest.get("generation", 0) + 1
    _write_json(stick / "manifest.json", manifest)
    (stick / "state" / "lock").unlink(missing_ok=True)
    return manifest


def layout_migration_pending(stick: Path) -> bool:
    """True when this stick still has to move to the schema-2 layout (a
    schema-1 stick, or a move that was interrupted)."""
    manifest = _load_json(stick / "manifest.json", None)
    if manifest is None:
        return False
    schema = manifest.get("schema_version", 0)
    return (schema < 2 or bool(manifest.get(LAYOUT_MIGRATION))) \
        and schema <= STICK_SCHEMA_VERSION


def _loose_files(stick: Path) -> dict[Path, list[Path]]:
    """Schema-1 files still loose in a sharded folder, by target folder."""
    out: dict[Path, list[Path]] = {}
    mems = stick / "memories"
    if not mems.is_dir():
        return out
    for tenant in sorted(d for d in mems.iterdir() if d.is_dir()):
        for sub, pat in (("memory", MEMORY_GLOB),
                         ("trajectories", TRAJECTORY_GLOB)):
            folder = tenant / sub
            if not folder.is_dir():
                continue
            for p in sorted(folder.glob(pat)):
                if _is_regular(p):
                    out.setdefault(folder / shard_of(p.name), []).append(p)
    return out


def migrate_layout(stick: Path) -> int:
    """Move a schema-1 stick to the schema-2 layout; returns files moved.

    Renames only, on the same volume: no file is copied, rewritten or
    deleted, so a yank at any point leaves every file whole, in its old
    folder or its new one. Order:
      1. manifest: schema_version 2 + LAYOUT_MIGRATION, keys unchanged
         (from here an older host refuses the stick)
      2. each loose file renamed into its sub-folder, folder by folder (a
         full FAT folder frees its entries as its files leave)
      3. a stopped sync's plan marker learns the new keys
      4. passport schema_version 2
      5. manifest: keys in their new form, LAYOUT_MIGRATION removed (done)
    A rerun repeats what is left; every step is safe to run twice. Base
    inventories are keyed by host file name and need no change.
    Two copies of one file (old folder and new) stop the move by name:
    a rename cut short on FAT can leave two entries over one set of
    clusters, and deleting either would free the other's data."""
    manifest = _load_json(stick / "manifest.json", None)
    if manifest is None:
        raise StickError(f"No manifest.json on stick {stick} — not provisioned?")
    if not manifest.get(LAYOUT_MIGRATION):
        manifest["schema_version"] = STICK_SCHEMA_VERSION
        manifest[LAYOUT_MIGRATION] = {"from_schema": 1, "started": time.time()}
        _write_json(stick / "manifest.json", manifest)
    moved = 0
    for folder, files in _loose_files(stick).items():
        folder.mkdir(exist_ok=True)
        for src in files:
            dst = folder / src.name
            if os.path.lexists(dst):
                raise StickError(
                    f"LAYOUT MOVE STOPPED: {src.name} is on the stick twice, "
                    f"in {src.parent} and in {folder}. Nothing was deleted. A "
                    f"move cut short can leave one file listed twice: check "
                    f"the stick (Windows: chkdsk /f; Linux: fsck.vfat or "
                    f"fsck.exfat), compare the two, delete the one in "
                    f"{src.parent}, then run the sync again.")
            os.replace(src, dst)
            moved += 1
    gen = manifest.get("generation", 0)
    mp = _marker_path(stick, gen + 1)
    marker = _load_marker(mp)
    if marker is not None and marker["generation"] == gen + 1:
        files = {_sharded_key(k): v for k, v in marker["files"].items()}
        if files != marker["files"]:
            _write_marker(mp, {"generation": gen + 1, "files": files})
    passport = _load_json(stick / "passport.json", None)
    if passport is not None and passport.get("schema_version") != STICK_SCHEMA_VERSION:
        passport["schema_version"] = STICK_SCHEMA_VERSION
        _write_json(stick / "passport.json", passport)
    manifest["files"] = {_sharded_key(k): v
                         for k, v in manifest.get("files", {}).items()}
    del manifest[LAYOUT_MIGRATION]
    _write_json(stick / "manifest.json", manifest)
    return moved


def encrypt_stick(stick: Path, passphrase: str,
                  kdf_params: Optional[dict] = None) -> dict:
    """In-place upgrade of a PLAINTEXT stick to encrypted. Resumable.

    Ordering is the design: the enc block (salt + key_check, state
    'migrating') commits to the passport FIRST, so a crash mid-migration
    can never strand files encrypted under a key that was never recorded.
    Files already carrying the CSTK header are skipped, so re-running the
    same command (same passphrase) finishes an interrupted run. state flips
    to 'ready' LAST — sync refuses a 'migrating' stick.

    The plaintext bytes are REPLACED, not scrubbed: on flash media the old
    clusters may survive until overwritten (wear leveling makes true
    scrubbing unreliable) — the caller should zero-fill the stick's free
    space afterwards if the plaintext history matters.

    Dropping the base inventories also forgets any host delete that hadn't
    couriered yet — that file resurrects on the host's next sync. Under-
    delete is the courier's one permitted failure direction; migrate from
    a synced state to avoid even that."""
    passport = _load_json(stick / "passport.json", None)
    if passport is None:
        raise StickError(f"No passport.json at {stick} — not a Cortex Stick.")
    # Refuse BEFORE the first write: the commit below runs repair_manifest,
    # which refuses a newer schema and an interrupted layout move, so
    # starting here would rewrite files and leave the passport 'migrating'
    # with no command able to finish (#7384 F2).
    manifest = _load_json(stick / "manifest.json", None)
    if manifest is None:
        raise StickError(f"No manifest.json at {stick} — not a Cortex Stick.")
    if manifest.get("schema_version", 0) > STICK_SCHEMA_VERSION:
        raise StickError(
            "Stick schema is newer than this host's Cortex Stick tool — "
            "update mnemo-cortex on this machine before encrypting."
        )
    enc = passport.get("enc")
    if enc and enc.get("state") == "ready":
        raise StickError("Stick is already encrypted.")
    resuming = bool(enc)
    if resuming:                               # resume an interrupted run
        key = _derive_key(passphrase, enc["kdf"])
        if _key_check(key) != enc.get("key_check"):
            raise StickError(
                "Wrong passphrase for the interrupted migration on this "
                "stick — use the one the migration started with.")
    else:
        # A fresh encrypt never starts or finishes a layout move: sync does.
        _refuse_mid_migration(manifest)
        enc, key = make_enc_block(passphrase, kdf_params)
        enc["state"] = "migrating"
    # Codec BEFORE the passport write: a host without 'cryptography' must
    # refuse here, not strand the stick in 'migrating' (which locks out
    # syncs on BOTH machines until someone finishes the job).
    codec = SivCodec(key)
    # A resumed encrypt finishes an interrupted layout move first (#7386
    # F4: an older host's encrypt on a half-moved stick left it 'migrating'
    # mid-move, which sync and repair both refuse, so this is the one way
    # out). No sync can run meanwhile: a 'migrating' stick refuses them all.
    if resuming and manifest.get(LAYOUT_MIGRATION):
        try:
            migrate_layout(stick)
        except StickError as e:
            # migrate_layout's stops end with sync's next step; sync refuses
            # this stick while it is mid-encryption, so name encrypt instead.
            msg, sync_step = str(e), "then run the sync again."
            encrypt_step = ("run the same `mnemo-cortex stick encrypt` again, "
                            "with the same passphrase.")
            if msg.endswith(sync_step):
                msg = msg[:-len(sync_step)] + "then " + encrypt_step
            else:
                msg += (" This stick is mid-encryption, so instead of a "
                        "sync, " + encrypt_step)
            raise StickError(msg) from e
        except OSError as e:
            raise StickError(
                f"LAYOUT MOVE STOPPED PART-WAY: the OS refused "
                f"{e.filename or 'a stick file'} ({_os_reason(e)}: "
                f"{e.strerror or e}). No memory was lost: every file is in "
                f"its old folder or its new one. Run the same `mnemo-cortex "
                f"stick encrypt` again, with the same passphrase, to finish "
                f"the move and the encryption.") from e
    if not resuming:
        passport["enc"] = enc
        _write_json(stick / "passport.json", passport)

    count = 0
    roots = (stick / "memories", stick / "pad", stick / "facts",
             stick / "state" / "conflicts")
    for root in roots:
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*")):
            if not p.is_file() or p.name.endswith(".tmp"):
                continue
            raw = p.read_bytes()
            if raw.startswith(ENC_MAGIC):      # already done (resume)
                continue
            atomic_write_bytes(p, codec.encode(raw))
            count += 1

    # brain: bare repo → encrypted bundle. Bundling FROM the stick's bare
    # repo (not the host's clone) preserves commits a host pushed but the
    # other machine hasn't pulled yet.
    bare = stick / "brain" / "brain.git"
    if bare.is_dir():
        has_refs = _git(bare, "for-each-ref").stdout.strip()
        if has_refs:
            branch = _git(bare, "symbolic-ref", "--short", "HEAD").stdout.strip()
            with tempfile.TemporaryDirectory() as td:
                out = Path(td) / "brain.bundle"
                r = _git(bare, "bundle", "create", str(out), branch or "--all")
                if r.returncode != 0:
                    raise StickError(
                        f"brain: bundle from stick bare repo failed: "
                        f"{r.stderr.strip()}")
                atomic_write_bytes(stick / "brain" / "brain.bundle.enc",
                                   codec.encode(out.read_bytes()))
        _rmtree_writable(bare)

    # Commit: manifest over the ciphertext, base inventories dropped (they
    # hold plaintext-space hashes; identical content re-agrees on first sync,
    # divergent files surface as conflicts — preserved, never lost), then
    # state=ready as the final word.
    manifest = repair_manifest(stick)
    for inv in (stick / "state").glob("inventory-*.json"):
        inv.unlink()
    passport = _load_json(stick / "passport.json", {})
    passport["enc"]["state"] = "ready"
    _write_json(stick / "passport.json", passport)
    return {"files_encrypted": count, "generation": manifest["generation"],
            "key": key}


# ── channels ───────────────────────────────────────────────────────────────

@dataclass
class Channel:
    """One synced surface. file-unit 3-way merge; 'jsonl' additionally
    union-merges concurrent edits line-by-line instead of conflicting."""
    name: str            # inventory namespace, e.g. "memories/cc/memory"
    host_dir: Path
    stick_dir: Path      # absolute, under the stick
    glob: str
    unit: str = "file"   # "file" | "jsonl"
    # The running server writes this channel's host files (memory records,
    # trajectory appends): every host-side write takes the record lock and
    # re-hashes the host file first (snag-mnemo-cross-process-record-writers).
    locked: bool = False
    # Schema 2: on the stick each file sits in the sub-folder shard_of(name).
    sharded: bool = False

    def stick_rel(self, rel: str) -> str:
        """The stick path (under stick_dir) for a host-relative name."""
        return f"{shard_of(rel)}/{rel}" if self.sharded else rel


@dataclass
class SyncReport:
    to_stick: list[str] = field(default_factory=list)
    to_host: list[str] = field(default_factory=list)
    deleted_on_stick: list[str] = field(default_factory=list)
    deleted_on_host: list[str] = field(default_factory=list)
    merged_jsonl: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    # Host file changed between the scan and its write (the server wrote
    # it): nothing done, base not advanced; the next sync resolves it.
    skipped: list[str] = field(default_factory=list)
    # Why each skipped path was skipped (same keys as `skipped`): the server
    # wrote it after the scan, or the file could not be read. One skip rule
    # either way: touch neither side, carry the base and manifest entry
    # forward unchanged. A sync with any skip is PARTIAL (CLI exit 3).
    skip_reasons: dict[str, str] = field(default_factory=dict)
    # Per channel: files on the stick the manifest did not list, taken into
    # the manifest by this sync (a crashed pass's new files, or a stick
    # copied by hand). Under-share is the only allowed failure: they are
    # carried, and said (#7303 B1).
    adopted: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    brain: str = "not configured"   # no brain_repo on this host
    facts_to_host: int = 0
    facts_to_stick: int = 0
    history_to_host: int = 0      # 4.21.2: origin fact_history rows carried
    history_to_stick: int = 0
    # Item 14 D: one line per tenant whose memories the stick deleted on this
    # host. Report only: the stick never opens the VecStore (the server owns
    # its one connection) and never runs the prune.
    index_cleanup: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.to_stick or self.to_host or self.deleted_on_stick
                    or self.deleted_on_host or self.merged_jsonl
                    or self.conflicts or self.brain in ("pushed", "merged")
                    or self.facts_to_host or self.facts_to_stick
                    or self.history_to_host or self.history_to_stick)


def _index_cleanup(report: SyncReport, *, dry_run: bool = False) -> list[str]:
    """Item 14 D: memories this sync deleted on the host leave their vectors
    in that tenant's index (recall already drops them, item 14 A). Say how
    many per tenant and name the cleanup; the default tenant takes no agent_id."""
    removed: dict[str, int] = {}
    for item in report.deleted_on_host:
        parts = item.split("/")
        if len(parts) == 4 and parts[0] == "memories" and parts[2] == "memory":
            removed[parts[1]] = removed.get(parts[1], 0) + 1
    lines = []
    for tenant, n in sorted(removed.items()):
        query = ("prune_orphans=true" if tenant == "default"
                 else f"agent_id={tenant}&prune_orphans=true")
        what = f"{n} {'memory' if n == 1 else 'memories'}"
        their = "its vector stays" if n == 1 else "their vectors stay"
        lines.append(f"{tenant}: {what} {'would be ' if dry_run else ''}removed here by the "
                     f"stick; {their} in the index until "
                     f"POST /vec/backfill?{query}")
    return lines


def _scan(root: Path, pattern: str, transform=None,
          unreadable: Optional[dict[str, str]] = None) -> dict[str, str]:
    """relpath → sha256 for truth files directly under root (non-recursive
    for globs; pad uses rglob via pattern '**/*').

    transform maps file bytes before hashing: on an encrypted stick the host
    side scans with codec.encode so host and stick compare in ciphertext
    space (SIV determinism is what makes this hash stable).

    unreadable: pass a dict and a file the scan cannot read (locked by
    another process, permission denied, gone between listing and read) is
    left OUT of the hashes and named there as relpath → reason instead of
    raising. The caller must then treat that path as UNKNOWN, never as
    absent: an absent host file is what a delete looks like
    (snag-stick-watch-permissionerror-scan). Without the dict the error
    raises, as before.

    A FOLDER the scan cannot list is named the same way, under a key that
    ends in "/" ("/" alone = root itself). Nothing below it was seen, so
    the caller must spread it over every path it knows there
    (_spread_unreadable)."""
    if not root.is_dir():
        return {}
    out = {}
    recursive = pattern.startswith("**/")
    # glob and rglob drop a folder they cannot list without an error, and a
    # file missing from the scan is what a delete looks like
    # (snag-stick-scan-unreadable-subdir-reads-as-delete). List first, loudly.
    for d, e in _unlistable_dirs(root, recursive).items():
        if unreadable is None:
            raise e
        unreadable[d] = _os_reason(e)
    it = root.rglob(pattern[3:]) if recursive else root.glob(pattern)
    for p in sorted(it):
        if p.name.endswith(".tmp"):
            continue
        try:
            if not _is_regular(p):
                continue
            if transform is None:
                sha = sha256_file(p)
            else:
                sha = hashlib.sha256(transform(p.read_bytes())).hexdigest()
        except OSError as e:
            if unreadable is None:
                raise
            unreadable[p.relative_to(root).as_posix()] = _os_reason(e)
            continue
        out[p.relative_to(root).as_posix()] = sha
    return out


def _unlistable_dirs(root: Path, recursive: bool) -> dict[str, OSError]:
    """Folders under root (root included) that cannot be listed, as
    "<relpath>/" → the error ("/" = root itself). recursive=False looks at
    root only, as a plain glob does."""
    bad: dict[str, OSError] = {}

    def note(e: OSError) -> None:
        try:
            rel = Path(e.filename).relative_to(root).as_posix() if e.filename else "."
        except ValueError:
            rel = "."
        bad["/" if rel == "." else rel + "/"] = e

    if recursive:
        for _ in os.walk(root, onerror=note):
            pass
    else:
        try:
            with os.scandir(root):
                pass
        except OSError as e:
            note(e)
    return bad


def _spread_unreadable(bad: dict[str, str], known) -> dict[str, str]:
    """bad (relpath → reason, from _scan) plus every path in `known` that
    lies BELOW an unreadable one. What could not be read hides everything
    under it: those paths are unknown this pass, never absent. A path named
    in its own right keeps its own reason."""
    out = dict(bad)
    for k, why in bad.items():
        prefix = "" if k == "/" else k if k.endswith("/") else k + "/"
        where = "the folder itself" if k == "/" else f"below {k}"
        for rel in known:
            if rel.startswith(prefix) and rel not in out:
                out[rel] = f"{why}, {where}"
    return out


def _scan_stick(root: Path, pattern: str, sharded: bool,
                unreadable: Optional[dict[str, str]] = None) -> dict[str, str]:
    """_scan of a channel's STICK folder, keyed by the host-relative name.
    Sharded: the files in root/<2 hex>/ whose name belongs in that folder;
    a file anywhere else (loose in root, in the wrong sub-folder) is not
    the channel's and is left alone."""
    if not sharded:
        return _scan(root, pattern, unreadable=unreadable)
    if not root.is_dir():
        return {}
    out: dict[str, str] = {}
    for d in sorted(root.iterdir()):
        if not (_SHARD_DIR.fullmatch(d.name) and _is_dir_quiet(d)):
            continue
        miss: dict[str, str] = {} if unreadable is not None else None
        for rel, sha in _scan(d, pattern, unreadable=miss).items():
            if shard_of(rel) == d.name:
                out[rel] = sha
        if miss and "/" in miss:
            # every record filed under this folder is unknown, and they
            # share no path prefix to skip by: stop, by name
            raise StickError(f"the stick folder {d} cannot be listed "
                             f"({miss['/']}); its records cannot be told "
                             "from deleted ones, so this pass stops here.")
        if miss:
            unreadable.update({r: w for r, w in miss.items()
                               if shard_of(r) == d.name})
    return out


_WINERROR_LOOP = 1921        # ERROR_CANT_RESOLVE_FILENAME: a symlink loop


def _is_regular(p: Path) -> bool:
    """True for a regular file; False when absent (no such path, a dangling
    symlink, a loop) or not a file. Any other stat error RAISES: the caller
    must treat that path as unknown, never as absent.

    stat, not is_file(): is_file() reads ANY stat error as False (Python
    3.14 swallows every OSError there), so a file whose stat is denied would
    read as absent = a delete. Only "no such path" is absent: it really is
    gone, and a dangling symlink (or a loop) must not become a permanent skip.
    A loop is ELOOP on POSIX, winerror 1921 (ERROR_CANT_RESOLVE_FILENAME,
    errno EINVAL) on Windows: pathlib before 3.14 ignored that code too."""
    try:
        mode = p.stat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as e:
        if e.errno == errno.ELOOP or getattr(e, "winerror", None) == _WINERROR_LOOP:
            return False
        raise
    return stat.S_ISREG(mode)


def _os_reason(e: OSError) -> str:
    """One-line reason for an unreadable file: the error class and errno
    (plus the Windows error code, which tells a sharing lock (32) from a
    permission denial (5))."""
    bits = [type(e).__name__]
    if e.errno is not None:
        bits.append(f"errno {e.errno}")
    if getattr(e, "winerror", None):
        bits.append(f"winerror {e.winerror}")
    return " ".join(bits)


def _copy_verified(src: Path, dst: Path, expect_sha: str) -> None:
    """Copy + readback-verify. tmp+rename so a yank never leaves a torn file
    where a truth file used to be."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    shutil.copy2(src, tmp)
    if sha256_file(tmp) != expect_sha:
        tmp.unlink(missing_ok=True)
        raise StickError(f"Readback verify FAILED copying {src} → {dst}")
    replace_with_retry(tmp, dst)


def _transfer(src: Path, dst: Path, expect_sha: str, codec,
              *, encrypting: bool) -> None:
    """Move a truth file across the host↔stick boundary through the codec.

    encrypting=True: host plaintext → stick ciphertext. expect_sha is the
    ciphertext hash (precomputable because SIV is deterministic).
    encrypting=False: stick ciphertext → host plaintext. src is verified
    against expect_sha, then the AEAD tag authenticates the decrypt.
    Plaintext codec degrades to the v1 copy+verify."""
    if not codec.encrypted:
        _copy_verified(src, dst, expect_sha)
        return
    raw = src.read_bytes()
    if encrypting:
        out = codec.encode(raw)
        if hashlib.sha256(out).hexdigest() != expect_sha:
            raise StickError(f"Encrypt-verify FAILED for {src} → {dst} "
                             "(file changed mid-sync?)")
    else:
        if hashlib.sha256(raw).hexdigest() != expect_sha:
            raise StickError(f"Source hash mismatch reading {src} — "
                             "changed mid-sync?")
        out = codec.decode(raw)
    out_sha = hashlib.sha256(out).hexdigest()
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    tmp.write_bytes(out)
    if sha256_file(tmp) != out_sha:
        tmp.unlink(missing_ok=True)
        raise StickError(f"Readback verify FAILED copying {src} → {dst}")
    replace_with_retry(tmp, dst)
    try:   # copy2 semantics: keep source mtime (the conflict tie-break reads it)
        st = src.stat()
        os.utime(dst, (st.st_atime, st.st_mtime))
    except OSError:
        pass


def _jsonl_union(host_file: Path, stick_file: Path, codec=None) -> str:
    """Union-merge two versions of an append-only JSONL by record id
    (content-hash for id-less lines). Order: stick lines first (they're the
    older courier state), then host-only appends. Returns merged text."""
    codec = codec or PlainCodec()

    def parse(path: Path, decode: bool = False) -> list[tuple[str, str]]:
        pairs = []
        if not path.is_file():
            return pairs
        data = path.read_bytes()
        if decode:
            data = codec.decode(data)
        for line in data.decode("utf-8").splitlines():
            if not line.strip():
                continue
            try:
                key = json.loads(line).get("id") or hashlib.sha256(
                    line.encode()).hexdigest()
            except (json.JSONDecodeError, AttributeError):
                key = hashlib.sha256(line.encode()).hexdigest()
            pairs.append((str(key), line))
        return pairs

    seen: dict[str, str] = {}
    for key, line in parse(stick_file, decode=codec.encrypted) + parse(host_file):
        seen.setdefault(key, line)
    return "\n".join(seen.values()) + ("\n" if seen else "")


def sync_channel(
    ch: Channel,
    base: dict[str, dict],
    manifest_files: dict[str, dict],
    report: SyncReport,
    *,
    codec=None,
    force: bool = False,
    dry_run: bool = False,
    scanned: Optional[dict] = None,
    plan_scan: Optional[dict] = None,
    resuming: bool = False,
) -> dict[str, dict]:
    """3-way merge of one channel. Returns the channel's new base inventory
    and updates manifest_files (keyed by stick-relative path) in place.

    scanned: filled with {manifest key: (host hash, stick hash)} as this
    pass saw them (the plan pass records it). plan_scan: that record; the
    apply pass skips any key whose hashes moved since the plan, so it writes
    only what the plan marker and the folder-cap check counted.
    resuming: a stopped sync's plan marker is live (verify accepted it).

    On an encrypted stick every hash here — host scan, stick scan, base,
    manifest — is a CIPHERTEXT hash; the host scan encrypts in memory to
    compute its stick-shape hash (deterministic SIV makes that stable)."""
    codec = codec or PlainCodec()
    host_bad: dict[str, str] = {}
    stick_bad: dict[str, str] = {}
    host = _scan(ch.host_dir, ch.glob,
                 transform=codec.encode if codec.encrypted else None,
                 unreadable=host_bad)
    stick_root = ch.stick_dir
    stick = _scan_stick(stick_root, ch.glob, ch.sharded, unreadable=stick_bad)
    known = set(host) | set(stick) | set(base)
    host_bad = _spread_unreadable(host_bad, known)
    stick_bad = _spread_unreadable(stick_bad, known)
    # A file either side could not read is UNKNOWN this pass, not absent:
    # left out of the scan it would read as a delete (host_dels below, then
    # del_stick unlinks the stick's copy). It is skipped like a file the
    # server wrote after the scan, and the next sync sees it again.
    unreadable = {rel: f"unreadable on the host ({why})"
                  for rel, why in host_bad.items()}
    for rel, why in stick_bad.items():
        unreadable[rel] = (f"{unreadable[rel]}; on the stick ({why})"
                           if rel in unreadable
                           else f"unreadable on the stick ({why})")
    # On a resumed stick, a LISTED stick file that read at verify and not at
    # this scan stops the sync by name (#7334 leg 3): a stopped pass may have
    # landed a write there, and a skip would commit the old hash (TORN).
    # Not resuming, verify proved it holds the listed hash: the skip is true.
    listed_bad = sorted(r for r in stick_bad if _mkey(ch, r) in manifest_files)
    if resuming and listed_bad:
        # the plan pass is dry: a refusal there has changed nothing
        nxt = (" Nothing was changed: make the file readable (close whatever "
               "holds it open), then run the sync again." if dry_run else "")
        raise StickError(
            "a file the manifest lists, which a stopped sync may have "
            "written, cannot be read on the stick: "
            + "; ".join(f"{_mkey(ch, r)} ({stick_bad[r]})"
                        for r in listed_bad[:5]) + "." + nxt)

    # Mass-delete guard: count deletions this sync WOULD apply on each side.
    host_dels = [r for r in base if r not in host and r in stick
                 and r not in unreadable and stick[r] == base[r].get("sha256")]
    stick_dels = [r for r in base if r not in stick and r in host
                  and r not in unreadable and host[r] == base[r].get("sha256")]
    for side, dels, total in (("host", stick_dels, len(host)),
                              ("stick", host_dels, len(stick))):
        if (total >= MASS_DELETE_MIN_FILES and dels
                and len(dels) / max(total, 1) > MASS_DELETE_FRACTION
                and not force):
            raise StickError(
                f"MASS-DELETE GUARD (channel={ch.name}): this sync would delete "
                f"{len(dels)}/{total} files on the {side}. If that is truly "
                f"intended, re-run with --force. Nothing was changed."
            )

    new_base: dict[str, dict] = {}

    def skip(rel: str, why: str) -> None:
        """The one skip rule: nothing done on either side, base and manifest
        entry carried forward unchanged, the report names path + reason.

        One exception, on a resumed stick: a listed file a stopped pass had
        already replaced or removed (verify accepted it through the plan
        marker) gets the manifest entry of what is on the stick now, or
        the commit would list a hash the stick no longer holds (TORN). The
        base stays, so the next sync merges it as changed on the stick.
        The plan pass (dry, on its scratch manifest) does the same, so the
        plan marker names that file too (review X1, #7334): a resumed pass
        that stops again is then still resumable."""
        key = f"{ch.name}/{rel}"
        report.skipped.append(key)
        report.skip_reasons[key] = why
        if rel in base:
            new_base[rel] = base[rel]
        mk = _mkey(ch, rel)
        if scanned is not None:
            # the plan marker takes this pass's stick hash, never a fresh read
            # that can raise (review Y1, #7338); the apply pass skips it too
            scanned[mk] = (_SKIPPED, None if rel in stick_bad else stick.get(rel))
        listed = manifest_files.get(mk)
        if (rel not in stick_bad and isinstance(listed, dict)
                and listed.get("sha256") != stick.get(rel)):
            if stick.get(rel) is None:
                manifest_files.pop(mk, None)
            else:
                manifest_files[mk] = {"sha256": stick[rel],
                                      "version": listed.get("version", 0) + 1}

    for rel in sorted(set(host) | set(stick) | set(base) | set(unreadable)):
        if rel in unreadable:
            skip(rel, unreadable[rel])
            continue
        h, s = host.get(rel), stick.get(rel)
        if scanned is not None:
            scanned[_mkey(ch, rel)] = (h, s)
        if plan_scan is not None and plan_scan.get(_mkey(ch, rel)) != (h, s):
            skip(rel, "changed since the plan (the server wrote it)")
            continue
        unlisted = s is not None and _mkey(ch, rel) not in manifest_files
        b = base.get(rel, {}).get("sha256")
        ver = base.get(rel, {}).get("version", 0)
        hp, sp = ch.host_dir / rel, stick_root / ch.stick_rel(rel)
        entry = None

        if h and s and h == s:
            kind = "agree"
        elif h == b and s and s != b:
            kind = "to_host"
        elif s == b and h and h != b:
            kind = "to_stick"
        elif h is None and s == b and b is not None:
            kind = "del_stick"
        elif s is None and h == b and b is not None:
            kind = "del_host"
        elif h is None and s is None:
            kind = "gone"
        else:
            kind = "conflict"

        # Every branch that writes, deletes or copies FROM the host file runs
        # under the record lock, after checking the host file is still what
        # the scan saw. Changed = the server wrote it since: skip, keep the
        # old base, touch neither side; the next sync sees it and resolves
        # it. (to_stick too: a copy of a file that changed mid-sync fails its
        # readback check and would abort the pass, tearing the generation.)
        guarded = (ch.locked and not dry_run
                   and kind in ("to_host", "to_stick", "del_host", "conflict"))
        with (_host_unchanged(hp, h, codec) if guarded
              else contextlib.nullcontext(None)) as why_not:
            if why_not:
                skip(rel, why_not)
                continue
            if kind == "agree":
                entry = {"sha256": h,
                         "version": manifest_files.get(_mkey(ch, rel), {}).get(
                             "version", max(ver, 1))}
            elif kind == "to_host":                         # stick changed → host
                if not dry_run:
                    _transfer(sp, hp, s, codec, encrypting=False)
                report.to_host.append(f"{ch.name}/{rel}")
                entry = {"sha256": s,
                         "version": manifest_files.get(_mkey(ch, rel), {}).get("version", ver + 1)}
            elif kind == "to_stick":                        # host changed → stick
                if not dry_run:
                    _transfer(hp, sp, h, codec, encrypting=True)
                report.to_stick.append(f"{ch.name}/{rel}")
                entry = {"sha256": h, "version": ver + 1}
            elif kind == "del_stick":                       # host deleted → stick
                if not dry_run:
                    sp.unlink(missing_ok=True)
                report.deleted_on_stick.append(f"{ch.name}/{rel}")
            elif kind == "del_host":                        # stick deleted → host
                if not dry_run:
                    unlink_with_retry(hp, missing_ok=True)
                report.deleted_on_host.append(f"{ch.name}/{rel}")
            elif kind == "conflict":
                entry = _resolve_conflict(ch, rel, h, s, ver, manifest_files,
                                          report, codec=codec, dry_run=dry_run)

        if entry:
            new_base[rel] = entry
            manifest_files[_mkey(ch, rel)] = entry
            if unlisted:
                report.adopted[ch.name] = report.adopted.get(ch.name, 0) + 1
        else:
            manifest_files.pop(_mkey(ch, rel), None)
    return new_base


@contextlib.contextmanager
def _host_unchanged(hp: Path, expect: Optional[str], codec):
    """Hold the host file's record lock (the server's lock, cross-process)
    and check its hash still equals what the scan saw (`expect`; None =
    absent), in the same space the scan hashed it (ciphertext on an
    encrypted stick). Yields None when unchanged, else the skip reason:
    changed since the scan, or unreadable now."""
    with locked_record(hp):
        try:
            if not _is_regular(hp):
                now = None
            elif codec.encrypted:
                now = hashlib.sha256(codec.encode(hp.read_bytes())).hexdigest()
            else:
                now = sha256_file(hp)
        except OSError as e:
            yield f"unreadable on the host ({_os_reason(e)})"
            return
        yield (None if now == expect
               else "changed since the scan (the server wrote it)")


# plan_scan value for a key the plan pass skipped: never equal to a real
# (host hash, stick hash) pair, so the apply pass skips that key as well.
_SKIPPED = "skipped"


def _mkey(ch: Channel, rel: str) -> str:
    """Manifest key: the file's stick path relative to the cortex root."""
    return f"{ch.name}/{ch.stick_rel(rel)}"


def _resolve_conflict(
    ch: Channel, rel: str, h: Optional[str], s: Optional[str], base_ver: int,
    manifest_files: dict, report: SyncReport, *, codec=None, dry_run: bool,
) -> Optional[dict]:
    """Deterministic conflict resolution, loser preserved on the stick.

    Edit beats delete (under-delete is the only permitted failure mode).
    Both-edit: JSONL channels union-merge; file channels pick a winner by
    stick generation, then mtime, then hash — and the loser is copied to
    state/conflicts/ before being overwritten."""
    codec = codec or PlainCodec()
    hp, sp = ch.host_dir / rel, ch.stick_dir / ch.stick_rel(rel)
    tag = f"{ch.name}/{rel}"

    if h and s is None:            # host edited, stick (other machine) deleted
        if not dry_run:
            _transfer(hp, sp, h, codec, encrypting=True)
        report.conflicts.append(f"{tag}: edit-vs-delete — edit wins, restored")
        return {"sha256": h, "version": base_ver + 1}
    if s and h is None:            # other machine edited, this host deleted
        if not dry_run:
            _transfer(sp, hp, s, codec, encrypting=False)
        report.conflicts.append(f"{tag}: delete-vs-edit — edit wins, restored")
        return {"sha256": s, "version": base_ver + 1}

    # From here on it's both-edit: neither side is a delete.
    assert h is not None and s is not None

    if ch.unit == "jsonl":         # append-only truth: union, nobody loses
        merged = _jsonl_union(hp, sp, codec)
        stick_bytes = codec.encode(merged.encode())
        sha = hashlib.sha256(stick_bytes).hexdigest()
        if not dry_run:
            hp.parent.mkdir(parents=True, exist_ok=True)
            sp.parent.mkdir(parents=True, exist_ok=True)
            # Bytes, not text: text mode writes CRLF on Windows, so the host
            # copy hashed unlike the stick's and the next sync copied it up.
            atomic_write_bytes(hp, merged.encode())
            atomic_write_bytes(sp, stick_bytes)
            if sha256_file(sp) != sha:
                raise StickError(f"Readback verify FAILED on merged {sp}")
        report.merged_jsonl.append(tag)
        return {"sha256": sha, "version": base_ver + 1}

    # Both-edit on a file channel.
    stick_ver = manifest_files.get(_mkey(ch, rel), {}).get("version", base_ver)
    if stick_ver > base_ver + 1:
        winner, w_sha, loser_path, loser_sha = "stick", s, hp, h
    elif stick_ver < base_ver + 1:
        winner, w_sha, loser_path, loser_sha = "host", h, sp, s
    else:  # tie → newer mtime, then lexicographic hash (fully deterministic)
        hm = hp.stat().st_mtime if hp.exists() else 0
        sm = sp.stat().st_mtime if sp.exists() else 0
        if hm != sm:
            winner = "host" if hm > sm else "stick"
        else:
            winner = "host" if (h or "") >= (s or "") else "stick"
        w_sha, loser_path, loser_sha = \
            (h, sp, s) if winner == "host" else (s, hp, h)

    if not dry_run:
        # The loser backup is the last copy of a losing edit — it gets the
        # same tmp+rename+readback guard as every truth write, and a hash
        # uniquifier so two conflicts in the same second can't clobber it.
        # It lives on the stick, so on an encrypted stick a losing HOST edit
        # is encrypted on its way in; a losing stick copy is ciphertext already.
        conflicts_dir = _conflicts_dir(ch)
        dst = conflicts_dir / (f"{int(time.time())}-{loser_sha[:8]}-"
                               f"{rel.replace('/', '__')}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        if loser_path == hp:
            _transfer(hp, dst, loser_sha, codec, encrypting=True)
        else:
            _copy_verified(sp, dst, loser_sha)
        if winner == "host":
            _transfer(hp, sp, h, codec, encrypting=True)
        else:
            _transfer(sp, hp, s, codec, encrypting=False)
    report.conflicts.append(
        f"{tag}: both edited — {winner} wins, loser saved to state/conflicts/"
    )
    return {"sha256": w_sha, "version": base_ver + 2}


def _conflicts_dir(ch: Channel) -> Path:
    """state/conflicts/ at the stick root (cortex/)."""
    p = ch.stick_dir
    while p.name != STICK_DIRNAME and p.parent != p:
        p = p.parent
    return p / "state" / "conflicts"


# ── brain channel (git courier remote) ─────────────────────────────────────

def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, timeout=120,
    )


def sync_brain(repo: Path, stick: Path, report: SyncReport, *,
               dry_run: bool = False) -> None:
    """Sync the brain git repo through a bare repo on the stick.

    fetch → ff/merge → push. A merge that conflicts is aborted and reported;
    the human resolves — the courier never writes conflict markers into a
    brain file behind anyone's back. A dirty working tree skips the channel."""
    if not (repo / ".git").exists():
        report.warnings.append(f"brain: {repo} is not a git repo — skipped")
        report.brain = "skipped"
        return
    if _git(repo, "status", "--porcelain").stdout.strip():
        report.warnings.append(
            "brain: working tree dirty — commit first, brain channel skipped")
        report.brain = "skipped-dirty"
        return
    branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    bare = stick / "brain" / "brain.git"
    if dry_run:
        report.brain = "dry-run"
        return
    if not bare.exists():
        r = subprocess.run(["git", "init", "--bare", str(bare)],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise StickError(f"git init --bare failed on stick: {r.stderr.strip()}")
        # git init --bare defaults HEAD to master; if the couriered branch is
        # named anything else, a later clone from the stick checks out nothing
        # ("remote HEAD refers to nonexistent ref"). Point HEAD at the branch
        # we actually carry.
        subprocess.run(
            ["git", "-C", str(bare), "symbolic-ref", "HEAD",
             f"refs/heads/{branch}"],
            capture_output=True, text=True,
        )

    fetch = _git(repo, "fetch", str(bare), branch)
    have_remote = fetch.returncode == 0
    if have_remote:
        counts = _git(repo, "rev-list", "--left-right", "--count",
                      f"HEAD...FETCH_HEAD").stdout.split()
        ahead, behind = (int(counts[0]), int(counts[1])) if len(counts) == 2 else (1, 0)
    else:
        ahead, behind = 1, 0  # empty bare repo: nothing to merge, just push

    if behind:
        merge = _git(repo, "merge", "--no-edit", "FETCH_HEAD")
        if merge.returncode != 0:
            _git(repo, "merge", "--abort")
            report.brain = "CONFLICT"
            report.conflicts.append(
                "brain: git merge conflict — resolve by hand "
                f"(git fetch {bare} {branch} && git merge FETCH_HEAD)")
            return
        report.brain = "merged"
    push = _git(repo, "push", str(bare), f"{branch}:{branch}")
    if push.returncode != 0:
        raise StickError(f"brain: push to stick failed: {push.stderr.strip()}")
    if ahead and report.brain != "merged":
        report.brain = "pushed"
    elif not ahead and not behind:
        report.brain = "clean"


def sync_brain_bundle(repo: Path, stick: Path, codec, report: SyncReport, *,
                      dry_run: bool = False) -> None:
    """Encrypted-stick brain channel: the courier is a full git bundle,
    encrypted like every other stick file. (A bare repo would leak the whole
    brain as readable zlib on a plaintext volume.)

    decrypt bundle → fetch → ff/merge → re-bundle → encrypt. Full history
    each time — brains are small; correctness over cleverness. Same failure
    domain as v1: brain.bundle.enc is NOT manifest-covered, so its failures
    can't tear a generation. Merge conflicts abort and report, human resolves.
    The plaintext bundle only ever exists in a host tempdir."""
    if not (repo / ".git").exists():
        report.warnings.append(f"brain: {repo} is not a git repo — skipped")
        report.brain = "skipped"
        return
    if _git(repo, "status", "--porcelain").stdout.strip():
        report.warnings.append(
            "brain: working tree dirty — commit first, brain channel skipped")
        report.brain = "skipped-dirty"
        return
    branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    enc_path = stick / "brain" / "brain.bundle.enc"
    if dry_run:
        report.brain = "dry-run"
        return

    with tempfile.TemporaryDirectory() as td:
        ahead, behind = 1, 0
        if enc_path.is_file():
            plain = Path(td) / "in.bundle"
            plain.write_bytes(codec.decode(enc_path.read_bytes()))
            fetch = _git(repo, "fetch", str(plain), branch)
            if fetch.returncode != 0:
                raise StickError(
                    f"brain: fetch from stick bundle failed (branch "
                    f"{branch!r}): {fetch.stderr.strip()}")
            counts = _git(repo, "rev-list", "--left-right", "--count",
                          "HEAD...FETCH_HEAD").stdout.split()
            ahead, behind = (int(counts[0]), int(counts[1])) if len(counts) == 2 else (1, 0)
        if behind:
            merge = _git(repo, "merge", "--no-edit", "FETCH_HEAD")
            if merge.returncode != 0:
                _git(repo, "merge", "--abort")
                report.brain = "CONFLICT"
                report.conflicts.append(
                    "brain: git merge conflict — resolve by hand "
                    "(mnemo-cortex stick brain-clone a copy, or decrypt the "
                    "bundle via a second sync after committing)")
                return
            report.brain = "merged"
            ahead = 1   # the merge commit itself must travel
        if ahead:
            out = Path(td) / "out.bundle"
            r = _git(repo, "bundle", "create", str(out), branch)
            if r.returncode != 0:
                raise StickError(
                    f"brain: bundle create failed: {r.stderr.strip()}")
            atomic_write_bytes(enc_path, codec.encode(out.read_bytes()))
            if report.brain != "merged":
                report.brain = "pushed"
        else:
            report.brain = "clean"


def clone_brain_from_stick(stick: Path, data_dir: Path, dest: Path) -> Path:
    """Bootstrap the brain repo on a second machine from an encrypted stick
    (the encrypted twin of `git clone <stick>/brain/brain.git`)."""
    codec = codec_for_stick(stick, data_dir)
    if dest.exists() and any(dest.iterdir()):
        raise StickError(f"Refusing to clone into non-empty {dest}")
    bare = stick / "brain" / "brain.git"
    if not codec.encrypted:
        src = bare if bare.is_dir() else None
        if src is None:
            raise StickError("No brain on this stick (brain/brain.git missing).")
        r = subprocess.run(["git", "clone", str(src), str(dest)],
                           capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            raise StickError(f"brain clone failed: {r.stderr.strip()}")
        return dest
    enc_path = stick / "brain" / "brain.bundle.enc"
    if not enc_path.is_file():
        raise StickError("No brain on this stick (brain/brain.bundle.enc "
                         "missing) — sync from the machine that has the repo first.")
    with tempfile.TemporaryDirectory() as td:
        plain = Path(td) / "brain.bundle"
        plain.write_bytes(codec.decode(enc_path.read_bytes()))
        # A bundle carries no HEAD — name the branch explicitly or the clone
        # checks out nothing ("remote HEAD refers to nonexistent ref").
        heads = subprocess.run(
            ["git", "bundle", "list-heads", str(plain)],
            capture_output=True, text=True, timeout=60,
        ).stdout.split()
        branches = [h.removeprefix("refs/heads/") for h in heads
                    if h.startswith("refs/heads/")]
        if not branches:
            raise StickError("brain bundle on stick carries no branches.")
        r = subprocess.run(
            ["git", "clone", "-b", branches[0], str(plain), str(dest)],
            capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            raise StickError(f"brain clone from bundle failed: {r.stderr.strip()}")
    return dest


# ── host config + the full sync ────────────────────────────────────────────

def load_host_config(data_dir: Path) -> dict:
    """{data_dir}/stick.json: host_id, brain_repo, tenants, mount_roots, pad.

    host_id is generated once and PERSISTED — identity belongs to the DATA
    STORE, not the machine name. A bare hostname is a footgun: two desks named
    "ubuntu" (or one reinstalled machine) would share a base inventory, and
    the second store's missing files would read as deletions — the courier
    would carry a massacre. The random suffix makes every store a distinct
    sync peer; a fresh install gets a fresh id and merges instead of deleting."""
    path = data_dir / "stick.json"
    cfg = _load_json(path, {})
    if not cfg.get("host_id"):
        cfg["host_id"] = f"{default_host_id()}-{os.urandom(3).hex()}"
        _write_json(path, cfg)
    cfg.setdefault("brain_repo", None)
    cfg.setdefault("tenants", None)       # None = every agent dir with memory/
    cfg.setdefault("mount_roots", [])
    cfg.setdefault("pad", True)
    cfg.setdefault("facts", True)
    return cfg


def discover_tenants(data_dir: Path, explicit: Optional[list[str]]) -> list[str]:
    """Tenant stores live at {data_dir}/agents/<id> (get_agent_data_dir's
    layout) — NOT directly under data_dir. Archived agents (agents kept as
    <id>.archived-YYYYMMDD) are skipped: validate_agent_id would reject the
    dot anyway, and a courier must not resurrect an archived store."""
    if explicit:
        return list(explicit)
    agents_root = data_dir / "agents"
    if not agents_root.is_dir():
        return []
    return sorted(
        d.name for d in agents_root.iterdir()
        if d.is_dir() and "." not in d.name
        and ((d / "memory").is_dir() or (d / "trajectories").is_dir())
    )


def build_channels(data_dir: Path, stick: Path, tenants: list[str],
                   pad: bool, sharded: bool = True) -> list[Channel]:
    chans = []
    for t in tenants:
        chans.append(Channel(
            name=f"memories/{t}/memory",
            host_dir=data_dir / "agents" / t / "memory",
            stick_dir=stick / "memories" / t / "memory",
            glob=MEMORY_GLOB,
            locked=True,
            sharded=sharded,
        ))
        chans.append(Channel(
            name=f"memories/{t}/trajectories",
            host_dir=data_dir / "agents" / t / "trajectories",
            stick_dir=stick / "memories" / t / "trajectories",
            glob=TRAJECTORY_GLOB,
            unit="jsonl",
            locked=True,
            sharded=sharded,
        ))
    if pad:
        chans.append(Channel(
            name="pad",
            host_dir=data_dir / "pad",
            stick_dir=stick / "pad",
            glob="**/*",
        ))
    return chans


def _plan_need_bytes(channels: list[Channel], plan: SyncReport,
                     encrypted: bool = False) -> int:
    """Bytes the apply pass will write to the stick, from the plan report:
    host→stick copies, union-merged JSONLs, and conflict-loser backups
    (counted at host-file size — conservative). Encrypted sticks add the
    per-file header+tag overhead."""
    by_name = sorted(channels, key=lambda c: len(c.name), reverse=True)
    need = 0
    entries = (plan.to_stick + plan.merged_jsonl
               + [c.split(":", 1)[0] for c in plan.conflicts])
    for entry in entries:
        for ch in by_name:   # longest-prefix match: names can nest
            if entry.startswith(ch.name + "/"):
                p = ch.host_dir / entry[len(ch.name) + 1:]
                try:
                    need += p.stat().st_size
                    if encrypted:
                        need += ENC_OVERHEAD
                except OSError:
                    pass
                break
    return need


# ── per-folder directory-entry cap (FAT) ────────────────────────────────────
# A FAT folder holds at most 65,536 32-byte directory entries, whatever the
# free space (snag-stick-fat32-dir-entry-limit: a forced sync died with 31 GB
# free). Sources: Microsoft, "FAT: General Overview of On-Disk Format" v1.02,
# "Other Notes Relating to FAT Directories": a driver "must not allow a
# directory [...] to be larger than 65,536 * 32 (2,097,152) bytes"; Linux
# include/uapi/linux/msdos_fs.h: FAT_MAX_DIR_ENTRIES (65536). A long name costs
# one entry per 13 UTF-16 characters (msdos_fs.h struct msdos_dir_slot: name0_4,
# name5_10, name11_12 = 5 + 6 + 2) plus its 8.3 entry. Measured on a real vfat
# mount in tests/fat32_probe.py.
FAT_MAX_DIR_ENTRIES = 65536
_FAT_LFN_CHARS = 13
_FAT_FS = {"vfat", "msdos", "fat", "fat12", "fat16", "fat32"}
# File systems whose folders hold millions of our files: no check.
_NO_CAP_FS = {"ext2", "ext3", "ext4", "btrfs", "xfs", "zfs", "f2fs", "tmpfs",
              "exfat", "ntfs", "ntfs3", "refs", "apfs", "hfs", "hfsplus",
              "overlay", "fuseblk"}
_SHORT_83 = r"[A-Z0-9_~!#$%&'()@^`{}-]"


@dataclass(frozen=True)
class FolderCap:
    """The stick's file system and its per-folder entry cap (None = none
    enforced). fs is the name the OS reported, or "unknown"."""
    fs: str
    max_entries: Optional[int]
    how: str = ""


def fat_entries_for_name(name: str) -> int:
    """Directory entries one FAT name costs: 1 for an upper-case 8.3 name,
    else 1 + ceil(UTF-16 length / 13). Lower-case 8.3 names cost 1 on
    Windows (NT case flags) and 2 on Linux vfat; we count 2 (conservative)."""
    if re.fullmatch(f"{_SHORT_83}{{1,8}}(\\.{_SHORT_83}{{1,3}})?", name):
        return 1
    units = len(name.encode("utf-16-le")) // 2
    return 1 + -(-units // _FAT_LFN_CHARS)


def _cap_for(fs: str, how: str) -> FolderCap:
    low = fs.lower()
    if low in _FAT_FS:
        return FolderCap(fs, FAT_MAX_DIR_ENTRIES, how)
    if low in _NO_CAP_FS:
        return FolderCap(fs, None, how)
    return FolderCap("unknown", None, f"{how}: {fs!r} is not a file system this check knows")


def _linux_fs(path: Path) -> Optional[str]:
    """fstype of the mount holding path, from /proc/self/mountinfo (the
    longest mount point that contains it)."""
    real = os.path.realpath(path)
    best, fs = "", None
    with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as f:
        for line in f:
            left, _, right = line.partition(" - ")
            fields = left.split()
            if len(fields) < 5 or not right:
                continue
            mp = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)),
                        fields[4])            # \040 = space
            inside = real == mp or real.startswith(mp.rstrip("/") + "/")
            if inside and len(mp) >= len(best):
                best, fs = mp, right.split()[0]
    return fs


def _windows_fs(path: Path) -> Optional[str]:
    """File system name of the volume holding path: GetVolumePathNameW then
    GetVolumeInformationW ("FAT32", "FAT", "exFAT", "NTFS", "ReFS")."""
    import ctypes
    k32 = ctypes.windll.kernel32
    root = ctypes.create_unicode_buffer(1024)
    if not k32.GetVolumePathNameW(str(path), root, len(root)):
        return None
    name = ctypes.create_unicode_buffer(64)
    if not k32.GetVolumeInformationW(root.value, None, 0, None, None, None,
                                     name, len(name)):
        return None
    return name.value


def detect_folder_cap(stick: Path) -> FolderCap:
    """Linux: /proc/self/mountinfo. Windows: GetVolumeInformationW. Anything
    else, or a read that fails: unknown (the caller warns, never refuses)."""
    try:
        if sys.platform.startswith("linux"):
            fs, how = _linux_fs(stick), "/proc/self/mountinfo"
        elif sys.platform == "win32":
            fs, how = _windows_fs(stick), "GetVolumeInformationW"
        else:
            return FolderCap("unknown", None, f"no file-system probe on {sys.platform}")
    except OSError as e:
        return FolderCap("unknown", None, f"file-system probe failed ({_os_reason(e)})")
    if not fs:
        return FolderCap("unknown", None, f"{how} named no file system")
    return _cap_for(fs, how)


def _folder_entries(folder: Path) -> int:
    """Live entries in a FAT folder now: every name's cost, plus . and ..
    (every folder but a volume root has them)."""
    n = 0 if os.path.ismount(folder) else 2
    with os.scandir(folder) as it:
        for e in it:
            n += fat_entries_for_name(e.name)
    return n


def _plan_stick_writes(channels: list[Channel], plan: SyncReport, stick: Path,
                       host_id: str, facts: bool) -> list[Path]:
    """Every stick path the apply pass and its commit may write, from the
    plan: host→stick copies, edit-wins restores, union merges, conflict-loser
    backups (state/conflicts/), facts, inventory, manifest, passport."""
    by_name = sorted(channels, key=lambda c: len(c.name), reverse=True)

    def channel_of(entry: str):
        for ch in by_name:
            if entry.startswith(ch.name + "/"):
                return ch, entry[len(ch.name) + 1:]
        return None, entry

    out = []
    for entry in plan.to_stick + plan.merged_jsonl:
        ch, rel = channel_of(entry)
        if ch:
            out.append(ch.stick_dir / ch.stick_rel(rel))
    for line in plan.conflicts:
        ch, rel = channel_of(line.split(":", 1)[0])
        if ch is None:
            continue
        if "edit-vs-delete" in line:
            out.append(ch.stick_dir / ch.stick_rel(rel))
        elif "both edited" in line:   # winner may overwrite; the loser is a NEW name
            out.append(ch.stick_dir / ch.stick_rel(rel))
            out.append(_conflicts_dir(ch) / (f"{int(time.time())}-{'0' * 8}-"
                                             f"{rel.replace('/', '__')}"))
    if facts:
        from agentb.stick_facts import FACTS_REL, HISTORY_REL
        out += [stick / FACTS_REL, stick / HISTORY_REL]
    out += [stick / "state" / f"inventory-{host_id}.json",
            stick / "manifest.json", stick / "passport.json"]
    return out


def _folder_cap_check(writes: list[Path], cap: FolderCap) -> None:
    """Refuse before any write when a stick folder would pass the cap.

    Per folder: entries now + every new name the plan adds there (a new
    sub-folder's name counts in ITS parent) + the largest .tmp name a write
    there makes beside its target. Deletes are not subtracted: the apply
    pass interleaves them with the adds, so the peak can be the full sum."""
    limit = cap.max_entries
    if limit is None:
        return
    adds: dict[Path, int] = {}
    new_files: dict[Path, int] = {}
    tmp: dict[Path, int] = {}
    seen: set[Path] = set()
    for p in writes:
        tmp[p.parent] = max(tmp.get(p.parent, 0),
                            fat_entries_for_name(p.name + ".tmp"))
        node = p
        while node not in seen and not os.path.lexists(node):
            seen.add(node)
            adds[node.parent] = adds.get(node.parent, 0) + fat_entries_for_name(node.name)
            if node == p:
                new_files[node.parent] = new_files.get(node.parent, 0) + 1
            if node.parent == node:
                break
            node = node.parent
    for folder in sorted(set(adds) | set(tmp)):
        try:
            have = _folder_entries(folder) if folder.is_dir() else 2
        except OSError as e:
            raise StickError(
                f"Cannot count the stick folder {folder} ({_os_reason(e)}: "
                f"{e.strerror or e}). Nothing was changed.") from e
        need = have + adds.get(folder, 0) + tmp.get(folder, 0)
        if need > limit:
            raise StickError(
                f"FOLDER FULL (folder={folder}): after this sync it would hold "
                f"{need:,} directory entries ({have:,} now, "
                f"+{adds.get(folder, 0):,} for {new_files.get(folder, 0):,} "
                f"new file(s), +{tmp.get(folder, 0)} for the temp file a copy "
                f"writes beside it). A {cap.fs} folder holds at most "
                f"{limit:,}, however much free space the stick has. Nothing "
                f"was changed, and --force does not override this. To carry "
                f"it: copy everything off the stick and reformat it as exFAT, "
                f"or wait for the split-folder layout.")


def _part_way_state(stick: Path, marker_files: dict, gen: int) -> str:
    """What a stopped sync left, read from the STICK per plan-marker key
    (#7302 findings 1 and 2): old (== from), landed (== to), or other."""
    writes = {k: v for k, v in marker_files.items() if v["from"] != v["to"]}
    landed = new = unread = 0
    other: list[str] = []
    for k, v in sorted(writes.items()):
        try:
            now = _stick_sha(stick / k)
        except OSError:
            unread += 1
            continue
        if now == v["to"]:
            landed += 1
            new += v["from"] is None
        elif now != v["from"]:
            other.append(k)
    if other:
        names = ", ".join(other[:5]) + (
            f" and {len(other) - 5} more" if len(other) > 5 else "")
        return (f"{len(other)} file(s) on the stick are neither their old nor "
                f"their planned version ({names}), and the manifest was not "
                f"updated (still generation {gen}): the stick is TORN, and the "
                "next sync refuses until `mnemo-cortex stick repair`.")
    if landed:
        state = (f"{landed} of {len(writes)} planned stick write(s) had landed "
                 f"({new} of them new file(s)); the manifest is still "
                 f"generation {gen}, and the next sync resumes from here.")
    else:
        state = (f"None of the {len(writes)} planned stick write(s) had "
                 "landed: the stick still matches its manifest (generation "
                 f"{gen}); the next sync carries on.")
    if unread:
        state += (f" {unread} planned file(s) could not be read back to "
                  "check: if one is torn, the next sync refuses it by name.")
    return state


def _fat_full_hint(path: Optional[str], cap: FolderCap, stick: Path) -> str:
    """After an OS write error on the STICK: say whether the folder is at the
    FAT cap (a fact from counting, not a guess from the error code). A host
    path never gets it: the cap is the stick's."""
    if not path or cap.max_entries is None:
        return ""
    p = Path(path)
    try:
        root = os.path.realpath(stick)
        if os.path.commonpath([os.path.realpath(p), root]) != root:
            return ""
        have = _folder_entries(p.parent)
        # a failed rename leaves the .tmp on disk (counted in have): what
        # did not fit is the target name
        name = (p.name[:-4] if p.name.endswith(".tmp") and os.path.lexists(p)
                else p.name)
    except (OSError, ValueError):     # ValueError: paths on different drives
        return ""
    if have + fat_entries_for_name(name) <= cap.max_entries:
        return ""
    return (f" That folder holds {have:,} of the {cap.max_entries:,} directory "
            f"entries a {cap.fs} folder allows: it is full.")


def sync(
    data_dir: Path,
    stick: Path,
    *,
    host_id: str,
    tenants: Optional[list[str]] = None,
    brain_repo: Optional[Path] = None,
    pad: bool = True,
    facts: bool = True,
    force: bool = False,
    dry_run: bool = False,
    codec=None,
    folder_cap: Optional[FolderCap] = None,
) -> SyncReport:
    """The courier sync.

    folder_cap: the stick's per-folder entry cap; None = detect it
    (detect_folder_cap). Tests inject a small one.

    Order is the whole design:
      1. verify manifest (torn-generation gate)
      2. PLAN PASS — every channel runs dry against a scratch manifest, so
         every guard (mass-delete, conflicts) fires BEFORE a single byte
         moves. A refusal really does mean "nothing was changed"; without
         this, a guard tripping on the second tenant would abandon the first
         tenant's already-written files and tear the generation.
      2b. per-folder entry cap (FAT): refuse, dry run included, when a stick
         folder would pass it. --force does not override it.
      3. brain git sync — brain.git is NOT manifest-covered, so its failures
         (push rejected, disk full from pack objects) can't tear the
         generation; running it before the channels also lets the free-space
         check see the space it consumed.
      4. free-space preflight, sized from the plan
      5. APPLY PASS — the channels, for real
      6. commit: fsync → inventory → manifest LAST → passport

    host_id must be the store-scoped id from load_host_config — a bare
    hostname is how two same-named machines end up sharing a base inventory
    and fabricating deletions.

    A yank during step 5 still tears the generation (USB media offers no
    transactions) — that's what `repair_manifest` is for; the next mount
    detects it and says so."""
    if not host_id:
        raise StickError("sync() requires a store-scoped host_id "
                         "(see load_host_config).")
    report = SyncReport()
    hid = host_id
    # Codec first: an encrypted stick this host can't unlock refuses before
    # anything else is even read.
    if codec is None:
        codec = codec_for_stick(stick, data_dir)
    lock = stick / "state" / "lock"
    locked = False

    def _take_lock() -> None:
        nonlocal locked
        lock.parent.mkdir(parents=True, exist_ok=True)
        if lock.exists() and time.time() - lock.stat().st_mtime < 3600:
            raise StickError(f"Another sync holds the stick lock ({lock}). "
                             "If that sync is dead, delete the lock file.")
        if not dry_run:
            try:
                lock.write_text(f"{hid} {int(time.time())}\n", encoding="utf-8")
            except OSError as e:  # read-only / write-protected: say what the OS said
                raise StickError(
                    f"Cannot write to the stick: the OS refused {lock} "
                    f"({_os_reason(e)}: {e.strerror or e}). Nothing was changed.") from e
            locked = True

    # Schema 1 → 2 (#7349): a real sync moves the files first, under the
    # lock, then verifies the moved stick (a move changes no file's bytes,
    # so verify judges it exactly as it would have judged the old layout).
    migrate = layout_migration_pending(stick)
    if migrate and not dry_run:
        _take_lock()
        try:
            moved = migrate_layout(stick)
        except OSError as e:
            lock.unlink(missing_ok=True)
            raise StickApplyError(
                f"LAYOUT MOVE STOPPED PART-WAY: the OS refused "
                f"{e.filename or 'a stick file'} ({_os_reason(e)}: "
                f"{e.strerror or e}). No memory was lost: every file is in its "
                f"old folder or its new one, and the next sync finishes the "
                f"move.") from e
        except BaseException:
            lock.unlink(missing_ok=True)
            raise
        report.warnings.append(
            f"stick moved to the new folder layout (schema 2): {moved} memory "
            f"and trajectory file(s) moved into sub-folders. Hosts on an older "
            f"Mnemo now refuse this stick until they are updated.")
    resume: dict = {}
    try:
        manifest = verify_manifest(stick, resume)
        if not locked:
            _take_lock()
    except BaseException:
        if locked:
            lock.unlink(missing_ok=True)
        raise
    sharded = manifest.get("schema_version", 0) >= 2

    try:
        tenant_list = discover_tenants(data_dir, tenants)
        # A stick may know tenants this host doesn't have yet — adopt them,
        # that's the point of a courier.
        stick_tenants = sorted(
            d.name for d in (stick / "memories").iterdir() if d.is_dir()
        ) if (stick / "memories").is_dir() else []
        tenant_list = sorted(set(tenant_list) | set(stick_tenants))

        channels = build_channels(data_dir, stick, tenant_list, pad, sharded)
        inv_path = stick / "state" / f"inventory-{hid}.json"
        base_all: dict = _load_json(inv_path, {})
        manifest_files = manifest.get("files", {})

        # ── 2. PLAN PASS — mutates nothing, fires every guard ──
        plan = SyncReport()
        out = plan if dry_run else report
        if not sharded:     # a dry run on a schema-1 stick: plan it as it is
            n = sum(len(v) for v in _loose_files(stick).values())
            out.warnings.append(
                f"this stick uses the old folder layout (schema 1): the next "
                f"real sync first moves its {n} memory and trajectory file(s) "
                f"into sub-folders (schema 2), then syncs. After that, hosts on "
                f"an older Mnemo refuse the stick until they are updated. The "
                f"per-folder entry check runs after the move.")
        if resume:
            out.warnings.append(
                f"the last sync stopped part-way: interrupted at generation "
                f"{resume['generation']}, resuming ({resume['landed']} of the "
                f"files the manifest lists had already reached their new "
                f"version)")
        # plan_files = the manifest as the finished sync will leave it
        # (channel keys are disjoint, so one dict serves every channel)
        plan_files = dict(manifest_files)
        plan_scan: dict = {}
        for ch in channels:
            sync_channel(ch, base_all.get(ch.name, {}), plan_files,
                         plan, codec=codec, force=force, dry_run=True,
                         scanned=plan_scan, resuming=bool(resume))
        def _brain(rep: SyncReport, dry: bool = False) -> None:
            assert brain_repo is not None   # callers gate on `if brain_repo`
            if codec.encrypted:
                sync_brain_bundle(Path(brain_repo), stick, codec, rep,
                                  dry_run=dry)
            else:
                sync_brain(Path(brain_repo), stick, rep, dry_run=dry)

        facts_bytes = 0

        def _facts(rep: SyncReport, files: dict, dry: bool = False,
                   before_write=None) -> None:
            nonlocal facts_bytes
            from agentb.stick_facts import sync_fact_history, sync_facts
            stick_id = _load_json(stick / "passport.json", {}).get("stick_id", "")
            db = data_dir / "facts.sqlite"
            rep.facts_to_host, rep.facts_to_stick, _, facts_bytes = sync_facts(
                db, stick, codec, stick_id, files, dry_run=dry,
                before_write=before_write)
            # history rides after the rows it describes (4.21.2)
            rep.history_to_host, rep.history_to_stick, _, hist_bytes = \
                sync_fact_history(db, stick, codec, files, dry_run=dry,
                                  before_write=before_write)
            facts_bytes += hist_bytes

        if facts:                        # plan the facts merge dry, like channels
            _facts(plan, plan_files, dry=True)

        # ── 2b. per-folder entry cap: refuse before the first write ──
        gen = manifest.get("generation", 0)
        cap = folder_cap or detect_folder_cap(stick)
        if cap.fs == "unknown":
            out.warnings.append(
                f"stick file system unknown ({cap.how}): the per-folder "
                "entry check was skipped")
        if sharded:   # schema 1 is a dry run here; its real sync moves first
            _folder_cap_check(_plan_stick_writes(channels, plan, stick, hid, facts)
                              + [_marker_path(stick, gen + 1)], cap)
        if dry_run:
            if brain_repo:
                _brain(plan, dry=True)
            plan.index_cleanup = _index_cleanup(plan, dry_run=True)
            return plan

        # ── 3. brain (outside the manifest's failure domain) ──
        if brain_repo:
            _brain(report)

        # ── 4. free-space, sized from the plan (incl. the facts payload) ──
        need = _plan_need_bytes(channels, plan, encrypted=codec.encrypted)
        if facts and (plan.facts_to_stick or plan.facts_to_host
                      or plan.history_to_stick or plan.history_to_host):
            need += facts_bytes
        free = shutil.disk_usage(stick).free
        if need + FREE_SPACE_MARGIN > free:
            raise StickError(
                f"Stick too full: sync needs ~{need // 1024}KB, "
                f"only {free // 1024}KB free. No memory files were changed."
            )

        # The plan marker (#7303 A3): every manifest key the finished sync
        # changes, with its stick hash now ("from") and its planned hash
        # ("to", None = deleted). Stick hashes and stick paths only.
        listed = {k: v.get("sha256") for k, v in manifest_files.items()
                  if isinstance(v, dict)}

        def _planned(k: str) -> Optional[str]:
            v = plan_files.get(k)
            return v.get("sha256") if isinstance(v, dict) else None

        def _now(k: str) -> Optional[str]:
            if k in plan_scan:
                return plan_scan[k][1]
            try:                       # a facts file: one read, by name
                return _stick_sha(stick / k)
            except OSError as e:
                raise StickError(
                    f"cannot read {k} on the stick ({_os_reason(e)}). Nothing "
                    f"was changed: make the file readable, then run the sync "
                    f"again.") from e

        marker_files = {k: {"from": _now(k), "to": _planned(k)}
                        for k in sorted(set(listed) | set(plan_files))
                        if _planned(k) != listed.get(k)}
        marker_path = _marker_path(stick, gen + 1)
        marker: Optional[dict] = None
        committed = False

        def _facts_drift(rel: str, sha: str) -> None:
            """A facts file about to land at a hash the plan did not see (a
            fact saved since the plan): the marker learns it first."""
            assert marker is not None
            if (marker["files"].get(rel) or {}).get("to") != sha:
                marker["files"][rel] = {"from": _stick_sha(stick / rel),
                                        "to": sha}
                _write_marker(marker_path, marker)

        try:
            _write_marker(marker_path, {"generation": gen + 1,
                                        "files": marker_files})
            marker = {"generation": gen + 1, "files": marker_files}
            for stale in (stick / "state").glob("apply-*.json"):
                if stale != marker_path:
                    try:
                        stale.unlink(missing_ok=True)
                    except OSError as e:    # stale = inert; never stop a sync for it
                        report.warnings.append(
                            f"could not remove the stale plan marker "
                            f"{stale.name} ({_os_reason(e)}); harmless")

            # ── 5. APPLY PASS ──
            new_base_all = {}
            for ch in channels:
                new_base_all[ch.name] = sync_channel(
                    ch, base_all.get(ch.name, {}), manifest_files, report,
                    codec=codec, force=force, plan_scan=plan_scan,
                    resuming=bool(resume),
                )
            report.index_cleanup = _index_cleanup(report)

            # facts ride inside the manifest commit like any truth file; the
            # row-wise ladder merge needs no base inventory (see stick_facts.py)
            if facts:
                _facts(report, manifest_files, before_write=_facts_drift)

            # ── 6. commit: fsync data to media, then inventory, manifest LAST ──
            if hasattr(os, "sync"):
                os.sync()
            _write_json(inv_path, new_base_all)
            manifest["files"] = manifest_files
            manifest["generation"] = gen + 1
            _write_json(stick / "manifest.json", manifest)
            committed = True
            try:
                marker_path.unlink(missing_ok=True)
            except OSError as e:     # stale from now on: the next sync removes it
                report.warnings.append(
                    f"could not remove the plan marker {marker_path.name} "
                    f"({_os_reason(e)}); harmless, the next sync removes it")

            passport = _load_json(stick / "passport.json", {})
            passport.setdefault("hosts", {})[hid] = {
                "last_sync": time.time(),
                "generation": manifest["generation"],
            }
            _write_json(stick / "passport.json", passport)
            if hasattr(os, "sync"):
                os.sync()
        except (OSError, StickError) as e:
            # Leg 2 (#7233): a write the OS refused mid-apply (or a readback
            # check that failed) reaches the human as what went wrong, with
            # the stick's real state, never a Traceback; "full" only when
            # counting the folder says so.
            if committed:
                state = (f"The manifest was written (generation {gen + 1}); "
                         "only the passport last-sync line was not.")
            elif marker is None:
                state = ("No memory file was written: the stick still "
                         f"matches its manifest (generation {gen}); the next "
                         "sync carries on.")
            else:
                state = _part_way_state(stick, marker["files"], gen)
            if isinstance(e, OSError):
                what = (f"the OS refused {e.filename}" if e.filename
                        else "an OS-level error")
                why = (f"{what} ({_os_reason(e)}: {e.strerror or e}). "
                       f"{state}{_fat_full_hint(e.filename, cap, stick)}")
            else:
                why = f"{e} {state}"
            raise StickApplyError(f"SYNC STOPPED PART-WAY: {why}") from e
    finally:
        if locked:
            lock.unlink(missing_ok=True)
    return report
