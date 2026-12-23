"""标准化：七种方法的手算对照、基线筛选、各种算不出来的情形、防未来函数。"""

from __future__ import annotations

import math

import pytest

from quant.factors.spec import BaselineSample, NormMethod, NormSpec, Origin, load_factor_set
from quant.norm import (
    NormResult,
    linear_clip,
    log_ratio,
    normalize,
    pctile_rank,
    robust_z_score,
)
from quant.series import DAY_MS, HOUR_MS, OFFICIAL_STEP_MS

T = 20_000 * DAY_MS + 8 * HOUR_MS
"""某天 08:00 UTC，是正式格。"""


def _history(
    raws: list[float], *, end_ms: int = T, origin: Origin = "live"
) -> tuple[BaselineSample, ...]:
    """逐正式格往回铺，最后一个样本在 `end_ms` 的前一格。"""
    n = len(raws)
    return tuple(
        BaselineSample(end_ms - (n - i) * OFFICIAL_STEP_MS, raw, origin)
        for i, raw in enumerate(raws)
    )


def _robust(**changes: object) -> NormSpec:
    return NormSpec.model_validate({"method": "robust_z", "window_d": 30, "min_n": 5, **changes})


PCTILE = NormSpec(method="pctile", window_d=30, min_n=5)

# ---------------------------------------------------------------- 基本函数


def test_robust_z_hand_computed() -> None:
    # 中位数 3，离差 2、1、0、1、97，MAD = 1；一个离群的 100 不影响尺度。
    sample = [100, 1, 3, 2, 4]
    assert robust_z_score(5, sample) == pytest.approx(2 / 1.4826)
    assert robust_z_score(1, sample) == pytest.approx(-2 / 1.4826)
    assert robust_z_score(3, sample) == 0
    # 偶数个：中位数 2.5，离差 1.5、0.5、0.5、1.5，MAD = 1。
    assert robust_z_score(4.5, [1, 2, 3, 4]) == pytest.approx(2 / 1.4826)


def test_robust_z_without_spread_is_none() -> None:
    assert robust_z_score(5, []) is None
    assert robust_z_score(5, [0.1] * 9) is None
    assert robust_z_score(5, [1, 1, 1, 1, 9]) is None, "过半相同时 MAD 就是 0"


def test_pctile_rank_splits_ties() -> None:
    assert pctile_rank(2, [1, 2, 2, 3, 4]) == pytest.approx(0.4)
    assert pctile_rank(0, [1, 2, 3]) == 0
    assert pctile_rank(9, [1, 2, 3]) == 1
    assert pctile_rank(7, [7, 7, 7, 7]) == 0.5
    assert pctile_rank(7, []) is None


def test_log_ratio() -> None:
    assert log_ratio(1, 3) == 0
    assert log_ratio(3, 3) == pytest.approx(1)
    assert log_ratio(math.sqrt(3), 3) == pytest.approx(0.5)
    assert log_ratio(1 / 3, 3) == pytest.approx(-1)
    assert log_ratio(50, 3) == 1
    assert log_ratio(1e-9, 3) == -1
    assert log_ratio(0, 3) is None
    assert log_ratio(-2, 3) is None
    with pytest.raises(ValueError, match="cap"):
        log_ratio(2, 1)


def test_linear_clip() -> None:
    assert linear_clip(1.5, 3) == 0.5
    assert linear_clip(-1.5, 3) == -0.5
    assert linear_clip(4, 3) == 1
    assert linear_clip(-4, 3) == -1
    with pytest.raises(ValueError, match="scale"):
        linear_clip(1, 0)


# ---------------------------------------------------------------- 不用基线的方法


@pytest.mark.parametrize(
    ("spec", "raw", "expected"),
    [
        (NormSpec(method="z_given"), 1.5, 0.5),
        (NormSpec(method="z_given"), -7.0, -1.0),
        (NormSpec(method="z_given", clip=2.0), 1.0, 0.5),
        (NormSpec(method="pct_given"), 0.0, -1.0),
        (NormSpec(method="pct_given"), 50.0, 0.0),
        (NormSpec(method="pct_given"), 85.0, 0.7),
        (NormSpec(method="pct_given"), 100.0000001, 1.0),
        (NormSpec(method="log_ratio"), 9.0, 1.0),
        (NormSpec(method="log_ratio", cap=9.0), 3.0, 0.5),
        (NormSpec(method="linear_clip", scale=20.0), -5.0, -0.25),
    ],
)
def test_methods_without_a_baseline(spec: NormSpec, raw: float, expected: float) -> None:
    result = normalize(raw, T, spec, _history([1.0, 2.0]))
    assert result.norm == pytest.approx(expected)
    assert (result.baseline_n, result.seed_share, result.reason) == (0, 0.0, None)


def test_ratio_without_a_logarithm_gives_a_reason_not_zero() -> None:
    result = normalize(0.0, T, NormSpec(method="log_ratio"), ())
    assert result == NormResult(None, 0, 0.0, "zero_dispersion")


def test_category_cannot_be_normalized() -> None:
    with pytest.raises(ValueError, match="category"):
        normalize(1.0, T, NormSpec(method="category"), ())


@pytest.mark.parametrize("raw", [math.nan, math.inf, -math.inf])
def test_non_finite_input_is_an_error_not_an_extreme_reading(raw: float) -> None:
    with pytest.raises(ValueError, match="有限"):
        normalize(raw, T, PCTILE, _history([1.0] * 5))


# ---------------------------------------------------------------- 用基线的方法


