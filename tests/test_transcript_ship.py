"""v4.25 tools/transcript-ship.py -- the client half of the archive tier.

Runs the real shipper against the real server app (TestClient stands in for
httpx.Client), so the seam between them is exercised, not two mocks.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from tests.test_transcripts import (
    FakeEmbedding, FakeReasoning, SID, OTHER_SID, _cfg, specimen,
)

TOOL = Path(__file__).resolve().parent.parent / "tools" / "transcript-ship.py"


def _load_ship():
    spec = importlib.util.spec_from_file_location("transcript_ship", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ship = _load_ship()


def test_tool_is_pure_ascii():
    data = TOOL.read_bytes()
    assert all(b < 128 for b in data), "transcript-ship.py must stay pure ASCII"


def test_session_key_layouts(tmp_path):
    assert ship.session_key(tmp_path / "proj" / f"{SID}.jsonl") == SID
    sub = tmp_path / "proj" / SID / "subagents" / "agent-a5053797b5eff1463.jsonl"
    assert ship.session_key(sub) == f"{SID}_agent-a5053797b5eff1463"
    assert ship.session_key(tmp_path / "proj" / "agent-abc.jsonl") is None
    assert ship.session_key(tmp_path / "history.jsonl") is None


@pytest.fixture
def app_client(tmp_path):
    data = tmp_path / "server"
    data.mkdir()
    with patch("agentb.server.create_resilient_embedding", return_value=FakeEmbedding()), \
         patch("agentb.server.create_resilient_reasoning", return_value=FakeReasoning()):
        from agentb.server import create_app
        with TestClient(create_app(_cfg(data))) as c:
            yield c, data


def _tree(tmp_path) -> Path:
    root = tmp_path / "projects"
    (root / "proj" / SID / "subagents").mkdir(parents=True)
    (root / "proj" / f"{SID}.jsonl").write_bytes(specimen())
    (root / "proj" / f"{OTHER_SID}.jsonl").write_bytes(specimen(OTHER_SID))
    (root / "proj" / SID / "subagents" / "agent-a1b2c3.jsonl").write_bytes(specimen())
    (root / "proj" / "notes.jsonl").write_bytes(b'{"x":1}\n')
    return root


class _Shared:
    """The shipper closes its client; the test's TestClient must outlive it."""

    def __init__(self, client):
        self.get, self.post = client.get, client.post

    def close(self):
        pass


def _run(app_client, root, state, *extra):
    client, _ = app_client
    with patch.object(ship.httpx, "Client", lambda base_url, timeout: _Shared(client)):
        return ship.main(["--root", str(root), "--agent", "cc", "--host", "igor-2",
                          "--server", "http://testserver", "--state", str(state), *extra])


def test_ship_end_to_end_then_skip_then_grow(app_client, tmp_path, capsys):
    root = _tree(tmp_path)
    state = tmp_path / "state.json"
    client = app_client[0]

    assert _run(app_client, root, state) == ship.EXIT_CLEAN
    out = capsys.readouterr().out
    assert "archived=3" in out and "not_a_session=1" in out
    listing = client.get("/transcripts", params={"agent_id": "cc"}).json()["sessions"]
    assert {s["session_id"] for s in listing} == {
        SID, OTHER_SID, f"{SID}_agent-a1b2c3"}

    # unchanged tree: nothing is read or posted
    assert _run(app_client, root, state) == ship.EXIT_CLEAN
    assert "skipped_same=3" in capsys.readouterr().out

    # a session grows: replaced, the rest skipped
    f = root / "proj" / f"{SID}.jsonl"
    f.write_bytes(f.read_bytes() + b'{"type":"system","content":"later"}\n')
    assert _run(app_client, root, state) == ship.EXIT_CLEAN
    out = capsys.readouterr().out
    assert "replaced=1" in out and "skipped_same=2" in out
    saved = json.loads(state.read_text(encoding="utf-8"))["files"]
    assert saved[str(f)]["status"] == "replaced"


