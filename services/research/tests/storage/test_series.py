"""K 线、点序列、游标：幂等、窗口口径、错误转换。"""

import pytest

from quant.series import HOUR_MS, Bar, Point
from research.errors import StorageError
from research.storage.engine import ResearchStore
from research.storage.series import Cursor

T0 = 1_609_459_200_000


def bar(open_ms: int, close: float = 100.0, *, buy: float | None = 4.0) -> Bar:
    sell = None if buy is None else 10.0 - buy
    return Bar(open_ms, open_ms + HOUR_MS, 100.0, 110.0, 90.0, close, 10.0, buy, sell, 1.0)


def test_bars_round_trip_by_close_time_left_open_right_closed(store: ResearchStore) -> None:
    bars = [bar(T0 + i * HOUR_MS) for i in range(4)]
    assert store.series.upsert_bars("binance", "perp", "BTC", "1h", bars) == 4
    got = store.series.read_bars("binance", "perp", "BTC", "1h", T0 + HOUR_MS, T0 + 3 * HOUR_MS)
    assert got == (bars[1], bars[2]), "收盘在窗口左端的不含、在右端的含"
    assert store.series.read_bars("binance", "spot", "BTC", "1h", 0, T0 * 2) == ()
    assert store.series.read_bars("binance", "perp", "ETH", "1h", 0, T0 * 2) == ()


def test_rewriting_a_bar_takes_the_new_value(store: ResearchStore) -> None:
    store.series.upsert_bars("bybit", "perp", "BTC", "1h", [bar(T0, buy=None)])
    store.series.upsert_bars("bybit", "perp", "BTC", "1h", [bar(T0, 105.0, buy=None)])
    (got,) = store.series.read_bars("bybit", "perp", "BTC", "1h", T0, T0 + HOUR_MS)
    assert (got.close, got.buy_base, got.sell_base, got.coverage) == (105.0, None, None, 1.0)


def test_empty_batches_write_nothing(store: ResearchStore) -> None:
    assert store.series.upsert_bars("binance", "perp", "BTC", "1h", []) == 0
    assert store.series.upsert_points("dvol", "BTC", []) == 0


def test_misaligned_or_wrong_length_bars_are_rejected(store: ResearchStore) -> None:
    with pytest.raises(ValueError, match="对齐"):
        store.series.upsert_bars("binance", "perp", "BTC", "1h", [bar(T0 + 1)])
    with pytest.raises(ValueError, match="周期"):
        store.series.upsert_bars("binance", "perp", "BTC", "15m", [bar(T0)])


def test_points_are_read_by_availability_not_by_timestamp(store: ResearchStore) -> None:
    late = Point(T0, T0 + 9 * HOUR_MS, 1.0, None)
    early = Point(T0 + HOUR_MS, T0 + HOUR_MS, 2.0, None)
    store.series.upsert_points("stable_cap_usd", "BTC", [late, early])
    read = store.series.read_points
    assert read("stable_cap_usd", "BTC", T0, T0 + 8 * HOUR_MS) == (early,)
    assert read("stable_cap_usd", "BTC", T0, T0 + 9 * HOUR_MS) == (early, late)
    assert read("stable_cap_usd", "BTC", T0 + HOUR_MS, T0 + 9 * HOUR_MS) == (late,)


def test_text_points_round_trip(store: ResearchStore) -> None:
    point = Point(T0, T0, None, "forming")
    assert store.series.upsert_points("p2.wave.phase", "BTC", [point, point]) == 1
    assert store.series.read_points("p2.wave.phase", "BTC", 0, T0) == (point,)


def test_unregistered_metric_is_rejected(store: ResearchStore) -> None:
    with pytest.raises(ValueError, match="oi_base"):
        store.series.upsert_points("oi_base", "BTC", [Point(T0, T0, 1.0, None)])


def test_cursor_round_trip(store: ResearchStore) -> None:
    assert store.series.cursor("bybit", "bars:x") is None
    store.series.save_cursor(Cursor("bybit", "bars:x", T0, 1))
    store.series.save_cursor(Cursor("bybit", "bars:x", T0 + 5, 2))
    assert store.series.cursor("bybit", "bars:x") == Cursor("bybit", "bars:x", T0 + 5, 2)
    assert store.series.cursor("okx", "bars:x") is None


def test_database_failures_become_storage_errors(store: ResearchStore) -> None:
    with store.engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE r_bars")
        conn.exec_driver_sql("DROP TABLE r_points")
        conn.exec_driver_sql("DROP TABLE r_backfill_cursor")
    with pytest.raises(StorageError, match="upsert_bars"):
        store.series.upsert_bars("binance", "perp", "BTC", "1h", [bar(T0)])
    with pytest.raises(StorageError, match="read_points"):
        store.series.read_points("dvol", "BTC", 0, 1)
    with pytest.raises(StorageError):
        store.series.cursor("a", "b")
    with pytest.raises(StorageError):
        store.series.coverage("BTC")
