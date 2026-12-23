"""成交聚合器：按成交时间归桶、去重、乱序、缺口与断线标记、迟到修订。"""

from __future__ import annotations

import pytest

from market.collectors.cex.trade_agg import MINUTE_MS, AggConfig, Trade, TradeAggregator
from market.domain import TradeBucket

T0 = 1_797_658_920_000  # 整分钟
CFG = AggConfig(grace_ms=2_000, revise_minutes=2, max_pending_seqs=50)


def _agg(start_ms: int = T0, *, online: bool = True, config: AggConfig = CFG) -> TradeAggregator:
    agg = TradeAggregator(
        venue="bybit", market="perp", symbol="BTC", start_ms=start_ms, config=config
    )
    if online:
        agg.set_online(start_ms)
    return agg


def _trade(
    tid: str,
    ts_ms: int,
    base: float,
    *,
    buy: bool = True,
    count: int = 1,
    seq: int | None = None,
    seq_first: int | None = None,
) -> Trade:
    first = seq if seq_first is None else seq_first
    return Trade(
        trade_id=tid,
        ts_ms=ts_ms,
        base=base,
        taker_buy=buy,
        count=count,
        seq_first=first,
        seq_last=seq,
    )


def _by_open(buckets: tuple[TradeBucket, ...]) -> dict[int, TradeBucket]:
    return {b.open_ms: b for b in buckets}


def test_sums_taker_buy_and_sell_by_trade_minute() -> None:
    agg = _agg(T0 - MINUTE_MS)  # 上一分钟就已在线，T0 这一分钟是完整的
    assert agg.drain(T0 + 2_000) != ()  # 起始那一分钟先产出
    agg.add(_trade("a", T0 + 1_000, 0.5))
    agg.add(_trade("b", T0 + 2_000, 0.25, buy=False))
    agg.add(_trade("c", T0 + 59_999, 0.1, count=3))
    agg.add(_trade("d", T0 + MINUTE_MS, 9.0))  # 属于下一分钟

    assert agg.drain(T0 + MINUTE_MS + 1_999) == ()  # 宽限期未过
    (bucket,) = agg.drain(T0 + MINUTE_MS + 2_000)

    assert bucket == TradeBucket(
        venue="bybit",
        market="perp",
        symbol="BTC",
        open_ms=T0,
        buy_base=0.6,
        sell_base=0.25,
        trades=5,
        complete=True,
    )


def test_first_partial_minute_is_incomplete() -> None:
    agg = _agg(T0 + 30_000)
    agg.add(_trade("a", T0 + 40_000, 1.0))
    (bucket,) = agg.drain(T0 + MINUTE_MS + 2_000)
    assert bucket.open_ms == T0
    assert bucket.buy_base == 1.0
    assert bucket.complete is False


def test_quiet_minute_yields_zero_bucket_marked_complete() -> None:
    agg = _agg(T0)
    buckets = agg.drain(T0 + 3 * MINUTE_MS + 2_000)
    assert [b.open_ms for b in buckets] == [T0, T0 + MINUTE_MS, T0 + 2 * MINUTE_MS]
    assert [b.complete for b in buckets] == [False, True, True]
    assert all(b.buy_base == 0 and b.sell_base == 0 and b.trades == 0 for b in buckets)


def test_duplicate_trade_ids_are_counted_once() -> None:
    agg = _agg(T0)
    agg.add(_trade("a", T0 + MINUTE_MS + 1, 1.0))
    agg.add(_trade("a", T0 + MINUTE_MS + 1, 1.0))
    buckets = _by_open(agg.drain(T0 + 2 * MINUTE_MS + 2_000))
    assert buckets[T0 + MINUTE_MS].buy_base == 1.0
    assert buckets[T0 + MINUTE_MS].trades == 1
    assert agg.stats.duplicates == 1


def test_out_of_order_trade_within_grace_lands_in_its_own_minute() -> None:
    agg = _agg(T0)
    agg.drain(T0 + MINUTE_MS + 2_000)
    agg.add(_trade("b", T0 + 2 * MINUTE_MS + 100, 2.0))
    agg.add(_trade("a", T0 + 2 * MINUTE_MS - 100, 1.0, buy=False))  # 迟到但该分钟尚未产出
    buckets = _by_open(agg.drain(T0 + 3 * MINUTE_MS + 2_000))
    assert buckets[T0 + MINUTE_MS].sell_base == 1.0
    assert buckets[T0 + MINUTE_MS].complete is True
    assert buckets[T0 + 2 * MINUTE_MS].buy_base == 2.0


