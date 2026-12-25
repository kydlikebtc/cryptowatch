"""把删掉的空间还给系统：该做才做、做不成只告警并留着标记、独占不会误伤别人。"""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from chain.storage import compact, open_store, open_store_for_reading
from chain.storage.db import Db
from chain.storage.engine import open_db

from .legacy import url

BLOB = "x" * 900


@pytest.fixture
def path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """一个删掉过不少数据、标记还在的库；空出来多少都值得收回。"""
    monkeypatch.setattr(compact, "_WORTH_BYTES", 1)
    path = tmp_path / "it's" / "chain.db"
    store = open_store(url(path))
    for i in range(400):
        store.set_meta(f"k{i}", BLOB)
    store.close()
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute("DELETE FROM kv_meta WHERE key LIKE 'k%'")
    _mark(path)
    return path


def _mark(path: Path) -> None:
    db = open_db(url(path))
    db.write("mark", compact.request_reclaim)
    db.dispose()


def _reclaim(path: Path) -> tuple[bool, bool]:
    """（文件有没有变小，标记还在不在）。"""
    db = open_db(url(path))
    done = compact.reclaim_space(db)
    due = db.read("due", compact.reclaim_is_due)
    db.dispose()
    return done, due


def test_opening_for_writing_shrinks_the_file_once(path: Path) -> None:
    before = path.stat().st_size
    open_store_for_reading(url(path)).close()
    assert path.stat().st_size == before, "只查不写的命令不动它"
    open_store(url(path)).close()
    after = path.stat().st_size
    assert after < before / 2
    assert _reclaim(path) == (False, False)
    assert path.stat().st_size == after
    with closing(sqlite3.connect(path)) as raw:
        assert raw.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert raw.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert [p.name for p in path.parent.iterdir()] == ["chain.db"], "临时文件要清干净"


def test_a_little_free_space_is_not_worth_rewriting(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(compact, "_WORTH_BYTES", 2**40)
    assert _reclaim(path) == (False, False)


def test_not_enough_disk_is_postponed(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = open_db(url(path))
    used, idle = db.read("space", compact.used_bytes)
    db.dispose()
    assert idle > used
    need = used * compact.VACUUM_FACTOR + compact.MARGIN_BYTES
    free = SimpleNamespace(free=need - 1)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: free)
    assert _reclaim(path) == (False, True)
    free.free = need
    assert _reclaim(path) == (True, False)


def test_an_open_connection_postpones_it(path: Path) -> None:
    with closing(sqlite3.connect(path)) as other:
        other.execute("SELECT * FROM kv_meta").fetchall()
        assert _reclaim(path) == (False, True)
        other.execute("DELETE FROM kv_meta WHERE key = 'nothing'")
        other.commit()
    assert _reclaim(path) == (True, False)


def test_a_failed_vacuum_does_not_stop_the_service(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(raw: sqlite3.Connection, _scratch: Path) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as patched:
        patched.setattr(compact, "_vacuum", full)
        store = open_store(url(path))
    store.set_meta("alive", "1")
    assert store.get_meta("alive") == "1"
    store.close()
    assert _reclaim(path) == (True, False)


def test_scratch_files_go_next_to_the_database(path: Path) -> None:
    """余量按库所在的盘查；默认的临时目录在容器里是内存。用完要还原，不影响进程里别的库。"""
    statements: list[str] = []
    with compact.exclusive(path) as raw:
        raw.set_trace_callback(statements.append)
        compact._vacuum(raw, path.parent)
    quoted = str(path.parent).replace("'", "''")
    assert statements[0] == f"PRAGMA temp_store_directory = '{quoted}'"
    assert statements[-1] == "PRAGMA temp_store_directory = ''"


def test_memory_database_just_clears_the_mark() -> None:
    db: Db = open_db("sqlite://")
    db.write("tables", lambda conn: conn.exec_driver_sql("CREATE TABLE kv_meta (key, value)"))
    db.write("mark", compact.request_reclaim)
    assert (db.path, compact.reclaim_space(db)) == (None, False)
    assert not db.read("due", compact.reclaim_is_due)
    db.dispose()


def test_exclusive_lets_go_when_done(path: Path) -> None:
    def blocked() -> Any:
        with closing(sqlite3.connect(path, timeout=0)) as other:
            return other.execute("SELECT count(*) FROM kv_meta").fetchone()

    with compact.exclusive(path), pytest.raises(sqlite3.OperationalError) as caught:
        blocked()
    assert compact.is_busy(caught.value)
    assert not compact.is_busy(sqlite3.OperationalError("别的错误"))
    assert blocked() is not None
