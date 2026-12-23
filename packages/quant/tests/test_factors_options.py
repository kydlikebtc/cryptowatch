"""期权族 `O_` 的手算夹具与缺数据用例。"""

from __future__ import annotations

import dataclasses
import math

import pytest

from quant.factors.spec import RawResult
from quant.series import DAY_MS, HOUR_MS, MINUTE_MS, TF_MS, Bar, Point

from .fakes import BarKey, FakeReader, make_bar
from .pose_world import OFFICIAL as T
from .pose_world import run, snap

H1: BarKey = ("binance", "perp", "1h")
M15_KEY: BarKey = ("binance", "perp", "15m")
H4: BarKey = ("binance", "perp", "4h")


def _points(metric: str, *points: Point) -> FakeReader:
    return FakeReader(point_series={metric: points})


@pytest.mark.parametrize(
    ("factor_id", "metric"),
    [
        ("O_maxpain_pull", "opt.maxpain_pull"),
        ("O_skew_25d_7d", "opt.skew_25d_7d"),
        ("O_pc_ratio_oi", "opt.pc_ratio_oi"),
    ],
)
def test_option_points_are_the_latest_fresh_snapshot(factor_id: str, metric: str) -> None:
    five, fifteen = T - 5 * MINUTE_MS, T - 15 * MINUTE_MS
    reader = _points(metric, snap(fifteen, 0.9), snap(five, 0.2))
    assert run(factor_id, reader, T) == RawResult.ok(0.2, coverage=1.0, as_of_ms=five)
    assert run(factor_id, _points(metric, snap(fifteen, 0.9)), T).reason == "stale_input"
    assert run(factor_id, _points(metric, snap(T, 0.0)), T).raw == 0.0  # 0 是真实读数


def test_dvol_percentile_is_copied_from_the_grid_slot() -> None:
    metric = "p2.booster.O_dvol_pct"
    assert run("O_dvol_pct", _points(metric, snap(T, 73.5)), T).raw == 73.5
    late = _points(metric, snap(T - HOUR_MS, 73.5))
    assert run("O_dvol_pct", late, T).reason == "stale_input"


def test_a_text_point_in_a_numeric_series_is_not_a_number() -> None:
    reader = _points("p2.booster.O_dvol_pct", Point(T, T, None, "x"))
    assert run("O_dvol_pct", reader, T).reason == "no_data"


def test_dvol_change_is_in_index_points() -> None:
    reader = _points("dvol", snap(T - 25 * HOUR_MS, 50.0), snap(T - HOUR_MS, 47.5))
    result = run("O_dvol_chg_24h", reader, T)
    assert result == RawResult.ok(-2.5, coverage=1.0, as_of_ms=T - HOUR_MS)
    gap = run("O_dvol_chg_24h", _points("dvol", snap(T, 47.5)), T)
    assert (gap.raw, gap.reason) == (None, "low_coverage")


# ------------------------------------------------------------------ 已实现 ÷ 隐含
def _zigzag(hours: int = 169) -> tuple[Bar, ...]:
    """收盘价在 60,000 与 60,000 × e^0.01 之间交替：每个小时对数收益都是 ±1%。"""
    up = 60_000 * math.exp(0.01)
    return tuple(make_bar(T - k * HOUR_MS, up if k % 2 else 60_000.0) for k in range(hours, 0, -1))


def _rv_iv(bars: tuple[Bar, ...], dvol: float = 50.0) -> RawResult:
    reader = FakeReader(bar_series={H1: bars}, point_series={"dvol": (snap(T - HOUR_MS, dvol),)})
    return run("O_rv_iv", reader, T)


def test_realized_over_implied_uses_root_mean_square_returns() -> None:
    result = _rv_iv(_zigzag())
    assert result.raw == pytest.approx(0.01 * math.sqrt(8_760) * 100 / 50)
    assert (result.coverage, result.as_of_ms) == (1.0, T)


def test_realized_volatility_skips_gaps_and_enforces_coverage() -> None:
    bars = _zigzag()
    # 中间缺一小时丢掉两个收益，其余收益照旧，均方根不变。
    gap = _rv_iv(bars[:50] + bars[51:])
    assert gap.raw == pytest.approx(0.01 * math.sqrt(8_760) * 100 / 50)
    assert gap.coverage == pytest.approx(166 / 168)
    thin = tuple(
        dataclasses.replace(b, coverage=0.5) if 20 <= i < 40 else b for i, b in enumerate(bars)
    )
    short = _rv_iv(thin)
    assert (short.raw, short.reason) == (None, "low_coverage")
    assert short.coverage == pytest.approx(147 / 168)
    assert _rv_iv(()).reason == "no_data"
    assert _rv_iv(bars, dvol=0.0).reason == "zero_dispersion"


# ------------------------------------------------------------------ Gamma 翻转距离
def _priced(close: float, tr: float = 500.0) -> FakeReader:
    """现价 `close`；4H 条每根真实波幅都是 `tr`。"""
    last = make_bar(T - TF_MS["15m"], close, tf="15m")
    flat = tuple(
        dataclasses.replace(make_bar(T - k * TF_MS["4h"], 60_000.0, tf="4h"),
                            high=60_000 + tr / 2, low=60_000 - tr / 2)
        for k in range(140, 0, -1)
    )  # fmt: skip
    return FakeReader(
        bar_series={M15_KEY: (last,), H4: flat}, point_series={"opt.gamma_flip": (snap(T, 59_000),)}
    )


def test_flip_distance_is_positive_above_the_flip_price() -> None:
    result = run("O_flip_dist_atr", _priced(60_000.0), T)
    assert result.raw == pytest.approx(2.0)
    assert (result.coverage, result.as_of_ms) == (1.0, T)
    assert run("O_flip_dist_atr", _priced(58_500.0), T).raw == pytest.approx(-1.0)
    assert run("O_flip_dist_atr", _priced(60_000.0, tr=0.0), T).reason == "zero_dispersion"


# ------------------------------------------------------------------ GEX 归一
def _gex(hours: int, now: float = -6e7) -> FakeReader:
    """每小时两个点：整点前 30 分钟的离谱值与整点的 ±2e7；t 处为 `now`。"""
    points = []
    for k in range(hours - 1, 0, -1):
        at = T - k * HOUR_MS
        points += [snap(at - 30 * MINUTE_MS, 9e9), snap(at, 2e7 if k % 2 else -2e7)]
    return _points("opt.gex_usd", *points, snap(T, now))


def test_gex_is_scaled_by_the_hourly_median_of_magnitudes() -> None:
    result = run("O_gex_norm", _gex(720), T)
    assert result.raw == pytest.approx(-3.0)  # −6e7 ÷ 2e7，每小时只取最后一个点
    assert (result.coverage, result.as_of_ms) == (1.0, T)


def test_gex_baseline_needs_half_a_month() -> None:
    assert run("O_gex_norm", _gex(360), T).raw == pytest.approx(-3.0)
    short = run("O_gex_norm", _gex(359), T)
    assert (short.raw, short.reason) == (None, "short_baseline")
    assert short.coverage == pytest.approx(359 / 720)
    stale = run("O_gex_norm", _gex(720), T + HOUR_MS)
    assert stale.reason == "stale_input"
    zero = _points("opt.gex_usd", *(snap(T - k * HOUR_MS, 0.0) for k in range(719, -1, -1)))
    assert run("O_gex_norm", zero, T).reason == "zero_dispersion"
    assert run("O_gex_norm", _points("opt.gex_usd", snap(T - 40 * DAY_MS, 1.0)), T).reason == (
        "no_data"
    )
