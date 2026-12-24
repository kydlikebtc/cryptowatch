"""common.dbaccess：真写一次再回滚；锁被占着不算写不进；不留痕迹；日志里说清楚文件是谁的。

恢复备份之后库文件属主成了 root，是真实发生过的故障：建表时表都在、只读不写，初始化照样成功，
之后每次写都失败。测试里用去掉写权限来模拟（改属主要 root）。
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import Connection, Engine, create_engine, event
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.pool import StaticPool

from common.dbaccess import (
    ACCESS_HINT,
    access_context,
    access_note,
    is_access_denied,
    probe_write,
)

needs_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制，测不出来")


def _engine(path: Path, *, timeout_s: float = 0.05) -> Engine:
    return create_engine(f"sqlite:///{path}", connect_args={"timeout": timeout_s})


def _failure(path: Path) -> SQLAlchemyError:
    engine = _engine(path)
    try:
        with pytest.raises(SQLAlchemyError) as info:
            probe_write(engine)
    finally:
        engine.dispose()
    return info.value


def _create(path: Path, journal_mode: str) -> Path:
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(f"PRAGMA journal_mode={journal_mode}")
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.commit()
    return path


@pytest.fixture
def path(tmp_path: Path) -> Path:
    """一个已经正常关掉的 WAL 库。"""
    return _create(tmp_path / "app.db", "WAL")


@pytest.fixture
def live(path: Path, tmp_path: Path) -> Path:
    """连同 `-wal`、`-shm` 一起拷走的现场（没有正常关闭就备份的样子）。"""
    folder = tmp_path / "restored"
    folder.mkdir()
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("INSERT INTO t VALUES (1)")
        conn.commit()
        for item in path.parent.glob("app.db*"):
            shutil.copy(item, folder / item.name)
    return folder / path.name


@pytest.fixture
def lock(path: Path) -> Iterator[Callable[[], None]]:
    """占住写锁，像另一个正在写库的进程那样。"""
    conn = sqlite3.connect(path, isolation_level=None)

    def take() -> None:
        conn.execute("BEGIN IMMEDIATE")

    yield take
    conn.close()


# ---------------------------------------------------------------- 写不进
@needs_permissions
@pytest.mark.parametrize("suffix", ["", "-wal", "-shm"])
def test_any_unwritable_file_is_found_and_described(live: Path, suffix: str) -> None:
    Path(f"{live}{suffix}").chmod(0o444)
    exc = _failure(live)
    assert is_access_denied(exc)
    assert ACCESS_HINT in access_note(exc)
    context = access_context(exc, f"sqlite:///{live}")
    assert (context["hint"], context["process_uid"]) == (ACCESS_HINT, os.geteuid())
    files = cast("dict[str, str]", context["files"])
    assert set(files) == {".", "app.db", "app.db-wal", "app.db-shm"}
    assert files[f"app.db{suffix}"] == f"uid={os.geteuid()} mode=0o444"


@needs_permissions
def test_unwritable_rollback_journal_database_is_found(tmp_path: Path) -> None:
    path = _create(tmp_path / "app.db", "DELETE")
    path.chmod(0o444)
    assert is_access_denied(_failure(path))


@needs_permissions
def test_a_directory_that_cannot_hold_the_journal_is_found(tmp_path: Path) -> None:
    """文件本身可写、目录不可写：回滚日志建不出来，一样写不进。"""
    folder = tmp_path / "data"
    folder.mkdir()
    path = _create(folder / "app.db", "DELETE")
    folder.chmod(0o555)
    try:
        assert is_access_denied(_failure(path))
    finally:
        folder.chmod(0o755)


@needs_permissions
def test_a_lock_does_not_hide_an_unwritable_file(path: Path, lock: Callable[[], None]) -> None:
    lock()
    path.chmod(0o444)
    assert is_access_denied(_failure(path))


# ---------------------------------------------------------------- 写得进
def test_busy_counts_as_writable(
    path: Path, lock: Callable[[], None], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    lock()
    engine = _engine(path)
    probe_write(engine)
    engine.dispose()
    (record,) = [r for r in caplog.records if r.getMessage() == "db_write_probe_busy"]
    assert vars(record)["ctx"] == {"database": str(path)}


def test_probe_leaves_no_trace_and_the_pool_usable(path: Path) -> None:
    before = path.read_bytes()
    engine = _engine(path)
    probe_write(engine)
    with engine.connect() as conn:
        tables = conn.exec_driver_sql("SELECT name FROM sqlite_master").scalars().all()
    engine.dispose()
    assert tables == ["t"]
    assert path.read_bytes() == before
    assert [item.name for item in path.parent.iterdir()] == [path.name]


def test_an_engine_that_begins_its_own_transactions_can_be_probed(path: Path) -> None:
    """有的服务关掉驱动的事务管理、由 `begin` 事件发 BEGIN；探测不能和它撞成事务套事务。"""

    def take_over(dbapi_connection: Any, _record: object) -> None:
        dbapi_connection.isolation_level = None

    def begin(conn: Connection) -> None:
        conn.exec_driver_sql("BEGIN")

    engine = _engine(path)
    event.listen(engine, "connect", take_over)
    event.listen(engine, "begin", begin)
    probe_write(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("INSERT INTO t VALUES (1)")
    engine.dispose()


def test_memory_database_is_writable() -> None:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    probe_write(engine)
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM sqlite_master").scalar_one() == 0
    engine.dispose()


def test_only_sqlite_is_probed() -> None:
    server = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    probe_write(cast("Engine", server))  # 一碰连接就会 AttributeError


# ---------------------------------------------------------------- 识别
def test_other_failures_do_not_blame_permissions(tmp_path: Path) -> None:
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"this is not a sqlite database file at all" * 100)
    exc = _failure(broken)
    assert not is_access_denied(exc)
    assert access_note(exc) == ""
    assert access_context(exc, "这不是数据库地址") == {}


@needs_permissions
def test_raw_driver_and_filesystem_errors_are_recognised(path: Path) -> None:
    path.chmod(0o444)
    with (
        closing(sqlite3.connect(path)) as conn,
        pytest.raises(sqlite3.OperationalError) as info,
    ):
        conn.execute("CREATE TABLE y (x INTEGER)")
    assert is_access_denied(info.value)
    assert is_access_denied(PermissionError(13, "Permission denied"))
    assert not is_access_denied(FileExistsError(17, "File exists"))
    assert not is_access_denied(OperationalError("SELECT 1", None, ValueError("别的驱动")))


def test_missing_files_and_other_databases_have_nothing_to_describe(tmp_path: Path) -> None:
    denied = PermissionError(13, "Permission denied")
    context = access_context(denied, f"sqlite:///{tmp_path / 'app.db'}")
    assert set(cast("dict[str, str]", context["files"])) == {"."}
    for url in ("sqlite://", "sqlite:///:memory:", "postgresql://db/app"):
        assert access_context(denied, url)["files"] == {}


def test_importing_common_does_not_load_sqlalchemy() -> None:
    """只用日志、时钟、签名的包不该为它多等一次导入。"""
    code = "import sys, common; sys.exit('sqlalchemy' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0  # noqa: S603
