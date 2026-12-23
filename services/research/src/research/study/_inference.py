"""IC 的显著性：t 值按规格算，p 值另外校准。

`t_adj` 严格按规格 4.4：逐格 IC 贡献（两边标准化秩之积，均值恰好是 Spearman 秩相关）的
Newey–West t 值，滞后 = 窗口 ÷ 4 − 1。

它有一个已知偏差：收益重叠到第 `滞后` 阶才断，Bartlett 核却把高阶自协方差打了折，标准误偏小。
因子本身变化慢时（费率分位、均线距离都是）尤其明显——用纯噪声模拟，名义 5% 的检验实际误报
10%–12%，直接拿去做 BH 会让假发现率超标。

所以 p 值取两种算法里**更保守**的一个：上面的 t，以及按原假设算的 t——因子与收益无关时，
乘积的自协方差等于两边自协方差之积，收益的自协方差在重叠之外为 0，于是长期方差
= `1 + 2 Σ ρ_x(l) ρ_y(l)`，没有核的折扣。模拟里它在各种持续性下都回到 4%–6%。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import fmean

from quant.stats.effn import overlap_n_eff
from quant.stats.newey_west import newey_west_mean, overlap_lag
from quant.stats.rank import average_ranks, spearman

__all__ = ["IcTest", "ic_test", "standard_ranks"]


@dataclass(frozen=True, slots=True)
class IcTest:
    """一组配对样本的 IC 与显著性。

    Attributes:
        ic: Spearman 秩相关；少于 3 对或一侧全部相同为 None。
        t_adj: Newey–West 调整后的 t 值；有效样本数不足或算不出来为 None。
        p: 校准后的双侧 p 值，与 `t_adj` 同时有值；不小于 `t_adj` 对应的正态 p。
        n_eff: 有效样本数。
    """

    ic: float | None
    t_adj: float | None
    p: float | None
    n_eff: float


def standard_ranks(values: Sequence[float]) -> tuple[float, ...]:
    """秩（并列取平均）标准化到均值 0、总体方差 1；调用方保证取值不全相同。"""
    ranks = average_ranks(values)
    middle = (len(values) + 1) / 2
    centered = [rank - middle for rank in ranks]
    scale = math.sqrt(math.sumprod(centered, centered) / len(centered))
    return tuple(value / scale for value in centered)


def _null_variance(x: Sequence[float], y: Sequence[float], lag: int) -> float:
    """原假设（两边无关）下乘积序列的长期方差；两边都已标准化。"""
    n = len(x)
    total = 1.0
    for step in range(1, lag + 1):
        rho_x = math.sumprod(x[step:], x[: n - step]) / n
        rho_y = math.sumprod(y[step:], y[: n - step]) / n
        total += 2 * rho_x * rho_y
    return total


def ic_test(x: Sequence[float], y: Sequence[float], window_h: int, *, min_n_eff: float) -> IcTest:
    """按时间升序配对的因子值与未来收益 → IC、t、p。

    Args:
        x: 因子的标准化值。
        y: 同一格之后 `window_h` 小时的收益。
        window_h: 标签窗口，4 小时的正整数倍。
        min_n_eff: 有效样本数低于它只给 IC：正态近似在小样本下误报偏多，不拿来当证据。

    Raises:
        ValueError: 窗口不是 4 小时的整数倍，或两边长度不同。
    """
    lag, n_eff = overlap_lag(window_h), overlap_n_eff(len(x), window_h)
    ic = spearman(x, y)
    if ic is None or n_eff < min_n_eff:
        return IcTest(ic, None, None, n_eff)
    ranks_x, ranks_y = standard_ranks(x), standard_ranks(y)
    product = [a * b for a, b in zip(ranks_x, ranks_y, strict=True)]
    tested = newey_west_mean(product, lag)
    if tested is None:
        return IcTest(ic, None, None, n_eff)
    variance = _null_variance(ranks_x, ranks_y, min(lag, len(x) - 1))
    # 方差算出来不为正（因子高频反转）时没有可用的第二种算法，只看第一种。
    cautious = abs(fmean(product)) / math.sqrt(variance / len(x)) if variance > 0 else math.inf
    statistic = min(abs(tested.t), cautious)
    return IcTest(ic, tested.t, math.erfc(statistic / math.sqrt(2)), n_eff)
