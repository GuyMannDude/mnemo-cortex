"""VecStore.__init__ that fails after the connection opened closes it
(snag-mnemo-vecstore-init-leaks-connection).

A half-built VecStore is never returned, so nothing calls close(): its sqlite
connection lived until garbage collection. On Windows an open connection
keeps the index file open, so the tenant dir could not be renamed or removed
after a failed open (a damaged or locked index on TenantManager.get()).

Each step that can fail after sqlite3.connect is forced to raise. The test
keeps its own reference to the connection, as a lingering frame or traceback
would, so only an explicit close in __init__ releases it.
"""
from __future__ import annotations

import os
import sqlite3

import pytest

from agentb import vec as vec_mod
from agentb.vec import VecStore


def _boom(*_a, **_k):
    raise RuntimeError("forced failure after _connect")


@pytest.fixture
def opened(monkeypatch):
    """Every connection opened on a vec_index.sqlite, kept alive here. The
    patch is on the global sqlite3 module, so other files are ignored."""
    seen: list[sqlite3.Connection] = []
    real = vec_mod.sqlite3.connect

    def recording_connect(*a, **k):
        conn = real(*a, **k)
        if a and os.path.basename(str(a[0])) == "vec_index.sqlite":
            seen.append(conn)
        return conn

    monkeypatch.setattr(vec_mod.sqlite3, "connect", recording_connect)
    return seen


def _is_closed(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


@pytest.mark.parametrize("step", ["sqlite_vec.load", "_ensure_schema", "_ensure_unit_norm"])
def test_a_failed_init_closes_its_connection_and_frees_the_file(tmp_path, monkeypatch, opened, step):
    db = tmp_path / "tenant" / "vec_index.sqlite"
    if step == "sqlite_vec.load":
        monkeypatch.setattr(vec_mod.sqlite_vec, "load", _boom)
    else:
        monkeypatch.setattr(VecStore, step, _boom)

    with pytest.raises(RuntimeError, match="forced failure"):
        VecStore(db)

    assert len(opened) == 1, "one connection opened before the failure"
    # Windows refuses to rename a file another handle holds open (WinError 32).
    assert db.exists()
    os.replace(db, db.with_name("moved.sqlite"))
    os.replace(tmp_path / "tenant", tmp_path / "tenant-moved")
    # Any OS: the connection itself is closed, not left to garbage collection.
    assert _is_closed(opened[0]), f"connection left open after {step} raised"


def test_control_a_good_init_keeps_its_connection_open(tmp_path, opened):
    """The fix closes only on failure: a store that opened is usable."""
    store = VecStore(tmp_path / "vec_index.sqlite")
    try:
        assert len(opened) == 1 and not _is_closed(opened[0])
    finally:
        store.close()
    assert _is_closed(opened[0])
