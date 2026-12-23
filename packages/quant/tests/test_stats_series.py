"""秩相关、Newey–West、BH-FDR。参考值来自公开例题、手算，或 SciPy 1.13.1 离线算好的结果。"""

from __future__ import annotations

import math
import random
import statistics

import pytest

from quant.stats.fdr import bh_adjusted, bh_reject
from quant.stats.newey_west import newey_west_mean, overlap_lag
from quant.stats.rank import average_ranks, spearman

# ---------------------------------------------------------------- 秩相关


def test_average_ranks_share_ties() -> None:
    assert average_ranks([10, 30, 20]) == (1, 3, 2)
    assert average_ranks([1, 2, 2, 3, 5, 5, 5, 8]) == (1, 2.5, 2.5, 4, 6, 6, 6, 8)
    assert average_ranks([7, 7, 7]) == (2, 2, 2)
    assert average_ranks([5]) == (1,)
    assert average_ranks([]) == ()


def test_spearman_textbook_example() -> None:
    """公开例题：智商与每周看电视小时数，ρ = −29/165。"""
    iq = [106, 100, 86, 101, 99, 103, 97, 113, 112, 110]
    tv = [7, 27, 2, 50, 28, 29, 20, 12, 6, 17]
    assert spearman(iq, tv) == pytest.approx(-29 / 165, abs=1e-12)


def test_spearman_with_ties_matches_scipy() -> None:
    x = [1, 2, 2, 3, 5, 5, 5, 8]
    y = [2, 1, 3, 3, 4, 6, 5, 5]
    assert spearman(x, y) == pytest.approx(0.8510794409931051, abs=1e-12)


def test_spearman_only_sees_order() -> None:
    x = [0.3, -1.2, 5.0, 2.2, 0.0]
    assert spearman(x, [math.exp(v) for v in x]) == 1.0
    assert spearman(x, [-(v**3) for v in x]) == -1.0


def test_spearman_agrees_with_the_standard_library() -> None:
    rng = random.Random(20261223)  # noqa: S311 —— 只用来造测试数据
    x = [round(rng.gauss(0, 1), 1) for _ in range(400)]
    y = [round(0.2 * v + rng.gauss(0, 1), 1) for v in x]
    assert spearman(x, y) == pytest.approx(statistics.correlation(x, y, method="ranked"))


def test_spearman_without_information_is_none() -> None:
    assert spearman([], []) is None
    assert spearman([1, 2], [1, 2]) is None, "两个点永远是 ±1，没有意义"
    assert spearman([1, 1, 1, 1], [1, 2, 3, 4]) is None
    assert spearman([1, 2, 3, 4], [0.1, 0.1, 0.1, 0.1]) is None


def test_rank_input_is_checked() -> None:
    with pytest.raises(ValueError, match="长度"):
        spearman([1, 2, 3], [1, 2])
    with pytest.raises(ValueError, match="NaN"):
        average_ranks([1, math.nan, 2])
    with pytest.raises(ValueError, match="NaN"):
        spearman([1, 2, 3], [1, math.nan, 2])


# ---------------------------------------------------------------- Newey–West


@pytest.mark.parametrize(
    ("horizon_h", "step_h", "lag"), [(4, 4, 0), (8, 4, 1), (24, 4, 5), (72, 4, 17), (4, 1, 3)]
)
def test_overlap_lag(horizon_h: int, step_h: int, lag: int) -> None:
    assert overlap_lag(horizon_h, step_h) == lag


@pytest.mark.parametrize(("horizon_h", "step_h"), [(1, 4), (6, 4), (0, 4), (-4, 4), (4, 0)])
def test_overlap_lag_needs_a_whole_number_of_steps(horizon_h: int, step_h: int) -> None:
    with pytest.raises(ValueError, match="整数倍"):
        overlap_lag(horizon_h, step_h)


def test_newey_west_without_lag_is_the_ordinary_t() -> None:
    values = [0.8, 1.3, -0.4, 2.1, 0.6, 1.7, -0.2, 0.9]
    result = newey_west_mean(values, 0)
    assert result is not None
    assert result.t == pytest.approx(2.7840542118295994, abs=1e-12)  # SciPy ttest_1samp
    assert result.se == pytest.approx(statistics.stdev(values) / math.sqrt(8), abs=1e-15)
    assert (result.n, result.lag) == (8, 0)
    assert result.mean == pytest.approx(0.85)


def test_newey_west_hand_computed() -> None:
    """[1, 2, 4, 3]，滞后 1。离差 −1.5、−0.5、1.5、0.5：

    γ0 = 5 ÷ 4 = 1.25；γ1 = (0.75 − 0.75 + 0.75) ÷ 4 = 0.1875；权重 1 − 1/2 = 0.5；
    长期方差 = 1.25 + 2 × 0.5 × 0.1875 = 1.4375；均值方差 = 1.4375 ÷ 4 × 4/3 = 23/48。
    """
    result = newey_west_mean([1, 2, 4, 3], 1)
    assert result is not None
    assert result.se == pytest.approx(math.sqrt(23 / 48), abs=1e-15)
    assert result.t == pytest.approx(2.5 / math.sqrt(23 / 48), abs=1e-12)


