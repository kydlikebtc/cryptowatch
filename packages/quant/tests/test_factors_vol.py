"""波动与量能族 `V_`：手算夹具，以及每个因子的缺数据行为。"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping

import pytest

from quant.factors.spec import RawResult
from quant.factors.windows import wilder_atr
from quant.rules import RulesError
from quant.series import DAY_MS, HOUR_MS, MINUTE_MS, Bar, Point

from .fakes import BarKey
from .flow_vol_helpers import (
    LIQ_METRICS,
    PERP,
    T,
    assert_missing,
    bar,
    hours,
    noise,
    reader_of,
    run,
    value,
    without,
)

H4: BarKey = ("binance", "perp", "4h")
M15: BarKey = ("binance", "perp", "15m")
MONTH_H = 30 * 24 + 4


# ---------------------------------------------------------------- vol_booster
def test_market_volume_booster_is_read_from_the_exact_slot() -> None:
    metric = "p2.booster.V_mkt24h"
    before = Point(T - HOUR_MS, T - HOUR_MS, 1.0, None)
    now = Point(T, T, 1.4, None)
    assert run("V_mkt24h", reader_of(points={metric: (before, now)})) == RawResult.ok(
        1.4, coverage=1.0, as_of_ms=T
    )
    assert_missing(run("V_mkt24h", reader_of(points={metric: (before,)})), "stale_input")
    assert_missing(run("V_mkt24h", reader_of()), "no_data")


# ---------------------------------------------------------------- vol_atr_pct
def four_hours(count: int, *, width: float = 2.0) -> tuple[Bar, ...]:
    """振幅恒为 `width`、收盘恒为 100 的 4h 条：ATR 恰好等于 `width`。"""
    half = width / 2
    return tuple(bar(k, high=100 + half, low=100 - half, tf="4h") for k in range(count, 0, -1))


def last_quarter(price: float) -> tuple[Bar, ...]:
    return (bar(1, close=price, tf="15m"),)


def test_atr_pct_is_atr_over_price() -> None:
    result = run("V_atr_pct_4h", reader_of({H4: four_hours(30), M15: last_quarter(125.0)}))
    assert value(result) == pytest.approx(2.0 / 125.0 * 100)
    assert (result.coverage, result.as_of_ms) == (1.0, T)


def test_atr_pct_matches_wilder_on_uneven_bars() -> None:
    wobble = noise(31, scale=1.0)
    bars = tuple(
        bar(k, close=100 + wobble(k), high=103 + abs(wobble(k)), low=97, tf="4h")
        for k in range(160, 0, -1)
    )
    atr = wilder_atr(bars[-140:], 14)  # 固定预热 140 根，更早的不许参与
    assert atr is not None
    got = run("V_atr_pct_4h", reader_of({H4: bars, M15: last_quarter(100.0)}))
    assert value(got) == pytest.approx(atr)


def test_atr_pct_missing_cases() -> None:
    bars, price = four_hours(30), last_quarter(100.0)
    assert_missing(run("V_atr_pct_4h", reader_of({H4: bars})), "no_data")
    assert_missing(run("V_atr_pct_4h", reader_of({M15: price})), "no_data")
    stale = (bar(2, tf="15m"),)
    assert_missing(run("V_atr_pct_4h", reader_of({H4: bars, M15: stale})), "stale_input")
    assert_missing(run("V_atr_pct_4h", reader_of({H4: bars[:-1], M15: price})), "stale_input")
    assert_missing(run("V_atr_pct_4h", reader_of({H4: bars[-14:], M15: price})), "low_coverage")
    zero = run("V_atr_pct_4h", reader_of({H4: bars, M15: last_quarter(0.0)}))
    assert_missing(zero, "zero_dispersion")


# ---------------------------------------------------------------- vol_rv_ratio
def swings(count: int, size: Callable[[int], float]) -> tuple[Bar, ...]:
    """第 k 小时的对数收益绝对值为 `size(k)`、正负交替的 1h 条。"""
    price, out = 100.0, []
    for k in range(count, 0, -1):
        price *= math.exp(size(k) if k % 2 else -size(k))
        out.append(bar(k, close=price))
    return tuple(out)


def test_rv_ratio_compares_root_mean_squares() -> None:
    bars = swings(169, lambda k: 0.02 if k <= 24 else 0.01)
    long_rms = math.sqrt((24 * 0.02**2 + 144 * 0.01**2) / 168)
    result = run("V_rv_ratio", reader_of({PERP: bars}))
    assert value(result) == pytest.approx(0.02 / long_rms, rel=1e-9)
    assert (result.coverage, result.as_of_ms) == (1.0, T)
    flat = run("V_rv_ratio", reader_of({PERP: swings(400, lambda k: 0.01)}))
    assert value(flat) == pytest.approx(1.0, rel=1e-9)


def test_rv_ratio_counts_only_returns_between_adjacent_hours() -> None:
    """缺一根条会少两个收益；不许把跨缺口的两小时收益当成一小时的。"""
    bars = swings(169, lambda k: 0.01)
    one = run("V_rv_ratio", reader_of({PERP: without(bars, 5)}))
    assert value(one) == pytest.approx(1.0, rel=1e-9)
    assert one.coverage == pytest.approx(22 / 24)
    two = run("V_rv_ratio", reader_of({PERP: without(bars, 5, 9)}))
    assert_missing(two, "low_coverage")
    assert two.coverage == pytest.approx(20 / 24)


def test_rv_ratio_missing_cases() -> None:
    assert_missing(run("V_rv_ratio", reader_of()), "no_data")
    bars = swings(169, lambda k: 0.01)
    young = run("V_rv_ratio", reader_of({PERP: bars[-100:]}))
    assert_missing(young, "low_coverage")
    assert young.coverage == pytest.approx(99 / 168)
    assert_missing(run("V_rv_ratio", reader_of({PERP: hours(169)})), "zero_dispersion")
    # 近 24 小时没动但一周里动过：0 倍是真实读数，不是缺数据。
    calm = run("V_rv_ratio", reader_of({PERP: swings(169, lambda k: 0.0 if k <= 24 else 0.01)}))
    assert value(calm) == 0.0


# ---------------------------------------------------------------- vol_volume_rel
def test_volume_rel_compares_hourly_means() -> None:
    bars = hours(MONTH_H + 9, vol=lambda k: 30.0 if k <= 4 else (10.0 if k <= MONTH_H else 9e9))
    result = run("V_vol_rel_4h", reader_of({PERP: bars}))
    assert result == RawResult.ok(3.0, coverage=1.0, as_of_ms=T)


def test_volume_rel_gaps_do_not_pull_the_baseline_down() -> None:
    bars = without(hours(MONTH_H, vol=lambda k: 20.0 if k <= 4 else 10.0), *range(50, 150))
    assert value(run("V_vol_rel_4h", reader_of({PERP: bars}))) == pytest.approx(2.0)


def test_volume_rel_missing_cases() -> None:
    bars = hours(MONTH_H)
    assert_missing(run("V_vol_rel_4h", reader_of()), "no_data")
    assert_missing(run("V_vol_rel_4h", reader_of({PERP: without(bars, 1)})), "low_coverage")
    need = 20 * 24
    assert run("V_vol_rel_4h", reader_of({PERP: bars[-(need + 4) :]})).reason is None
    fewer = run("V_vol_rel_4h", reader_of({PERP: bars[-(need + 3) :]}))
    assert_missing(fewer, "short_baseline")
    dead = hours(MONTH_H, vol=lambda k: 5.0 if k <= 4 else 0.0)
    assert_missing(run("V_vol_rel_4h", reader_of({PERP: dead})), "zero_dispersion")


# ---------------------------------------------------------------- vol_range_compress
def test_range_compress_is_the_window_range_in_atr() -> None:
    highs, lows = {3: 107.0}, {20: 99.0, 25: 1.0}  # 第 25 小时在窗口外
    hourly = tuple(
        bar(k, high=highs.get(k, 101.0), low=lows.get(k, 100.0)) for k in range(30, 0, -1)
    )
    result = run("V_range_compress", reader_of({PERP: hourly, H4: four_hours(30)}))
    assert result == RawResult.ok(4.0, coverage=1.0, as_of_ms=T)


def test_range_compress_missing_cases() -> None:
    hourly, h4 = hours(24), four_hours(30)
    assert_missing(run("V_range_compress", reader_of({H4: h4})), "no_data")
    gone = without(hourly, 1, 2, 3)
    assert_missing(run("V_range_compress", reader_of({PERP: gone, H4: h4})), "low_coverage")
    assert_missing(run("V_range_compress", reader_of({PERP: hourly})), "no_data")
    assert_missing(run("V_range_compress", reader_of({PERP: hourly, H4: h4[:-1]})), "stale_input")
    motionless = four_hours(30, width=0.0)
    frozen = run("V_range_compress", reader_of({PERP: hourly, H4: motionless}))
    assert_missing(frozen, "zero_dispersion")


# ---------------------------------------------------------------- vol_liq_burst
HOUR_MIN = 60
WEEK_MIN = 7 * 24 * HOUR_MIN


def minutes(value_at: Callable[[int], float | None], count: int) -> tuple[Point, ...]:
    """距 t 第 m 分钟（1 为最近）的强平额；None 表示那一分钟采集不完整、没有点。"""
    out = []
    for m in range(count, 0, -1):
        usd = value_at(m)
        if usd is not None:
            out.append(Point(T - m * MINUTE_MS, T - (m - 1) * MINUTE_MS, usd, None))
    return tuple(out)


def liq(value_at: Callable[[int], float | None], count: int = HOUR_MIN + WEEK_MIN + 30,
        **special: tuple[Point, ...]) -> Mapping[str, tuple[Point, ...]]:  # fmt: skip
    """四条强平序列；`special` 以「下划线代替冒号」的名字替换其中某条。"""
    same = minutes(value_at, count)
    return {name: special.get(name.replace(":", "_"), same) for name in LIQ_METRICS}


def test_liq_burst_is_the_recent_hour_over_the_hourly_mean() -> None:
    points = liq(lambda m: 50.0 if m <= HOUR_MIN else (10.0 if m <= HOUR_MIN + WEEK_MIN else 9e9))
    result = run("V_liq_burst", reader_of(points=points))
    assert value(result) == pytest.approx(5.0)
    assert (result.coverage, result.as_of_ms) == (1.0, T)


def test_liq_burst_baseline_averages_only_recorded_minutes() -> None:
    """停机的分钟没有点：不许当成 0 把均值拉低。"""
    points = liq(lambda m: None if 2_000 <= m < 6_000 else (30.0 if m <= HOUR_MIN else 10.0))
    assert value(run("V_liq_burst", reader_of(points=points))) == pytest.approx(3.0)


def test_liq_burst_uses_only_minutes_every_series_has() -> None:
    lopsided = minutes(lambda m: None if m % 20 == 0 else (30.0 if m <= HOUR_MIN else 10.0), 10_140)
    points = liq(lambda m: 9e9 if m % 20 == 0 else (30.0 if m <= HOUR_MIN else 10.0),
                 liq_long_usd_bybit=lopsided)  # fmt: skip
    result = run("V_liq_burst", reader_of(points=points))
    assert result.coverage == pytest.approx(57 / 60)
    # 近窗只对现存分钟求和、不放大：57 分钟 × 120 ÷（60 × 40）。
    assert value(result) == pytest.approx(57 * 120 / (60 * 40))


def test_liq_burst_real_zero_differs_from_missing() -> None:
    quiet = liq(lambda m: 0.0 if m <= HOUR_MIN else 10.0)
    assert value(run("V_liq_burst", reader_of(points=quiet))) == 0.0
    nothing = liq(lambda m: 5.0 if m <= HOUR_MIN else 0.0)
    assert_missing(run("V_liq_burst", reader_of(points=nothing)), "zero_dispersion")


def test_liq_burst_missing_cases() -> None:
    assert_missing(run("V_liq_burst", reader_of()), "no_data")
    one_venue = {k: v for k, v in liq(lambda m: 1.0).items() if k.endswith("binance")}
    assert_missing(run("V_liq_burst", reader_of(points=one_venue)), "no_data")
    patchy = liq(lambda m: None if m <= 7 else 1.0)
    gone = run("V_liq_burst", reader_of(points=patchy))
    assert_missing(gone, "low_coverage")
    assert gone.coverage == pytest.approx(53 / 60)
    assert gone.as_of_ms == T - 7 * MINUTE_MS
    need = 3 * DAY_MS // MINUTE_MS
    assert run("V_liq_burst", reader_of(points=liq(lambda m: 1.0, 60 + need))).reason is None
    young = run("V_liq_burst", reader_of(points=liq(lambda m: 1.0, 59 + need)))
    assert_missing(young, "short_baseline")


@pytest.mark.parametrize(
    ("factor_id", "bad"),
    [
        ("V_rv_ratio", {"short_h": 0}),
        ("V_rv_ratio", {"short_h": 200}),
        ("V_vol_rel_4h", {"window_h": -4}),
        ("V_atr_pct_4h", {"atr_tf": "3h"}),
    ],
)
def test_bad_rule_files_fail_loudly(factor_id: str, bad: dict[str, object]) -> None:
    with pytest.raises(RulesError):
        run(factor_id, reader_of(), T, **bad)