def test_robust_z_is_clipped_then_scaled() -> None:
    history = _history([1, 2, 3, 4, 100])
    spec = _robust()
    assert normalize(5, T, spec, history).norm == pytest.approx(2 / 1.4826 / 3)
    assert normalize(500, T, spec, history).norm == 1
    assert normalize(-500, T, spec, history).norm == -1
    assert normalize(5, T, _robust(clip=2), history).norm == pytest.approx(1 / 1.4826)


def test_pctile_maps_to_plus_minus_one() -> None:
    history = _history([1, 2, 2, 3, 4])
    assert normalize(2, T, PCTILE, history).norm == pytest.approx(-0.2)
    assert normalize(9, T, PCTILE, history).norm == 1
    assert normalize(0, T, PCTILE, history).norm == -1


@pytest.mark.parametrize("method", ["robust_z", "pctile"])
@pytest.mark.parametrize("count", [0, 4])
def test_short_baseline_reports_what_it_has(method: NormMethod, count: int) -> None:
    spec = NormSpec(method=method, window_d=30, min_n=5)
    result = normalize(1.0, T, spec, _history([float(i) for i in range(count)], origin="seed"))
    assert result == NormResult(None, count, 1.0 if count else 0.0, "short_baseline")


def test_default_minimum_is_half_the_window() -> None:
    spec = NormSpec(method="pctile", window_d=30)
    enough = [float(i) for i in range(90)]
    assert normalize(1.0, T, spec, _history(enough[:89])).reason == "short_baseline"
    assert normalize(1.0, T, spec, _history(enough)).reason is None


def test_constant_baseline_has_no_dispersion() -> None:
    result = normalize(0.2, T, _robust(), _history([0.1] * 6))
    assert result == NormResult(None, 6, 0.0, "zero_dispersion")
    assert normalize(0.1, T, PCTILE, _history([0.1] * 6)).norm == 0, "分位法遇到并列取中间"


def test_window_is_open_at_both_ends() -> None:
    start = T - 30 * DAY_MS
    inside = [BaselineSample(start + OFFICIAL_STEP_MS * i, float(i), "live") for i in range(1, 6)]
    edges = [BaselineSample(start, 99.0, "live"), *inside, BaselineSample(T, 99.0, "live")]
    result = normalize(3.0, T, PCTILE, edges)
    assert (result.norm, result.baseline_n) == (0, 5)


def test_same_slot_only_compares_the_same_hour_of_day() -> None:
    raws = [float(i % 6) * 100 + i // 6 for i in range(60)]  # 六个钟点的水平差得很远
    spec = _robust(same_slot=True)
    history = _history(raws)
    result = normalize(5.0, T, spec, history)
    same_hour = [s.raw for s in history if s.ts_ms % DAY_MS == T % DAY_MS]
    assert result.baseline_n == len(same_hour) == 10
    expected = robust_z_score(5.0, same_hour)
    assert expected is not None
    assert result.norm == pytest.approx(max(-1, min(1, expected / 3)))
    assert normalize(5.0, T, _robust(), history).baseline_n == 60


def test_hour_preview_uses_the_preceding_official_slot() -> None:
    history = _history([float(i) for i in range(60)], end_ms=T + OFFICIAL_STEP_MS)
    preview = normalize(30.0, T + HOUR_MS, _robust(same_slot=True), history)
    assert preview.baseline_n == 10, "09:00 与 08:00 的正式样本比，含今天刚过去的那一格"


def test_preview_samples_never_enter_the_baseline() -> None:
    history = _history([1, 2, 3, 4, 5])
    polluted = sorted(
        [*history, *(BaselineSample(s.ts_ms + HOUR_MS, 1e9, "live") for s in history)],
        key=lambda s: s.ts_ms,
    )
    assert normalize(3, T, PCTILE, polluted) == normalize(3, T, PCTILE, history)


def test_seed_share_counts_only_the_samples_used() -> None:
    seeded = _history([float(i) for i in range(6)], end_ms=T - 2 * OFFICIAL_STEP_MS, origin="seed")
    history = (
        BaselineSample(T - 40 * DAY_MS, 0.0, "seed"),  # 窗口外，不算
        *seeded,
        BaselineSample(T - 2 * OFFICIAL_STEP_MS, 7.0, "replay"),
        BaselineSample(T - OFFICIAL_STEP_MS, 8.0, "live"),
    )
    result = normalize(3.0, T, PCTILE, history)
    assert (result.baseline_n, result.seed_share) == (8, 0.75)


# ---------------------------------------------------------------- 防未来函数


@pytest.mark.parametrize("spec", [PCTILE, _robust(), _robust(same_slot=True, min_n=2)])
def test_future_and_current_samples_cannot_change_the_result(spec: NormSpec) -> None:
    """投毒与前缀不变：t 及以后的样本再极端也不影响 t 的值；截断数据重算逐值相同。"""
    history = _history([math.sin(i) for i in range(120)])
    poison = tuple(
        BaselineSample(T + i * OFFICIAL_STEP_MS, 1e12 * (-1) ** i, "live") for i in range(40)
    )
    clean = normalize(0.3, T, spec, history)
    assert clean.norm is not None
    assert normalize(0.3, T, spec, history + poison) == clean
    assert normalize(0.3, T, spec, poison + history) == clean, "没排好序也不许漏进未来"


def test_every_configured_method_stays_in_range() -> None:
    """规则文件里真实用到的每种配置，读数再极端也不越界、不出现 NaN。"""
    history = _history([math.sin(i) for i in range(2190)])
    for item in load_factor_set().factors:
        if item.norm.method == "category":
            continue
        for raw in (-1e12, -1.0, 0.0, 1e-9, 1.0, 1e12):
            result = normalize(raw, T, item.norm, history)
            if result.norm is None:
                assert result.reason == "zero_dispersion", item.id
            else:
                assert -1 <= result.norm <= 1, item.id
