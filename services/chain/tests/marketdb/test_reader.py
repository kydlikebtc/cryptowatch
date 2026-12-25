"""读取器：买卖量合并规则、时间窗、强平桶、最新一根、健康判断、线程安全。"""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from chain.domain import SRC_MARKET_DB, LiqMinute, MktBar1m
from chain.errors import MarketDbError
from chain.marketdb import open_market_reader
from chain.marketdb.connection import open_readonly
from chain.marketdb.reader import SqliteMarketReader
from chain.marketdb.schema import OPTIONAL_COLUMNS, REQUIRED_COLUMNS
from chain.ports import MarketReader
from chain.testing import ManualClock

from .market_files import KV_DDL, bar, make_market_db, url_of

T0 = 1_797_984_000_000
MIN = 60_000


def _reader(path: Path, now_ms: int = T0) -> SqliteMarketReader:
    reader = open_market_reader(url_of(path), ManualClock(now_ms))
    assert isinstance(reader, SqliteMarketReader)
    return reader


def _bucket(open_ms: int, *, complete: int, venue: str = "bybit") -> tuple[object, ...]:
    return (venue, "perp", "BTC", open_ms, 7.0, 3.0, 42, complete)


def test_reader_satisfies_the_port(tmp_path: Path) -> None:
    reader: MarketReader = open_market_reader(url_of(tmp_path / "x.db"), ManualClock(T0))
    assert isinstance(reader, MarketReader)


# ---------------------------------------------------------------- 1 分钟条
def test_bars_merge_flow_by_the_market_rule(tmp_path: Path) -> None:
    bars = [
        bar(T0, venue="bybit", buy=6.0, sell=4.0),  # 自带买卖量：用自己的
        bar(T0 + MIN, venue="bybit"),  # 没有：用同分钟完整的桶
        bar(T0 + 2 * MIN, venue="bybit"),  # 桶不完整：保持 None
        bar(T0 + 3 * MIN, venue="bybit"),  # 没有桶：保持 None
    ]
    buckets = [
        _bucket(T0, complete=1),
        _bucket(T0 + MIN, complete=1),
        _bucket(T0 + 2 * MIN, complete=0),
        _bucket(T0 + 3 * MIN, complete=1, venue="okx"),
    ]
    reader = _reader(make_market_db(tmp_path / "m.db", bars=bars, buckets=buckets))
    rows = reader.bars_1m("bybit", "perp", "BTC", T0, T0 + 4 * MIN)
    flows = [(r.buy_base, r.sell_base) for r in rows]
    assert flows == [(6.0, 4.0), (7.0, 3.0), (None, None), (None, None)]
    assert rows[1] == MktBar1m(
        "bybit", "perp", "BTC", T0 + MIN, 97_000.0, 97_010.0, 96_990.0, 97_005.0, 10.0, 7.0, 3.0
    )
    reader.close()


def test_a_complete_bucket_without_trades_is_not_a_real_zero(tmp_path: Path) -> None:
    """主机休眠会留下「标着完整、0 笔成交」的桶：K 线有量时当缺失，K 线也没量时才是真的 0。"""
    empty = [("bybit", "perp", "BTC", T0 + n * MIN, 0.0, 0.0, 0, 1) for n in range(2)]
    quiet = (*bar(T0 + MIN, venue="bybit")[:8], 0.0, None, None)
    path = make_market_db(tmp_path / "m.db", bars=[bar(T0, venue="bybit"), quiet], buckets=empty)
    rows = _reader(path).bars_1m("bybit", "perp", "BTC", T0, T0 + 2 * MIN)
    assert [(r.vol_base, r.buy_base, r.sell_base) for r in rows] == [
        (10.0, None, None),
        (0.0, 0.0, 0.0),
    ]


def test_half_a_flow_is_treated_as_no_flow(tmp_path: Path) -> None:
    """领域类型约定买卖量要么都有、要么都没有；库里只有一半时不许编另一半。"""
    path = make_market_db(tmp_path / "m.db", bars=[bar(T0, buy=6.0), bar(T0 + MIN, sell=1.0)])
    rows = _reader(path).bars_1m("binance", "perp", "BTC", T0, T0 + 2 * MIN)
    assert [(r.buy_base, r.sell_base) for r in rows] == [(None, None), (None, None)]