def test_ship_file_vanished_after_listing_is_gone_not_failed(app_client, tmp_path, capsys):
    """Claude Code sweeps old sessions while the shipper runs: a file the walk
    listed can be gone by stat time. That is GONE (dropped from state, exit
    clean), never FAIL (2026-10-02: 8 of these turned an hourly cron red)."""
    root = _tree(tmp_path)
    state = tmp_path / "state.json"
    assert _run(app_client, root, state) == ship.EXIT_CLEAN
    capsys.readouterr()

    victim = root / "proj" / f"{OTHER_SID}.jsonl"
    real_key = ship.session_key

    def key_then_vanish(path):
        key = real_key(path)
        if path == victim:
            victim.unlink()          # between the walk and the stat
        return key

    with patch.object(ship, "session_key", key_then_vanish):
        assert _run(app_client, root, state) == ship.EXIT_CLEAN
    out = capsys.readouterr().out
    assert f"GONE {OTHER_SID}" in out
    assert "gone=1" in out and "failed=0" in out and "skipped_same=2" in out
    saved = json.loads(state.read_text(encoding="utf-8"))["files"]
    assert str(victim) not in saved


def test_ship_conflict_is_partial_and_not_reposted(app_client, tmp_path, capsys):
    root = _tree(tmp_path)
    state = tmp_path / "state.json"
    assert _run(app_client, root, state) == ship.EXIT_CLEAN
    f = root / "proj" / f"{OTHER_SID}.jsonl"
    f.write_bytes(b"#" + f.read_bytes())                  # divergent rewrite
    assert _run(app_client, root, state) == ship.EXIT_PARTIAL
    assert "conflict=1" in capsys.readouterr().out
    os.utime(f, None)                                     # touched, same bytes
    assert _run(app_client, root, state) == ship.EXIT_PARTIAL   # still red, not re-POSTed
    out = capsys.readouterr()
    assert "conflict=1" in out.out and "unresolved since" in out.err
    assert _run(app_client, root, state) == ship.EXIT_PARTIAL   # untouched: same verdict


def test_ship_through_a_pause_archives_lines_outside_the_window(app_client, tmp_path, capsys):
    # item 18b': the server no longer answers "paused" to an upload; it stubs
    # the window's lines itself, so the shipper (unchanged) archives and moves on.
    root = _tree(tmp_path)
    state = tmp_path / "state.json"
    app_client[0].post("/capture/pause", json={"minutes": 5})
    assert _run(app_client, root, state) == ship.EXIT_CLEAN
    out = capsys.readouterr().out
    assert "archived=3" in out and "paused=0" in out
    assert state.exists()


def test_ship_dry_run_sends_and_writes_nothing(app_client, tmp_path, capsys):
    root = _tree(tmp_path)
    state = tmp_path / "state.json"
    assert _run(app_client, root, state, "--dry-run") == ship.EXIT_CLEAN
    assert "would_ship=3" in capsys.readouterr().out
    assert not state.exists()
    assert app_client[0].get("/transcripts", params={"agent_id": "cc"}).json()["sessions"] == []


def test_ship_server_down_exits_2(tmp_path, capsys):
    root = _tree(tmp_path)
    rc = ship.main(["--root", str(root), "--agent", "cc", "--host", "igor-2",
                    "--server", "http://127.0.0.1:9", "--state", str(tmp_path / "s.json"),
                    "--timeout", "3"])
    assert rc == ship.EXIT_DOWN
    assert "server down" in capsys.readouterr().out


# ── item 18c': seat, client_now, the clock hold, old-shipper sessions ──

def _now_lines(sid: str, t: float, n: int = 4) -> bytes:
    from datetime import datetime as _dt, timezone as _tz
    out = []
    for i in range(n):
        role = "user" if i % 2 == 0 else "assistant"
        out.append(json.dumps({"sessionId": sid, "type": role, "uuid": f"n{i}",
                               "timestamp": _dt.fromtimestamp(t + i, _tz.utc).isoformat(),
                               "message": {"role": role, "content": f"now-line-{i}"}}))
    return ("\n".join(out) + "\n").encode()


class _Spy(_Shared):
    def __init__(self, client, seen):
        super().__init__(client)
        real = client.post

        def post(url, **kw):
            seen.append(kw.get("params") or {})
            return real(url, **kw)
        self.post = post


def _run_spy(app_client, root, state, seen, *extra):
    client, _ = app_client
    with patch.object(ship.httpx, "Client", lambda base_url, timeout: _Spy(client, seen)):
        return ship.main(["--root", str(root), "--agent", "cc", "--host", "igor",
                          "--server", "http://testserver", "--state", str(state), *extra])


