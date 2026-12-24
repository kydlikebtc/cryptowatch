"""chain.db 写不进时：会写库的命令启动就失败，只查不写的照常能用。

以前服务照常启动、状态文件照样更新，探活报正常，其实什么都没存下来。
用去掉写权限来模拟（真实情形是恢复备份后属主成了 root）。
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from chain.collectors import cex as cex_sources
from chain.domain import BudgetMinute
from chain.errors import StorageError
from chain.runtime import cli, commands, serve
from chain.runtime.tuning import MINUTE_MS
from chain.storage import engine as engine_module
from chain.storage import open_store, open_store_for_reading
from common.clock import SystemClock
from common.dbaccess import ACCESS_HINT

needs_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制，测不出来")
# seed-import 的文件故意不存在：库要在读它之前就验好。
WRITING = [["run"], ["once"], ["backfill"], ["seed-import", "--file", "missing"],
           ["liq-calibrate", "--days", "2"]]  # fmt: skip


def _events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    return [vars(r)["ctx"] for r in caplog.records if r.getMessage() == name]


@pytest.fixture
def path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """一个建好表、有一行权重占用、已经正常关掉的库；环境变量指着它。"""
    path = tmp_path / "chain.db"
    for name, value in {
        "RELAY_INGEST_SECRET": "unit-test-secret",
        "RELAY_INGEST_URL": "http://relay.test:8081",
        "CHAIN_DB_URL": f"sqlite:///{path}",
        "CHAIN_STATUS_PATH": str(tmp_path / "status.json"),
        "CHAIN_MARKET_DB_URL": "",
        "CHAIN_RULES_DIR": "",
    }.items():
        monkeypatch.setenv(name, value)
    store = open_store(f"sqlite:///{path}")
    minute = SystemClock().now_ms() // MINUTE_MS * MINUTE_MS - 5 * MINUTE_MS
    store.upsert_budget_minutes([BudgetMinute(minute, 840, 900, {"hot": 840}, 0, 0)])
    store.close()
    return path


@pytest.fixture
def no_sources(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """装配数据源就算「启动了」：记一笔并停在那里，不真的连网。"""
    reached: list[str] = []

    def build(*_args: object, **_kwargs: object) -> None:
        reached.append("sources")
        raise RuntimeError("测试到此为止")

    monkeypatch.setattr(serve, "build_sources", build)
    monkeypatch.setattr(cex_sources, "build_cex_collectors", build)
    monkeypatch.setattr(commands, "build_hl_sources", build)
    return reached


@pytest.fixture
def lock(path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[], None]]:
    """占住写锁，像另一个正在写库的进程那样；等锁的时间调短。"""
    pragmas = (*engine_module._CONNECT_PRAGMAS, "PRAGMA busy_timeout=50")
    monkeypatch.setattr(engine_module, "_CONNECT_PRAGMAS", pragmas)
    conn = sqlite3.connect(path, isolation_level=None)

    def take() -> None:
        conn.execute("BEGIN IMMEDIATE")

    yield take
    conn.close()


def _set_journal_mode(path: Path, mode: str) -> None:
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(f"PRAGMA journal_mode={mode}")


# ---------------------------------------------------------------- 写库的命令
@needs_permissions
@pytest.mark.parametrize("argv", WRITING, ids=lambda argv: argv[0])
def test_writing_commands_refuse_an_unwritable_database(
    path: Path, no_sources: list[str], caplog: pytest.LogCaptureFixture, argv: list[str]
) -> None:
    path.chmod(0o444)
    assert cli.main(argv) == cli.EXIT_FAILED
    assert no_sources == [], "还没开始连数据源就该失败"
    (failure,) = [r for r in caplog.records if r.getMessage() == "chain_db_open_failed"]
    assert failure.levelno == logging.ERROR
    context = vars(failure)["ctx"]
    assert (context["hint"], context["process_uid"]) == (ACCESS_HINT, os.geteuid())
    assert context["files"]["chain.db"] == f"uid={os.geteuid()} mode=0o444"
    (ended,) = _events(caplog, "command_failed")
    assert ended["command"] == argv[0]
    assert ACCESS_HINT in ended["error"]
    assert not (path.parent / "status.json").exists(), "没启动就不该写状态文件"


@needs_permissions
def test_a_rollback_journal_database_gets_the_same_message(
    path: Path, no_sources: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    """不是 WAL 的库在切日志模式那一步就失败，同样要说清楚是权限，不能当成意外崩溃。"""
    _set_journal_mode(path, "DELETE")
    path.chmod(0o444)
    assert cli.main(["run"]) == cli.EXIT_FAILED
    assert _events(caplog, "command_crashed") == []
    (context,) = _events(caplog, "chain_db_open_failed")
    assert context["hint"] == ACCESS_HINT


@pytest.mark.parametrize("argv", [["run"], ["once"], ["backfill"]], ids=lambda argv: argv[0])
def test_writable_database_starts_as_before(
    path: Path, no_sources: list[str], caplog: pytest.LogCaptureFixture, argv: list[str]
) -> None:
    before = path.read_bytes()
    cli.main(argv)
    assert no_sources == ["sources"]
    assert _events(caplog, "chain_db_open_failed") == []
    assert path.read_bytes() == before


def test_a_held_write_lock_does_not_stop_the_service(
    path: Path, lock: Callable[[], None], no_sources: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    lock()
    cli.main(["run"])
    assert no_sources == ["sources"]
    assert len(_events(caplog, "db_write_probe_busy")) == 1


# ---------------------------------------------------------------- 只查不写的命令
@needs_permissions
@pytest.mark.parametrize("journal_mode", ["wal", "delete"])
def test_budget_report_works_on_an_unwritable_database(
    path: Path, capsys: pytest.CaptureFixture[str], journal_mode: str
) -> None:
    _set_journal_mode(path, journal_mode)
    path.chmod(0o444)
    assert cli.main(["budget-report", "--hours", "1"]) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out)["peak_60s"] == 900


@needs_permissions
def test_cex_replay_works_on_an_unwritable_database(
    path: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """没有历史时它本来就以 1 退出；这里只看它走到了出报告那一步，没有被库挡住。"""
    path.chmod(0o444)
    cli.main(["cex-replay", "--days", "2"])
    assert _events(caplog, "chain_db_open_failed") == []
    assert json.loads(capsys.readouterr().out)["days"] == 2


@needs_permissions
def test_opening_for_reading_still_cannot_write(path: Path) -> None:
    path.chmod(0o444)
    store = open_store_for_reading(f"sqlite:///{path}")
    try:
        assert store.addresses() == ()
        with pytest.raises(StorageError):
            store.set_meta("k", "v")
    finally:
        store.close()