def test_bars_window_is_half_open_ordered_and_single_series(tmp_path: Path) -> None:
    bars = [bar(T0 + n * MIN) for n in (3, 1, 0)]
    noise = [
        bar(T0, venue="okx"), bar(T0, market="mark"), bar(T0, market="spot"), bar(T0, symbol="ETH"),
    ]  # fmt: skip
    reader = _reader(make_market_db(tmp_path / "m.db", bars=[*bars, *noise]))
    rows = reader.bars_1m("binance", "perp", "BTC", T0, T0 + 3 * MIN)
    assert [r.open_ms for r in rows] == [T0, T0 + MIN], "缺的分钟直接缺失，不补"
    assert [r.market for r in reader.bars_1m("binance", "mark", "BTC", T0, T0 + MIN)] == ["mark"]
    assert reader.bars_1m("binance", "perp", "BTC", T0, T0) == ()
    assert reader.latest_bar_ms("binance", "perp", "BTC") == T0 + 3 * MIN
    assert reader.latest_bar_ms("coinbase", "spot", "BTC") is None


# ---------------------------------------------------------------- 强平桶
def test_liq_minutes_cover_the_known_venues(tmp_path: Path) -> None:
    liqs = [
        ("bybit", "BTC", T0 + MIN, 5.0, 6.0, 2, 1, 0),
        ("binance", "BTC", T0 + MIN, 1.0, 2.0, 2, 0, 1),
        ("bybit", "BTC", T0, 0.0, 0.0, 0, 1, 0),
        ("bybit", "ETH", T0, 9.0, 9.0, 1, 1, 0),
        ("bitmex", "BTC", T0, 9.0, 9.0, 1, 1, 0),  # 不在本服务的场所之列
    ]
    reader = _reader(make_market_db(tmp_path / "m.db", liqs=liqs))
    assert reader.liq_minutes("BTC", T0, T0 + 2 * MIN) == (
        LiqMinute("bybit", "BTC", T0, 0.0, 0.0, complete=True, lower_bound=False),
        LiqMinute("binance", "BTC", T0 + MIN, 1.0, 2.0, complete=False, lower_bound=True),
        LiqMinute("bybit", "BTC", T0 + MIN, 5.0, 6.0, complete=True, lower_bound=False),
    )
    assert len(reader.liq_minutes("BTC", T0, T0 + MIN)) == 1


# ---------------------------------------------------------------- 健康
def test_health_turns_stale_after_180_seconds(tmp_path: Path) -> None:
    path = make_market_db(tmp_path / "m.db", bars=[bar(T0), bar(T0 + 9 * MIN, venue="okx")])
    clock = ManualClock(T0 + 180_000)
    reader = open_market_reader(url_of(path), clock)
    fresh = reader.health()
    assert (fresh.source, fresh.ok, fresh.error) == (SRC_MARKET_DB, True, None)
    assert fresh.last_ok_ms == clock.now_ms()
    assert fresh.latency_ms is not None
    clock.advance(1)
    stale = reader.health()
    assert stale.ok is False
    assert stale.last_ok_ms == T0 + 180_000, "保留最近一次正常的时刻"
    assert stale.error is not None
    assert "180 秒" in stale.error


def test_health_without_binance_perp_bars(tmp_path: Path) -> None:
    reader = _reader(make_market_db(tmp_path / "m.db", bars=[bar(T0, market="spot")]))
    health = reader.health()
    assert (health.ok, health.last_ok_ms) == (False, None)
    assert "还没有" in (health.error or "")


