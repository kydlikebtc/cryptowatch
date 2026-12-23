"""IC 的显著性：与现成实现一致、纯噪声不超报、真信号检得出。"""

from __future__ import annotations

import math
import random

import pytest

from quant.stats.newey_west import newey_west_mean
from quant.stats.rank import spearman
from research.study._inference import ic_test, standard_ranks

from .synthetic import autoregressive, overlapping_returns


def test_mean_of_rank_products_is_the_spearman_correlation() -> None:
    x = [3.0, 1.0, 2.0, 2.0, 5.0, 4.0]
    y = [2.0, 1.0, 4.0, 3.0, 6.0, 3.0]
    a, b = standard_ranks(x), standard_ranks(y)
    assert math.isclose(sum(a), 0, abs_tol=1e-12)
    assert math.isclose(math.sumprod(a, a) / 6, 1)
    assert math.isclose(math.sumprod(a, b) / 6, spearman(x, y) or 0)


def test_t_follows_the_spec_and_p_is_never_more_optimistic() -> None:
    rng = random.Random(5)  # noqa: S311
    x = autoregressive(rng, 900, 0.95)
    y = overlapping_returns(rng, 900, 6)
    result = ic_test(x, y, 24, min_n_eff=30)
    a, b = standard_ranks(x), standard_ranks(y)
    want = newey_west_mean([p * q for p, q in zip(a, b, strict=True)], 5)
    assert want is not None
    assert result.t_adj == want.t
    assert result.ic == spearman(x, y)
    assert result.n_eff == 150
    assert result.p is not None
    assert math.erfc(abs(want.t) / math.sqrt(2)) <= result.p <= 1


def test_without_overlap_both_formulas_agree_closely() -> None:
    rng = random.Random(6)  # noqa: S311
    x, y = autoregressive(rng, 2000, 0.5), overlapping_returns(rng, 2000, 1)
    result = ic_test(x, y, 4, min_n_eff=30)
    assert result.p is not None
    assert result.t_adj is not None
    assert math.isclose(result.p, math.erfc(abs(result.t_adj) / math.sqrt(2)), rel_tol=0.05)


def test_small_or_degenerate_samples_get_no_verdict() -> None:
    rng = random.Random(7)  # noqa: S311
    x, y = autoregressive(rng, 100, 0.5), overlapping_returns(rng, 100, 18)
    small = ic_test(x, y, 72, min_n_eff=30)
    assert small.ic is not None
    assert (small.t_adj, small.p) == (None, None)
    assert small.n_eff == pytest.approx(100 / 18)
    flat = ic_test([1.0] * 100, y, 4, min_n_eff=1)
    assert (flat.ic, flat.t_adj, flat.p) == (None, None, None)
    same = ic_test([1.0, 2.0] * 50, [1.0, 2.0] * 50, 4, min_n_eff=1)
    assert same.ic == 1
    assert same.t_adj is None, "逐格贡献全相同，没有离散度可言"
    with pytest.raises(ValueError, match="整数倍"):
        ic_test(x, y, 6, min_n_eff=30)


def test_an_anti_persistent_factor_falls_back_to_the_spec_t() -> None:
    x = [(-1.0) ** i * (1 + i % 7 / 100) for i in range(400)]
    y = [math.sin(i * math.pi * 0.98) + i % 5 / 50 for i in range(400)]
    result = ic_test(x, y, 72, min_n_eff=1)
    assert result.p is not None
    assert result.t_adj is not None


@pytest.mark.parametrize(("persistence", "steps"), [(0.0, 1), (0.0, 18), (0.95, 6), (0.98, 18)])
def test_false_positive_rate_stays_near_nominal(persistence: float, steps: int) -> None:
    """300 次纯噪声：名义 5%，容许抽样误差（标准误约 1.3 个百分点）。"""
    rng = random.Random(1000 * steps + int(100 * persistence))  # noqa: S311
    hits = 0
    for _ in range(300):
        x, y = autoregressive(rng, 1200, persistence), overlapping_returns(rng, 1200, steps)
        p = ic_test(x, y, 4 * steps, min_n_eff=30).p
        hits += p is not None and p < 0.05
    assert hits / 300 <= 0.09