def test_ship_sends_seat_and_iso_client_now(app_client, tmp_path):
    from datetime import datetime as _dt
    root = _tree(tmp_path)
    seen = []
    assert _run_spy(app_client, root, tmp_path / "s.json", seen, "--seat", "cc-cc3") == ship.EXIT_CLEAN
    assert seen and all(p["seat"] == "cc-cc3" for p in seen)
    for p in seen:
        assert isinstance(p["client_now"], str)
        assert _dt.fromisoformat(p["client_now"]).tzinfo is not None
    seen.clear()
    (root / "proj" / f"{SID}.jsonl").write_bytes(specimen() + b'{"type":"system","content":"x"}\n')
    _run_spy(app_client, root, tmp_path / "s.json", seen)
    assert seen and "seat" not in seen[0], "no --seat: no seat on the wire"


def test_ship_seat_bystander_lands_pauser_is_stubbed(app_client, tmp_path):
    client = app_client[0]
    client.post("/capture/pause", json={"agent_id": "cc", "seat": "linus-a", "minutes": 5})
    t = __import__("time").time()
    for seat, sid in (("linus-a", SID), ("linus-b", OTHER_SID)):
        root = tmp_path / seat
        (root / "proj").mkdir(parents=True)
        (root / "proj" / f"{sid}.jsonl").write_bytes(_now_lines(sid, t))
        assert _run(app_client, root, tmp_path / f"{seat}.json", "--seat", seat) == ship.EXIT_CLEAN
    got = {s["session_id"]: s for s in client.get(
        "/transcripts", params={"agent_id": "cc"}).json()["sessions"]}
    m_a = client.get(f"/transcripts/{SID}", params={"agent_id": "cc"}).json()
    m_b = client.get(f"/transcripts/{OTHER_SID}", params={"agent_id": "cc"}).json()
    assert SID in got and OTHER_SID in got
    assert (m_a.get("manifest") or m_a).get("withheld_lines") == 4
    assert (m_b.get("manifest") or m_b).get("withheld_lines", 0) == 0


class _SkewedDatetime(ship.datetime):
    @classmethod
    def now(cls, tz=None):
        return super().now(tz) + __import__("datetime").timedelta(minutes=10)


def test_ship_held_for_clock_is_resent_not_stored(app_client, tmp_path, capsys):
    """A reply held FOR CLOCK must not be stored as shipped: a file that does
    not grow would never ship its lines (#7039 q3)."""
    client = app_client[0]
    root = _tree(tmp_path)
    state = tmp_path / "state.json"
    assert _run(app_client, root, state) == ship.EXIT_CLEAN          # trusted first ship
    capsys.readouterr()
    client.post("/capture/pause", json={"agent_id": "cc", "minutes": 5})
    f = root / "proj" / f"{SID}.jsonl"
    f.write_bytes(f.read_bytes() + b'{"type":"system","content":"grown",'
                  b'"timestamp":"2026-09-22T10:10:00.000Z"}\n')
    with patch.object(ship, "datetime", _SkewedDatetime):
        assert _run(app_client, root, state) == ship.EXIT_PARTIAL    # clock 10 min fast: held
    cap = capsys.readouterr()
    assert f"HELD-CLOCK {SID}" in cap.err and "CLOCK: 1 file(s)" in cap.err
    assert "held_clock=1" in cap.out
    saved = json.loads(state.read_text(encoding="utf-8"))["files"]
    assert saved[str(f)]["status"] == "archived", "the held upload was not stored as shipped"
    client.post("/capture/resume", json={"all": True})
    # clock fixed, file unchanged (same mtime and size): it is re-sent and lands
    assert _run(app_client, root, state) == ship.EXIT_CLEAN
    assert "replaced=1" in capsys.readouterr().out


def test_ship_other_holds_stay_as_before(app_client, tmp_path, capsys):
    """An unfinished last line is a hold that needs growth: stored as before."""
    root = tmp_path / "projects"
    (root / "proj").mkdir(parents=True)
    f = root / "proj" / f"{SID}.jsonl"
    f.write_bytes(specimen())
    state = tmp_path / "state.json"
    assert _run(app_client, root, state) == ship.EXIT_CLEAN
    f.write_bytes(f.read_bytes() + b'{"type":"user","unfinished')
    assert _run(app_client, root, state) == ship.EXIT_CLEAN
    assert "held_clock=0" in capsys.readouterr().out


