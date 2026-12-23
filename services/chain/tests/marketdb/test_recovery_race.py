"""只读挂载下，读方撞上写方正在改写 WAL 索引头：短暂重试，不当成行情库坏了。

双进程连读 3.8 万次实测出现过 1 次，隔 5 毫秒重读即恢复；这里用注入的错误稳定复现。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

import chain.marketdb.reader as reader_module
from chain.marketdb.connection import UnavailableError, open_readonly
from chain.marketdb.reader import SqliteMarketReader
from chain.testing import ManualClock

from .market_files import bar, make_market_db

T0 = 1_797_984_000_000


def _sqlite_error(name: str) -> sqlite3.OperationalError:
    error = sqlite3.OperationalError("attempt to write a readonly database")
    error.sqlite_errorname = name
    return error


class FlakyOpen:
    """前 `fails` 次打开报 `name`，之后正常。"""

    def __init__(self, fails: int, name: str) -> None:
        self.fails, self.name, self.calls = fails, name, 0

    def __call__(self, path: Path, busy_timeout_s: float) -> tuple[sqlite3.Connection, int]:
        self.calls += 1
        if self.calls <= self.fails:
            raise UnavailableError("行情库打不开") from _sqlite_error(self.name)
        return open_readonly(path, busy_timeout_s)


@pytest.fixture
def reader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SqliteMarketReader:
    path = tmp_path / "m.db"
    make_market_db(path, bars=[bar(T0)])
    monkeypatch.setattr(reader_module, "_RECOVERY_WAIT_S", 0.0)
    return SqliteMarketReader(path, ManualClock(T0))


def test_a_momentary_race_is_retried(
    reader: SqliteMarketReader, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    flaky = FlakyOpen(2, "SQLITE_READONLY_RECOVERY")
    monkeypatch.setattr(reader_module, "open_readonly", flaky)
    with caplog.at_level("INFO"):
        assert len(reader.bars_1m("binance", "perp", "BTC", 0, 2**62)) == 1
    assert flaky.calls == 3
    assert "market_db_unavailable" not in caplog.text


def test_a_database_that_really_needs_recovery_is_unavailable(
    reader: SqliteMarketReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    flaky = FlakyOpen(10**6, "SQLITE_READONLY_RECOVERY")
    monkeypatch.setattr(reader_module, "open_readonly", flaky)
    assert reader.bars_1m("binance", "perp", "BTC", 0, 2**62) == ()
    assert 1 < flaky.calls < 20
    assert not reader.health().ok


def test_other_failures_are_not_retried(
    reader: SqliteMarketReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    flaky = FlakyOpen(10**6, "SQLITE_READONLY_DIRECTORY")
    monkeypatch.setattr(reader_module, "open_readonly", flaky)
    assert reader.latest_bar_ms("binance", "perp", "BTC") is None
    assert flaky.calls == 1
