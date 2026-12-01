# Cortex Stick — sneakernet for AI memory

> Your AI doesn't know you. This does. And it fits in your pocket.

You work from two desks — home and the shop, home and the office. Both
machines run Mnemo, and they drift: the decision you saved at one desk
doesn't exist at the other. The usual fixes put your AI's working memory
on somebody else's wire (cloud sync) or need infrastructure you don't
want to run (VPN, tailnet).

The Cortex Stick is a USB stick that works as a **courier** between two
full Mnemo installations. It is not a server — there's no database engine,
no embedder, nothing running on it. It carries the delta:

- **memories** — the per-agent memory JSONs (the truth files)
- **trajectories** — the append-only "how we did it" recipe logs
- **brain** — optionally, your brain/notes git repo (the stick holds a
  bare repo both machines push/pull through)
- **pad** — a free-form folder for dragging in-flight work between desks

Plug it in, sync, pull it out, carry it, plug it in. The other machine
catches up. No cloud, no VPN, no account.

## Quick start

```bash
# once, on any machine, with the stick mounted — YOUR choice of mode:
mnemo-cortex stick init /media/you/USB             # plain: readable by eye
mnemo-cortex stick init --encrypt /media/you/USB   # encrypted: passphrase

# encrypted sticks only — once, on the OTHER machine, with the stick in:
mnemo-cortex stick unlock     # same passphrase — enrolls this host

# then, at each desk, whenever the stick is in:
mnemo-cortex stick sync

# or let it happen automatically while you work:
mnemo-cortex stick watch      # syncs on plug-in, then EJECTS the stick (pull it)
mnemo-cortex stick watch --notify   # + desktop toast per sync / refusal
mnemo-cortex stick watch --no-eject # stay mounted, re-sync every --interval
mnemo-cortex stick sync --eject     # one manual sync that ejects afterwards
```

### Zero-terminal courier (recommended)

Run the watcher as a background unit and the stick becomes plug-and-walk-away:
insert it, the sync runs, the stick is unmounted/ejected once the hashes are
verified, and a toast says "synced + ejected, pull it now". The eject is what
makes "safe to remove" literal — a FAT stick yanked while mounted keeps its
dirty bit and the next Windows desk nags "scan and fix". If the eject fails the
toast says so ("EJECT FAILED: unmount by hand") and the stick stays mounted;
a sync that left conflict losers in `state/conflicts/` also stays mounted so
you can read them. A refusal (torn generation, guard trip, wrong key) raises
a toast too — unattended mode never hides a stick that needs a human.

Linux — systemd user unit (`~/.config/systemd/user/cortex-stick-watch.service`):

```ini
[Unit]
Description=Cortex Stick courier — auto-sync on plug-in

[Service]
ExecStart=%h/.local/bin/mnemo-cortex stick watch --poll 5 --notify
Restart=on-failure
RestartSec=15
RestartSteps=4
RestartMaxDelaySec=60

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now cortex-stick-watch.service
```

Windows — Task Scheduler: an *At log on* task running
`mnemo-cortex stick watch --poll 5 --notify` (start hidden). The watcher
polls for the stick itself, so no drive-letter trigger plumbing is needed.

