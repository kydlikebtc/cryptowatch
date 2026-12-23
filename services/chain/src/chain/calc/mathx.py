"""计算器共用的小段数学：分位、z 值、加权分位、ATR、取整、四象限判定。全部是纯函数。

分位一律用线性插值（与多数统计软件的默认算法相同）；空输入返回 None，不抛异常。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from itertools import pairwise
from typing import Literal

__all__ = [
    "Quadrant",
    "clamp",
    "floor_bin",
    "mean_std",
    "percentile",
    "percentile_rank",
    "quadrant",
    "round_sig",
    "weighted_mean",
    "weighted_quantile",
    "wilder_atr",
    "zscore",
]

Quadrant = Literal["open_long", "close_long", "open_short", "close_short", "unknown"]
"""价 × OI × CVD 的四象限；`unknown` 为方向不明。"""


def clamp(value: float, lo: float, hi: float) -> float:
    """截断到 `[lo, hi]`。"""
    return min(max(value, lo), hi)


def floor_bin(value: float, width: float) -> float:
    """价格桶下沿 `floor(value ÷ width) × width`。

    Raises:
        ValueError: `width` 不是正数。
    """
    if width <= 0:
        raise ValueError(f"桶宽必须为正: {width}")
    return math.floor(value / width) * width


def round_sig(value: float, digits: int) -> float:
    """保留 `digits` 位有效数字；0 原样返回。

    Raises:
        ValueError: `digits` 小于 1，或 `value` 不是有限数。
    """
    if digits < 1 or not math.isfinite(value):
        raise ValueError(f"参数非法: value={value}, digits={digits}")
    if value == 0:
        return 0.0
    return round(value, digits - 1 - math.floor(math.log10(abs(value))))


def percentile(values: Sequence[float], pct: float) -> float | None:
    """第 `pct`（0–100）分位，线性插值；空序列为 None。输入不要求有序。

    Raises:
        ValueError: `pct` 超出 0–100。
    """
    if not 0 <= pct <= 100:
        raise ValueError(f"分位必须在 0–100: {pct}")
    if not values:
        return None
    ordered = sorted(values)
    rank = (len(ordered) - 1) * pct / 100
    below = math.floor(rank)
    above = min(below + 1, len(ordered) - 1)
    return ordered[below] + (ordered[above] - ordered[below]) * (rank - below)


def percentile_rank(values: Sequence[float], value: float) -> float | None:
    """`value` 在 `values` 里的分位（0–100）：小于它的个数加相等的一半，再除以总数。"""
    if not values:
        return None
    below = sum(1 for v in values if v < value)
    equal = sum(1 for v in values if v == value)
    return (below + equal / 2) / len(values) * 100


def mean_std(values: Sequence[float]) -> tuple[float, float] | None:
    """均值与**总体**标准差（除以 n）；空序列为 None。"""
    if not values:
        return None
    mean = math.fsum(values) / len(values)
    return mean, math.sqrt(math.fsum((v - mean) ** 2 for v in values) / len(values))


def zscore(values: Sequence[float], value: float) -> float | None:
    """`(value − 均值) ÷ 标准差`；空序列或标准差为 0 时为 None。"""
    stats = mean_std(values)
    if stats is None or math.isclose(stats[1], 0.0, abs_tol=1e-12):
        return None
    return (value - stats[0]) / stats[1]


def weighted_mean(pairs: Sequence[tuple[float, float]]) -> float | None:
    """`(取值, 权重)` 的加权均值；权重合计不为正时为 None。"""
    total = math.fsum(weight for _, weight in pairs)
    if total <= 0:
        return None
    return math.fsum(value * weight for value, weight in pairs) / total


def weighted_quantile(pairs: Sequence[tuple[float, float]], q: float) -> float | None:
    """`(取值, 权重)` 的加权分位：取值升序累加权重，第一个累计占比 ≥ `q` 的取值。

    Args:
        q: 0–1。

    Returns:
        权重合计不为正时为 None。权重为 0 的取值不会被选中。

    Raises:
        ValueError: `q` 超出 0–1，或有负权重。
    """
    if not 0 <= q <= 1:
        raise ValueError(f"分位必须在 0–1: {q}")
    if any(weight < 0 for _, weight in pairs):
        raise ValueError("权重不能为负")
    positive = sorted((value, weight) for value, weight in pairs if weight > 0)
    if not positive:
        return None
    target = q * math.fsum(weight for _, weight in positive)
    cumulative = 0.0
    for value, weight in positive:
        cumulative += weight
        if cumulative >= target or math.isclose(cumulative, target):
            return value
    return positive[-1][0]


def wilder_atr(bars: Sequence[tuple[float, float, float]], period: int) -> tuple[float | None, ...]:
    """Wilder ATR，与输入等长。

    第一根没有前收盘价，不产生真实波幅；攒够 `period` 个真实波幅时取简单均值作为起点，之后
    `ATR = (ATR前 × (period − 1) + TR) ÷ period`。每个位置只用到它自己与更早的条。

    Args:
        bars: `(high, low, close)`，按时间升序、连续。

    Returns:
        不足 `period + 1` 根的位置为 None。

    Raises:
        ValueError: `period` 小于 1。
    """
    if period < 1:
        raise ValueError(f"period 必须 ≥ 1: {period}")
    out: list[float | None] = [None] * min(len(bars), 1)
    seed: list[float] = []
    atr: float | None = None
    for (_, _, prev_close), (high, low, _) in pairwise(bars):
        true_range = max(high - low, abs(high - prev_close), abs(low - prev_close))
        if atr is not None:
            atr = (atr * (period - 1) + true_range) / period
        else:
            seed.append(true_range)
            atr = math.fsum(seed) / period if len(seed) == period else None
        out.append(atr)
    return tuple(out)


def quadrant(price_delta: float, oi_delta: float, cvd: float | None) -> Quadrant:
    """四象限判定，与主终端衍生品规格 3.2 同一定义。

    价↑ OI↑ 为开多；价↓ OI↓ 为平多；价↓ OI↑ 为开空；价↑ OI↓ 为平空。价格与 CVD **反向**、价格或
    OI 没动、或没有 CVD 时为 `unknown`；CVD 恰为 0 不算反向，照常归因。

    Args:
        price_delta: 收盘 − 开盘。
        oi_delta: 期末 OI − 期初 OI（单边）。
        cvd: 主动净量；没有买卖量为 None。
    """
    if cvd is None or price_delta == 0 or oi_delta == 0 or price_delta * cvd < 0:
        return "unknown"
    if price_delta > 0:
        return "open_long" if oi_delta > 0 else "close_short"
    return "open_short" if oi_delta > 0 else "close_long"
