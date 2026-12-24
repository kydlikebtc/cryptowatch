"""迁移的安全性：中途失败整体回滚、两个进程同时打开、别的后端，以及「只许加东西」的守护。"""

from __future__ import annotations

import re
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, create_engine, event
from sqlalchemy.exc import OperationalError

from relay import db as db_module
from relay.db import Database, DatabaseError
from relay.migrate import MIGRATIONS, SCHEMA_VERSION, Migration, add_columns, migrate

from .old_relay_db import (
    OLD_ADMIN_SCHEMA,
    OLD_ROWS,
    assert_not_in_use,
    fill_old_database,
    rows_of,
    run_script,
    schema_of,
    url_of,
    version_of,
)


@pytest.fixture
def old(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "relay.db"
    fill_old_database(path)
    yield path
    path.chmod(0o644)
    assert_not_in_use(path)


# ---------------------------------------------------------------- 失败与并发


def _boom(conn: Connection) -> None:
    add_columns(conn, "sessions", {"half": "VARCHAR(8)"})
    conn.exec_driver_sql("CREATE TABLE half_done (x INTEGER)")
    raise RuntimeError("迁移到一半进程被打断")


def _rejected_by_sqlite(conn: Connection) -> None:
    add_columns(conn, "sessions", {"half": "VARCHAR(8)"})
    add_columns(conn, "sessions", {"required": "INTEGER NOT NULL"})  # 有行时加不上


@pytest.mark.parametrize(
    ("step", "error"), [(_boom, RuntimeError), (_rejected_by_sqlite, OperationalError)]
)
def test_a_failing_step_rolls_everything_back(old: Path, step: Any, error: type[Exception]) -> None:
    before = schema_of(old)
    engine = create_engine(url_of(old))
    with pytest.raises(error):
        migrate(engine, (*MIGRATIONS, Migration(SCHEMA_VERSION + 1, "boom", step)))
    engine.dispose()
    assert version_of(old) == 0, "前面已成功的步骤也要一起回滚"
    assert schema_of(old) == before
    assert rows_of(old) == OLD_ROWS
    Database(url_of(old)).close()
    assert version_of(old) == SCHEMA_VERSION


def test_repeating_the_steps_changes_nothing(old: Path) -> None:
    Database(url_of(old)).close()
    before = schema_of(old)
    run_script(old, "PRAGMA user_version = 0")
    Database(url_of(old)).close()
    assert schema_of(old) == before
    assert rows_of(old) == OLD_ROWS


_OPENER = """
import sys, time
from pathlib import Path
from relay.db import Database
from relay.models import LoginResult
url, gate, ready = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
ready.touch()
while not gate.exists():
    time.sleep(0.0005)
db = Database(url)
with db.write() as repo:
    repo.add_audit(code_id=None, ip=ready.name, user_agent="", result=LoginResult.EXPIRED, now_ms=1)
db.close()
"""


def open_together(path: Path, count: int) -> None:
    """`count` 个进程等同一个信号，同时打开这个库并各写一行。"""
    gate = path.with_name("gate")
    ready = [path.with_name(f"p{n}") for n in range(count)]
    procs = [
        subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", _OPENER, url_of(path), str(gate), str(flag)],
            stderr=subprocess.PIPE,
            text=True,
        )
        for flag in ready
    ]
    try:
        deadline = time.monotonic() + 30
        while not all(flag.exists() for flag in ready):
            assert time.monotonic() < deadline, "子进程没有起来"
            time.sleep(0.01)
        gate.touch()
        results = [(proc.communicate(timeout=30)[1], proc.returncode) for proc in procs]
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
    assert [code for _err, code in results] == [0] * count, results


@pytest.mark.parametrize("existing", [True, False], ids=["old", "empty"])
def test_two_processes_opening_at_once(old: Path, tmp_path: Path, existing: bool) -> None:
    """服务刚起时手工又跑了一条命令：谁也不许报错，已有的行和各自写的行都在。"""
    path = old if existing else tmp_path / "empty.db"
    open_together(path, 2)
    assert version_of(path) == SCHEMA_VERSION
    with closing(sqlite3.connect(path)) as raw:
        written = raw.execute("SELECT ip FROM login_audit WHERE at = 1 ORDER BY ip").fetchall()
        total = raw.execute("SELECT count(*) FROM login_audit").fetchone()[0]
    assert written == [("p0",), ("p1",)]
    assert total == 2 + (len(OLD_ROWS["login_audit"]) if existing else 0)


