"""小时聚合：开高低收、CVD 门槛与 OKX 退化、整点 OI 取点、成本区、窗口与缺口。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import replace

import pytest

from chain.calc.cex import CexHour, aggregate_hours, settled_taker
from chain.calc.mathx import weighted_mean, weighted_quantile
from chain.domain import CexVenue, MktBar1m, OiPoint, TakerPoint
from chain.testing import make_bars, make_oi_points

from .helpers import HOUR, RULES, START_MS

MIN = 60_000
Oi = Sequence[OiPoint]


def _agg(
    bars: Sequence[MktBar1m],
    oi: Oi = (),
    taker: Sequence[TakerPoint] = (),
    *,
    venue: CexVenue = "binance",
    end_ms: int = START_MS + HOUR,
) -> tuple[CexHour, ...]:
    return aggregate_hours(venue, bars, oi, taker, start_ms=START_MS, end_ms=end_ms, rules=RULES)


def _bar(
    minute: int, price: float, *, vol: float = 10.0, buy: float | None = None,
    venue: str = "binance",
) -> MktBar1m:  # fmt: skip
    """单点成交的一分钟：高低收相同，典型价就是 `price`。"""
    sell = None if buy is None else vol - buy
    return MktBar1m(
        venue, "perp", "BTC", START_MS + minute * MIN, price, price, price, price, vol, buy, sell
    )


def test_ohlcv_vwap_and_cvd() -> None:
    bars = [_bar(0, 100.0, vol=1, buy=1), _bar(1, 130.0, vol=2, buy=0), _bar(2, 90.0, vol=1, buy=1)]
    bars += [_bar(m, 110.0, vol=1, buy=0.75) for m in range(3, 60)]
    (item,) = _agg(bars)
    assert (item.open, item.high, item.low, item.close) == (100.0, 130.0, 90.0, 110.0)
    assert item.vol_base == pytest.approx(61.0)
    assert item.vwap == pytest.approx((100 + 260 + 90 + 57 * 110) / 61)
    assert item.cvd_base == pytest.approx(1 - 2 + 1 + 57 * 0.5)
    assert (item.d_oi, item.oi_res) == (None, None)


@pytest.mark.parametrize(("with_flow", "has_cvd"), [(55, True), (54, False)])
def test_cvd_needs_enough_minutes(with_flow: int, has_cvd: bool) -> None:
    bars = [_bar(m, 100.0, buy=6.0 if m < with_flow else None) for m in range(60)]
    (item,) = _agg(bars)
    assert (item.cvd_base is not None) is has_cvd
    assert (item.cost_long is not None) is has_cvd
    assert item.cost_any is not None


def test_okx_falls_back_to_hourly_taker_volume() -> None:
    bars = [_bar(m, 100.0, venue="okx") for m in range(60)]
    points = [
        TakerPoint("okx", "BTC", START_MS, "1h", 700.0, 500.0),
        TakerPoint("okx", "BTC", START_MS + HOUR, "1h", 1.0, 9_999.0),
        TakerPoint("okx", "BTC", START_MS, "5m", 1.0, 2.0),
    ]
    (item,) = _agg(bars, taker=points, venue="okx")
    assert item.cvd_base == pytest.approx(200.0)
    assert item.cost_long is None  # 没有逐分钟买卖量，成本区只能按成交量
    assert _agg(bars, venue="okx")[0].cvd_base is None


def _okx_hour(flow_minutes: int, *, bars_n: int = 60, net: float = 2.0) -> list[MktBar1m]:
    """一小时的 OKX 条：前 `flow_minutes` 分钟有买卖量，每分钟净量 `net`。"""
    buy = 5.0 + net / 2
    return [
        _bar(m, 100.0 + m, buy=buy if m < flow_minutes else None, venue="okx")
        for m in range(bars_n)
    ]


OFFICIAL = TakerPoint("okx", "BTC", START_MS, "1h", 700.0, 972.0)
"""官方 1 小时值：净卖 272，与成交流的方向相反。"""


@pytest.mark.parametrize(
    ("flow_minutes", "expected"),
    [(60, 120.0), (59, -272.0), (57, -272.0), (55, -272.0), (54, -272.0), (0, -272.0)],
)
def test_okx_partial_flow_gives_way_to_the_official_hour(
    flow_minutes: int, expected: float
) -> None:
    """缺一分钟也算残缺：官方值到了就用官方值，60 分钟齐全才用自己的成交流。"""
    (item,) = _agg(_okx_hour(flow_minutes), taker=[OFFICIAL], venue="okx")
    assert item.cvd_base == pytest.approx(expected)


@pytest.mark.parametrize(
    ("total", "bars_n", "kept"),
    [
        (600.0, 60, True),
        (594.0, 60, True),  # 刚好少 1%
        (593.9, 60, False),
        (290.0, 60, False),  # 交易所先挂出来的半截数
        (900.0, 60, True),  # 偏多不是没收全
        (590.0, 59, True),  # K 线缺了一根，按已有的 590 比
        (0.0, 60, False),
    ],
)
def test_a_half_filled_official_hour_does_not_count(total: float, bars_n: int, kept: bool) -> None:
    point = TakerPoint("okx", "BTC", START_MS, "1h", total / 2, total / 2)
    assert settled_taker(_okx_hour(0, bars_n=bars_n), [point]) == ((point,) if kept else ())


def test_settling_looks_only_at_the_same_hour_and_venue() -> None:
    """没有 K 线可比的、别的粒度的，原样留下。"""
    others = (
        TakerPoint("okx", "BTC", START_MS + HOUR, "1h", 1.0, 1.0),
        TakerPoint("okx", "BTC", START_MS, "5m", 1.0, 1.0),
        TakerPoint("bybit", "BTC", START_MS, "1h", 1.0, 1.0),
    )
    assert settled_taker(_okx_hour(60), others) == others


def test_a_missing_bar_also_makes_the_flow_partial() -> None:
    (item,) = _agg(_okx_hour(59, bars_n=59), taker=[OFFICIAL], venue="okx")
    assert item.cvd_base == pytest.approx(-272.0)


@pytest.mark.parametrize(("flow_minutes", "expected"), [(60, 120.0), (55, 110.0), (54, None)])
@pytest.mark.parametrize("venue", ["okx", "bybit"])
def test_without_an_official_hour_the_minute_threshold_still_rules(
    venue: CexVenue, flow_minutes: int, expected: float | None
) -> None:
    bars = [replace(bar, venue=venue) for bar in _okx_hour(flow_minutes)]
    (item,) = _agg(bars, venue=venue)
    assert item.cvd_base == (None if expected is None else pytest.approx(expected))


def test_cost_zones_keep_using_the_minute_flow() -> None:
    """官方值只有整小时一个数，分不出价位：成本区照旧由分钟成交流定。"""
    with_official = _agg(_okx_hour(57), taker=[OFFICIAL], venue="okx")[0]
    alone = _agg(_okx_hour(57), venue="okx")[0]
    assert with_official.cost_long == alone.cost_long is not None
    assert with_official.cost_short == alone.cost_short is not None


def test_cost_zones_use_directional_weights() -> None:
    bars = [_bar(m, 100.0 + m, vol=10.0, buy=9.0 if m < 30 else 1.0) for m in range(60)]
    (item,) = _agg(bars)
    buys = [(100.0 + m, 9.0 if m < 30 else 1.0) for m in range(60)]
    sells = [(price, 10.0 - buy) for price, buy in buys]
    for actual, pairs in ((item.cost_long, buys), (item.cost_short, sells)):
        assert actual is not None
        assert actual.lo == weighted_quantile(pairs, 0.15)
        assert actual.mid == weighted_mean(pairs)
        assert actual.hi == weighted_quantile(pairs, 0.85)
    assert item.cost_long is not None
    assert item.cost_short is not None
    assert item.cost_long.mid < item.cost_short.mid


def test_zero_volume_hour_uses_close() -> None:
    (item,) = _agg([_bar(m, 100.0 + m, vol=0.0, buy=0.0) for m in range(60)])
    assert (item.vwap, item.cost_any, item.cost_long) == (159.0, None, None)


def _hour_bars(count: int = 1) -> tuple[MktBar1m, ...]:
    return make_bars(START_MS, [100.0] * (60 * count))


def test_oi_uses_exact_hour_boundaries() -> None:
    oi = make_oi_points("binance", START_MS, [1_000.0 + 10 * i for i in range(13)])
    (item,) = _agg(_hour_bars(), oi)
    assert (item.oi_start, item.oi_end, item.d_oi, item.oi_res) == (1_000.0, 1_120.0, 120.0, "5m")


def test_five_minute_points_win_over_hourly_at_the_same_instant() -> None:
    hourly = make_oi_points("okx", START_MS, [5_000.0, 6_000.0], res="1h")
    fine = make_oi_points("okx", START_MS, [1_000.0] * 13)
    bars = make_bars(START_MS, [100.0] * 60, venue="okx")
    for mixed in ((*hourly, *fine), (*fine, *hourly)):
        (item,) = _agg(bars, sorted(mixed, key=lambda p: p.ts_ms), venue="okx")
        assert (item.d_oi, item.oi_res) == (0.0, "5m")
    (item,) = _agg(bars, hourly, venue="okx")
    assert (item.d_oi, item.oi_res) == (1_000.0, "1h")


@pytest.mark.parametrize(
    ("offsets", "expected"),
    [
        ((-5, 60), (1.0, 2.0)),  # 期初差 5 分钟，在容差内
        ((-6, 60), (None, 2.0)),
        ((5, 60), (1.0, 2.0)),  # 期初没有更早的点时可以用稍后的
        ((0, 55), (1.0, 2.0)),
        ((0, 54), (1.0, None)),
        ((0, 65), (1.0, None)),  # 期末不许用收盘之后的点（未来数据）
    ],
)
def test_oi_boundary_tolerance(
    offsets: tuple[int, int], expected: tuple[float | None, float | None]
) -> None:
    oi = [
        OiPoint("binance", "BTC", START_MS + minute * MIN, value, value, "5m")
        for minute, value in zip(offsets, (1.0, 2.0), strict=True)
    ]
    (item,) = _agg(_hour_bars(), oi)
    assert (item.oi_start, item.oi_end) == expected


def test_only_complete_hours_and_gaps_are_not_filled() -> None:
    bars = [*_hour_bars(), *make_bars(START_MS + 2 * HOUR, [100.0] * 60)]
    end_ms = START_MS + 3 * HOUR - 1
    assert [h.open_ms for h in _agg(bars, end_ms=end_ms)] == [START_MS]
    opens = [h.open_ms for h in _agg(bars, end_ms=end_ms + 1)]
    assert opens == [START_MS, START_MS + 2 * HOUR]
    assert _agg([], end_ms=end_ms) == ()


def test_other_venues_duplicates_and_out_of_window_bars_are_ignored() -> None:
    bars = list(_hour_bars())
    noise = [
        *make_bars(START_MS - HOUR, [1.0] * 60),
        *[b for bar in bars for b in (bar, bar)],
        *make_bars(START_MS + HOUR, [1.0] * 60),
        *make_bars(START_MS, [1.0] * 60, venue="bybit"),
    ]
    oi = [*make_oi_points("bybit", START_MS, [7.0] * 13)]
    assert _agg(noise, oi) == _agg(bars)


def test_start_must_be_on_the_hour() -> None:
    with pytest.raises(ValueError, match="整点"):
        aggregate_hours(
            "binance", (), (), (), start_ms=START_MS + 1, end_ms=START_MS + HOUR, rules=RULES
        )


def test_truncated_input_gives_a_prefix() -> None:
    closes = [100.0 + math.sin(i / 7) for i in range(60 * 6)]
    bars = make_bars(START_MS, closes)
    oi = [
        p
        for p in make_oi_points("binance", START_MS, [1_000.0 + i for i in range(73)])
        if (p.ts_ms - START_MS) // (5 * MIN) not in (24, 36, 47, 48)  # 挖掉几个点
    ]
    full = _agg(bars, oi, end_ms=START_MS + 6 * HOUR)
    for cut in range(1, 7):
        at_ms = START_MS + cut * HOUR
        seen = _agg(
            [b for b in bars if b.open_ms < at_ms], [p for p in oi if p.ts_ms <= at_ms],
            end_ms=at_ms,
        )  # fmt: skip
        assert seen == full[:cut]