def test_old_shipper_session_stays_untrusted_after_new_shipper(app_client, tmp_path):
    """A session an old (no client_now) shipper archived a line of stays
    untrusted after the new shipper re-ships it (server marker, 18b' F2), so
    its pointer stays text-free (#7142)."""
    client = app_client[0]
    root = _tree(tmp_path)
    f = root / "proj" / f"{SID}.jsonl"
    r = client.post("/transcripts", params={"agent_id": "cc", "host": "igor", "session_id": SID},
                    content=f.read_bytes())                           # old shipper: no clock
    assert r.status_code == 200
    f.write_bytes(f.read_bytes() + b'{"type":"system","content":"later"}\n')
    assert _run(app_client, root, tmp_path / "s.json", "--seat", "cc-cc3") == ship.EXIT_CLEAN
    m = client.get(f"/transcripts/{SID}", params={"agent_id": "cc"}).json()
    assert (m.get("manifest") or m).get("lines_clock_trusted") is False


# --- bookkeeping-only appends (snag transcript-ship-timeout-after-desktop-relaunch) ---
# A Claude Desktop relaunch appends one `cost-state` line to every session it
# holds; re-sending each whole file for that line ran past the 300 s cron cap.

COST = b'{"type":"cost-state","sessionId":"x","totalCostUSD":1.5}\n'
REAL = b'{"type":"system","content":"later"}\n'


def _shipped_one(app_client, tmp_path, data: bytes | None = None):
    """One session shipped clean; returns (root, file, state path, its record)."""
    root = tmp_path / "projects"
    (root / "proj").mkdir(parents=True)
    f = root / "proj" / f"{SID}.jsonl"
    f.write_bytes(specimen() if data is None else data)
    state = tmp_path / "state.json"
    assert _run(app_client, root, state) == ship.EXIT_CLEAN
    return root, f, state, json.loads(state.read_text(encoding="utf-8"))["files"][str(f)]


def _posts(app_client, root, state, *extra):
    seen: list = []
    rc = _run_spy(app_client, root, state, seen, *extra)
    return rc, len(seen)


def test_bookkeeping_only_append_is_skipped_and_state_kept(app_client, tmp_path, capsys):
    root, f, state, before = _shipped_one(app_client, tmp_path)
    capsys.readouterr()
    f.write_bytes(f.read_bytes() + COST + COST)
    assert _posts(app_client, root, state) == (ship.EXIT_CLEAN, 0)
    out = capsys.readouterr().out
    assert f"SKIP-BOOKKEEPING {SID}" in out and "cost-state" in out
    assert "skipped_bookkeeping=1" in out
    assert json.loads(state.read_text(encoding="utf-8"))["files"][str(f)] == before


def test_bookkeeping_plus_one_real_line_is_sent(app_client, tmp_path, capsys):
    root, f, state, _ = _shipped_one(app_client, tmp_path)
    f.write_bytes(f.read_bytes() + COST + REAL + COST)
    assert _posts(app_client, root, state) == (ship.EXIT_CLEAN, 1)
    assert "replaced=1" in capsys.readouterr().out


def test_real_line_after_an_earlier_skip_is_sent(app_client, tmp_path, capsys):
    root, f, state, _ = _shipped_one(app_client, tmp_path)
    f.write_bytes(f.read_bytes() + COST)
    assert _posts(app_client, root, state) == (ship.EXIT_CLEAN, 0)
    f.write_bytes(f.read_bytes() + REAL)
    assert _posts(app_client, root, state) == (ship.EXIT_CLEAN, 1)
    assert "replaced=1" in capsys.readouterr().out
    rec = json.loads(state.read_text(encoding="utf-8"))["files"][str(f)]
    assert rec["size"] == f.stat().st_size


@pytest.mark.parametrize("tail", [
    b'{"type":"cost-statement"}\n',                 # unknown type
    b'{"type":"last-prompt","lastPrompt":"x"}\n',   # untimed, but carries content
    b'{"kind":"cost-state"}\n',                     # no type key
    b'["cost-state"]\n',                            # not an object
    COST + b'{"type":"cost-state"',                 # torn last line
    COST + b'{"type":"cost-state"}',                # whole object, no newline
    COST + b'{"type":"cost-state"} ',               # the same, trailing space
    COST + b"\n",                                   # blank line
    b"[" * 100000 + b"]" * 100000 + b"\n",          # too deep to parse
], ids=["unknown", "content-untimed", "no-type", "not-object", "torn", "unterminated",
        "unterminated-space", "blank", "too-deep"])
