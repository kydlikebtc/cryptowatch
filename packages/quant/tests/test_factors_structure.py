"""结构族 `S_`：均线偏离、动量、价值区、裸 POC 与 `p2.*` 直读的手算夹具。"""

from __future__ import annotations

import dataclasses
import math

import pytest

from quant.asof import AsOf
from quant.factors._profile import build_profile, poc_bin, value_area
from quant.factors.spec import RawResult
from quant.factors.windows import atr_at
from quant.rules import RulesError
from quant.series import DAY_MS, HOUR_MS, TF_MS, Bar, Tf, bucket_open

from .fakes import BarKey, FakeReader, make_bar
from .pose_world import GRID, MONDAY, build_world, label, params_of, run, snap
from .pose_world import OFFICIAL as T

PX: BarKey = ("binance", "perp", "15m")
M15 = TF_MS["15m"]


def _flat(open_ms: int, px: float, *, vol: float = 1.0, tf: Tf = "15m", half: float = 0.0) -> Bar:
    """收在 `px`、上下各 `half` 的条。"""
    return dataclasses.replace(
        make_bar(open_ms, px, tf=tf, vol=vol, buy=vol / 2), high=px + half, low=px - half
    )


def _priced(px: float, at_ms: int = T) -> Bar:
    return _flat(at_ms - M15, px)


def _atr_bars(tf: Tf, true_range: float, end_ms: int = T, px: float = 60_000.0) -> tuple[Bar, ...]:
    """ATR 恰好等于 `true_range` 的一串条。"""
    last = bucket_open(end_ms, tf)
    return tuple(
        _flat(last - k * TF_MS[tf], px, tf=tf, half=true_range / 2) for k in range(140, 0, -1)
    )


# ------------------------------------------------------------------ 均线偏离
def _daily(*offsets: int, px: float = 60_000.0) -> tuple[Bar, ...]:
    end = bucket_open(T, "1d")
    return tuple(_flat(end - k * DAY_MS, px + (100 if k % 2 else -100), tf="1d") for k in offsets)


def _ma(days: tuple[Bar, ...], px: float = 66_000.0) -> RawResult:
    reader = FakeReader(bar_series={PX: (_priced(px),), ("binance", "perp", "1d"): days})
    return run("S_ma55_dist", reader, T)


def test_ma_distance_uses_the_last_closed_daily_bars() -> None:
    result = _ma(_daily(*range(60, 0, -1)))
    mean = (28 * 60_100 + 27 * 59_900) / 55  # 只取最近 55 根
    assert result.raw == pytest.approx((66_000 / mean - 1) * 100)
    assert (result.coverage, result.as_of_ms) == (1.0, T)


def test_ma_distance_needs_every_daily_bar() -> None:
    short = _ma(_daily(*range(54, 0, -1)))
    assert (short.raw, short.reason) == (None, "low_coverage")
    assert short.coverage == pytest.approx(54 / 55)
    holed = _ma(_daily(*(k for k in range(60, 0, -1) if k != 30)))
    assert (holed.raw, holed.reason) == (None, "low_coverage")
    assert _ma(_daily(*range(60, 1, -1))).reason == "stale_input"
    assert _ma(()).reason == "no_data"
    days = _daily(*range(60, 0, -1))
    no_price = FakeReader(bar_series={("binance", "perp", "1d"): days})
    assert run("S_ma55_dist", no_price, T).reason == "no_data"
    assert _ma(tuple(_flat(b.open_ms, 0.0, tf="1d") for b in days)).reason == "zero_dispersion"


# ------------------------------------------------------------------ 动量
@pytest.mark.parametrize(
    ("factor_id", "tf", "hours", "root"), [("S_mom_24h", "1h", 24, 24), ("S_mom_7d", "4h", 168, 42)]
)
def test_momentum_is_scaled_by_atr_and_root_time(
    factor_id: str, tf: Tf, hours: int, root: int
) -> None:
    prices = (_priced(60_000.0, T - hours * HOUR_MS), _priced(63_000.0))
    reader = FakeReader(bar_series={PX: prices, ("binance", "perp", tf): _atr_bars(tf, 630.0)})
    result = run(factor_id, reader, T)
    assert result.raw == pytest.approx(math.log(1.05) / (0.01 * math.sqrt(root)))
    assert (result.coverage, result.as_of_ms) == (1.0, T)


