"""秩相关（IC）。"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from typing import Final

__all__ = ["average_ranks", "spearman"]

_MIN_PAIRS: Final = 3


def average_ranks(values: Sequence[float]) -> tuple[float, ...]:
    """每个值的秩（从 1 起），并列值取平均秩；顺序与输入一致。

    Raises:
        ValueError: 含 NaN（NaN 排不了序，缺失要由调用方先剔除）。
    """
    if any(map(math.isnan, values)):
        raise ValueError("含 NaN，无法排秩")
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    start = 0
    while start < len(order):
        stop = start + 1
        while stop < len(order) and values[order[stop]] == values[order[start]]:
            stop += 1
        for i in order[start:stop]:
            ranks[i] = (start + 1 + stop) / 2
        start = stop
    return tuple(ranks)


def spearman(x: Sequence[float], y: Sequence[float]) -> float | None:
    """Spearman 秩相关，[-1, 1]。

    Args:
        x / y: 等长、逐项配对、都不含缺失（调用方先剔除任一侧缺失的格）。

    Returns:
        相关系数；少于 3 对、或任一侧全部相同（没有秩方差）为 None。

    Raises:
        ValueError: 两边长度不同，或含 NaN。
    """
    if len(x) != len(y):
        raise ValueError(f"两边长度不同: {len(x)} 与 {len(y)}")
    rank_x, rank_y = average_ranks(x), average_ranks(y)
    if len(x) < _MIN_PAIRS or len(set(rank_x)) == 1 or len(set(rank_y)) == 1:
        return None
    return max(-1.0, min(1.0, statistics.correlation(rank_x, rank_y)))
