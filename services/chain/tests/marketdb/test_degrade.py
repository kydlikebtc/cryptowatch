"""读不到时的降级：不抛异常、说清原因、日志只在状态变化时各记一次、恢复后自动续上。"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from chain.domain import SRC_MARKET_DB
from chain.errors import MarketDbError
from chain.marketdb import open_market_reader
from chain.marketdb.reader import SqliteMarketReader
from chain.ports import MarketReader
from chain.testing import ManualClock

from .market_files import MARKET_DDL, bar, make_market_db, url_of

T0 = 1_797_984_000_000
MIN = 60_000


def _assert_unavailable(reader: MarketReader, reason: str) -> None:
    assert reader.bars_1m("binance", "perp", "BTC", 0, 2**62) == ()
    assert reader.liq_minutes("BTC", 0, 2**62) == ()
    assert reader.latest_bar_ms("binance", "perp", "BTC") is None
    health = reader.health()
    assert (health.source, health.ok, health.last_ok_ms) == (SRC_MARKET_DB, False, None)
    assert reason in (health.error or ""), health.error


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        (None, "没有配置"),
        ("", "没有配置"),
        ("not a url", "不是合法"),
        ("postgresql://db/market", "SQLite"),
        ("sqlite://", "SQLite 文件"),
        ("sqlite:///:memory:", "SQLite 文件"),
    ],
)
def test_unusable_configuration(url: str | None, reason: str) -> None:
    reader = open_market_reader(url, ManualClock(T0))
    _assert_unavailable(reader, reason)
    reader.close()
    reader.close()


def test_missing_file_is_not_created_and_is_picked_up_later(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "m.db"
    with caplog.at_level("INFO"):
        reader = open_market_reader(url_of(path), ManualClock(T0))
        _assert_unavailable(reader, "不存在")
        _assert_unavailable(reader, "不存在")
        assert list(tmp_path.iterdir()) == [], "只读打开绝不建文件"
        make_market_db(path, bars=[bar(T0)])
        assert reader.latest_bar_ms("binance", "perp", "BTC") == T0
        assert reader.health().ok
    events = [record.message for record in caplog.records]
    assert events.count("market_db_unavailable") == 1, "同一个原因只记一次，不刷屏"
    assert events.count("market_db_available") == 1


def test_error_text_does_not_leak_the_path(tmp_path: Path) -> None:
    """健康条目会进对外的块：原因里不带服务器上的路径（路径只写日志）。"""
    reader = open_market_reader(url_of(tmp_path / "m.db"), ManualClock(T0))
    assert str(tmp_path) not in (reader.health().error or "")


def test_not_a_database(tmp_path: Path) -> None:
    path = tmp_path / "m.db"
    path.write_bytes(b"plain text, not a database" * 200)
    _assert_unavailable(open_market_reader(url_of(path), ManualClock(T0)), "SQLITE_NOTADB")


def test_old_version_then_upgraded(tmp_path: Path) -> None:
    path = make_market_db(tmp_path / "m.db", version=1, bars=[bar(T0)])
    reader = open_market_reader(url_of(path), ManualClock(T0))
    _assert_unavailable(reader, "版本 1")
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute("PRAGMA user_version = 3")  # 比契约新也可以：只要列还在
    assert reader.health().ok


def test_missing_table_or_column(tmp_path: Path) -> None:
    no_table = MARKET_DDL.replace("CREATE TABLE liq_buckets", "CREATE TABLE liq_other").replace(
        "ON liq_buckets", "ON liq_other"
    )
    first = tmp_path / "a.db"
    raw = sqlite3.connect(first)
    raw.executescript(no_table)
    raw.execute("PRAGMA user_version = 2")
    raw.close()
    reader = open_market_reader(url_of(first), ManualClock(T0))
    _assert_unavailable(reader, "liq_buckets.venue")
    second = make_market_db(tmp_path / "b.db")
    with closing(sqlite3.connect(second)) as raw, raw:
        raw.execute("ALTER TABLE liq_buckets DROP COLUMN lower_bound")
    _assert_unavailable(
        open_market_reader(url_of(second), ManualClock(T0)), "liq_buckets.lower_bound"
    )


def test_extra_columns_are_fine(tmp_path: Path) -> None:
    path = make_market_db(tmp_path / "m.db", bars=[bar(T0)])
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute("ALTER TABLE bars_1m ADD COLUMN trades INTEGER")
    assert open_market_reader(url_of(path), ManualClock(T0)).health().ok


def test_a_replaced_file_is_followed(tmp_path: Path) -> None:
    """从备份恢复行情库等于换了一个文件：不许继续读已经被替换掉的那一份。"""
    path = make_market_db(tmp_path / "m.db", bars=[bar(T0)])
    reader = open_market_reader(url_of(path), ManualClock(T0))
    assert reader.latest_bar_ms("binance", "perp", "BTC") == T0
    for suffix in ("-wal", "-shm"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)
    restored = make_market_db(tmp_path / "restored.db", bars=[bar(T0 + 5 * MIN)])
    os.replace(restored, path)
    assert reader.latest_bar_ms("binance", "perp", "BTC") == T0 + 5 * MIN


def test_a_deleted_file_becomes_unavailable(tmp_path: Path) -> None:
    path = make_market_db(tmp_path / "m.db", bars=[bar(T0)])
    clock = ManualClock(T0)
    reader = open_market_reader(url_of(path), clock)
    assert reader.health().ok
    path.unlink()
    clock.advance(1000)
    health = reader.health()
    assert health.ok is False
    assert health.last_ok_ms == T0
    assert reader.bars_1m("binance", "perp", "BTC", 0, 2**62) == ()


@pytest.mark.parametrize("name", ["行情 库.db", "a#b.db", "100%.db"])
def test_paths_with_special_characters(tmp_path: Path, name: str) -> None:
    path = make_market_db(tmp_path / name, bars=[bar(T0)])
    reader = open_market_reader(url_of(path), ManualClock(T0))
    assert reader.latest_bar_ms("binance", "perp", "BTC") == T0


def test_a_locked_database_times_out_instead_of_hanging(tmp_path: Path) -> None:
    """别的进程独占整个库（如离线整理）：等满忙等待就放弃，松开后自动恢复。"""
    path = make_market_db(tmp_path / "m.db", bars=[bar(T0)])
    owner = sqlite3.connect(path, isolation_level=None)
    owner.execute("PRAGMA locking_mode = EXCLUSIVE")
    owner.execute("BEGIN EXCLUSIVE")
    reader = SqliteMarketReader(path, ManualClock(T0), busy_timeout_s=0.05)
    with pytest.raises(MarketDbError, match="SQLITE_BUSY"):  # 库没问题，是这一次没读成
        reader.latest_bar_ms("binance", "perp", "BTC")
    assert "SQLITE_BUSY" in (reader.health().error or "")
    owner.execute("COMMIT")
    owner.close()
    assert reader.health().ok
