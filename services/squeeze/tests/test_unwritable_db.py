"""妖币雷达的库写不进时：run / once 启动就失败，不再空转。

以前服务照常启动、照常扫描，但每轮都在存库那一步失败，什么都不发布。
用去掉写权限来模拟（真实情形是恢复备份后属主成了 root）。
"""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from common.dbaccess import ACCESS_HINT
from squeeze import __main__ as cli
from squeeze.storage import StorageError, create_db_engine

needs_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制，测不出来")


def _events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    return [vars(r)["ctx"] for r in caplog.records if r.getMessage() == name]


@pytest.fixture
def path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """一个建好表、已经正常关掉的库；环境变量指着它。"""
    path = tmp_path / "squeeze.db"
    monkeypatch.setenv("RELAY_INGEST_SECRET", "unit-test-secret")
    monkeypatch.setenv("RELAY_INGEST_URL", "http://relay.test")
    monkeypatch.setenv("SQUEEZE_DB_URL", f"sqlite:///{path}")
    monkeypatch.delenv("SQUEEZE_RULES_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "build_collectors", lambda _clock: ())
    create_db_engine(f"sqlite:///{path}").dispose()
    return path


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """开始扫描就算「启动了」：记一笔并停在那里。"""
    reached: list[str] = []

    async def scan(*_args: object, **_kwargs: object) -> None:
        reached.append("scan")
        raise RuntimeError("测试到此为止")

    monkeypatch.setattr(cli, "run_cycle", scan)
    monkeypatch.setattr(cli, "run_forever", scan)
    return reached


@pytest.fixture
def lock(path: Path) -> Iterator[Callable[[], None]]:
    """占住写锁，像另一个正在写库的进程那样。"""
    conn = sqlite3.connect(path, isolation_level=None)

    def take() -> None:
        conn.execute("BEGIN IMMEDIATE")

    yield take
    conn.close()


@needs_permissions
@pytest.mark.parametrize("command", ["run", "once"])
def test_unwritable_database_fails_at_startup(
    path: Path, scans: list[str], caplog: pytest.LogCaptureFixture, command: str
) -> None:
    path.chmod(0o444)
    assert cli.main([command]) == cli.EXIT_FAILED
    assert scans == [], "还没开始扫描就该失败"
    (failure,) = [r for r in caplog.records if r.getMessage() == "db_engine_failed"]
    assert failure.levelno == logging.ERROR
    context = vars(failure)["ctx"]
    assert (context["hint"], context["process_uid"]) == (ACCESS_HINT, os.geteuid())
    assert context["files"]["squeeze.db"] == f"uid={os.geteuid()} mode=0o444"
    (ended,) = _events(caplog, "command_failed")
    assert ended["command"] == command
    assert ACCESS_HINT in ended["error"]


@pytest.mark.parametrize("command", ["run", "once"])
def test_writable_database_starts_as_before(
    path: Path, scans: list[str], caplog: pytest.LogCaptureFixture, command: str
) -> None:
    before = path.read_bytes()
    cli.main([command])
    assert scans == ["scan"]
    assert _events(caplog, "db_engine_failed") == []
    assert path.read_bytes() == before


def test_a_held_write_lock_does_not_stop_the_service(
    path: Path,
    lock: Callable[[], None],
    scans: list[str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("SQUEEZE_DB_URL", f"sqlite:///{path}?timeout=0.05")  # 不必真等满 5 秒
    lock()
    cli.main(["run"])
    assert scans == ["scan"]
    assert len(_events(caplog, "db_write_probe_busy")) == 1


def test_other_failures_do_not_blame_permissions(
    path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path.write_bytes(b"definitely not sqlite" * 100)
    with pytest.raises(StorageError) as info:
        create_db_engine(f"sqlite:///{path}")
    assert ACCESS_HINT not in str(info.value)
    (context,) = _events(caplog, "db_engine_failed")
    assert "hint" not in context


# ---------------------------------------------------------------- 日志模式


def _journal_mode(path: Path) -> str:
    with closing(sqlite3.connect(path)) as conn:
        return str(conn.execute("PRAGMA journal_mode").fetchone()[0])


def test_old_databases_are_switched_to_wal(path: Path) -> None:
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("CREATE TABLE keep (x INTEGER)")
        conn.execute("INSERT INTO keep VALUES (7)")
        conn.commit()
    create_db_engine(f"sqlite:///{path}").dispose()
    assert _journal_mode(path) == "wal"
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT x FROM keep").fetchone() == (7,)


def test_an_idle_service_still_holds_the_database(path: Path) -> None:
    """恢复脚本靠「拿不拿得到独占」判断服务停没停：WAL 库空闲时也占着，回滚日志的库探不出来。"""
    engine = create_db_engine(f"sqlite:///{path}")
    with closing(sqlite3.connect(path, timeout=0.05, isolation_level=None)) as other:
        other.execute("PRAGMA locking_mode=EXCLUSIVE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            other.execute("BEGIN EXCLUSIVE")
        engine.dispose()
        other.execute("BEGIN EXCLUSIVE")
