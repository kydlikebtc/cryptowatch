"""`P_basis_z30` / `P_basis_chg_4h`：手算夹具，以及与线上衍生品块在真实数据上的逐值对照。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

import pytest

from quant.factors.spec import RawResult
from quant.series import HOUR_MS, MINUTE_MS, TF_MS, Point

from .fakes import BarKey, FakeReader, make_bar
from .pose_world import OFFICIAL as T
from .pose_world import run, snap

M15 = TF_MS["15m"]
METRIC = "basis_pct:binance"
SPOT = 50_000.0
MARK_KEY: BarKey = ("binance", "mark", "15m")
SPOT_KEY: BarKey = ("binance", "spot", "15m")
FIXTURE: Final[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "basis_cross_p1.json").read_text(encoding="utf-8")
)


def _reader(
    history: Sequence[Point], now_pct: float = 0.2, past_pct: float | None = 0.1
) -> FakeReader:
    """收盘在 t（与 t − 4h）的标记价 / 现货条，加上给定的历史基差点。"""
    closes = {T: now_pct} if past_pct is None else {T - 4 * HOUR_MS: past_pct, T: now_pct}
    mark = tuple(make_bar(at - M15, SPOT * (1 + pct / 100), tf="15m") for at, pct in closes.items())
    spot = tuple(make_bar(at - M15, SPOT, tf="15m") for at in closes)
    return FakeReader(
        bar_series={MARK_KEY: mark, SPOT_KEY: spot}, point_series={METRIC: tuple(history)}
    )


def _hourly(hours: int = 720) -> tuple[Point, ...]:
    """每小时一个点，0 与 0.1 交替：均值 0.05、总体标准差 0.05。"""
    return tuple(snap(T - k * HOUR_MS, 0.1 * (k % 2)) for k in range(hours - 1, -1, -1))


def test_basis_z_matches_a_hand_computed_case() -> None:
    result = run("P_basis_z30", _reader(_hourly()), T)
    assert result.raw == pytest.approx(3.0)  # (0.2 − 0.05) ÷ 0.05
    assert (result.coverage, result.as_of_ms) == (1.0, T)


def test_basis_change_is_measured_in_the_same_deviations() -> None:
    result = run("P_basis_chg_4h", _reader(_hourly()), T)
    assert result.raw == pytest.approx(2.0)  # (0.2 − 0.1) ÷ 0.05
    gap = run("P_basis_chg_4h", _reader(_hourly(), past_pct=None), T)
    assert (gap.raw, gap.reason) == (None, "low_coverage")


@pytest.mark.parametrize("factor_id", ["P_basis_z30", "P_basis_chg_4h"])
def test_a_last_bar_with_missing_minutes_is_not_a_price(factor_id: str) -> None:
    """标记价末根缺了尾部 11 分钟：它的收盘价比现货旧 11 分钟，凑出来的基差是假的。"""
    good = _reader(_hourly())
    stale = make_bar(T - M15, SPOT * 1.01, tf="15m", coverage=4 / 15)
    mark = (*good.bar_series[MARK_KEY][:-1], stale)
    torn = FakeReader(
        bar_series={**good.bar_series, MARK_KEY: mark}, point_series=good.point_series
    )
    result = run(factor_id, torn, T)
    assert (result.raw, result.reason) == (None, "low_coverage")


def test_coverage_counts_hours_not_points() -> None:
    dense = tuple(snap(T - k * 5 * MINUTE_MS, 0.1 * (k % 2)) for k in range(720 * 12))
    for history in (_hourly(), dense):
        assert run("P_basis_z30", _reader(history), T).coverage == 1.0
    # 点再密，只覆盖 647 个小时也不够 90%。
    for hours, ok in ((648, True), (647, False)):
        recent = tuple(p for p in dense if p.avail_ms > T - hours * HOUR_MS)
        for factor_id in ("P_basis_z30", "P_basis_chg_4h"):
            result = run(factor_id, _reader(recent), T)
            assert result.coverage == pytest.approx(hours / 720)
            assert (result.reason is None) is ok
            assert ok or result.reason == "low_coverage"


def test_flat_history_and_missing_prices() -> None:
    flat = tuple(snap(T - k * HOUR_MS, 0.07) for k in range(720))
    assert run("P_basis_z30", _reader(flat), T).reason == "zero_dispersion"
    assert run("P_basis_chg_4h", _reader(flat), T).reason == "zero_dispersion"
    assert run("P_basis_z30", _reader(()), T).reason == "no_data"
    full = _reader(_hourly())
    for key in (MARK_KEY, SPOT_KEY):
        cut = {**full.bar_series, key: full.bar_series[key][:-1]}
        reader = FakeReader(bar_series=cut, point_series=full.point_series)
        assert run("P_basis_z30", reader, T).reason == "stale_input"
    zero_spot = {**full.bar_series, SPOT_KEY: (make_bar(T - M15, 0.0, tf="15m"),)}
    reader = FakeReader(bar_series=zero_spot, point_series=full.point_series)
    assert run("P_basis_z30", reader, T) == RawResult.missing("no_data")


@pytest.fixture(scope="module")
def recorded() -> FakeReader:
    """录制的真实数据：近 32 天每 5 分钟一个基差点，加上各对照时刻的 15m 收盘价。"""
    start, step, scale = FIXTURE["start_ms"], FIXTURE["step_ms"], FIXTURE["scale"]
    history = tuple(
        Point(start + i * step, start + i * step + MINUTE_MS, value / scale, None)
        for i, value in enumerate(FIXTURE["history"])
        if value is not None
    )
    closes: list[list[float]] = FIXTURE["closes"]
    bars = {
        key: tuple(make_bar(int(row[0]) - M15, row[column], tf="15m") for row in closes)
        for column, key in ((1, MARK_KEY), (2, SPOT_KEY))
    }
    return FakeReader(bar_series=bars, point_series={METRIC: history})


@pytest.mark.parametrize("index", range(len(FIXTURE["expected"])))
def test_basis_z_equals_the_online_derivatives_block(recorded: FakeReader, index: int) -> None:
    """同一时刻、同一组价格：与 `derivatives.basis.z30` 之差 < 1e-6（P4 规格第 16 节）。

    期望值由线上衍生品块自己的代码在同一份真实数据上算出；`quant` 不 import `market`。
    """
    want = FIXTURE["expected"][index]
    result = run("P_basis_z30", recorded, want["t_ms"])
    assert result.raw is not None
    assert abs(result.raw - want["z30"]) < 1e-6
    assert result.coverage == 1.0


@pytest.mark.parametrize("index", range(len(FIXTURE["expected"])))
def test_basis_change_uses_the_online_standard_deviation(recorded: FakeReader, index: int) -> None:
    want = FIXTURE["expected"][index]
    closes = {int(at): (mark / spot - 1) * 100 for at, mark, spot in FIXTURE["closes"]}
    moved = closes[want["t_ms"]] - closes[want["t_ms"] - 4 * HOUR_MS]
    result = run("P_basis_chg_4h", recorded, want["t_ms"])
    assert result.raw == pytest.approx(moved / want["std30_pct"], abs=1e-6)