# ---------------------------------------------------------------- 查询失败与并发
def test_corrupt_pages_raise_but_health_does_not(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """库能打开、结构也对，但数据页坏了：读方法抛异常，健康只报原因。"""
    path = make_market_db(tmp_path / "m.db", bars=[bar(T0 + n * MIN) for n in range(3000)])
    page = 4096
    raw = bytearray(path.read_bytes())
    for start in range(page * (len(raw) // page // 2), len(raw), page):
        raw[start : start + 64] = b"\xff" * 64  # 后半部分页面的页头全部写坏
    path.write_bytes(raw)
    reader = _reader(path)
    with pytest.raises(MarketDbError, match=r"bars_1m.*SQLITE_CORRUPT"):
        reader.bars_1m("binance", "perp", "BTC", 0, 2**62)
    assert "market_db_query_failed" in caplog.text
    health = reader.health()
    assert health.ok is False


def test_schema_change_between_reads_degrades_and_recovers(tmp_path: Path) -> None:
    path = make_market_db(tmp_path / "m.db", bars=[bar(T0)])
    reader = _reader(path)
    assert len(reader.bars_1m("binance", "perp", "BTC", T0, T0 + 1)) == 1
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute("ALTER TABLE trade_buckets RENAME COLUMN complete TO finished")
    assert reader.bars_1m("binance", "perp", "BTC", T0, T0 + 1) == ()
    assert "trade_buckets.complete" in (reader.health().error or "")
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute("ALTER TABLE trade_buckets RENAME COLUMN finished TO complete")
    assert len(reader.bars_1m("binance", "perp", "BTC", T0, T0 + 1)) == 1
    assert reader.health().ok


def test_health_never_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reader = _reader(make_market_db(tmp_path / "m.db", bars=[bar(T0)]))

    def broken(*_args: object) -> list[object]:
        raise MarketDbError("读行情库失败（health）: SQLITE_BUSY")

    monkeypatch.setattr(reader, "_query", broken)
    assert reader.health().ok is False
    assert "SQLITE_BUSY" in (reader.health().error or "")


def test_reader_is_shared_between_threads(tmp_path: Path) -> None:
    path = make_market_db(tmp_path / "m.db", bars=[bar(T0 + n * MIN) for n in range(500)])
    reader = _reader(path)

    def read(_index: int) -> int:
        return len(reader.bars_1m("binance", "perp", "BTC", T0, T0 + 500 * MIN))

    with ThreadPoolExecutor(8) as pool:
        assert set(pool.map(read, range(64))) == {500}
    reader.close()


def test_closed_reader_stays_closed(tmp_path: Path) -> None:
    reader = _reader(make_market_db(tmp_path / "m.db", bars=[bar(T0)]))
    assert reader.health().ok
    reader.close()
    reader.close()
    assert reader.bars_1m("binance", "perp", "BTC", T0, T0 + 1) == ()
    assert reader.health().ok is False


# ---------------------------------------------------------------- 读契约
def test_only_the_declared_tables_and_columns_are_touched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """规格 2.5：只许读声明过的表与列。用 SQLite 的授权回调把每次访问都记下来核对。"""
    touched: set[tuple[str, str]] = set()
    other_actions: set[int] = set()

    def authorize(action: int, first: str | None, second: str | None, *_rest: object) -> int:
        if action == sqlite3.SQLITE_READ:
            touched.add((str(first), str(second)))
        elif action not in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION):
            other_actions.add(action)
        return sqlite3.SQLITE_OK

    def open_watched(path: Path, busy_timeout_s: float) -> tuple[sqlite3.Connection, int]:
        conn, version = open_readonly(path, busy_timeout_s)
        conn.set_authorizer(authorize)
        return conn, version

    monkeypatch.setattr("chain.marketdb.reader.open_readonly", open_watched)
    path = make_market_db(tmp_path / "m.db", bars=[bar(T0)])
    with closing(sqlite3.connect(path)) as raw:
        raw.executescript(KV_DDL)
    reader = _reader(path)
    assert reader.bars_1m("binance", "perp", "BTC", T0, T0 + 1)
    reader.liq_minutes("BTC", T0, T0 + 1)
    reader.latest_bar_ms("binance", "perp", "BTC")
    reader.health()
    reader.sentinel_context()
    allowed = {**REQUIRED_COLUMNS, **OPTIONAL_COLUMNS}
    declared = {(table, column) for table, names in allowed.items() for column in names}
    assert {table for table, _ in touched} == set(allowed)
    assert touched <= declared
    assert other_actions == set(), "只有查询，没有写入、建表或附加库"


def test_the_connection_itself_refuses_writes(tmp_path: Path) -> None:
    path = make_market_db(tmp_path / "m.db", bars=[bar(T0)])
    conn, version = open_readonly(path, 1.0)
    assert version == 2
    for sql in ("DELETE FROM bars_1m", "CREATE TABLE x (y)", "PRAGMA user_version = 9"):
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute(sql)
    conn.close()


def test_the_database_is_released_after_every_read(tmp_path: Path) -> None:
    """行情服务升级表结构前要独占整个库，还有别的进程开着就拒绝启动：读完必须立刻放手。"""
    path = make_market_db(tmp_path / "m.db", bars=[bar(T0)])
    reader = _reader(path)
    assert reader.health().ok
    assert reader.bars_1m("binance", "perp", "BTC", T0, T0 + 1)
    upgrader = sqlite3.connect(path, isolation_level=None, timeout=0)
    upgrader.execute("PRAGMA user_version").fetchone()
    upgrader.execute("PRAGMA locking_mode = EXCLUSIVE")
    upgrader.execute("BEGIN IMMEDIATE")  # 读方还占着的话这里立刻报 database is locked
    upgrader.execute("ROLLBACK")
    upgrader.close()