def test_anything_but_whole_known_bookkeeping_lines_is_sent(app_client, tmp_path, tail):
    root, f, state, _ = _shipped_one(app_client, tmp_path)
    f.write_bytes(f.read_bytes() + tail)
    assert _posts(app_client, root, state)[1] == 1


def test_shrunk_or_rewritten_file_is_sent(app_client, tmp_path):
    root, f, state, _ = _shipped_one(app_client, tmp_path)
    data = f.read_bytes()
    f.write_bytes(data[: data.rfind(b"\n", 0, len(data) - 1) + 1])     # shrunk
    assert _posts(app_client, root, state)[1] == 1
    root2, f2, state2, _ = _shipped_one(app_client, tmp_path / "b")
    data = f2.read_bytes()
    f2.write_bytes(data.replace(b"Now ship it", b"Now ship IT") + COST)  # earlier bytes changed
    assert _posts(app_client, root2, state2)[1] == 1


def test_append_onto_an_unterminated_last_line_is_sent(app_client, tmp_path):
    # The last ship ended on a whole JSON line with no newline; the appended
    # object joins that line, so the earlier line changed: send.
    root, f, state, rec = _shipped_one(app_client, tmp_path, specimen().rstrip(b"\n"))
    assert rec["status"] == "archived"
    f.write_bytes(f.read_bytes() + COST)
    assert _posts(app_client, root, state)[1] == 1


def test_bookkeeping_after_a_conflict_is_sent(tmp_path):
    raw = specimen() + COST
    prev = {"size": len(specimen()), "status": "conflict",
            "sha256": __import__("hashlib").sha256(specimen()).hexdigest()}
    assert ship.bookkeeping_only_append(raw, prev) is None
    prev["status"] = "replaced"
    assert ship.bookkeeping_only_append(raw, prev)
    prev["size"] = str(prev["size"])          # a hand-edited / corrupt state record
    assert ship.bookkeeping_only_append(raw, prev) is None


def test_dry_run_prints_the_skip_and_its_reason(app_client, tmp_path, capsys):
    root, f, state, _ = _shipped_one(app_client, tmp_path)
    capsys.readouterr()
    f.write_bytes(f.read_bytes() + COST)
    assert _run(app_client, root, state, "--dry-run") == ship.EXIT_CLEAN
    out = capsys.readouterr().out
    assert f"SKIP-BOOKKEEPING {SID}: only 1 appended bookkeeping line(s) (cost-state)" in out
    assert "would_ship=0" in out and "skipped_bookkeeping=1" in out


# --- what a relaunch appends now (snag transcript-ship-timeout-after-desktop-relaunch) ---
# Seven line types. Three are free; atis-latch only with an empty atis;
# last-prompt, custom-title and agent-name carry text, so they pass only as
# repeats of a line of the same type, with the same text, in the shipped bytes
# (or with no text field at all).

def _line(**obj) -> bytes:
    return json.dumps(obj).encode() + b"\n"


def _prompt(text) -> bytes:
    return _line(type="last-prompt", lastPrompt=text, leafUuid="leaf-1", sessionId=SID)


def _title(text) -> bytes:
    return _line(type="custom-title", customTitle=text, sessionId=SID)


def _name(text) -> bytes:
    return _line(type="agent-name", agentName=text, sessionId=SID)


ATIS = _line(type="atis-latch", atis="", sessionId=SID)
FREE_LINES = {
    "cost-state": COST,
    "data-flow-records": _line(type="data-flow-records", v=1, snapshot=True, sessionId=SID,
                               records=[{"response_id": "r1", "listed": ["a"]}]),
    "api-request-route": _line(type="api-request-route", provider="p", credential="c",
                               sessionId=SID),
}
WORDS = "words typed by a user"
SHIPPED = (specimen() + _line(type="user", message={"role": "user", "content": WORDS})
           + _prompt("paint the fence green") + _title("fence plan")
           + _name("blue kite") + _prompt("then the gate"))


def _why(tail: bytes, head: bytes = SHIPPED) -> str | None:
    """The skip decision for `tail` appended after a good ship of `head`."""
    prev = {"size": len(head), "status": "archived",
            "sha256": __import__("hashlib").sha256(head).hexdigest()}
    return ship.bookkeeping_only_append(head + tail, prev)


