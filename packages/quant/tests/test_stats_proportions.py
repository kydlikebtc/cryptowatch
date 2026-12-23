"""比例类统计：Wilson 区间、二项检验、有效样本数。

参考值：SciPy 1.13.1（独立实现，离线算好抄进来），以及规格 12.1 的两张对照表。
"""

from __future__ import annotations

import math
from itertools import pairwise

import pytest

from quant.series import HOUR_MS
from quant.stats.binom import binom_sf
from quant.stats.effn import cluster_share, min_detectable_ic, non_overlapping, overlap_n_eff
from quant.stats.wilson import wilson_interval

# ---------------------------------------------------------------- Wilson


@pytest.mark.parametrize(
    ("hits", "n", "low_pct", "high_pct"),
    [(10, 20, 30, 70), (50, 100, 40, 60), (200, 400, 45, 55)],
)
def test_wilson_matches_the_acceptance_table(
    hits: int, n: int, low_pct: int, high_pct: int
) -> None:
    interval = wilson_interval(hits, n)
    assert interval is not None
    assert (round(interval[0] * 100), round(interval[1] * 100)) == (low_pct, high_pct)


@pytest.mark.parametrize(
    ("hits", "n", "low", "high"),
    [
        (10, 20, 0.2992980081982124, 0.7007019918017876),
        (0, 10, 0.0, 0.27753279986288926),
        (10, 10, 0.7224672001371109, 1.0),
        (1, 30, 0.005908590381612441, 0.16670390991409173),
        (7, 9, 0.4525889691069889, 0.9367748928821533),
    ],
)
def test_wilson_matches_scipy(hits: int, n: int, low: float, high: float) -> None:
    assert wilson_interval(hits, n) == pytest.approx((low, high), abs=1e-12)


def test_wilson_accepts_other_levels_and_fractional_counts() -> None:
    wide = wilson_interval(10, 20, z=2.5758293035489004)
    assert wide == pytest.approx((0.25044770032177954, 0.7495522996782205), abs=1e-12)
    # 按有效样本数算区间：命中率 58% × n_eff 10 = 5.8 次命中。手算：
    # z² = 3.841459；中心 = (0.58 + 0.192073) ÷ 1.384146 = 0.557797；
    # 半宽 = 1.959964 × √(0.2436 ÷ 10 + 3.841459 ÷ 400) ÷ 1.384146 = 0.260960。
    # 期望值另用 30 位十进制独立算过。
    fractional = wilson_interval(5.8, 10)
    assert fractional == pytest.approx((0.29683771139094, 0.81875704063100), abs=1e-12)


def test_wilson_stays_inside_zero_one_and_contains_the_rate() -> None:
    for n in (1, 3, 30, 99, 1000):
        for hits in range(n + 1):
            interval = wilson_interval(hits, n)
            assert interval is not None
            assert 0 <= interval[0] <= hits / n <= interval[1] <= 1


def test_wilson_without_samples_has_no_interval() -> None:
    assert wilson_interval(0, 0) is None
    assert wilson_interval(0, -1) is None


@pytest.mark.parametrize("hits", [-0.1, 10.1, math.nan])
def test_wilson_rejects_impossible_counts(hits: float) -> None:
    with pytest.raises(ValueError, match="hits"):
        wilson_interval(hits, 10)


def test_wilson_rejects_a_non_positive_quantile() -> None:
    with pytest.raises(ValueError, match="z"):
        wilson_interval(5, 10, z=0)


# ---------------------------------------------------------------- 二项检验


@pytest.mark.parametrize(
    ("hits", "n", "p0", "expected"),
    [
        (1, 1, 0.3, 0.3),
        (5, 5, 0.5, 0.03125),
        (3, 10, 0.2, 0.32220047360000015),
        (12, 40, 0.17, 0.030088462198126092),
        (9, 30, 0.05, 1.0678057083488735e-05),
        (60, 200, 0.25, 0.06247223105646393),
        (300, 365, 0.2, 1.075316153224109e-143),
        (1, 2190, 0.0001, 0.19668707875748975),
        (2500, 5000, 0.5, 0.5056416137477397),
        (4000, 8000, 0.45, 1.6857110565116788e-19),
    ],
)
def test_binom_sf_matches_scipy(hits: int, n: int, p0: float, expected: float) -> None:
    assert binom_sf(hits, n, p0) == pytest.approx(expected, rel=1e-9, abs=0.0)


def test_binom_sf_matches_exact_fair_coin_counting() -> None:
    n = 25
    for hits in range(n + 1):
        exact = sum(math.comb(n, k) for k in range(hits, n + 1)) / 2**n
        assert binom_sf(hits, n, 0.5) == pytest.approx(exact, rel=1e-12)