def test_momentum_without_the_past_price_or_volatility() -> None:
    h1: BarKey = ("binance", "perp", "1h")
    prices = (_priced(60_000.0, T - DAY_MS), _priced(63_000.0))
    no_past = FakeReader(bar_series={PX: prices[1:], h1: _atr_bars("1h", 600.0)})
    assert run("S_mom_24h", no_past, T).reason == "low_coverage"
    frozen = FakeReader(bar_series={PX: prices, h1: _atr_bars("1h", 0.0)})
    assert run("S_mom_24h", frozen, T).reason == "zero_dispersion"
    few = FakeReader(bar_series={PX: prices, h1: _atr_bars("1h", 600.0)[-10:]})
    assert run("S_mom_24h", few, T).reason == "low_coverage"
    zero = FakeReader(bar_series={PX: (_priced(0.0, T - DAY_MS), prices[1]),
                                  h1: _atr_bars("1h", 600.0)})  # fmt: skip
    assert run("S_mom_24h", zero, T).reason == "low_coverage"  # 价格为 0 是坏数据，当缺失


def test_unknown_timeframes_are_a_rules_error() -> None:
    with pytest.raises(RulesError, match="3h"):
        run("S_mom_24h", build_world(), T, atr_tf="3h")


# ------------------------------------------------------------------ 成交量分布
def test_profile_spreads_volume_evenly_over_touched_bins() -> None:
    bars = (_flat(0, 105.0, vol=6.0, half=10.0), _flat(M15, 101.0, vol=1.0),
            _flat(2 * M15, 100.0, vol=0.0))  # fmt: skip
    hist = build_profile(bars, 10.0)  # 95–115 → 档 9、10、11 各 2；101 → 档 10
    assert hist == {9: 2.0, 10: 3.0, 11: 2.0}
    assert poc_bin(hist) == 10
    assert value_area(hist, 10, 70.0) == (9, 10)  # 两侧一样大时先并下方
    assert value_area(hist, 10, 100.0) == (9, 11)


def test_poc_ties_go_to_the_centre_then_lower() -> None:
    assert poc_bin({1: 5.0, 2: 1.0, 5: 5.0, 6: 1.0}) == 5  # 中心 3.5：1 距 2.5、5 距 1.5
    assert poc_bin({1: 5.0, 4: 5.0}) == 1


# 上一完整周里四档的成交量占比 60 / 20 / 12 / 8 → 70% 价值区是 [60,000, 60,050]。
WEEK_LEVELS = ((60_010.0, 60.0), (60_030.0, 20.0), (59_980.0, 12.0), (59_960.0, 8.0))


def _week(px: float, bars: int = 672, at_ms: int = T) -> FakeReader:
    start = MONDAY - 7 * DAY_MS
    week = tuple(
        _flat(start + k * M15, WEEK_LEVELS[k % 4][0], vol=WEEK_LEVELS[k % 4][1])
        for k in range(bars)
    )
    before = _flat(start - M15, 10_000.0, vol=1e9)  # 再上一周的巨量不该混进来
    return FakeReader(bar_series={PX: (before, *week, _priced(px, at_ms))})


@pytest.mark.parametrize(
    ("px", "want"),
    [(60_050.01, "above"), (60_050.0, "inside"), (60_000.0, "inside"), (59_999.99, "below")],
)
def test_value_area_position_of_the_previous_full_week(px: float, want: str) -> None:
    result = run("S_va_pos", _week(px), T)
    assert result == RawResult.category(want, coverage=1.0, as_of_ms=T)


def test_the_week_that_just_closed_counts_as_complete() -> None:
    full = _week(0.0).bar_series[PX][:-1]
    reader = FakeReader(bar_series={PX: full})
    # 周一 00:00：刚收完的那一周就是「上一完整周」，现价是它的最后一根收盘 59,960。
    assert run("S_va_pos", reader, MONDAY).cat == "below"
    # 差一小时还没收完：看的是再上一周，那一周没有足够的数据。
    assert run("S_va_pos", reader, MONDAY - HOUR_MS).reason == "low_coverage"


def test_value_area_needs_a_covered_week_with_volume() -> None:
    assert run("S_va_pos", _week(60_000.0, bars=659), T).reason is None
    thin = run("S_va_pos", _week(60_000.0, bars=658), T)
    assert (thin.cat, thin.reason) == (None, "low_coverage")
    assert thin.coverage == pytest.approx(658 / 672)
    silent = tuple(_flat(MONDAY - k * M15, 60_000.0, vol=0.0) for k in range(672, 0, -1))
    reader = FakeReader(bar_series={PX: (*silent, _priced(60_000.0))})
    assert run("S_va_pos", reader, T).reason == "zero_dispersion"