def test_relaunch_tail_of_all_seven_types_is_skipped_and_state_kept(app_client, tmp_path, capsys):
    root, f, state, before = _shipped_one(app_client, tmp_path, SHIPPED)
    capsys.readouterr()
    f.write_bytes(SHIPPED + _prompt("then the gate") + _title("fence plan")
                  + _name("blue kite") + ATIS + b"".join(FREE_LINES.values()))
    assert _posts(app_client, root, state) == (ship.EXIT_CLEAN, 0)
    out = capsys.readouterr().out
    assert "only 7 appended bookkeeping line(s)" in out and "skipped_bookkeeping=1" in out
    for kind in (*FREE_LINES, "atis-latch", "last-prompt", "custom-title", "agent-name"):
        assert kind in out
    assert json.loads(state.read_text(encoding="utf-8"))["files"][str(f)] == before
    # nothing is lost by the skip: the next real line sends the whole file
    f.write_bytes(f.read_bytes() + REAL)
    assert _posts(app_client, root, state) == (ship.EXIT_CLEAN, 1)
    assert "replaced=1" in capsys.readouterr().out
    assert json.loads(state.read_text(encoding="utf-8"))["files"][str(f)]["size"] == f.stat().st_size


@pytest.mark.parametrize("tail", [
    *FREE_LINES.values(),
    ATIS,
    _prompt("then the gate"),
    _prompt("paint the fence green"),                          # not only the newest one
    _title("fence plan"),
    _name("blue kite"),
    b'{"lastPrompt":"then \\u0074he gate","type":"last-prompt"}\n',  # same value, other bytes
    _line(type="last-prompt", leafUuid="leaf-2", sessionId=SID),
    _line(type="custom-title", sessionId=SID),
    _line(type="agent-name", sessionId=SID),
], ids=[*FREE_LINES, "atis-empty", "prompt-repeat", "older-prompt-repeat", "title-repeat",
        "name-repeat", "repeat-spelled-otherwise", "prompt-no-text", "title-no-text",
        "name-no-text"])
def test_each_relaunch_line_alone_is_skipped(tail):
    assert _why(tail)
    assert _why(tail + REAL) is None and _why(REAL + tail) is None


@pytest.mark.parametrize("tail", [
    _prompt("never shipped"),
    _title("never shipped"),
    _name("never shipped"),
    _prompt("then the gate") + _prompt("never shipped"),
    _prompt("never shipped") + _prompt("then the gate"),
    _prompt("never shipped") * 2,                 # a repeat of the tail, not of the shipped bytes
    _title("fence plan") + _prompt("never shipped"),
], ids=["prompt", "title", "name", "after-a-repeat", "before-a-repeat", "twice", "other-type-repeats"])
def test_text_that_was_never_shipped_is_sent(tail):
    assert _why(tail) is None


@pytest.mark.parametrize("tail", [
    _prompt("then the"), _prompt("the gate"), _prompt("then the gate now"),
    _prompt("Then the gate"), _prompt("then the gate "), _prompt(" then the gate"), _prompt(""),
    _title("fence"), _title("fence plan 2"), _title(""),
    _name("blue"), _name("blue kite 2"), _name(""),
], ids=["start", "end", "longer", "case", "space", "leading-space", "empty",
        "title-part", "title-longer", "title-empty",
        "name-part", "name-longer", "name-empty"])
def test_a_part_match_is_not_a_repeat(tail):
    assert _why(tail) is None


@pytest.mark.parametrize("tail", [
    _prompt("fence plan"), _title("then the gate"), _name("fence plan"), _title("blue kite"),
], ids=["title-as-prompt", "prompt-as-title", "title-as-name", "name-as-title"])
def test_the_same_words_under_the_other_type_are_sent(tail):
    assert _why(tail) is None


@pytest.mark.parametrize("tail", [_prompt(WORDS), _title(WORDS), _name(WORDS)],
                         ids=["prompt", "title", "name"])
def test_the_same_words_in_a_user_line_are_no_repeat(tail):
    assert _why(tail) is None


def test_a_shipped_line_quoted_inside_another_line_is_no_repeat():
    quoted = _prompt("quoted words")
    head = specimen() + _line(type="user", message={"content": quoted.decode()},
                              toolUseResult=json.loads(quoted))
    assert _why(quoted, head) is None
    assert _why(quoted, head + quoted)


