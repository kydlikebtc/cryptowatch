"""行情库写不进时：会写库的命令启动就失败，只读的回放照常能用。

以前服务照常启动、块照发，只是什么都存不下来。
用去掉写权限来模拟（真实情形是恢复备份后属主成了 root）。
"""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from common.dbaccess import ACCESS_HINT
from market.rules.structure_model import StructureRules
from market.runtime import cli, cli_p2
from market.storage import StorageError
from market.storage import engine as engine_module
from market.storage.repo import MarketRepo, open_repo

from .conftest import RELAY, SECRET
from .p2_fakes import FakeCalcs, seed_bars

needs_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root 不受文件权限限制，测不出来")


def _events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    return [vars(r)["ctx"] for r in caplog.records if r.getMessage() == name]


@pytest.fixture
def path(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """一个建好表、已经正常关掉的行情库；环境变量指着它。"""
    path = tmp_path / "market.db"
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("RELAY_INGEST_URL", RELAY)
    clean_env.setenv("MARKET_DB_URL", f"sqlite:///{path}")
    open_repo(f"sqlite:///{path}").close()
    return path


@pytest.fixture
def no_sources(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """装配数据源就算「启动了」：记一笔并停在那里，不真的连交易所。"""
    reached: list[str] = []
    opened: list[MarketRepo] = []

    def open_and_keep(url: str) -> MarketRepo:
        opened.append(open_repo(url))
        return opened[-1]

    def build(*_args: object, **_kwargs: object) -> None:
        reached.append("build_sources")
        raise RuntimeError("测试到此为止")

    monkeypatch.setattr(cli, "open_repo", open_and_keep)
    monkeypatch.setattr(cli, "build_sources", build)
    yield reached
    for repo in opened:  # 停在装配那一步时，命令还没走到会关库的地方
        repo.close()


@pytest.fixture
def lock(path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[], None]]:
    """占住写锁，像另一个正在写库的进程那样；等锁的时间调短。"""
    pragmas = (*engine_module._FILE_PRAGMAS, "PRAGMA busy_timeout=50")
    monkeypatch.setattr(engine_module, "_FILE_PRAGMAS", pragmas)
    conn = sqlite3.connect(path, isolation_level=None)

    def take() -> None:
        conn.execute("BEGIN IMMEDIATE")

    yield take
    conn.close()


# ---------------------------------------------------------------- 写库的命令
@needs_permissions
@pytest.mark.parametrize("command", ["run", "once", "backfill"])
def test_writing_commands_refuse_an_unwritable_database(
    path: Path, no_sources: list[str], caplog: pytest.LogCaptureFixture, command: str
) -> None:
    path.chmod(0o444)
    assert cli.main([command]) == cli.EXIT_FAILED
    assert no_sources == [], "还没开始连数据源就该失败"
    (failure,) = [r for r in caplog.records if r.getMessage() == "db_engine_failed"]
    assert failure.levelno == logging.ERROR
    context = vars(failure)["ctx"]
    assert (context["hint"], context["process_uid"]) == (ACCESS_HINT, os.geteuid())
    assert context["files"]["market.db"] == f"uid={os.geteuid()} mode=0o444"
    (ended,) = _events(caplog, "command_failed")
    assert ended["command"] == command
    assert ACCESS_HINT in ended["error"]


@pytest.mark.parametrize("command", ["run", "once", "backfill"])
def test_writable_database_starts_as_before(
    path: Path, no_sources: list[str], caplog: pytest.LogCaptureFixture, command: str
) -> None:
    before = path.read_bytes()
    cli.main([command])
    assert no_sources == ["build_sources"]
    assert _events(caplog, "db_engine_failed") == []
    assert path.read_bytes() == before


def test_a_held_write_lock_does_not_stop_the_service(
    path: Path, lock: Callable[[], None], no_sources: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    lock()
    cli.main(["run"])
    assert no_sources == ["build_sources"]
    assert len(_events(caplog, "db_write_probe_busy")) == 1


def test_other_failures_do_not_blame_permissions(
    path: Path, no_sources: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    path.write_bytes(b"definitely not sqlite" * 100)
    assert cli.main(["run"]) == cli.EXIT_FAILED
    (context,) = _events(caplog, "db_engine_failed")
    assert "hint" not in context
    assert no_sources == []


# ---------------------------------------------------------------- 只读的命令
@needs_permissions
@pytest.mark.parametrize("journal_mode", ["wal", "delete"])
def test_history_replay_works_on_an_unwritable_database(
    path: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    structure_rules: StructureRules, journal_mode: str,
) -> None:  # fmt: skip
    store = open_repo(f"sqlite:///{path}")
    seed_bars(store, 2 * 1440)
    store.close()
    with sqlite3.connect(path) as conn:
        conn.execute(f"PRAGMA journal_mode={journal_mode}")
    conn.close()
    path.chmod(0o444)
    monkeypatch.setattr(cli_p2, "default_calcs", lambda: FakeCalcs(structure_rules).calcs())
    out = tmp_path / "out.jsonl"
    window = ["--from", "2026-12-18T12:00", "--to", "2026-12-20"]
    assert cli.main(["history-replay", *window, "--out", str(out)]) == cli.EXIT_OK
    assert out.stat().st_size > 0


@needs_permissions
def test_opening_for_reading_still_cannot_write(path: Path) -> None:
    path.chmod(0o444)
    store = open_repo(f"sqlite:///{path}", require_write=False)
    try:
        assert store.count_bars_1m("binance", "perp", "BTC", 0, 1) == 0
        with pytest.raises(StorageError, match="写库失败"):
            store.prune_before(1)
    finally:
        store.close()