def test_late_trade_after_emission_reissues_bucket_as_incomplete() -> None:
    agg = _agg(T0)
    agg.drain(T0 + MINUTE_MS + 2_000)
    agg.add(_trade("a", T0 + MINUTE_MS + 5, 1.0))
    first = _by_open(agg.drain(T0 + 2 * MINUTE_MS + 2_000))
    assert first[T0 + MINUTE_MS].complete is True

    agg.add(_trade("late", T0 + MINUTE_MS + 50_000, 0.5, buy=False))
    (revised,) = agg.drain(T0 + 2 * MINUTE_MS + 3_000)

    assert revised.open_ms == T0 + MINUTE_MS
    assert revised.buy_base == 1.0
    assert revised.sell_base == 0.5
    assert revised.complete is False
    assert agg.stats.revised == 1
    assert agg.drain(T0 + 2 * MINUTE_MS + 4_000) == ()  # 只重发一次


def test_trade_older_than_retention_is_dropped_and_counted() -> None:
    agg = _agg(T0)
    agg.drain(T0 + 5 * MINUTE_MS + 2_000)
    agg.add(_trade("old", T0 + MINUTE_MS + 1, 1.0))
    assert agg.drain(T0 + 5 * MINUTE_MS + 3_000) == ()
    assert agg.stats.late_dropped == 1


def test_trade_before_stream_start_is_ignored() -> None:
    agg = _agg(T0 + 30_000)
    agg.add(_trade("pre", T0 - 1, 1.0))
    (bucket,) = agg.drain(T0 + MINUTE_MS + 2_000)
    assert bucket.trades == 0
    assert agg.stats.late_dropped == 0


def test_offline_window_marks_every_touched_minute_incomplete() -> None:
    agg = _agg(T0)
    agg.drain(T0 + MINUTE_MS + 2_000)
    agg.add(_trade("a", T0 + MINUTE_MS + 10_000, 1.0))
    agg.set_offline(T0 + MINUTE_MS + 20_000)
    # 断线期间也照常产出，但不许当成完整的 0
    during = _by_open(agg.drain(T0 + 3 * MINUTE_MS + 2_000))
    assert during[T0 + MINUTE_MS].complete is False
    assert during[T0 + MINUTE_MS].buy_base == 1.0
    assert during[T0 + 2 * MINUTE_MS].complete is False
    assert during[T0 + 2 * MINUTE_MS].trades == 0

    agg.set_online(T0 + 3 * MINUTE_MS + 10_000)
    after = _by_open(agg.drain(T0 + 5 * MINUTE_MS + 2_000))
    assert after[T0 + 3 * MINUTE_MS].complete is False  # 重连那一分钟只覆盖了后半段
    assert after[T0 + 4 * MINUTE_MS].complete is True


def test_set_offline_keeps_the_earliest_start() -> None:
    agg = _agg(T0)
    agg.drain(T0 + MINUTE_MS + 2_000)
    agg.set_offline(T0 + MINUTE_MS + 59_000)
    agg.set_offline(T0 + 2 * MINUTE_MS + 30_000)  # 重复的断线事件不许把起点往后挪
    agg.set_online(T0 + 2 * MINUTE_MS + 40_000)
    buckets = _by_open(agg.drain(T0 + 4 * MINUTE_MS + 2_000))
    assert buckets[T0 + MINUTE_MS].complete is False
    assert buckets[T0 + 2 * MINUTE_MS].complete is False
    assert buckets[T0 + 3 * MINUTE_MS].complete is True


def test_reconnect_gap_reissues_already_emitted_minute() -> None:
    agg = _agg(T0)
    agg.drain(T0 + 2 * MINUTE_MS + 2_000)  # T0+1m 已作为完整桶产出
    agg.set_offline(T0 + MINUTE_MS + 50_000)  # 事后才发现那时就没数据了
    (revised,) = agg.drain(T0 + 2 * MINUTE_MS + 3_000)
    assert revised.open_ms == T0 + MINUTE_MS
    assert revised.complete is False


def test_sequence_gap_marks_minutes_between_neighbours_incomplete() -> None:
    agg = _agg(T0)
    agg.drain(T0 + MINUTE_MS + 2_000)
    agg.add(_trade("1", T0 + MINUTE_MS + 1_000, 1.0, seq=1))
    agg.add(_trade("2", T0 + MINUTE_MS + 2_000, 1.0, seq=2))
    agg.add(_trade("5", T0 + 2 * MINUTE_MS + 3_000, 1.0, seq=5))  # 3、4 丢了
    agg.add(_trade("6", T0 + 3 * MINUTE_MS + 1_000, 1.0, seq=6))
    buckets = _by_open(agg.drain(T0 + 4 * MINUTE_MS + 2_000))
    assert buckets[T0 + MINUTE_MS].complete is False
    assert buckets[T0 + 2 * MINUTE_MS].complete is False
    assert buckets[T0 + 3 * MINUTE_MS].complete is True
    assert agg.stats.seq_gaps == 1


def test_sequence_gap_filled_before_emission_keeps_bucket_complete() -> None:
    agg = _agg(T0)
    agg.drain(T0 + MINUTE_MS + 2_000)
    agg.add(_trade("1", T0 + MINUTE_MS + 1_000, 1.0, seq=1))
    agg.add(_trade("3", T0 + MINUTE_MS + 3_000, 1.0, seq=3))
    agg.add(_trade("2", T0 + MINUTE_MS + 2_000, 1.0, seq=2))  # 乱序补上
    buckets = _by_open(agg.drain(T0 + 2 * MINUTE_MS + 2_000))
    assert buckets[T0 + MINUTE_MS].complete is True
    assert buckets[T0 + MINUTE_MS].buy_base == 3.0


