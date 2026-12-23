"""1m 条 / 成交流桶 / 高周期 K 线：幂等 upsert、窗口、买卖量补齐、聚合。"""

from __future__ import annotations

import pytest

from market.domain import Bar1m, BarHtf, ClosePoint, FlowHour, TradeBucket
from market.ports import Store
from market.storage.db import UPSERT_CHUNK_ROWS
from market.storage.repo import MarketRepo

MIN = 60_000
HOUR = 60 * MIN
T0 = 1_797_674_400_000  # 整点


def bar(i: int, *, venue: str = "bybit", buy: float | None = None, close: float = 100.0) -> Bar1m:
    sell = None if buy is None else buy / 2
    return Bar1m(venue, "perp", "BTC", T0 + i * MIN, 99.0, 101.0, 98.0, close + i, 10.0, buy, sell)  # type: ignore[arg-type]


def bucket(i: int, *, complete: bool = True, buy: float = 4.0) -> TradeBucket:
    return TradeBucket("bybit", "perp", "BTC", T0 + i * MIN, buy, 1.0, 7, complete)


def test_repo_satisfies_store_protocol(repo: MarketRepo) -> None:
    store: Store = repo
    assert store.bars_1m("bybit", "perp", "BTC", 0, T0) == ()


def test_upsert_is_idempotent_and_last_write_wins(repo: MarketRepo) -> None:
    assert repo.upsert_bars_1m([bar(0), bar(1)]) == 2
    assert repo.upsert_bars_1m([bar(1, close=500.0)]) == 1
    assert repo.upsert_bars_1m([]) == 0
    bars = repo.bars_1m("bybit", "perp", "BTC", T0, T0 + 10 * MIN)
    assert [b.open_ms for b in bars] == [T0, T0 + MIN]
    assert bars[1].close == 501.0
    assert repo.count_bars_1m("bybit", "perp", "BTC", T0, T0 + 10 * MIN) == 2


def test_duplicate_keys_in_one_batch_keep_the_later_row(repo: MarketRepo) -> None:
    assert repo.upsert_bars_1m([bar(0, close=1.0), bar(0, close=2.0)]) == 1
    assert repo.bars_1m("bybit", "perp", "BTC", T0, T0 + MIN)[0].close == 2.0


def test_bulk_upsert_spans_several_chunks(repo: MarketRepo) -> None:
    count = UPSERT_CHUNK_ROWS + 10
    assert repo.upsert_bars_1m([bar(i) for i in range(count)]) == count
    assert repo.count_bars_1m("bybit", "perp", "BTC", T0, T0 + count * MIN) == count
    assert repo.bar_1m_bounds("bybit", "perp", "BTC") == (T0, T0 + (count - 1) * MIN)


def test_window_is_half_open_and_series_are_isolated(repo: MarketRepo) -> None:
    repo.upsert_bars_1m([bar(0), bar(1), bar(2), bar(1, venue="okx")])
    window = repo.bars_1m("bybit", "perp", "BTC", T0 + MIN, T0 + 2 * MIN)
    assert [b.open_ms for b in window] == [T0 + MIN]
    assert repo.bars_1m("bybit", "spot", "BTC", T0, T0 + HOUR) == ()
    assert repo.bars_1m("bybit", "perp", "ETH", T0, T0 + HOUR) == ()
    assert repo.bar_1m_bounds("okx", "perp", "BTC") == (T0 + MIN, T0 + MIN)
    assert repo.bar_1m_bounds("coinbase", "spot", "BTC") is None


def test_bars_take_buy_sell_from_complete_buckets_only(repo: MarketRepo) -> None:
    repo.upsert_bars_1m([bar(0), bar(1), bar(2), bar(3, buy=8.0)])
    written = repo.upsert_trade_buckets([bucket(0), bucket(1, complete=False), bucket(3, buy=99.0)])
    assert written == 3
    bars = repo.bars_1m("bybit", "perp", "BTC", T0, T0 + HOUR)
    assert (bars[0].buy_base, bars[0].sell_base) == (4.0, 1.0)
    assert (bars[1].buy_base, bars[1].sell_base) == (None, None)  # 不完整的桶不并入
    assert (bars[2].buy_base, bars[2].sell_base) == (None, None)  # 没有桶
    assert (bars[3].buy_base, bars[3].sell_base) == (8.0, 4.0)  # 条自带的优先
    assert bars[0].net_base == 3.0


def test_bucket_becoming_complete_overwrites_the_earlier_one(repo: MarketRepo) -> None:
    repo.upsert_bars_1m([bar(0)])
    repo.upsert_trade_buckets([bucket(0, complete=False)])
    repo.upsert_trade_buckets([bucket(0, complete=True, buy=6.0)])
    assert repo.bars_1m("bybit", "perp", "BTC", T0, T0 + MIN)[0].buy_base == 6.0


def test_closes_sampled_keeps_only_step_multiples(repo: MarketRepo) -> None:
    repo.upsert_bars_1m([bar(i) for i in range(12) if i != 5])
    points = repo.closes_sampled("bybit", "perp", "BTC", T0, T0 + HOUR, 5 * MIN)
    assert points == (ClosePoint(T0, 100.0), ClosePoint(T0 + 10 * MIN, 110.0))
    with pytest.raises(ValueError, match="step_ms"):
        repo.closes_sampled("bybit", "perp", "BTC", T0, T0 + HOUR, 0)


def test_flow_hours_aggregate_minutes_with_buy_sell(repo: MarketRepo) -> None:
    repo.upsert_bars_1m([bar(i, buy=2.0) for i in range(3)])  # 第一个小时：条自带
    repo.upsert_bars_1m([bar(60), bar(61), bar(62)])  # 第二个小时：靠桶补
    repo.upsert_trade_buckets([bucket(60), bucket(61, complete=False)])
    repo.upsert_bars_1m([bar(120)])  # 第三个小时：没有买卖量 → 不返回
    hours = repo.flow_hours("bybit", "perp", "BTC", T0, T0 + 3 * HOUR)
    assert hours == (FlowHour(T0, 6.0, 3.0, 3), FlowHour(T0 + HOUR, 4.0, 1.0, 1))
    assert repo.flow_hours("bybit", "perp", "BTC", T0 + HOUR, T0 + 2 * HOUR) == (hours[1],)


def test_htf_bars_return_latest_limit_ascending(repo: MarketRepo) -> None:
    def htf(i: int, interval: str = "1h") -> BarHtf:
        return BarHtf("binance", "perp", "BTC", interval, T0 + i * HOUR, 1, 2, 0.5, 1.5 + i, 9)  # type: ignore[arg-type]

    assert repo.upsert_bars_htf([htf(i) for i in range(5)] + [htf(0, "4h")]) == 6
    assert repo.upsert_bars_htf([htf(4)]) == 1
    latest = repo.bars_htf("binance", "perp", "BTC", "1h", 3)
    assert [b.open_ms for b in latest] == [T0 + 2 * HOUR, T0 + 3 * HOUR, T0 + 4 * HOUR]
    assert latest[0].interval == "1h"
    assert len(repo.bars_htf("binance", "perp", "BTC", "4h", 10)) == 1
    assert repo.bars_htf("binance", "perp", "BTC", "1d", 10) == ()
    assert repo.bars_htf("binance", "perp", "BTC", "1h", 0) == ()