Both modes are first-class and stay supported: plain sticks are
human-auditable and zero-dependency; encrypted sticks survive being lost.
A plain stick can upgrade later with `stick encrypt`; sticks provisioned
by v1.0 keep working (the first sync on an updated host moves their files
into sub-folders once: see [Folder layout](#folder-layout-schema-2)).

`stick status` shows what would travel in each direction without changing
anything, plus when each machine last synced and whether the stick is
encrypted.

Encrypted sticks need one extra package on each host:
`pip install 'mnemo-cortex[stick-crypto]'`.

## Encryption

A plaintext stick is a notebook full of your AI's working memory — lose it
and whoever finds it reads everything. Encrypt it:

- **What's protected.** Every truth file on the stick — memories,
  trajectories, pad files, conflict backups — is AES-256-SIV ciphertext,
  and the brain travels as an encrypted git bundle instead of a readable
  repo. A found stick leaks *structure* (file names, sizes, counts, which
  agents exist) but never content.
- **Where the key lives.** On each host, at `{data_dir}/stick-keys/`
  (0600) — **never on the stick**. It derives from your passphrase
  (scrypt); the stick's passport holds only the salt and a fingerprint, so
  a wrong passphrase fails loud instead of writing garbage. Enroll each
  host once with `stick unlock`; after that sync and watch run unattended.
- **Losing the passphrase** loses the courier, not your data — both
  machines keep their full installs. Re-init a fresh stick.
- **Already have a plaintext stick?** `mnemo-cortex stick encrypt` upgrades
  it in place (resumable if interrupted — rerun with the same passphrase).
  One honest caveat: replaced plaintext can linger in the stick's *free
  space* (flash wear leveling defeats targeted scrubbing) — if the
  plaintext era matters, zero-fill the free space afterwards, e.g. fill the
  stick with a junk file and delete it.
- **Tampering** (or bit rot) is caught twice: the manifest hash check
  refuses the generation, and even after a `stick repair` the AEAD tag
  refuses the decrypt. Tampered content can never reach a host as truth.
- Repair works *without* the key — anyone can make a torn stick consistent
  again; only key-holders can read it.
- `stick brain-clone <dest>` bootstraps the brain repo on a new machine
  from the encrypted bundle.

Encryption is in-tool rather than volume-level (BitLocker/VeraCrypt/LUKS)
so it behaves identically on Windows, macOS, and Linux with no drivers, no
admin rights, and no per-plug-in mount step — but nothing stops you from
running the stick on an encrypted volume *as well*.

## How it stays safe

- **Only truth files cross.** Vector indexes, caches, and sidecar files are
  derived data — each machine rebuilds its own. New memories are recallable
  immediately via disk truth; embeddings catch up on the server's next
  backfill pass.
- **Every sync is a 3-way merge.** The stick remembers what each machine
  had at last sync, so it can tell "new on the other side" from "deleted
  here" — no silent overwrites, no resurrection of deleted memories.
- **Conflicts never destroy data.** If the same memory was edited at both
  desks, one version wins deterministically and the loser is preserved on
  the stick under `state/conflicts/`. If one desk edited what the other
  deleted, the edit wins. Trajectory logs union-merge — append-only truth
  never loses a row.
- **Nothing moves until every check passes.** A sync first *plans* the whole
  run — every guard fires before a single byte is copied — so a refusal
  really does mean nothing was changed, on either machine or the stick.
- **Yank-proof commits.** Files are hashed into a manifest that is written
  last; a stick yanked mid-sync fails verification on the next plug-in and
  the sync refuses, loudly, instead of merging from a torn state. "Safe to
  remove ✓" prints only after every written file is readback-verified. If a
  yank does tear a generation, `mnemo-cortex stick repair` rebuilds the
  manifest from the stick's contents and the next sync merges from there —
  no manual surgery, nothing deleted by the repair.
- **Massacre guard.** If a sync would delete more than a quarter of a
  store (a wiped or replaced machine), it refuses and explains, and only
  proceeds with `--force`.

## Facts travel too

The structured Facts store (`facts.sqlite`) syncs as its own channel: the
stick carries a canonical JSONL export and each host merges row-wise under
the same promotion-ladder rules the store enforces locally — a verified
fact survives a newer lower-confidence contradiction from the other desk,
a fresh demotion ("this is wrong") propagates, and a stale demotion loses
to a later re-establishment. Every change the courier applies is recorded
in the fact history with `changed_by='stick:<id>'`. Opt out with
`"facts": false` in `{data_dir}/stick.json`.

## What it does not do (yet)

- **No session logs.** Raw session capture stays on each machine; the
  dreamer digests locally.
- **No fact-history sync** — the audit log stays local by design; each
  host's history describes what happened there.
- **Two-desk, one-human.** Multi-user shared lanes are designed for
  (the merge machinery is already order-safe) but not shipped.

## Files on the stick

```
<mount>/cortex/
  passport.json        which stick this is, which machines it has met,
                       encryption salt + fingerprint (never the key)
  manifest.json        per-file SHA-256 of the current generation
  memories/<agent>/memory/<2 hex>/         memory JSONs, per agent
  memories/<agent>/trajectories/<2 hex>/   trajectory JSONLs, per agent
  brain/brain.git      bare git repo (plaintext stick)
  brain/brain.bundle.enc   encrypted git bundle (encrypted stick)
  facts/facts.jsonl    merged Facts-store export
  pad/                 yours — drag anything
  state/               per-machine inventories, conflict archive, lock
```

Everything is a plain file. On a plaintext stick your data is sitting right
there, readable; on an encrypted stick the same files are there, dark
without the passphrase.

## Folder layout (schema 2)

**Why.** A FAT32 folder holds at most 65,536 directory entries, however
much free space the stick has. A memory file's name costs 3 of them, so
one FAT32 folder fills at about 21,800 memories, and a sync that needs
one more file stops. Since schema 2, the stick keeps each agent's memory
and trajectory files in up to 256 sub-folders named by two hex digits
(`memories/cc/memory/3f/<file>.json`). The sub-folder is the first two
hex digits of the SHA-256 of the file name, so files spread evenly. A
FAT32 stick now fills a folder only at about 5.6 million memories per
agent, and the folder-cap check still counts every sub-folder before a
sync writes anything. The layout is the same on every file system (FAT32,
exFAT, NTFS, ext4, APFS): a stick can move between machines and formats
without changing shape. On your machines nothing changes: the
sub-folders exist only on the stick.

**The first sync after the update moves the stick.** The first real sync
(or watch pass) on an updated host finds a schema-1 stick and moves every
memory and trajectory file into its sub-folder before it does anything
else. The move only renames files on the stick: nothing is copied,
rewritten or deleted. The sync then carries on as usual and says:

    stick moved to the new folder layout (schema 2): N memory and
    trajectory file(s) moved into sub-folders.

The move is safe to interrupt. Pull the stick out half-way and every file
is whole, in its old folder or its new one, and the sync says:
"LAYOUT MOVE STOPPED PART-WAY ... No memory was lost". The next real sync
finishes the move. `stick status` and `sync --dry-run`
change nothing: on a stick that has not started to move, they plan the old
layout and say the move is coming; on a half-moved stick they refuse and
ask for a real sync. `stick repair` and a FRESH `stick encrypt` refuse a
half-moved stick the same way, and write nothing. An encrypt that is
RESUMING (the stick is already mid-encryption, same passphrase) finishes
the move first, then the encryption; see below.

If the move finds the same file in its old folder and its new one, it
stops and says "LAYOUT MOVE STOPPED: <file> is on the stick twice". A move
that was cut short can leave one file listed twice. Nothing was deleted.
Follow the message: check the stick (Windows: `chkdsk /f`; Linux:
`fsck.vfat` or `fsck.exfat`), compare the two copies, delete the one in the
old folder, then run the sync again. On a stick that is mid-encryption
(sync refuses it), the move runs inside `stick encrypt`, and the message
ends instead with: run the same `mnemo-cortex stick encrypt` again, with
the same passphrase. That finishes the move and the encryption.

`N` counts what *that* run moved. After an interrupted move, the run that
finishes reports only the files it moved, not the total. Example: a move
stopped after 5,000 of 25,000 files, then the resumed run says "20000 ...
moved".

How long it takes, measured in our lab on 25,000 files: about 34 seconds
on FAT32 mounted with `flush` (the Linux desktop default for USB sticks),
and 5.5 seconds on exFAT. These are lab numbers on one machine; yours will
differ.

**Update every host before the stick visits it.** Once a stick has moved
(or started to move), a host on an older Mnemo refuses it, and writes
nothing, with:

    Stick schema is newer than this host's Cortex Stick tool — update
    mnemo-cortex on this machine before syncing/repairing

`sync`, `sync --force`, `repair` and `watch` refuse this way. One catch on
the old version: `stick status` prints SYNC REFUSED but still exits 0, so
a script that checks only the exit code reads it as fine. Update
mnemo-cortex on every machine, then plug the stick in.

One old command does not check: `stick encrypt`. Run on an older Mnemo
against a plaintext stick that has moved or started to move, it encrypts
the files, marks the stick as mid-encryption, and only then refuses.
Nothing is lost, but no host can sync the stick until the encryption
finishes. The way out is the same whether the move finished or stopped
part-way: on an UPDATED host, run `mnemo-cortex stick encrypt` again with
the SAME passphrase. It finishes the move if one was left half done, then
the encryption, and every host can then unlock and sync. A wrong
passphrase is refused before any file moves. If that move is cut short
again, the same command run again finishes it.
An already encrypted stick is safe: the old `stick encrypt` refuses it as
"already encrypted" before it writes anything.

**Folders that are not split, and why none of them can fill:**

- `pad/` holds the folders you make. The tool never puts many files in one
  pad folder. If you do, the folder-cap check counts pad files too, and
  refuses before writing.
- `state/conflicts/` gains one file per both-desks edit, about 5 entries
  each on FAT32: roughly 13,000 conflicts before it fills. The folder-cap
  check counts these backups and refuses first; read and clear old losers
  long before then.
- `memories/` holds one folder per agent.
- `state/` holds one inventory per host, the lock, and at most a plan
  marker or two.
- `facts/` holds two files.
- `brain/brain.git` is a git repo, and git already splits its objects
  into 256 two-hex folders. An encrypted stick carries one bundle file.

## Moving a FAT32 stick to exFAT

exFAT has no 65,536-entry limit. A folder can be at most 256 MB, which is
8,388,608 entries (Microsoft, "exFAT file system specification", sections
7.6.7 and 9.5). A 21-character file name costs 4 of them, so one exFAT
folder holds about 2.09 million of our files. To move a stick:

1. Stop `stick watch` on the machine you use, so it does not sync a
   half-copied stick.
2. Copy the whole `cortex/` folder off the stick to your computer.
   Include `passport.json` and `state/`.
3. Format the stick as exFAT. This erases it.
4. Copy the `cortex/` folder back onto the stick.
5. Run `mnemo-cortex stick repair`.
6. Run `mnemo-cortex stick sync`. Start `stick watch` again.

**Never run `stick init` on the reformatted stick.** `init` makes a new
stick with a new identity, so every host's record of the old one is
orphaned, and on an encrypted stick a new salt means your copied files no
longer open with your key. Copy the old stick back and repair it.
