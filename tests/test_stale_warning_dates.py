"""A stored created_at that has no date must not stop a recall.

created_at comes from the /writeback timestamp, with no lower bound, so a time
that falls in year 0 once it is in UTC is stored. The warning is still given:
the record is past its threshold, only the date is not known.
"""
from __future__ import annotations

import time
from datetime import datetime

import pytest

from agentb.provenance import compute_stale_warning
from tests.test_transcripts import _NoFromTimestamp, client, make_client, no_fromtimestamp  # noqa: F401


def _epoch(ts: str) -> float:
    return datetime.fromisoformat(ts).timestamp()


YEAR_0 = _epoch("0001-01-01T00:00:00+14:00")


def _check(warning, created_at, date):
    days = (time.time() - created_at) / 86400.0
    assert warning.pop("age_days") == pytest.approx(days, abs=0.2)
    assert warning == {
        "category": "topology", "threshold_days": 30, "severity": "stale",
        "message": f"TOPOLOGY fact from {date} ({int(days)} days old). "
                   "Verify with a tool call before acting."}


@pytest.mark.parametrize("created_at, date", [
    pytest.param(YEAR_0, "an unknown date", id="year 0"),
    pytest.param(-1e300, "an unknown date", id="far below"),
    pytest.param(_epoch("0060-07-04T12:00:00+00:00"), "0060-07-04", id="year 60"),
    pytest.param(_epoch("1965-01-01T00:00:00+00:00"), "1965-01-01", id="before 1970"),
    pytest.param(_epoch("2020-02-29T23:59:59+00:00"), "2020-02-29", id="plain")])
def test_old_record_keeps_its_warning(created_at, date):
    _check(compute_stale_warning("topology", created_at), created_at, date)


@pytest.mark.parametrize("ts", [
    pytest.param("0060-07-04T12:00:00+00:00", id="year 60"),
    pytest.param("1965-01-01T00:00:00+00:00", id="before 1970")])
def test_old_record_keeps_its_warning_without_fromtimestamp(no_fromtimestamp, ts):  # noqa: F811
    _check(compute_stale_warning("topology", _epoch(ts)), _epoch(ts), ts[:10])


@pytest.mark.parametrize("created_at", [
    pytest.param(float("nan"), id="nan"), pytest.param(float("inf"), id="inf"),
    pytest.param(float("-inf"), id="minus inf"), pytest.param("soon", id="text"),
    pytest.param([1], id="list"), pytest.param(10 ** 400, id="too big for a float")])
def test_created_at_that_is_no_time_gives_no_warning(created_at):
    assert compute_stale_warning("topology", created_at) is None


def test_recall_answers_when_a_memory_is_dated_year_0(client):  # noqa: F811
    r = client.post("/writeback", json={
        "session_id": "s1", "agent_id": "cc", "category": "topology", "source": "user",
        "summary": "the server listens on port 50001", "timestamp": "0001-01-01T00:00:00+14:00"})
    assert r.status_code == 200, r.text
    r = client.post("/context", json={"agent_id": "cc", "prompt": "where does the server listen"})
    assert r.status_code == 200, r.text
    [chunk] = [c for c in r.json()["chunks"] if "50001" in c["content"]]
    _check(chunk["stale_warning"], YEAR_0, "an unknown date")