def _pairwise_se(values: list[float], lag: int) -> float:
    """另一种写法核对：对全部 (i, j) 按 Bartlett 权重求和，不用自协方差。"""
    n, mean = len(values), sum(values) / len(values)
    e = [v - mean for v in values]
    total = sum(
        (1 - abs(i - j) / (lag + 1)) * e[i] * e[j]
        for i in range(n)
        for j in range(n)
        if abs(i - j) <= lag
    )
    return math.sqrt(total / n**2 * n / (n - 1))


@pytest.mark.parametrize("lag", [1, 5, 17])
def test_newey_west_matches_the_pairwise_form(lag: int) -> None:
    rng = random.Random(7)  # noqa: S311 —— 只用来造测试数据
    noise = [rng.gauss(0, 1) for _ in range(120)]
    # 重叠窗口：相邻值共享大部分噪声，普通标准误会低估。
    values = [sum(noise[i : i + 18]) for i in range(100)]
    result, plain = newey_west_mean(values, lag), newey_west_mean(values, 0)
    assert result is not None
    assert plain is not None
    assert result.se == pytest.approx(_pairwise_se(values, lag), rel=1e-10)
    assert result.se > plain.se, "正自相关时调整后的标准误必须更大"
    assert abs(result.t) < abs(plain.t)


def test_newey_west_lag_is_capped_by_the_sample() -> None:
    result = newey_west_mean([1, 2, 4, 3], 17)
    assert result is not None
    assert result.lag == 3
    assert result.se == pytest.approx(_pairwise_se([1, 2, 4, 3], 3), rel=1e-12)


@pytest.mark.parametrize(
    "values", [[], [0.4], [0.1] * 3, [0.1] * 7, [0.0] * 50, [1e-200, 2e-200, 1e-200]]
)
def test_newey_west_without_variance_is_none(values: list[float]) -> None:
    """常数序列（含 0.1 这种二进制除不尽的）不许因为舍入误差冒出天文数字的 t 值。"""
    assert newey_west_mean(values, 2) is None


def test_newey_west_input_is_checked() -> None:
    with pytest.raises(ValueError, match="滞后"):
        newey_west_mean([1, 2, 3], -1)
    for bad in (math.nan, math.inf):
        with pytest.raises(ValueError, match="有限"):
            newey_west_mean([1, bad, 3], 0)


# ---------------------------------------------------------------- BH-FDR

BH_1995 = (
    0.0001, 0.0004, 0.0019, 0.0095, 0.0201, 0.0278, 0.0298, 0.0344, 0.0459, 0.3240, 0.4262,
    0.5719, 0.6528, 0.7590, 1.0000,
)  # fmt: skip
"""Benjamini 与 Hochberg 1995 年原文的 15 个 p 值：q = 0.05 时拒绝最小的 4 个。"""


def test_bh_original_paper_example() -> None:
    assert bh_reject(BH_1995, 0.05) == (True,) * 4 + (False,) * 11
    assert bh_adjusted(BH_1995) == pytest.approx(
        (0.0015, 0.003, 0.0095, 0.035625, 0.0603, 0.06385714285714286, 0.06385714285714286, 0.0645,
         0.0765, 0.486, 0.5811818181818181, 0.714875, 0.7532307692307693, 0.8132142857142857, 1.0),
        abs=1e-12,
    )  # fmt: skip


def test_bh_hand_computed_with_ties_keeps_input_order() -> None:
    """升序 0.01、0.01、0.03、0.04、0.5，m = 5。

    m·p ÷ 名次 = 0.05、0.025、0.05、0.05、0.5；从大到小取累积最小 → 0.025、0.025、0.05、0.05、0.5。
    """
    p_values = (0.04, 0.01, 0.5, 0.03, 0.01)
    assert bh_adjusted(p_values) == pytest.approx((0.05, 0.025, 0.5, 0.05, 0.025), abs=1e-15)
    assert bh_reject(p_values, 0.03) == (False, True, False, False, True)
    assert bh_reject(p_values, 0.10) == (True, True, False, True, True)


def test_bh_step_up_rescues_a_smaller_p() -> None:
    """0.04 单看过不了自己的线（1/2 × 0.05），但更大的 0.045 过了 2/2 × 0.05，两个一起拒绝。"""
    assert bh_reject((0.045, 0.04), 0.05) == (True, True)


def test_bh_single_and_empty() -> None:
    assert bh_adjusted((0.03,)) == (0.03,)
    assert bh_adjusted(()) == ()
    assert bh_reject((), 0.10) == ()
    assert bh_adjusted((1.0, 1.0)) == (1.0, 1.0)


def test_bh_input_is_checked() -> None:
    for bad in (-0.01, 1.01, math.nan):
        with pytest.raises(ValueError, match="p 值"):
            bh_adjusted((0.5, bad))
    for q in (-0.1, 1.5, math.nan):
        with pytest.raises(ValueError, match="q"):
            bh_reject((0.5,), q)