def test_aggregated_trade_uses_its_first_sequence_for_gap_check() -> None:
    agg = _agg(T0)
    agg.drain(T0 + MINUTE_MS + 2_000)
    agg.add(_trade("10", T0 + MINUTE_MS + 1_000, 1.0, seq=10))
    agg.add(_trade("13", T0 + MINUTE_MS + 2_000, 1.0, seq=13, seq_first=11, count=3))
    agg.add(_trade("15", T0 + MINUTE_MS + 3_000, 1.0, seq=15, seq_first=15))  # 14 丢了
    buckets = _by_open(agg.drain(T0 + 2 * MINUTE_MS + 2_000))
    assert buckets[T0 + MINUTE_MS].complete is False
    assert agg.stats.seq_gaps == 1


def test_sequence_gap_found_after_emission_reissues_bucket() -> None:
    agg = _agg(T0)
    agg.drain(T0 + MINUTE_MS + 2_000)
    agg.add(_trade("1", T0 + MINUTE_MS + 59_000, 1.0, seq=1))
    assert _by_open(agg.drain(T0 + 2 * MINUTE_MS + 2_000))[T0 + MINUTE_MS].complete is True
    agg.add(_trade("3", T0 + 2 * MINUTE_MS + 5_000, 1.0, seq=3))
    (revised,) = agg.drain(T0 + 2 * MINUTE_MS + 6_000)
    assert revised.open_ms == T0 + MINUTE_MS
    assert revised.complete is False


def test_huge_sequence_gap_is_flagged_without_tracking_each_id() -> None:
    agg = _agg(T0)
    agg.drain(T0 + MINUTE_MS + 2_000)
    agg.add(_trade("1", T0 + MINUTE_MS + 1_000, 1.0, seq=1))
    agg.add(_trade("x", T0 + MINUTE_MS + 2_000, 1.0, seq=10_000))
    agg.add(_trade("2", T0 + MINUTE_MS + 1_500, 1.0, seq=2))  # 补回一个也恢复不了
    buckets = _by_open(agg.drain(T0 + 2 * MINUTE_MS + 2_000))
    assert buckets[T0 + MINUTE_MS].complete is False


def test_anchor_and_reconnect_reset_the_expected_sequence() -> None:
    agg = _agg(T0)
    agg.drain(T0 + MINUTE_MS + 2_000)
    agg.anchor(100, T0 + MINUTE_MS + 500)
    agg.add(_trade("101", T0 + MINUTE_MS + 1_000, 1.0, seq=101))
    assert agg.stats.seq_gaps == 0
    agg.anchor(100, T0 + MINUTE_MS + 500)  # 回放旧锚点不许把期望序号往回拨
    agg.add(_trade("102", T0 + MINUTE_MS + 1_500, 1.0, seq=102))
    assert agg.stats.seq_gaps == 0

    agg.set_offline(T0 + 2 * MINUTE_MS + 1_000)
    agg.set_online(T0 + 2 * MINUTE_MS + 2_000)
    agg.add(_trade("500", T0 + 2 * MINUTE_MS + 3_000, 1.0, seq=500))  # 断线期间的缺口已按时间标记
    assert agg.stats.seq_gaps == 0
    buckets = _by_open(agg.drain(T0 + 4 * MINUTE_MS + 2_000))
    assert buckets[T0 + MINUTE_MS].complete is True
    assert buckets[T0 + 2 * MINUTE_MS].complete is False
    assert buckets[T0 + 3 * MINUTE_MS].complete is True


def test_anchor_ahead_of_the_expected_sequence_reveals_a_gap() -> None:
    agg = _agg(T0)
    agg.drain(T0 + MINUTE_MS + 2_000)
    agg.add(_trade("1", T0 + MINUTE_MS + 1_000, 1.0, seq=1))
    agg.anchor(3, T0 + MINUTE_MS + 2_000)  # 锚点说已经到 3 了：2 没收到
    buckets = _by_open(agg.drain(T0 + 2 * MINUTE_MS + 2_000))
    assert buckets[T0 + MINUTE_MS].complete is False
    assert agg.stats.seq_gaps == 1


def test_explicit_gap_mark_and_config_validation() -> None:
    agg = _agg(T0)
    agg.drain(T0 + MINUTE_MS + 2_000)
    agg.mark_gap(T0 + MINUTE_MS + 5_000, T0 + MINUTE_MS + 5_000)
    buckets = _by_open(agg.drain(T0 + 3 * MINUTE_MS + 2_000))
    assert buckets[T0 + MINUTE_MS].complete is False
    assert buckets[T0 + 2 * MINUTE_MS].complete is True
    with pytest.raises(ValueError, match="不能为负"):
        AggConfig(grace_ms=-1)
