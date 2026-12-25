"""calc/_bars：1m → 高周期聚合（UTC 对齐、只出已收盘、缺分钟规则）与共用的 ATR / 均量。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from market.calc._bars import (
    MINUTE_MS,
    aggregate_bars,
    atr_init,
    atr_step,
    avg_volume,
    bucket_start,
    closed_until,
    from_htf,
    merge_history,
    pending_bars,
)
from market.calc.kpi import wilder_atr
from market.domain import Bar1m, BarHtf
from market.domain_p2 import TIMEFRAME_MS, TIMEFRAMES, BarAgg, PartialFlow, Timeframe

H = 3_600_000
D = 24 * H


def ms(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp() * 1000)


T0 = ms("2026-12-14T00:00")  # 周一


def bar(open_ms: int, close: float = 100.0, *, spread: float = 1.0, vol: float = 2.0,
        buy: float | None = 1.5, sell: float | None = 0.5) -> Bar1m:  # fmt: skip
    return Bar1m("binance", "perp", "BTC", open_ms, close - 0.5, close + spread, close - spread,
                 close, vol, buy, sell)  # fmt: skip


def minutes(start_ms: int, count: int, **kwargs: float) -> list[Bar1m]:
    return [bar(start_ms + i * MINUTE_MS, 100.0 + i, **kwargs) for i in range(count)]


# ---------------------------------------------------------------- 对齐
@pytest.mark.parametrize(
    ("timeframe", "moment", "expected"),
    [
        ("15m", "2026-12-19T10:14:59", "2026-12-19T10:00"),
        ("15m", "2026-12-19T10:15:00", "2026-12-19T10:15"),
        ("1h", "2026-12-19T10:59:59", "2026-12-19T10:00"),
        ("4h", "2026-12-19T10:00:00", "2026-12-19T08:00"),
        ("4h", "2026-12-19T23:59:00", "2026-12-19T20:00"),
        ("1d", "2026-12-19T23:59:00", "2026-12-19T00:00"),
        ("1w", "2026-12-19T10:00:00", "2026-12-14T00:00"),  # 周六 → 本周一
        ("1w", "2026-12-14T00:00:00", "2026-12-14T00:00"),
        ("1w", "2026-12-13T23:59:00", "2026-12-07T00:00"),  # 周日 → 上周一
    ],
)
def test_bucket_start_is_utc_aligned(timeframe: Timeframe, moment: str, expected: str) -> None:
    assert bucket_start(ms(moment), timeframe) == ms(expected)


def test_timeframe_table() -> None:
    assert TIMEFRAMES == ("15m", "1h", "4h", "1d", "1w")
    assert [TIMEFRAME_MS[t] // MINUTE_MS for t in TIMEFRAMES] == [15, 60, 240, 1440, 10080]


# ---------------------------------------------------------------- 聚合
def test_full_bucket_ohlcv_and_flow() -> None:
    bars = minutes(T0, 60)
    (agg,) = aggregate_bars(bars, "1h", until_ms=T0 + H, min_coverage=0.9)
    assert agg == BarAgg(
        venue="binance", market="perp", symbol="BTC", timeframe="1h", open_ms=T0,
        open=99.5, high=160.0, low=99.0, close=159.0,
        vol_base=120.0, buy_base=90.0, sell_base=30.0, minutes=60,
    )  # fmt: skip
    assert agg.close_ms == T0 + H
    assert agg.net_base == 60.0
    assert agg.expected_minutes == 60


def test_only_closed_buckets_are_emitted() -> None:
    bars = minutes(T0, 150)  # 2.5 小时
    assert [b.open_ms for b in aggregate_bars(bars, "1h", until_ms=T0 + 150 * MINUTE_MS,
                                             min_coverage=0.9)] == [T0, T0 + H]  # fmt: skip
    # 同样的数据，时钟还没走到第二个小时的收盘：只出第一根（哪怕该小时的 60 根都在）
    assert len(aggregate_bars(bars, "1h", until_ms=T0 + 2 * H - 1, min_coverage=0.9)) == 1
    assert aggregate_bars(bars, "1h", until_ms=T0 + H - 1, min_coverage=0.9) == ()
    assert aggregate_bars(bars, "4h", until_ms=T0 + 150 * MINUTE_MS, min_coverage=0.9) == ()


def test_no_lookahead_prefix_property() -> None:
    """截到 T 的数据聚合出来的条，是全量数据聚合结果的前缀。"""
    bars = minutes(T0, 600)
    full = aggregate_bars(bars, "15m", until_ms=closed_until(bars, T0 + 30 * D), min_coverage=0.9)
    for cut in (1, 14, 15, 16, 299, 300, 451):
        part = bars[:cut]
        got = aggregate_bars(part, "15m", until_ms=closed_until(part, T0 + 30 * D),
                             min_coverage=0.9)  # fmt: skip
        assert got == full[: len(got)]
        assert len(got) == cut // 15


def test_closed_until_uses_data_watermark_and_clock() -> None:
    bars = minutes(T0, 59)  # 最后一根 00:58
    assert closed_until(bars, T0 + 2 * H) == T0 + 59 * MINUTE_MS
    assert closed_until(bars, T0 + 30 * MINUTE_MS) == T0 + 30 * MINUTE_MS
    assert closed_until([], T0) == 0
    # 00:59 还没入库：这一小时不算收盘
    assert aggregate_bars(bars, "1h", until_ms=closed_until(bars, T0 + 2 * H),
                          min_coverage=0.9) == ()  # fmt: skip


def test_missing_minutes_within_tolerance_are_skipped_not_filled() -> None:
    bars = [b for i, b in enumerate(minutes(T0, 60)) if i not in (0, 30, 59)]
    (agg,) = aggregate_bars(bars, "1h", until_ms=T0 + H, min_coverage=0.9)
    assert agg.minutes == 57
    assert agg.open == bars[0].open  # 第一根现存的条
    assert agg.close == bars[-1].close
    assert agg.vol_base == pytest.approx(57 * 2.0)  # 只加现存的，不按比例放大
    assert agg.buy_base == pytest.approx(57 * 1.5)


def test_bucket_below_coverage_is_dropped() -> None:
    first = minutes(T0, 60)
    second = minutes(T0 + H, 60)[:53]  # 53 / 60 < 0.9
    third = minutes(T0 + 2 * H, 60)
    out = aggregate_bars(first + second + third, "1h", until_ms=T0 + 3 * H, min_coverage=0.9)
    assert [b.open_ms for b in out] == [T0, T0 + 2 * H]
    kept = aggregate_bars(first + second + third, "1h", until_ms=T0 + 3 * H, min_coverage=0.88)
    assert [b.minutes for b in kept] == [60, 53, 60]


def test_empty_bucket_is_a_gap() -> None:
    bars = minutes(T0, 60) + minutes(T0 + 3 * H, 60)
    out = aggregate_bars(bars, "1h", until_ms=T0 + 4 * H, min_coverage=0.9)
    assert [b.open_ms for b in out] == [T0, T0 + 3 * H]


def test_partial_first_bucket_is_dropped() -> None:
    bars = minutes(T0 + 40 * MINUTE_MS, 80)  # 00:40 起
    out = aggregate_bars(bars, "1h", until_ms=T0 + 2 * H, min_coverage=0.9)
    assert [b.open_ms for b in out] == [T0 + H]


def test_flow_is_none_when_any_minute_lacks_it() -> None:
    bars = minutes(T0, 60)
    bars[17] = bar(bars[17].open_ms, buy=None, sell=None)
    (agg,) = aggregate_bars(bars, "1h", until_ms=T0 + H, min_coverage=0.9)
    assert (agg.buy_base, agg.sell_base, agg.net_base) == (None, None, None)
    assert agg.vol_base == pytest.approx(120.0)


def test_partial_flow_splits_the_known_net_from_the_unknown_volume() -> None:
    bars = minutes(T0, 60)
    bars[17] = bar(bars[17].open_ms, vol=7.0, buy=None, sell=None)
    (agg,) = aggregate_bars(bars, "1h", until_ms=T0 + H, min_coverage=0.9)
    assert agg.net_base is None  # 要求完整的地方（背离等）照旧当作没有
    assert agg.partial_flow == PartialFlow(net_base=59 * 1.0, gap_vol_base=7.0, minutes=59)
    assert agg.flow_coverage == pytest.approx(59 / 60)


def test_missing_bars_lower_the_flow_coverage_too() -> None:
    bars = [b for i, b in enumerate(minutes(T0, 60)) if i not in (10, 11)]
    bars[20] = bar(bars[20].open_ms, buy=None, sell=None)
    (agg,) = aggregate_bars(bars, "1h", until_ms=T0 + H, min_coverage=0.9)
    assert agg.flow_coverage == pytest.approx(57 / 60)


def test_no_partial_flow_when_every_or_no_minute_has_it() -> None:
    (full,) = aggregate_bars(minutes(T0, 60), "1h", until_ms=T0 + H, min_coverage=0.9)
    assert (full.partial_flow, full.flow_coverage) == (None, None)
    bare = [bar(b.open_ms, buy=None, sell=None) for b in minutes(T0, 60)]
    (none,) = aggregate_bars(bare, "1h", until_ms=T0 + H, min_coverage=0.9)
    assert (none.partial_flow, none.flow_coverage) == (None, None)


def test_week_and_day_buckets() -> None:
    bars = minutes(T0 - D, 8 * 1440)  # 周日 00:00 起 8 天
    days = aggregate_bars(bars, "1d", until_ms=T0 + 7 * D, min_coverage=0.9)
    assert [b.open_ms for b in days] == [T0 - D + i * D for i in range(8)]
    weeks = aggregate_bars(bars, "1w", until_ms=T0 + 7 * D, min_coverage=0.9)
    assert [(b.open_ms, b.minutes) for b in weeks] == [(T0, 10080)]  # 只有周日一天的那一周被丢弃
    assert weeks[0].open == bars[1440].open
    assert weeks[0].close == bars[-1].close


def test_empty_input() -> None:
    assert aggregate_bars([], "4h", until_ms=T0, min_coverage=0.9) == ()


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda b: [b[1], b[0], *b[2:]], "升序"),
        (lambda b: [b[0], b[0], *b[1:]], "升序"),
        (lambda b: [*b, Bar1m("bybit", "perp", "BTC", b[-1].open_ms + MINUTE_MS, 1, 1, 1, 1, 1)],
         "同一序列"),
        (lambda b: [*b, bar(b[-1].open_ms + MINUTE_MS + 1)], "整分钟"),
    ],
)  # fmt: skip
def test_invalid_input_is_rejected(mutate: object, message: str) -> None:
    bars = mutate(minutes(T0, 5))  # type: ignore[operator]
    with pytest.raises(ValueError, match=message):
        aggregate_bars(bars, "15m", until_ms=T0 + H, min_coverage=0.9)


@pytest.mark.parametrize("coverage", [0.0, -0.1, 1.01])
def test_invalid_coverage_is_rejected(coverage: float) -> None:
    with pytest.raises(ValueError, match="min_coverage"):
        aggregate_bars(minutes(T0, 5), "15m", until_ms=T0 + H, min_coverage=coverage)


def test_inputs_are_not_mutated() -> None:
    bars = minutes(T0, 60)
    snapshot = list(bars)
    aggregate_bars(bars, "15m", until_ms=T0 + H, min_coverage=0.9)
    assert bars == snapshot


# ---------------------------------------------------------------- 高周期历史
def _htf(interval: str, open_ms: int, close: float) -> BarHtf:
    return BarHtf("binance", "perp", "BTC", interval, open_ms, close - 1, close + 2, close - 2,  # type: ignore[arg-type]
                  close, 10.0)  # fmt: skip


def test_from_htf_and_merge_history() -> None:
    history = from_htf(
        [_htf("1d", T0 - 2 * D, 90.0), _htf("1d", T0 - D, 91.0), _htf("1d", T0, 92.0)]
    )
    assert [b.timeframe for b in history] == ["1d"] * 3
    assert history[0].minutes == 1440
    assert history[0].buy_base is None
    aggregated = aggregate_bars(minutes(T0, 2 * 1440), "1d", until_ms=T0 + 2 * D, min_coverage=0.9)
    merged = merge_history(history, aggregated)
    assert [b.open_ms for b in merged] == [T0 - 2 * D, T0 - D, T0, T0 + D]
    assert merged[2] is aggregated[0], "同一根以 1m 聚合的为准（带买卖量）"
    assert merge_history((), aggregated) == aggregated
    assert merge_history(history, ()) == history
    with pytest.raises(ValueError, match="周期"):
        merge_history(history, aggregate_bars(minutes(T0, 60), "1h", until_ms=T0 + H,
                                              min_coverage=0.9))  # fmt: skip
    with pytest.raises(ValueError, match="周期"):
        from_htf([_htf("1d", T0, 1.0), _htf("4h", T0 + D, 1.0)])
    assert from_htf([]) == ()


def test_pending_bars_filters_by_cursor() -> None:
    bars = aggregate_bars(minutes(T0, 240), "1h", until_ms=T0 + 4 * H, min_coverage=0.9)
    assert pending_bars(bars, -1) == bars
    assert pending_bars(bars, T0 + H) == bars[2:]
    assert pending_bars(bars, T0 + 3 * H) == ()


# ---------------------------------------------------------------- ATR 与均量
def _aggs(count: int) -> tuple[BarAgg, ...]:
    out = []
    for i in range(count):
        close = 100.0 + (i * 7 % 11) - i * 0.3
        out.append(BarAgg("binance", "perp", "BTC", "4h", T0 + i * 4 * H, close - 1,
                          close + 2 + i % 3, close - 3, close, 10.0 + i, minutes=240))  # fmt: skip
    return tuple(out)


def test_incremental_atr_matches_wilder() -> None:
    bars = _aggs(40)
    state = atr_init(14)
    assert state.value is None
    for i, item in enumerate(bars, start=1):
        state = atr_step(state, item)
        htf = [BarHtf(b.venue, b.market, b.symbol, "4h", b.open_ms, b.open, b.high, b.low,
                      b.close, b.vol_base) for b in bars[:i]]  # fmt: skip
        expected = wilder_atr(htf, 14)
        if expected is None:
            assert state.value is None
        else:
            assert state.value == pytest.approx(expected, rel=1e-12)
    assert state.count == 39
    assert state.prev_close == bars[-1].close
    with pytest.raises(ValueError, match="period"):
        atr_init(0)


def test_avg_volume_uses_only_bars_before_the_cutoff() -> None:
    bars = _aggs(30)
    cutoff = bars[20].open_ms
    window = 10 * 4 * H
    expected = sum(b.vol_base for b in bars[10:20]) / 10
    assert avg_volume(bars, before_ms=cutoff, window_ms=window, min_bars=10) == expected
    assert avg_volume(bars, before_ms=cutoff, window_ms=window, min_bars=11) is None
    assert avg_volume(bars, before_ms=bars[0].open_ms, window_ms=window, min_bars=1) is None
    assert avg_volume((), before_ms=cutoff, window_ms=window, min_bars=1) is None
    with pytest.raises(ValueError, match="min_bars"):
        avg_volume(bars, before_ms=cutoff, window_ms=window, min_bars=0)