def test_an_empty_text_is_a_text_and_a_missing_one_is_not():
    no_text = _line(type="last-prompt", leafUuid="leaf-2", sessionId=SID)
    assert _why(_prompt(""), SHIPPED + no_text) is None
    assert _why(_prompt(""), SHIPPED + _prompt(""))


def test_the_lists_hold_these_types_and_no_other():
    # a new type goes on a list only after a look at what it carries
    assert ship.BOOKKEEPING_TYPES == {"cost-state", "data-flow-records", "api-request-route"}
    assert ship.REPEAT_FIELDS == {"last-prompt": "lastPrompt", "custom-title": "customTitle",
                                  "agent-name": "agentName"}


@pytest.mark.parametrize("value", [None, 1, True, ["then the gate"], {"a": 1}],
                         ids=["null", "number", "bool", "list", "object"])
def test_a_text_field_that_is_not_text_is_sent(value):
    # also when the shipped bytes hold the very same line
    assert _why(_prompt(value), SHIPPED + _prompt(value)) is None
    assert _why(_title(value), SHIPPED + _title(value)) is None
    assert _why(_name(value), SHIPPED + _name(value)) is None
    # and such a shipped line does not get in the way of a real repeat
    assert _why(_prompt("then the gate"), SHIPPED + _prompt(value))


@pytest.mark.parametrize("tail", [
    _line(type="atis-latch", atis="x", sessionId=SID),
    _line(type="atis-latch", atis=" ", sessionId=SID),
    _line(type="atis-latch", atis=None, sessionId=SID),
    _line(type="atis-latch", atis=0, sessionId=SID),
    _line(type="atis-latch", atis=[], sessionId=SID),
    _line(type="atis-latch", sessionId=SID),
], ids=["text", "space", "null", "zero", "list", "missing"])
def test_atis_latch_with_anything_but_an_empty_string_is_sent(tail):
    assert _why(tail) is None
    assert _why(tail, SHIPPED + tail) is None, "atis-latch is never a repeat"


@pytest.mark.parametrize("kind", [
    "queue-operation", "ai-title", "mode", "session-owner", "user", "Cost-State", "", None,
    1, ["cost-state"], {"cost-state": 1},
], ids=["queue-operation", "ai-title", "mode", "session-owner", "user", "case", "empty", "null",
        "number", "list", "object"])
def test_a_type_not_on_the_list_is_sent_even_when_shipped_before(kind):
    line = _line(type=kind, content="typed", sessionId=SID)
    assert _why(line, SHIPPED + line) is None
    assert _why(COST + line) is None


def test_unparseable_shipped_lines_do_not_stop_the_search():
    bad = (b"last-prompt not json\n\n" + b'["last-prompt"]\n'
           + b'{"type":"last-prompt","lastPrompt":"\xff"}\n'
           + b'{"type":"last-prompt","x":' + b"[" * 100000 + b"]" * 100000 + b"}\n"
           + b'{"type":["last-prompt"],"lastPrompt":"never shipped"}\n')
    head = bad + SHIPPED + bad
    assert _why(_prompt("then the gate"), head)
    assert _why(_prompt("never shipped"), head) is None


def test_a_repeat_after_changed_shipped_bytes_is_sent():
    prev = {"size": len(SHIPPED), "status": "archived",
            "sha256": __import__("hashlib").sha256(SHIPPED).hexdigest()}
    tail = _prompt("then the gate")
    assert ship.bookkeeping_only_append(SHIPPED + tail, prev)
    changed = SHIPPED.replace(b"green", b"white")
    assert len(changed) == len(SHIPPED) and changed != SHIPPED
    assert ship.bookkeeping_only_append(changed + tail, prev) is None


def test_shipped_lines_are_parsed_only_when_a_repeat_needs_them():
    head = SHIPPED + _prompt("a sentinel")
    no_text = _line(type="last-prompt", leafUuid="leaf-2") + ATIS + b"".join(FREE_LINES.values())
    parsed: list = []
    real = json.loads

    def loads(s, *a, **kw):
        parsed.append(s)
        return real(s, *a, **kw)
    with patch.object(ship.json, "loads", loads):
        assert _why(no_text, head)
        assert _why(_prompt("a sentinel") + REAL, head) is None     # sent anyway: no search
        assert not any(b"user" in s or b"paint" in s for s in parsed)
        assert _why(_prompt("a sentinel"), head)
        assert any(b"paint" in s for s in parsed), "the spy does see the shipped part"


