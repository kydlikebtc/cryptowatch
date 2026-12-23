"""重叠窗口均值的 Newey–West 调整 t 值。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import fmean

__all__ = ["NeweyWest", "newey_west_mean", "overlap_lag"]


@dataclass(frozen=True, slots=True)
class NeweyWest:
    """序列均值的检验结果。

    Attributes:
        mean: 样本均值。
        se: 调整后的标准误。
        t: `mean ÷ se`。
        n: 样本数。
        lag: 用的滞后阶数。
    """

    mean: float
    se: float
    t: float
    n: int
    lag: int


def overlap_lag(horizon_h: int, step_h: int = 4) -> int:
    """重叠标签的滞后阶数 = `horizon_h ÷ step_h − 1`，不小于 0（步长 4 小时：24h → 5）。

    Raises:
        ValueError: `horizon_h` 不是 `step_h` 的正整数倍。
    """
    if step_h <= 0 or horizon_h <= 0 or horizon_h % step_h:
        raise ValueError(f"窗口 {horizon_h}h 必须是步长 {step_h}h 的正整数倍")
    return horizon_h // step_h - 1


def _long_run_variance(residuals: Sequence[float], lag: int) -> float:
    """Bartlett 核的长期方差：`γ₀ + 2 Σ (1 − l ÷ (lag + 1)) γ_l`，`γ_l` 的分母是 n。"""
    n = len(residuals)
    total = math.sumprod(residuals, residuals)
    for step in range(1, lag + 1):
        weight = 1 - step / (lag + 1)
        total += 2 * weight * math.sumprod(residuals[step:], residuals[: n - step])
    return total / n


def newey_west_mean(values: Sequence[float], lag: int) -> NeweyWest | None:
    """检验均值是否为 0：Bartlett 核的长期方差，按时间升序。

    方差用 `n ÷ (n − 1)` 的小样本修正，使 `lag = 0` 时恰好等于普通单样本 t 值（验收要求）。

    Args:
        values: 时间升序的序列（如逐格 IC 贡献或逐格收益）。
        lag: 滞后阶数，≥ 0；大于 `n − 1` 时按 `n − 1` 算。

    Returns:
        结果；少于 2 个样本、或长期方差 ≤ 0（含全部相同）为 None。

    Raises:
        ValueError: `lag` 为负，或序列含 NaN / 无穷。
    """
    if lag < 0:
        raise ValueError(f"滞后阶数不能为负: {lag}")
    if not all(map(math.isfinite, values)):
        raise ValueError("序列必须全部是有限数")
    n = len(values)
    # 常数序列要先挡掉：均值的舍入误差会留下 1e-17 量级的「离差」，除出天文数字的 t 值。
    if n < 2 or min(values) == max(values):
        return None
    used_lag = min(lag, n - 1)
    mean = fmean(values)
    variance = _long_run_variance([v - mean for v in values], used_lag) / (n - 1)
    if variance <= 0:
        return None
    se = math.sqrt(variance)
    return NeweyWest(mean=mean, se=se, t=mean / se, n=n, lag=used_lag)
