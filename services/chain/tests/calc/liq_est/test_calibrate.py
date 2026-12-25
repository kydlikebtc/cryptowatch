"""校准：合成数据上还原预设权重与折扣、样本门槛、网格选参、可复现。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any, Final

import pytest

from chain.calc.liq_est import (
    CalibrationInputs,
    CalibrationResult,
    calibrate,
    calibrate_with_gaps,
    measure_sample,
)
from chain.calc.liq_est._sample import collect_actuals
from chain.calc.state_codec import dump_state, load_state
from chain.domain import CexVenue, LiqMinute, LiqOrder
from chain.rules import LiqEstRules

from .helpers import DAY, MIN, RULES, START_MS, STEP, synthetic_calibration

TRUE_WEIGHTS: Final[Mapping[float, float]] = {5: 0.10, 10: 0.25, 25: 0.30, 50: 0.20, 100: 0.15}
"""与规则文件的先验（0.15 / 0.30 / 0.30 / 0.15 / 0.10）刻意不同。"""
TOLERANCE: Final = 0.02


def _rules(half_life_h: tuple[float, ...] = (336,), **changes: Any) -> LiqEstRules:
    """缩小网格，测试不必跑满 36 组。"""
    grid = RULES.calibration.grid.model_copy(
        update={"half_life_h": half_life_h, "taker_clip": ((0.3, 0.7),), "noise_oi_pct": (0.02,)}
    )
    cal = RULES.calibration.model_copy(update={"grid": grid, **changes})
    return RULES.model_copy(update={"calibration": cal})


def _weights(result: CalibrationResult) -> dict[float, float]:
    return dict(dict(result.weights)["major"])


@pytest.fixture(scope="module")
def good() -> CalibrationInputs:
    """40 天、开仓集中在少数价位的历史：三所各有折扣，应当达到全部门槛。"""
    return synthetic_calibration(
        40, TRUE_WEIGHTS, discounts={"binance": 0.05, "bybit": 0.2, "okx": 0.1}, noise=0.05,
        burst=288, seed=6,
    )  # fmt: skip


@pytest.fixture(scope="module")
def fitted(good: CalibrationInputs) -> CalibrationResult:
    return calibrate(good, _rules())


@pytest.mark.parametrize(("seed", "vol_bp"), [(5, 12.0), (6, 20.0)])
def test_recovers_preset_weights_on_dense_history(seed: int, vol_bp: float) -> None:
    inputs = synthetic_calibration(
        40, TRUE_WEIGHTS, discounts={"bybit": 0.2}, seed=seed, vol_bp=vol_bp
    )
    result = calibrate(inputs, _rules())
    assert _weights(result) == pytest.approx(TRUE_WEIGHTS, abs=TOLERANCE)
    assert dict(result.discounts)["bybit"] == pytest.approx(0.2, rel=0.03)
    assert result.spearman is not None
    assert result.spearman > 0.9


def test_reaches_calibrated_when_every_gate_passes(fitted: CalibrationResult) -> None:
    assert (fitted.status, fitted.reasons, fitted.days) == ("calibrated", (), 40)
    assert fitted.lift is not None
    assert fitted.lift >= RULES.calibration.min_lift
    assert _weights(fitted) == pytest.approx(TRUE_WEIGHTS, abs=TOLERANCE)
    assert (fitted.half_life_h, fitted.taker_clip, fitted.noise_oi_pct) == (336, (0.3, 0.7), 0.02)
    assert fitted.rule_version == RULES.rule_version
    assert fitted.as_of_ms == START_MS + 40 * DAY


def test_other_venues_only_fit_a_discount(fitted: CalibrationResult) -> None:
    assert [venue for venue, _ in fitted.discounts] == ["binance", "bybit", "okx"]
    assert dict(fitted.discounts) == pytest.approx(
        {"binance": 0.05, "bybit": 0.2, "okx": 0.1}, rel=0.05
    )
    by_profile = dict(fitted.profile_discounts)
    assert by_profile["major"] == fitted.discounts
    assert set(dict(by_profile["short"])) == {"binance", "bybit", "okx"}
    for _, weights in fitted.weights:
        assert sum(w for _, w in weights) == pytest.approx(1.0)


def test_result_is_reproducible_and_serializable(
    good: CalibrationInputs, fitted: CalibrationResult
) -> None:
    assert calibrate(good, _rules()) == fitted
    assert load_state(CalibrationResult, dump_state(fitted)) == fitted


def _last_days(inputs: CalibrationInputs, days: int) -> CalibrationInputs:
    """只留最近 `days` 天的实际强平（模型历史仍是全的）。"""
    since_ms = inputs.now_ms - days * DAY
    rows = tuple(row for row in inputs.liq_minutes if row.open_ms >= since_ms)
    return replace(inputs, liq_minutes=rows)


@pytest.mark.parametrize("days", [1, 7, 29])
def test_refuses_with_less_than_thirty_days(good: CalibrationInputs, days: int) -> None:
    result = calibrate(_last_days(good, days), _rules())
    assert (result.status, result.days) == ("uncalibrated", days)
    assert any(f"只有 {days} 天，不足 30 天" in reason for reason in result.reasons)


def test_thirty_days_is_enough(good: CalibrationInputs) -> None:
    result = calibrate(_last_days(good, 30), _rules())
    assert result.days == 30
    assert not any("不足 30 天" in reason for reason in result.reasons)


def test_broken_stream_does_not_count_as_data(good: CalibrationInputs) -> None:
    since_ms = good.now_ms - 11 * DAY
    rows = tuple(
        replace(row, complete=False) if row.open_ms >= since_ms else row
        for row in good.liq_minutes
    )  # fmt: skip
    result = calibrate(replace(good, liq_minutes=rows), _rules())
    assert (result.status, result.days) == ("uncalibrated", 29)


def test_needs_enough_volatile_days(good: CalibrationInputs) -> None:
    result = calibrate(good, _rules(volatile_day_pct=60))
    assert result.status == "uncalibrated"
    assert any("振幅超过 60% 的交易日只有 0 天" in reason for reason in result.reasons)


@pytest.mark.parametrize(
    ("change", "reason"), [({"min_lift": 99}, "命中提升"), ({"min_spearman": 1.0}, "相关系数")]
)
def test_each_out_of_sample_gate_blocks(
    good: CalibrationInputs, change: dict[str, Any], reason: str
) -> None:
    result = calibrate(good, _rules(**change))
    assert result.status == "uncalibrated"
    assert len(result.reasons) == 1
    assert reason in result.reasons[0]


def test_grid_finds_the_true_half_life_but_asks_for_a_rule_change() -> None:
    major = RULES.profiles["major"].model_copy(update={"half_life_h": 72})
    truth = RULES.model_copy(update={"profiles": {**RULES.profiles, "major": major}})
    inputs = synthetic_calibration(
        40, TRUE_WEIGHTS, discounts={"bybit": 0.2}, seed=6, burst=288, rules=truth
    )
    result = calibrate(inputs, _rules(half_life_h=(36, 72, 168, 336)))
    assert result.half_life_h == 72
    assert _weights(result) == pytest.approx(TRUE_WEIGHTS, abs=TOLERANCE)
    assert result.status == "uncalibrated"
    assert any("与规则文件不同" in reason for reason in result.reasons)
    own = truth.model_copy(update={"calibration": _rules().calibration})
    assert not any("与规则文件不同" in reason for reason in calibrate(inputs, own).reasons)


def test_unswept_leverage_is_reported_not_silently_zeroed() -> None:
    inputs = synthetic_calibration(
        40, TRUE_WEIGHTS, discounts={"bybit": 0.2}, seed=6, vol_bp=5, burst=288
    )
    result = calibrate(inputs, _rules())
    assert _weights(result)[5] == 0
    assert result.status == "uncalibrated"
    assert any("没有扫到过 5×" in reason for reason in result.reasons)


def test_without_any_liquidation_data(good: CalibrationInputs) -> None:
    result = calibrate(replace(good, liq_minutes=()), _rules())
    assert (result.status, result.days, result.weights) == ("uncalibrated", 0, ())
    assert any("没有实际强平数据" in reason for reason in result.reasons)
    empty = CalibrationInputs("BTC", good.now_ms, (), good.mmr, (), ())
    assert calibrate(empty, _rules()).status == "uncalibrated"


def test_all_zero_liquidations(good: CalibrationInputs) -> None:
    rows = tuple(replace(row, long_usd=0.0, short_usd=0.0) for row in good.liq_minutes)
    result = calibrate(replace(good, liq_minutes=rows), _rules())
    assert (result.status, result.weights, result.days) == ("uncalibrated", (), 40)
    assert result.reasons == ("拟合系数全为零",)
    assert result.half_life_h == 336


# ---------------------------------------------------------------- 样本进度与原因的归类
def test_the_sample_check_agrees_with_the_calibration(good: CalibrationInputs) -> None:
    for days in (1, 29, 30):
        inputs = _last_days(good, days)
        sample = measure_sample(inputs, RULES)
        assert sample.days == days
        assert ("days" in sample.gaps) is (days < 30)
        result, gaps = calibrate_with_gaps(inputs, _rules())
        assert (result.days, set(sample.gaps) <= set(gaps)) == (days, True)
        assert set(sample.reasons) <= set(result.reasons)


def test_one_bucket_short_of_thirty_days_is_not_shown_as_thirty(good: CalibrationInputs) -> None:
    since_ms = good.now_ms - 30 * DAY + STEP
    rows = tuple(row for row in good.liq_minutes if row.open_ms >= since_ms)
    sample = measure_sample(replace(good, liq_minutes=rows), RULES)
    assert (sample.days, sample.gaps) == (29.99, ("days",))


def test_gaps_in_the_stream_are_not_counted_as_accumulated_days(good: CalibrationInputs) -> None:
    """头尾相距 40 天、中间断了 20 天，只算 20 天。"""
    lo, hi = START_MS + 10 * DAY, START_MS + 30 * DAY
    rows = tuple(row for row in good.liq_minutes if not lo <= row.open_ms < hi)
    assert measure_sample(replace(good, liq_minutes=rows), RULES).days == 20


def test_days_without_prices_are_not_counted(good: CalibrationInputs) -> None:
    """有强平、没有行情的那几天拟合用不上，不能算进积累的天数。"""
    since_ms = START_MS + 15 * DAY
    priced = tuple(b for b in good.buckets if b.open_ms >= since_ms)
    assert measure_sample(replace(good, buckets=priced), RULES).days == 25


def test_nothing_at_all_is_named_as_such(good: CalibrationInputs) -> None:
    sample = measure_sample(CalibrationInputs("BTC", good.now_ms, (), good.mmr, (), ()), RULES)
    assert (sample.days, sample.volatile_days) == (0, 0)
    assert sample.gaps == ("days", "volatile_days", "no_data")


@pytest.mark.parametrize(
    ("change", "gap"),
    [
        ({"min_lift": 99}, "lift"),
        ({"min_spearman": 1.0}, "spearman"),
        ({"volatile_day_pct": 60}, "volatile_days"),
    ],
)
def test_each_failed_gate_has_its_own_gap(
    good: CalibrationInputs, change: dict[str, Any], gap: str
) -> None:
    result, gaps = calibrate_with_gaps(good, _rules(**change))
    assert (result.status, gaps) == ("uncalibrated", (gap,))


def test_unusable_parameters_are_one_gap(
    good: CalibrationInputs, fitted: CalibrationResult
) -> None:
    rows = tuple(replace(row, long_usd=0.0, short_usd=0.0) for row in good.liq_minutes)
    assert calibrate_with_gaps(replace(good, liq_minutes=rows), _rules())[1] == ("params",)
    assert calibrate_with_gaps(good, _rules()) == (fitted, ())


def _minute(venue: CexVenue, minute: int, long: float, *, complete: bool = True) -> LiqMinute:
    return LiqMinute(venue, "BTC", START_MS + minute * MIN, long, 0.0, complete, False)


def test_actuals_group_by_bucket_and_mark_gaps() -> None:
    rows = [
        _minute("bybit", 0, 1.0), _minute("bybit", 4, 2.0), _minute("bybit", 5, 4.0),
        _minute("bybit", 6, 8.0, complete=False), _minute("bybit", 10, 0.0),
    ]  # fmt: skip
    actual = collect_actuals(rows, ())
    assert actual.usd == {("bybit", "long"): {START_MS: 3.0, START_MS + STEP: 12.0}}
    assert actual.observed == {"bybit": frozenset({START_MS, START_MS + 2 * STEP})}
    assert actual.total("long", START_MS) == 3.0
    assert actual.total("long", START_MS + STEP) == 0.0  # 断流的桶不计


def test_actuals_use_orders_only_without_minute_rows() -> None:
    orders = [
        LiqOrder(venue, "BTC", START_MS + minute * MIN + 7, "short", 2.0, 100.0, "bankruptcy")
        for venue in ("okx", "bybit")
        for minute in (1, 12)
    ]
    actual = collect_actuals([_minute("bybit", 0, 0.0)], orders)
    assert actual.usd == {("okx", "short"): {START_MS: 200.0, START_MS + 2 * STEP: 200.0}}
    assert actual.observed["okx"] == {START_MS + i * STEP for i in range(3)}