# --- quick fail on a dead link (snag transcript-ship-timeout-after-desktop-relaunch) ---
# One transport error (timeouts included) ends the run: the next file would
# only hang on the same dead link while the cron cap runs out with no summary.

FOUR = [f"{i:08d}-0000-4000-8000-000000000000" for i in range(1, 5)]


def _four(tmp_path) -> Path:
    root = tmp_path / "projects"
    (root / "proj").mkdir(parents=True)
    for sid in FOUR:
        (root / "proj" / f"{sid}.jsonl").write_bytes(specimen(sid))
    return root


class _Failing(_Shared):
    """Posts through to the real app, except the Nth one, which `fail` decides."""

    def __init__(self, client, seen, nth, fail):
        super().__init__(client)
        real = client.post

        def post(url, **kw):
            seen.append((kw.get("params") or {}).get("session_id"))
            if len(seen) == nth:
                return fail()
            return real(url, **kw)
        self.post = post


def _run_failing(app_client, root, state, nth, fail, *extra):
    client, _ = app_client
    seen: list = []
    with patch.object(ship.httpx, "Client",
                      lambda base_url, timeout: _Failing(client, seen, nth, fail)):
        rc = ship.main(["--root", str(root), "--agent", "cc", "--host", "igor",
                        "--server", "http://testserver", "--state", str(state), *extra])
    return rc, seen


def _raise(exc):
    def fail():
        raise exc
    return fail


@pytest.mark.parametrize("exc", [
    ship.httpx.ConnectError("link down"),
    ship.httpx.ReadTimeout("no answer"),
], ids=["connect-error", "read-timeout"])
def test_transport_error_stops_the_run(app_client, tmp_path, capsys, exc):
    root = _four(tmp_path)
    state = tmp_path / "state.json"
    rc, seen = _run_failing(app_client, root, state, 2, _raise(exc))
    assert seen == FOUR[:2], "no request after the transport error"
    assert rc == ship.EXIT_PARTIAL                    # file 1 shipped: partial, not down
    cap = capsys.readouterr()
    assert f"STOP {FOUR[1]}: transport error, 2 candidate(s) left for the next run" in cap.err
    assert "archived=1" in cap.out and "failed=1" in cap.out and "candidates=4" in cap.out
    saved = json.loads(state.read_text(encoding="utf-8"))["files"]
    assert {Path(p).stem for p in saved} == {FOUR[0]}, "unsent files stay out of state"


def test_transport_error_on_the_first_file_is_down(app_client, tmp_path, capsys):
    rc, seen = _run_failing(app_client, _four(tmp_path), tmp_path / "s.json", 1,
                            _raise(ship.httpx.ReadTimeout("no answer")))
    assert seen == FOUR[:1] and rc == ship.EXIT_DOWN
    assert "summary: " in capsys.readouterr().out


def test_http_500_does_not_stop_the_run(app_client, tmp_path, capsys):
    rc, seen = _run_failing(app_client, _four(tmp_path), tmp_path / "s.json", 2,
                            lambda: ship.httpx.Response(500, text="boom"))
    assert seen == FOUR and rc == ship.EXIT_PARTIAL
    out = capsys.readouterr().out
    assert "archived=3" in out and "failed=1" in out


def _built_timeout(app_client, tmp_path, *extra):
    client, _ = app_client
    got = {}

    def build(base_url, timeout):
        got["t"] = timeout
        return _Shared(client)
    with patch.object(ship.httpx, "Client", build):
        ship.main(["--root", str(_four(tmp_path)), "--agent", "cc", "--host", "igor",
                   "--server", "http://testserver", "--state", str(tmp_path / "s.json"),
                   *extra])
    return got["t"]


def test_client_timeout_is_split(app_client, tmp_path):
    t = _built_timeout(app_client, tmp_path)
    assert isinstance(t, ship.httpx.Timeout)
    assert (t.connect, t.read, t.write, t.pool) == (10, 120, 30, 10)
    t = _built_timeout(app_client, tmp_path / "b", "--timeout", "77", "--connect-timeout", "4")
    assert (t.connect, t.read) == (4, 77)