def test_binom_sf_edges() -> None:
    assert binom_sf(0, 0, 0.3) == 1.0
    assert binom_sf(0, 50, 0.3) == 1.0
    assert binom_sf(1, 50, 0.0) == 0.0
    assert binom_sf(0, 50, 0.0) == 1.0
    assert binom_sf(50, 50, 1.0) == 1.0


def test_binom_sf_is_monotone_and_never_exceeds_one() -> None:
    values = [binom_sf(hits, 600, 0.37) for hits in range(601)]
    assert max(values) <= 1
    assert values[1] == pytest.approx(1, abs=1e-11)
    assert all(later <= earlier + 1e-11 for earlier, later in pairwise(values))


@pytest.mark.parametrize(
    ("hits", "n", "p0"), [(-1, 5, 0.5), (6, 5, 0.5), (1, 5, -0.1), (1, 5, 1.1), (1, 5, math.nan)]
)
def test_binom_sf_rejects_impossible_input(hits: int, n: int, p0: float) -> None:
    with pytest.raises(ValueError, match=r"hits|p0"):
        binom_sf(hits, n, p0)


# ---------------------------------------------------------------- 有效样本数


@pytest.mark.parametrize(
    ("days", "horizon_h", "expected"),
    [
        (63, 4, 0.10), (63, 24, 0.25), (63, 72, 0.43),
        (730, 4, 0.03), (730, 24, 0.07), (730, 72, 0.13),
        (1460, 4, 0.02), (1460, 24, 0.05), (1460, 72, 0.09),
    ],
)  # fmt: skip
def test_min_detectable_ic_matches_the_spec_table(
    days: int, horizon_h: int, expected: float
) -> None:
    smallest = min_detectable_ic(overlap_n_eff(days * 6, horizon_h))
    assert smallest is not None
    assert round(smallest, 2) == expected


def test_overlap_n_eff_never_exceeds_n() -> None:
    assert overlap_n_eff(378, 24) == 63
    assert overlap_n_eff(378, 4) == 378
    assert overlap_n_eff(378, 1) == 378, "窗口短于步长就没有重叠"
    assert overlap_n_eff(100, 24, step_h=1) == pytest.approx(100 / 24)
    assert overlap_n_eff(0, 24) == 0


@pytest.mark.parametrize(("n", "horizon_h", "step_h"), [(-1, 24, 4), (10, 0, 4), (10, 24, 0)])
def test_overlap_n_eff_rejects_bad_input(n: int, horizon_h: int, step_h: int) -> None:
    with pytest.raises(ValueError, match="必须"):
        overlap_n_eff(n, horizon_h, step_h)


def test_min_detectable_ic_needs_samples() -> None:
    assert min_detectable_ic(0) is None
    assert min_detectable_ic(-3) is None
    assert min_detectable_ic(4) == pytest.approx(0.98)


def test_non_overlapping_is_greedy_from_the_earliest() -> None:
    hours = [0, 1, 3, 4, 5, 8, 8, 20]
    times = [h * HOUR_MS for h in hours]
    # 0 选；1、3 太近；4 与 0 恰好隔 4 小时，选；5 太近；8 选；同一时刻的第二个 8 不选；20 选。
    assert non_overlapping(times, 4 * HOUR_MS) == (0, 3, 5, 7)
    assert non_overlapping(times, 100 * HOUR_MS) == (0,)
    assert non_overlapping((), HOUR_MS) == ()


def test_cluster_share_counts_adjacent_gaps() -> None:
    times = [h * HOUR_MS for h in (0, 1, 3, 7, 7, 20)]
    # 相邻间隔 1、2、4、0、13 小时：小于 4 小时的有 1、2、0 三个，共 5 个间隔。
    assert cluster_share(times, 4 * HOUR_MS) == pytest.approx(3 / 5)
    assert cluster_share([0, 0], HOUR_MS) == 1.0
    assert cluster_share([0, HOUR_MS], HOUR_MS) == 0.0, "间隔恰好等于窗口不算扎堆"
    assert cluster_share([5], HOUR_MS) is None
    assert cluster_share((), HOUR_MS) is None


@pytest.mark.parametrize(("times", "window_ms"), [((2, 1), 10), ((1, 2), 0), ((1, 2), -5)])
def test_event_time_input_is_checked(times: tuple[int, ...], window_ms: int) -> None:
    with pytest.raises(ValueError, match=r"升序|窗口"):
        non_overlapping(times, window_ms)
    with pytest.raises(ValueError, match=r"升序|窗口"):
        cluster_share(times, window_ms)
