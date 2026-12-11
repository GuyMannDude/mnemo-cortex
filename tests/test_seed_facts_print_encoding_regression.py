"""#7589 regression: on a cp1252 stdout (Windows, any pipe or log file)
tools/seed-facts.py raised UnicodeEncodeError on the first arrow it printed
after a save, and the loop ended: every later fact was never seeded.

Runs the REAL script as a subprocess with PYTHONIOENCODING set the way a
Windows pipe sets it, against a stub /facts server on 127.0.0.1 whose save
answer makes the script print its arrow line for every fact.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SEED = Path(__file__).resolve().parents[1] / "tools" / "seed-facts.py"
ENTITIES = ["alpha", "bravo", "charlie"]


class _FactsStub(BaseHTTPRequestHandler):
    saved: list[dict]

    def _reply(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802 — every fact is NEW
        self._reply(404, {"found": False})

    def do_POST(self):  # noqa: N802 — every save is held by a lock: prints the arrow
        n = int(self.headers.get("Content-Length", 0))
        self.saved.append(json.loads(self.rfile.read(n)))
        self._reply(200, {"proposal_id": len(self.saved),
                          "authority": "locked", "reason": "held for review"})

    def log_message(self, format, *args):  # noqa: A002 — keep the test output quiet
        pass


@pytest.fixture
def stub():
    saved: list[dict] = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), type("Stub", (_FactsStub,), {"saved": saved}))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", saved
    srv.shutdown()
    srv.server_close()


def _run(url: str, tmp_path: Path, encoding: str) -> subprocess.CompletedProcess:
    seed = tmp_path / "seed.yaml"
    seed.write_text("facts:\n" + "".join(
        f"  - entity: {e}\n    attribute: port\n    value: \"{i}\"\n"
        f"    evidence_source: \"test:{i}\"\n" for i, e in enumerate(ENTITIES)),
        encoding="utf-8")
    # HOME stays the temp dir; the parent's import path goes along, so a
    # python whose httpx/yaml live in the user site (~/.local) still finds them.
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path),
           "USERPROFILE": str(tmp_path), "PYTHONIOENCODING": encoding,
           "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    if "SYSTEMROOT" in os.environ:     # a Windows child cannot start its sockets without it
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    return subprocess.run([sys.executable, str(SEED), "--yaml", str(seed), "--mnemo-url", url],
                          env=env, cwd=tmp_path, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=60)


@pytest.mark.parametrize("encoding", ["utf-8", "cp1252"])
def test_every_fact_is_seeded_on_any_stdout_encoding(stub, tmp_path, encoding):
    url, saved = stub
    run = _run(url, tmp_path, encoding)
    tail = run.stderr.decode("utf-8", "replace")[-600:]
    assert [f["entity"] for f in saved] == ENTITIES, f"seeded {[f['entity'] for f in saved]}: {tail}"
    assert run.returncode == 0, f"rc {run.returncode}: {tail}"
    arrow = "\u2192".encode("utf-8") if encoding == "utf-8" else b"\\u2192"
    assert run.stdout.count(arrow) == len(ENTITIES), run.stdout