def test_a_newer_program_winning_the_race_is_not_stamped_back(
    old: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """排队等写锁时库被更新的版本升级过：拿到锁后要重新看版本，不许把版本号改小。"""
    newer = SCHEMA_VERSION + 1

    def overtaken(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if statement == "BEGIN IMMEDIATE":
            run_script(old, f"PRAGMA user_version = {newer}")

    engine = create_engine(url_of(old))
    event.listen(engine, "before_cursor_execute", overtaken)
    before = schema_of(old)
    assert migrate(engine) == newer
    engine.dispose()
    assert (version_of(old), schema_of(old)) == (newer, before)
    assert [r.getMessage() for r in caplog.records] == ["relay_db_schema_too_new"]


def test_switching_to_wal_waits_for_a_short_lock(old: Path) -> None:
    """SQLite 切日志模式时可能不等锁就报忙（这里把等锁时间设为 0 来稳定重现），要自己重试。"""
    with (
        closing(sqlite3.connect(old, isolation_level=None, check_same_thread=False)) as other,
        closing(sqlite3.connect(old, timeout=0)) as conn,
    ):
        other.execute("BEGIN IMMEDIATE")
        release = threading.Timer(0.2, other.execute, ("ROLLBACK",))
        release.start()
        db_module._sqlite_wal(conn, None)
        release.join()
        assert conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)


def test_an_old_database_locked_for_too_long_fails_unchanged(
    old: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """切日志模式遇到占用会重试，但有时限；失败后库还是原来的旧库。"""
    monkeypatch.setattr(db_module, "_SQLITE_BUSY_TIMEOUT_MS", 50)
    before = old.read_bytes()
    with closing(sqlite3.connect(old, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        with pytest.raises(DatabaseError, match="初始化失败"):
            Database(url_of(old))
        assert time.monotonic() - started < 2
    assert old.read_bytes() == before


# ---------------------------------------------------------------- 管理后台的表与别的后端


def test_steps_may_touch_admin_tables_and_skip_absent_ones(old: Path) -> None:
    def add_note(conn: Connection) -> None:
        add_columns(conn, "admin_audit", {"note": "VARCHAR(20)"})

    steps = (*MIGRATIONS, Migration(SCHEMA_VERSION + 1, "admin_note", add_note))
    enabled = old.with_name("enabled.db")
    enabled.write_bytes(old.read_bytes())
    run_script(enabled, OLD_ADMIN_SCHEMA)
    for path in (old, enabled):
        engine = create_engine(url_of(path))
        assert migrate(engine, steps) == 0
        assert migrate(engine, steps) == SCHEMA_VERSION + 1
        engine.dispose()
    assert "admin_audit" not in schema_of(old), "没启用后台的库不该冒出后台的表"
    with closing(sqlite3.connect(enabled)) as raw:
        assert raw.execute("SELECT target, note FROM admin_audit").fetchall() == [("-", None)]


def test_other_back_ends_only_get_missing_tables(
    old: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_script(old, "DROP TABLE sessions")
    engine = create_engine(url_of(old))
    monkeypatch.setattr(engine.dialect, "name", "other")
    migrate(engine)
    engine.dispose()
    assert version_of(old) == 0
    with closing(sqlite3.connect(old)) as raw:
        assert raw.execute("SELECT count(*) FROM sessions").fetchone() == (0,)
        assert len(raw.execute("PRAGMA table_info(login_audit)").fetchall()) == 6


# ---------------------------------------------------------------- 守护：只许加东西

_ADDITIVE = re.compile(r"CREATE TABLE \w+ |CREATE INDEX |ALTER TABLE \w+ ADD COLUMN ")
_HARMLESS = re.compile(r"SELECT |PRAGMA |BEGIN IMMEDIATE$")


def _forbidden(statements: list[str]) -> list[str]:
    """迁移里不许出现的语句：改行、删行、删表删列、改名，以及加必填却没有默认值的列。"""
    found = []
    for statement in (" ".join(raw.split()) for raw in statements):
        required = " ADD COLUMN " in statement and "NOT NULL" in statement
        additive = _ADDITIVE.match(statement) and not (required and "DEFAULT" not in statement)
        if not additive and not _HARMLESS.match(statement):
            found.append(statement)
    return found


def test_migrations_only_ever_add(old: Path) -> None:
    run_script(old, OLD_ADMIN_SCHEMA)
    statements: list[str] = []
    engine = create_engine(url_of(old))
    event.listen(
        engine, "before_cursor_execute", lambda _c, _cur, sql, *_rest: statements.append(sql)
    )
    before = schema_of(old)
    migrate(engine)
    engine.dispose()
    assert any("ADD COLUMN" in statement for statement in statements), "没有录到迁移的语句"
    assert _forbidden(statements) == []
    after = schema_of(old)
    for table, shape in before.items():
        if table == "objects":
            continue
        old_columns, new_columns = shape[0], after[table][0]  # type: ignore[index]
        assert new_columns[: len(old_columns)] == old_columns, "已有的列原样在前，新列只加在后面"


@pytest.mark.parametrize(
    "statement",
    [
        "DROP TABLE sessions",
        "ALTER TABLE login_audit DROP COLUMN ip",
        "ALTER TABLE login_audit RENAME COLUMN ip TO addr",
        "ALTER TABLE login_audit ADD COLUMN x INTEGER NOT NULL",
        "UPDATE login_audit SET ip = ''",
        "DELETE FROM login_audit",
        "INSERT INTO sessions SELECT * FROM sessions",
        "CREATE UNIQUE INDEX u ON login_audit (ip)",
    ],
)
def test_the_guard_recognises_destructive_steps(statement: str) -> None:
    assert _forbidden([statement]) == [statement]


def test_the_guard_accepts_additive_steps() -> None:
    allowed = [
        "\nCREATE TABLE t (\n\tx INTEGER\n)",
        "CREATE INDEX i ON t (x)",
        "ALTER TABLE t ADD COLUMN y INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE t ADD COLUMN z INTEGER",
    ]
    assert _forbidden(allowed) == []
