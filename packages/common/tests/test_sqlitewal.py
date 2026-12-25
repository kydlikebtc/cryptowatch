"""common.sqlitewal：关库后 `-wal`、`-shm` 都留着，只读目录里照样能打开；检查点不丢数据、不久等。"""

from __future__ import annotations

import logging
import os
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, text

from common import sqlitewal
from common.sqlitewal import checkpoint, keep_wal_files

needs_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制，测不出来")


def _writer(path: Path, *, fold: bool = True) -> Engine:
    engine = create_engine(f"sqlite:///{path}")
    keep_wal_files(engine, fold_on_close=fold)
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA journal_mode=WAL")
    return engine


def _insert(engine: Engine, *values: int) -> None:
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS t (x INTEGER)"))
        for value in values:
            conn.execute(text("INSERT INTO t VALUES (:x)"), {"x": value})


def _read(path: Path) -> list[int]:
    """与别的服务一样只读打开。"""
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, isolation_level=None)) as conn:
        conn.execute("PRAGMA query_only = ON").close()
        return [row[0] for row in conn.execute("SELECT x FROM t ORDER BY x")]


def _names(folder: Path) -> set[str]:
    return {item.name for item in folder.iterdir()}


@pytest.fixture
def folder(tmp_path: Path) -> Iterator[Path]:
    """放库的目录；测试里会改成只读，结束后改回来才删得掉。"""
    made = tmp_path / "db"
    made.mkdir()
    yield made
    made.chmod(0o755)


def _freeze(folder: Path) -> None:
    for item in folder.iterdir():
        item.chmod(0o444)
    folder.chmod(0o555)


@needs_permissions
def test_default_close_leaves_nothing_to_open_in_a_read_only_folder(folder: Path) -> None:
    """反例：不做处理时就是打不开。这条不再成立的话，整个模块就没有存在的必要了。"""
    path = folder / "app.db"
    engine = create_engine(f"sqlite:///{path}")
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA journal_mode=WAL")
    _insert(engine, 1)
    engine.dispose()
    assert _names(folder) == {"app.db"}
    _freeze(folder)
    with pytest.raises(sqlite3.OperationalError):
        _read(path)


@needs_permissions
@pytest.mark.parametrize("fold", [True, False], ids=["folded", "as_is"])
def test_closed_database_opens_in_a_read_only_folder(folder: Path, fold: bool) -> None:
    path = folder / "app.db"
    engine = _writer(path, fold=fold)
    _insert(engine, 1, 2)
    engine.dispose()
    assert _names(folder) == {"app.db", "app.db-wal", "app.db-shm"}
    assert (path.with_name("app.db-wal").stat().st_size == 0) is fold
    _freeze(folder)
    assert _read(path) == [1, 2]


@needs_permissions
def test_hard_exit_leaves_the_database_readable(folder: Path) -> None:
    """看门狗就是这样结束进程的：不关库、不收尾，已提交的数据一条不少。"""
    path = folder / "app.db"
    code = (
        "import os, sys\nfrom sqlalchemy import create_engine, text\n"
        "from common.sqlitewal import keep_wal_files\n"
        "engine = create_engine(f'sqlite:///{sys.argv[1]}')\n"
        "keep_wal_files(engine, fold_on_close=True)\n"
        "with engine.connect() as conn: conn.exec_driver_sql('PRAGMA journal_mode=WAL')\n"
        "with engine.begin() as conn:\n"
        "    conn.execute(text('CREATE TABLE t (x INTEGER)'))\n"
        "    conn.execute(text('INSERT INTO t VALUES (7)'))\n"
        "half = engine.connect(); half.execute(text('INSERT INTO t VALUES (8)'))\n"
        "os._exit(70)\n"
    )
    done = subprocess.run([sys.executable, "-c", code, str(path)], check=False)  # noqa: S603
    assert done.returncode == 70
    _freeze(folder)
    assert _read(path) == [7], "没提交的那条不该出现"


def test_folding_on_close_puts_everything_into_the_main_file(folder: Path) -> None:
    """有人停服后只拷走主文件：拿到的应当是完整的库。"""
    path = folder / "app.db"
    engine = _writer(path)
    _insert(engine, *range(50))
    engine.dispose()
    alone = folder / "copy.db"
    alone.write_bytes(path.read_bytes())
    assert _read(alone) == list(range(50))


def test_reopening_after_a_kept_close_loses_nothing(folder: Path) -> None:
    path = folder / "app.db"
    for value in range(3):
        engine = _writer(path)
        _insert(engine, value)
        engine.dispose()
        engine.dispose()  # 可重复调用
    assert _read(path) == [0, 1, 2]


def test_checkpoint_empties_a_leftover_wal(folder: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = folder / "app.db"
    engine = _writer(path, fold=False)
    _insert(engine, *range(100))
    engine.dispose()
    wal = path.with_name("app.db-wal")
    before = wal.stat().st_size
    assert before > 0
    engine = _writer(path)
    with caplog.at_level(logging.INFO):
        assert checkpoint(engine, reason="startup") is True
    assert wal.stat().st_size == 0
    record = next(r for r in caplog.records if r.getMessage() == "db_checkpoint")
    assert record.__dict__["ctx"]["wal_bytes"] == before
    assert record.__dict__["ctx"]["reason"] == "startup"
    engine.dispose()
    assert len(_read(path)) == 100


def test_checkpoint_does_not_wait_long_for_a_reader(folder: Path) -> None:
    """别的进程正在读旧快照时合并不完：如实返回、不耽误启动，忙等待的设置也要还原。"""
    path = folder / "app.db"
    engine = _writer(path)
    _insert(engine, 1)
    with closing(sqlite3.connect(path, isolation_level=None)) as reader:
        reader.execute("BEGIN")
        assert reader.execute("SELECT count(*) FROM t").fetchone() == (1,)
        _insert(engine, 2)
        began = time.monotonic()
        assert checkpoint(engine, reason="startup", wait_ms=50) is False
        assert time.monotonic() - began < 2
        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 5000
        reader.execute("ROLLBACK")
    assert checkpoint(engine, reason="startup") is True
    engine.dispose()
    assert _read(path) == [1, 2]


def test_checkpoint_on_a_database_that_is_not_wal(folder: Path) -> None:
    engine = create_engine(f"sqlite:///{folder / 'old.db'}")
    keep_wal_files(engine, fold_on_close=True)
    _insert(engine, 1)
    assert checkpoint(engine, reason="startup") is True
    engine.dispose()
    assert _names(folder) == {"old.db"}


def test_in_memory_database_is_left_alone() -> None:
    engine = create_engine("sqlite://")
    keep_wal_files(engine, fold_on_close=True)
    _insert(engine, 1)
    assert checkpoint(engine, reason="startup") is True
    engine.dispose()


def test_failing_checkpoint_is_logged_not_raised(
    folder: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """合并不了只是 `-wal` 大一些，不能让启动或关库失败。"""
    path = folder / "app.db"
    engine = _writer(path)
    _insert(engine, 1)
    monkeypatch.setattr(sqlitewal, "_TRUNCATE", "PRAGMA wal_checkpoint(TRUNCATE) nonsense")
    with caplog.at_level(logging.WARNING):
        assert checkpoint(engine, reason="startup") is False
        engine.dispose()
    assert [r.getMessage() for r in caplog.records] == ["db_checkpoint_failed"] * 2
    assert _read(path) == [1]