# ------------------------------------------------------------------ 裸 POC
DAY_END = bucket_open(T, "1d")
DAYS_ONLY = {"lookback_days": 6, "lookback_weeks": 0}


def _path(**prices: float) -> list[Bar]:
    """最近 6 个完整日加今天的 15m 条；默认 66,000，`d3=60_000` 表示倒数第 3 个完整日的价格。"""
    out = []
    for open_ms in range(DAY_END - 6 * DAY_MS, T, M15):
        ago = (DAY_END - 1 - open_ms) // DAY_MS + 1
        out.append(_flat(open_ms, prices.get(f"d{ago}", 66_000.0)))
    return out


def _naked(bars: list[Bar], true_range: float = 1_500.0, **changes: float) -> RawResult:
    reader = FakeReader(
        bar_series={PX: tuple(bars), ("binance", "perp", "4h"): _atr_bars("4h", true_range)}
    )
    return run("S_naked_poc_pull", reader, T, **{**DAYS_ONLY, **changes})


def test_nearest_naked_poc_pulls_with_linear_decay() -> None:
    # 倒数第 6–4 天在 60,000，此后再没回去：只有最靠近现在的那一天是裸的，d = −6,000 ÷ 1,500 = −4。
    result = _naked(_path(d6=60_000.0, d5=60_000.0, d4=60_000.0))
    assert result.raw == pytest.approx(-0.5)
    assert (result.coverage, result.as_of_ms) == (1.0, T)
    above = _naked(_path(d6=60_000.0, d4=69_000.0))
    assert above.raw == pytest.approx(0.75)  # +2 ATR 比 −4 ATR 近


def test_no_naked_poc_or_out_of_reach_is_a_real_zero() -> None:
    nothing = _naked(_path())
    assert (nothing.raw, nothing.reason) == (0.0, None)
    far = _naked(_path(d4=60_000.0), true_range=700.0)
    assert far.raw == 0.0
    assert math.copysign(1.0, far.raw) == 1.0  # 不留 −0.0


@pytest.mark.parametrize(("low", "touched"), [(60_009.99, True), (60_010.0, False)])
def test_a_poc_is_a_price_bin_not_a_point(low: float, touched: bool) -> None:
    bars = _path(d4=60_000.0)
    dip = next(i for i, b in enumerate(bars) if b.open_ms == DAY_END - DAY_MS)
    bars[dip] = dataclasses.replace(bars[dip], low=low)
    assert (_naked(bars).raw == 0.0) is touched


def test_partially_covered_days_never_become_candidates() -> None:
    bars = _path(d4=60_000.0)
    day = [i for i, b in enumerate(bars) if b.close == 60_000.0]
    assert _naked([b for i, b in enumerate(bars) if i not in day[:1]]).raw == pytest.approx(-0.5)
    # 那一天缺 3 根（覆盖 96.9% < 98%）：不够格当候选；整个回看窗口仍够 98%。
    result = _naked([b for i, b in enumerate(bars) if i not in day[:3]])
    assert (result.raw, result.reason) == (0.0, None)


def test_days_without_volume_have_no_poc() -> None:
    bars = [dataclasses.replace(b, vol_base=0.0) if b.close == 60_000.0 else b
            for b in _path(d4=60_000.0)]  # fmt: skip
    assert _naked(bars).raw == 0.0


def test_naked_poc_missing_inputs() -> None:
    bars = _path(d4=60_000.0)
    short = _naked(bars[96:])
    assert (short.raw, short.reason) == (None, "low_coverage")
    assert short.coverage == pytest.approx(1 - 96 / len(bars))
    assert _naked(bars[:-1]).reason == "stale_input"
    assert _naked([]).reason == "no_data"
    assert _naked(bars, true_range=0.0).reason == "zero_dispersion"
    no_atr = FakeReader(bar_series={PX: tuple(bars)})
    assert run("S_naked_poc_pull", no_atr, T, **DAYS_ONLY).reason == "no_data"


