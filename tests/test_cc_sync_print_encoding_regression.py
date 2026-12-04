"""#7554 regression: on a cp1252 stdout (Windows, any pipe or log file)
mnemo-cc-sync.py's success print raised UnicodeEncodeError on its arrow. The
write was already stored, the offset was never saved, and the next tick
re-sent the batch: a duplicate at any write wait.

Runs the REAL script as a subprocess, two ticks, against a real local server
(the scratch fixture from the bridge write-timeout test), with
PYTHONIOENCODING set the way a Windows pipe sets it.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_bridge_write_timeout_regression import server  # noqa: F401 (fixture)

SYNC = Path(__file__).resolve().parents[1] / "integrations" / "claude-code" / "mnemo-cc-sync.py"
AGENT = "ccsyncencoding"


def _setup(data: Path, stem: str) -> tuple[Path, Path]:
    home = data / "home"
    sess = home / "projects" / "-encoding"
    sess.mkdir(parents=True)
    jsonl = sess / f"{stem}.jsonl"
    jsonl.write_text("".join(
        json.dumps({"type": role, "timestamp": f"2026-12-03T10:00:{i:02d}Z",
                    "message": {"role": role, "content": f"{role} turn {i}"}}) + "\n"
        for i, role in enumerate(["user", "assistant"] * 4)), encoding="utf-8")
    (home / "offset.json").write_text(json.dumps({"files": {}, "seeded": True}))
    return home, jsonl


def _tick(url: str, home: Path, encoding: str) -> subprocess.CompletedProcess:
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(home),
           "PYTHONIOENCODING": encoding, "MNEMO_URL": url, "MNEMO_AGENT_ID": AGENT,
           "MNEMO_CC_SESSIONS_DIR": str(home / "projects"),
           "MNEMO_CC_OFFSET_FILE": str(home / "offset.json"),
           "USERPROFILE": str(home)}   # Path.home() on Windows
    if "SYSTEMROOT" in os.environ:     # a Windows child cannot start its sockets without it
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    return subprocess.run([sys.executable, str(SYNC)], env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=60)


def _stored(data: Path) -> list[str]:
    mem = data / "agents" / AGENT / "memory"
    return sorted(r["id"] for r in (json.loads(p.read_text()) for p in mem.glob("*.json"))
                  if "auto-sync from JSONL" in r.get("summary", ""))


def _offset(home: Path, jsonl: Path) -> int | None:
    files = json.loads((home / "offset.json").read_text()).get("files", {})
    return files.get(str(jsonl.relative_to(home / "projects")), {}).get("byte_offset")


def _two_ticks(server, stem: str, encoding: str):
    url, data = server
    home, jsonl = _setup(data, stem)
    t1 = _tick(url, home, encoding)
    after1 = (_stored(data), _offset(home, jsonl))
    t2 = _tick(url, home, encoding)
    return t1, t2, after1, _stored(data), jsonl


@pytest.mark.parametrize("encoding", ["utf-8", "cp1252"])
def test_a_tick_on_any_stdout_encoding_saves_its_offset(server, encoding):
    t1, t2, (ids1, off1), ids2, jsonl = _two_ticks(server, "enc-session-1", encoding)
    tail = t1.stderr.decode("utf-8", "replace")[-600:]
    assert t1.returncode == 0, f"tick 1 rc {t1.returncode}: {tail}"
    assert len(ids1) == 1, f"tick 1 stored {ids1}"
    assert off1 == jsonl.stat().st_size, f"tick 1 offset {off1}, file {jsonl.stat().st_size}"
    assert t2.returncode == 0 and b"posted" not in t2.stdout, t2.stdout
    assert ids2 == ids1, f"tick 2 re-sent the batch: {ids2}"


def test_a_non_ascii_character_reaching_a_print_cannot_skip_the_offset_save(server):
    # The session id (the file stem) is printed; U+2713 is not in cp1252.
    t1, t2, (ids1, off1), ids2, jsonl = _two_ticks(server, "\u2713\u2713-session-1", "cp1252")
    tail = t1.stderr.decode("utf-8", "replace")[-600:]
    assert t1.returncode == 0, f"tick 1 rc {t1.returncode}: {tail}"
    assert len(ids1) == 1, f"tick 1 stored {ids1}: {tail}"
    assert off1 == jsonl.stat().st_size, f"tick 1 offset {off1}: {tail}"
    assert b"posted" not in t2.stdout, t2.stdout
    assert ids2 == ids1, f"tick 2 re-sent the batch: {ids2}"
