"""迁移：建新库、重复打开、补建缺表、逐级升级、失败的那一步回滚、拒绝降级与误指行情库。

第 3 版要搬数据，单独在 `test_fills_v3.py`。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import Connection

from chain import domain as d
from chain.errors import StorageError
from chain.storage import open_store
from chain.storage.engine import open_db
from chain.storage.migrate import MIGRATIONS, SCHEMA_VERSION, Migration, migrate
from chain.testing import NOW_MS, make_address_row
from contract.samples import build_chain_sentinel_events


def _url(path: Path) -> str:
    return f"sqlite:///{path}"


def _version(path: Path) -> int:
    with closing(sqlite3.connect(path)) as raw, raw:
        return int(raw.execute("PRAGMA user_version").fetchone()[0])


def _tables(path: Path) -> set[str]:
    with closing(sqlite3.connect(path)) as raw, raw:
        rows = raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {row[0] for row in rows}


def test_new_database_gets_the_current_version(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "chain.db"
    open_store(_url(path)).close()
    assert _version(path) == SCHEMA_VERSION
    assert [step.version for step in MIGRATIONS] == list(range(1, SCHEMA_VERSION + 1))


def test_reopening_keeps_every_row_and_writes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "chain.db"
    first = open_store(_url(path))
    first.upsert_addresses([make_address_row(1)])
    first.close()
    before = path.read_bytes()
    second = open_store(_url(path))
    assert second.addresses() == (make_address_row(1),)
    second.close()
    assert path.read_bytes() == before, "版本已是最新时打开库不该写任何东西"


def test_missing_tables_are_rebuilt(tmp_path: Path) -> None:
    path = tmp_path / "chain.db"
    open_store(_url(path)).close()
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute("DROP TABLE kv_meta")
    store = open_store(_url(path))
    store.set_meta("k", "v")
    assert store.get_meta("k") == "v"
    store.close()


OUTCOME_TABLES = {
    "sentinel_outcome_events", "sentinel_outcomes", "sentinel_outcome_giveups",
    "outcome_baseline_labels",
}  # fmt: skip


def test_version_1_database_gains_the_outcome_tables_and_keeps_its_rows(tmp_path: Path) -> None:
    """P3 的旧库：只有版本 1 的表；升级只加表，原有的行一个字节不改。"""
    path = tmp_path / "chain.db"
    first = open_store(_url(path))
    first.insert_sentinel_events(build_chain_sentinel_events())
    kept = first.sentinel_events(0, 2**62)
    first.close()
    with closing(sqlite3.connect(path)) as raw, raw:
        for table in OUTCOME_TABLES:
            raw.execute(f"DROP TABLE {table}")
        raw.execute("PRAGMA user_version = 1")
    db = open_db(_url(path))
    assert migrate(db) == 1
    db.dispose()
    assert _version(path) == SCHEMA_VERSION == 3
    assert _tables(path) >= OUTCOME_TABLES
    store = open_store(_url(path))
    assert store.sentinel_events(0, 2**62) == kept
    assert store.outcome_giveups() == ()
    store.close()


def _add_note(conn: Connection) -> None:
    conn.exec_driver_sql("ALTER TABLE kv_meta ADD COLUMN note VARCHAR")


def _boom(conn: Connection) -> None:
    _add_note(conn)
    raise RuntimeError("迁移到一半进程被打断")


def test_future_steps_apply_once_in_order(tmp_path: Path) -> None:
    path = tmp_path / "chain.db"
    store = open_store(_url(path))
    store.set_meta("k", "v")
    store.close()
    steps = (*MIGRATIONS, Migration(SCHEMA_VERSION + 1, "note", _add_note))
    db = open_db(_url(path))
    assert migrate(db, steps) == SCHEMA_VERSION
    assert migrate(db, steps) == SCHEMA_VERSION + 1, "第二次已是最新，不再执行"
    db.dispose()
    assert _version(path) == SCHEMA_VERSION + 1
    with closing(sqlite3.connect(path)) as raw, raw:
        assert raw.execute("SELECT * FROM kv_meta").fetchall() == [("k", "v", None)]


def test_a_step_another_process_already_did_is_skipped(tmp_path: Path) -> None:
    """看过版本、还没轮到自己时，别的进程把库升到了更新的版本：不能再做一遍，更不能把版本号改小。"""
    path = tmp_path / "chain.db"
    with closing(sqlite3.connect(path)) as raw:
        raw.execute("PRAGMA user_version = 0")
    db = open_db(_url(path))

    def overtaken(_conn: Connection) -> None:
        raise AssertionError("这一步已经有人做过了")

    write = db.write

    def racing[T](op: str, fn: Callable[[Connection], T]) -> T:
        if op == "migrate_1":
            open_store(_url(path)).close()
        return write(op, fn)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(db, "write", racing)
        steps = (Migration(1, "a", overtaken), Migration(2, "b", overtaken), MIGRATIONS[-1])
        assert migrate(db, steps) == 0
    db.dispose()
    assert _version(path) == SCHEMA_VERSION


def test_a_failing_step_leaves_nothing_behind(tmp_path: Path) -> None:
    path = tmp_path / "chain.db"
    open_store(_url(path)).close()
    db = open_db(_url(path))
    steps = (
        *MIGRATIONS,
        Migration(SCHEMA_VERSION + 1, "fine", lambda _conn: None),
        Migration(SCHEMA_VERSION + 2, "boom", _boom),
    )
    with pytest.raises(RuntimeError):
        migrate(db, steps)
    assert _version(path) == SCHEMA_VERSION + 1, "一步一个事务：前面做完的留下，下次从断处接着做"
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    db.dispose()
    with closing(sqlite3.connect(path)) as raw, raw:
        columns = [row[1] for row in raw.execute("PRAGMA table_info(kv_meta)")]
    assert columns == ["key", "value"], "加了一半的列必须跟着回滚"
    open_store(_url(path)).close()


def test_newer_database_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "chain.db"
    open_store(_url(path)).close()
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    with pytest.raises(StorageError, match="拒绝降级"):
        open_store(_url(path))


def test_pointing_at_the_market_database_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "market.db"
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute("CREATE TABLE bars_1m (open_ms INTEGER PRIMARY KEY)")
    with pytest.raises(StorageError, match="行情库"):
        open_store(_url(path))
    assert _tables(path) == {"bars_1m"}


def test_concurrent_first_open_is_safe(tmp_path: Path) -> None:
    """服务刚起时手工又跑了一个命令行：两边同时建库，谁也不许报错或丢表。"""
    path = tmp_path / "chain.db"

    def open_and_write(index: int) -> int:
        store = open_store(_url(path))
        try:
            return store.insert_metric_points([d.MetricPoint("m", "BTC", NOW_MS + index, 1.0, "v")])
        finally:
            store.close()

    with ThreadPoolExecutor(8) as pool:
        assert list(pool.map(open_and_write, range(8))) == [1] * 8
    store = open_store(_url(path))
    assert len(store.metric_points("m", "BTC", 0, 2**62)) == 8
    store.close()