def _naive_pull(t_ms: int) -> float:
    """照定义逐条扫描的参照实现：不剪枝、不合并区间。"""
    world, params = build_world(), params_of("S_naked_poc_pull")
    bars = [b for b in world.bar_series[PX] if b.close_ms <= t_ms]
    last = bars[-1].close
    atr = atr_at(AsOf(world, t_ms, strict=True), "binance", "perp", "4h", t_ms,
                 period=14, warmup_bars=140)  # fmt: skip
    assert isinstance(atr, float)
    distances = []
    for tf, count, width in (("1d", 30, 10.0), ("1w", 12, 25.0)):
        kind: Tf = "1d" if tf == "1d" else "1w"
        end = bucket_open(t_ms, kind)
        for _ in range(count):
            start = end - TF_MS[kind]
            poc = poc_bin(build_profile([b for b in bars if start <= b.open_ms < end], width))
            low, high = poc * width, (poc + 1) * width
            if not any(b.low < high and b.high >= low for b in bars if b.open_ms >= end):
                distances.append((low - last) / atr)
            end = start
    if not distances:
        return 0.0
    nearest = min(distances, key=abs)
    return math.copysign(max(0.0, 1 - abs(nearest) / params.num("reach_atr")), nearest)


@pytest.mark.parametrize("t_ms", [*GRID, T - 5 * HOUR_MS, T + 9 * HOUR_MS])
def test_naked_poc_equals_the_naive_definition(t_ms: int) -> None:
    assert run("S_naked_poc_pull", build_world(), t_ms).raw == pytest.approx(_naive_pull(t_ms))


# ------------------------------------------------------------------ p2.* 直读
@pytest.mark.parametrize(
    ("factor_id", "metric"),
    [
        ("S_range_pos_4h", "p2.range4h.pos_pct"),
        ("S_box_age_rel", "p2.range4h.age_rel"),
        ("S_pivot_leg", "p2.pivot.mid.leg"),
        ("S_div_active", "p2.div.active_dir"),
    ],
)
def test_structure_numbers_come_from_the_exact_slot(factor_id: str, metric: str) -> None:
    points = (snap(T - HOUR_MS, 0.7), snap(T, 0.0))
    reader = FakeReader(point_series={metric: points})
    assert run(factor_id, reader, T) == RawResult.ok(0.0, coverage=1.0, as_of_ms=T)
    assert run(factor_id, FakeReader(point_series={metric: points[:1]}), T).reason == "stale_input"


@pytest.mark.parametrize(
    ("factor_id", "metric", "text"),
    [
        ("S_breakout_state", "p2.breakout4h.state", "down.warm.normal.failed"),
        ("S_wave_phase", "p2.wave.phase", "none"),
    ],
)
def test_structure_categories_come_from_the_exact_slot(
    factor_id: str, metric: str, text: str
) -> None:
    reader = FakeReader(point_series={metric: (label(T - HOUR_MS, "x"), label(T, text))})
    assert run(factor_id, reader, T) == RawResult.category(text, coverage=1.0, as_of_ms=T)
    late = FakeReader(point_series={metric: (label(T - HOUR_MS, text),)})
    assert run(factor_id, late, T).reason == "stale_input"
    number = FakeReader(point_series={metric: (snap(T, 1.0),)})
    assert run(factor_id, number, T).reason == "no_data"


# （距 MONDAY 的天数区间, 档宽, 页面算出的 POC / VAL / VAH）
PAGE_LEVELS = (
    ((-7, 0), 25.0, (55_775.0, 55_725.0, 56_850.0)),
    ((-14, -7), 25.0, (57_225.0, 55_550.0, 57_975.0)),
    ((-1, 0), 10.0, (56_160.0, 55_800.0, 56_320.0)),
)


@pytest.mark.parametrize(("days", "width", "want"), PAGE_LEVELS)
def test_profile_equals_the_page_algorithm_on_the_same_bars(
    days: tuple[int, int], width: float, want: tuple[float, float, float]
) -> None:
    """分布算法与页面 structure 块逐值相同；期望值由页面的 `vp_levels` 在同一组条上算出。

    线上两者仍会有小差异：页面合并三所的 1m 条，这里是单所 15m 条（`parity="proxy"`）。
    """
    start, end = (MONDAY + day * DAY_MS for day in days)
    hist = build_profile(
        [b for b in build_world().bar_series[PX] if start <= b.open_ms < end], width
    )
    poc = poc_bin(hist)
    low, high = value_area(hist, poc, 70.0)
    assert (poc * width, low * width, (high + 1) * width) == want
