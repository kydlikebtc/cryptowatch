"""几个进程同时打开同一个库：切到 WAL 那一步 SQLite 不等锁，要自己限时重试。

服务刚起时手工又跑了一个命令行，就是这种情形；库已经是 WAL 之后不会再遇到。
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from chain.errors import StorageError
from chain.storage import engine as engine_module
from chain.storage import open_store

RACER = Path(__file__).with_name("open_race.py")
RACERS = 6
ROUNDS = 40


def _legacy(path: Path) -> None:
    """一个还是回滚日志模式的库（从没被本服务打开过，或由备份工具写出来的）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute("CREATE TABLE leftover (x INTEGER)")


def _journal_mode(path: Path) -> str:
    with closing(sqlite3.connect(path)) as raw:
        return str(raw.execute("PRAGMA journal_mode").fetchone()[0])


@pytest.fixture
def racers() -> Iterator[list[subprocess.Popen[str]]]:
    started = [
        subprocess.Popen(  # noqa: S603
            [sys.executable, str(RACER), str(index)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        for index in range(RACERS)
    ]  # fmt: skip
    try:
        for process in started:
            assert process.stdout is not None
            assert process.stdout.readline().strip() == "ready"
        yield started
    finally:
        for process in started:
            process.kill()
            process.communicate()


def _race(racers: list[subprocess.Popen[str]], path: Path) -> list[str]:
    """让所有进程在同一刻打开 `path`，返回各自的结果。"""
    for process in racers:
        assert process.stdin is not None
        process.stdin.write(f"{path}\n")
        process.stdin.flush()
    return [process.stdout.readline().strip() for process in racers if process.stdout is not None]


@pytest.mark.parametrize("legacy", [False, True], ids=["new", "rollback-journal"])
def test_processes_racing_to_open_never_fail(
    racers: list[subprocess.Popen[str]], tmp_path: Path, legacy: bool
) -> None:
    """压力测试：不重试时，这个规模每次都会撞上几个「database is locked」。"""
    failures: list[str] = []
    for turn in range(ROUNDS):
        path = tmp_path / str(turn) / "chain.db"
        path.parent.mkdir()
        if legacy:
            _legacy(path)
        failures += [result for result in _race(racers, path) if result != "ok"]
        with closing(sqlite3.connect(path)) as raw:
            rows = raw.execute("SELECT COUNT(*) FROM chain_metric_points").fetchone()
        assert rows == (RACERS,), f"第 {turn} 轮有进程没写进去: {failures}"
    assert failures == []


def test_switching_to_wal_waits_for_a_short_lock(tmp_path: Path) -> None:
    """别人攥着写锁时切日志模式会立刻报忙，不理会 `busy_timeout`：稳定重现，要等到锁放开。"""
    path = tmp_path / "chain.db"
    _legacy(path)
    with closing(sqlite3.connect(path, isolation_level=None, check_same_thread=False)) as other:
        other.execute("BEGIN IMMEDIATE")
        release = threading.Timer(0.3, other.execute, ("ROLLBACK",))
        release.start()
        try:
            store = open_store(f"sqlite:///{path}")
        finally:
            release.join()
        store.set_meta("k", "v")
        assert store.get_meta("k") == "v"
        store.close()
    assert _journal_mode(path) == "wal"


def test_a_lock_that_never_clears_still_fails_in_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """重试有时限；失败后库原样不动。"""
    monkeypatch.setattr(engine_module, "_WAL_SWITCH_TIMEOUT_S", 0.05)
    path = tmp_path / "chain.db"
    _legacy(path)
    before = path.read_bytes()
    with closing(sqlite3.connect(path, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        with pytest.raises(StorageError, match="打不开"):
            open_store(f"sqlite:///{path}")
        assert time.monotonic() - started < 2
    assert path.read_bytes() == before
