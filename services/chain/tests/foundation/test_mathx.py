"""共用数学小函数。"""

from __future__ import annotations

import pytest

from chain.calc import mathx


@pytest.mark.parametrize(
    ("pct", "expected"), [(0, 1.0), (50, 2.5), (100, 4.0), (90, 3.7), (25, 1.75)]
)
def test_percentile_interpolates_linearly(pct: float, expected: float) -> None:
    assert mathx.percentile([4.0, 1.0, 3.0, 2.0], pct) == pytest.approx(expected)


def test_percentile_edges() -> None:
    assert mathx.percentile([], 50) is None
    assert mathx.percentile([7.0], 90) == 7.0
    with pytest.raises(ValueError, match="0–100"):
        mathx.percentile([1.0], 101)


def test_percentile_rank_counts_half_of_ties() -> None:
    assert mathx.percentile_rank([1.0, 2.0, 2.0, 3.0], 2.0) == pytest.approx(50.0)
    assert mathx.percentile_rank([1.0, 2.0], 5.0) == pytest.approx(100.0)
    assert mathx.percentile_rank([], 1.0) is None


def test_mean_std_and_zscore() -> None:
    assert mathx.mean_std([2.0, 4.0]) == (3.0, 1.0)
    assert mathx.mean_std([]) is None
    assert mathx.zscore([2.0, 4.0], 5.0) == pytest.approx(2.0)
    assert mathx.zscore([3.0, 3.0], 5.0) is None, "标准差为 0"
    assert mathx.zscore([], 5.0) is None


def test_weighted_mean() -> None:
    assert mathx.weighted_mean([(10.0, 1.0), (20.0, 3.0)]) == pytest.approx(17.5)
    assert mathx.weighted_mean([(10.0, 0.0)]) is None
    assert mathx.weighted_mean([]) is None


def test_weighted_quantile_ignores_zero_weight_and_order() -> None:
    pairs = [(30.0, 1.0), (10.0, 1.0), (20.0, 2.0), (99.0, 0.0)]
    assert mathx.weighted_quantile(pairs, 0.0) == 10.0
    assert mathx.weighted_quantile(pairs, 0.25) == 10.0
    assert mathx.weighted_quantile(pairs, 0.5) == 20.0
    assert mathx.weighted_quantile(pairs, 1.0) == 30.0
    assert mathx.weighted_quantile([], 0.5) is None


def test_weighted_quantile_rejects_bad_input() -> None:
    with pytest.raises(ValueError, match="0–1"):
        mathx.weighted_quantile([(1.0, 1.0)], 1.5)
    with pytest.raises(ValueError, match="权重"):
        mathx.weighted_quantile([(1.0, -1.0)], 0.5)


def test_wilder_atr_warms_up_then_smooths() -> None:
    bars = [(10.0, 8.0, 9.0), (11.0, 9.0, 10.0), (12.0, 8.0, 9.0), (10.0, 9.0, 9.5)]
    atr = mathx.wilder_atr(bars, 2)
    assert atr[:2] == (None, None)
    assert atr[2] == pytest.approx((2.0 + 4.0) / 2)
    assert atr[3] == pytest.approx((3.0 * 1 + 1.0) / 2)


def test_wilder_atr_uses_gap_from_previous_close() -> None:
    assert mathx.wilder_atr([(10.0, 9.0, 9.0), (20.0, 19.0, 19.5)], 1) == (None, 11.0)


def test_wilder_atr_is_prefix_stable() -> None:
    bars = [(100 + i % 7, 95 + i % 5, 97 + i % 3) for i in range(60)]
    full = mathx.wilder_atr(bars, 14)
    assert mathx.wilder_atr(bars[:30], 14) == full[:30]
    assert mathx.wilder_atr([], 14) == ()
    with pytest.raises(ValueError, match="period"):
        mathx.wilder_atr(bars, 0)


def test_round_sig() -> None:
    assert mathx.round_sig(123_456.0, 4) == 123_500.0
    assert mathx.round_sig(-0.00123449, 4) == pytest.approx(-0.001234)
    assert mathx.round_sig(0.0, 4) == 0.0
    with pytest.raises(ValueError, match="非法"):
        mathx.round_sig(float("nan"), 4)


def test_floor_bin_and_clamp() -> None:
    assert mathx.floor_bin(97_405.0, 250.0) == 97_250.0
    assert mathx.floor_bin(97_250.0, 250.0) == 97_250.0
    with pytest.raises(ValueError, match="桶宽"):
        mathx.floor_bin(1.0, 0.0)
    assert [mathx.clamp(v, 0.3, 0.7) for v in (0.1, 0.5, 0.9)] == [0.3, 0.5, 0.7]


@pytest.mark.parametrize(
    ("price", "oi", "cvd", "expected"),
    [
        (1.0, 1.0, 1.0, "open_long"),
        (-1.0, -1.0, -1.0, "close_long"),
        (-1.0, 1.0, -1.0, "open_short"),
        (1.0, -1.0, 1.0, "close_short"),
        (1.0, 1.0, -1.0, "unknown"),
        (-1.0, 1.0, 1.0, "unknown"),
        (1.0, 1.0, 0.0, "open_long"),
        (0.0, 1.0, 1.0, "unknown"),
        (1.0, 0.0, 1.0, "unknown"),
        (1.0, 1.0, None, "unknown"),
    ],
)
def test_quadrant_matches_terminal_definition(
    price: float, oi: float, cvd: float | None, expected: str
) -> None:
    assert mathx.quadrant(price, oi, cvd) == expected
