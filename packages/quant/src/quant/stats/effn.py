"""有效样本数与事件聚集度：重叠窗口、扎堆事件都会让「样本数」虚高。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from itertools import pairwise
from typing import Final

__all__ = ["cluster_share", "min_detectable_ic", "non_overlapping", "overlap_n_eff"]

_Z: Final = 1.96


def overlap_n_eff(n: int, horizon_h: int, step_h: int = 4) -> float:
    """逐格重叠标签的有效样本数 ≈ `n ÷ (horizon_h ÷ step_h)`，不大于 n。

    Raises:
        ValueError: `n` 为负，或窗口、步长不为正。
    """
    if n < 0 or horizon_h <= 0 or step_h <= 0:
        raise ValueError(f"n 必须非负、窗口与步长必须为正: {n}, {horizon_h}, {step_h}")
    return n * step_h / max(horizon_h, step_h)


def _check_events(times_ms: Sequence[int], window_ms: int) -> None:
    if window_ms <= 0:
        raise ValueError(f"窗口必须为正: {window_ms}")
    if any(later < earlier for earlier, later in pairwise(times_ms)):
        raise ValueError("事件时刻必须升序")


def non_overlapping(times_ms: Sequence[int], window_ms: int) -> tuple[int, ...]:
    """贪心选出互不重叠的事件：从最早的开始，与上一个选中的间隔 ≥ `window_ms` 才选。

    Args:
        times_ms: 事件时刻，升序，可有相同时刻。
        window_ms: 窗口长度。

    Returns:
        选中事件在输入里的下标，升序；其个数就是 `n_eff`。

    Raises:
        ValueError: 输入未升序或窗口不为正。
    """
    _check_events(times_ms, window_ms)
    picked: list[int] = []
    for i, ts_ms in enumerate(times_ms):
        if not picked or ts_ms - times_ms[picked[-1]] >= window_ms:
            picked.append(i)
    return tuple(picked)


def cluster_share(times_ms: Sequence[int], window_ms: int) -> float | None:
    """事件聚集度：相邻两次事件的间隔里，小于窗口的占比，0–1；少于 2 个事件为 None。

    分母是间隔数（事件数 − 1）：第一个事件没有「前一次」，不参与计算。

    Raises:
        ValueError: 输入未升序或窗口不为正。
    """
    _check_events(times_ms, window_ms)
    if len(times_ms) < 2:
        return None
    close = sum(later - earlier < window_ms for earlier, later in pairwise(times_ms))
    return close / (len(times_ms) - 1)


def min_detectable_ic(n_eff: float) -> float | None:
    """95% 置信下可分辨的最小 |IC| = `1.96 ÷ √n_eff`；`n_eff ≤ 0` 为 None。

    `n_eff < 4` 时结果会接近甚至超过 1，意思是这点样本什么都分辨不出来。
    """
    return _Z / math.sqrt(n_eff) if n_eff > 0 else None
