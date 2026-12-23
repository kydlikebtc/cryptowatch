"""套单识别用的 OI 小工具：按时刻取快照、4H OI 增量、分位数。纯函数，不碰时钟、网络、库。

**无未来函数**：某时刻的 OI 只取「不晚于该时刻」的最近一条快照（且不早于容差）。入参里即使带着
更晚的快照（一口气重建历史时）也不会被用到，所以截到任意时刻的结果都是全量结果的前缀。
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass

from market.domain import OiSnap, Venue
from market.domain_p2 import BarAgg

__all__ = ["OiLookup", "build_lookup", "percentile"]

_MINUTE_MS = 60_000


@dataclass(frozen=True, slots=True)
class OiLookup:
    """一个场所的 OI 快照索引。

    Attributes:
        times: 各快照的时刻，升序。
        values: 对应的未平仓量，标的币数量。
        tol_ms: 取数容差：快照最多比目标时刻早这么多毫秒。
    """

    times: tuple[int, ...]
    values: tuple[float, ...]
    tol_ms: int

    def at(self, moment_ms: int) -> float | None:
        """`moment_ms` 时刻的 OI：不晚于它的最近一条快照；没有或超出容差为 None。"""
        index = bisect_right(self.times, moment_ms) - 1
        if index < 0 or moment_ms - self.times[index] > self.tol_ms:
            return None
        return self.values[index]

    def delta(self, bar: BarAgg) -> float | None:
        """一根 K 线内的 OI 增量 = 收盘时 OI − 开盘时 OI；任一端取不到为 None。"""
        opened, closed = self.at(bar.open_ms), self.at(bar.close_ms)
        if opened is None or closed is None:
            return None
        return closed - opened


def build_lookup(snaps: Sequence[OiSnap], venue: Venue, tol_min: float) -> OiLookup:
    """把一个场所的 OI 快照建成索引。

    Args:
        snaps: 该所的 OI 快照，按 `ts_ms` 升序（允许同刻重复，取后一条）。
        venue: 期望的场所。
        tol_min: 取数容差，分钟（规则 `traps.oi_tolerance_min`）。

    Raises:
        ValueError: 混入了别的场所的快照，或没有按时间升序（调用方的编程错误）。
    """
    prev_ms: int | None = None
    for snap in snaps:
        if snap.venue != venue:
            raise ValueError(f"OI 快照场所不符: 需要 {venue}，收到 {snap.venue}")
        if prev_ms is not None and snap.ts_ms < prev_ms:
            raise ValueError(f"OI 快照必须按 ts_ms 升序: {prev_ms} 之后是 {snap.ts_ms}")
        prev_ms = snap.ts_ms
    return OiLookup(
        times=tuple(s.ts_ms for s in snaps),
        values=tuple(s.oi_base for s in snaps),
        tol_ms=round(tol_min * _MINUTE_MS),
    )


def percentile(values: Sequence[float], pct: float) -> float:
    """线性插值分位数：排序后秩 `pct ÷ 100 × (n − 1)` 处的值（相邻两个样本间线性插值）。

    Raises:
        ValueError: 样本为空，或 `pct` 不在 [0, 100] 内。
    """
    if not values:
        raise ValueError("分位数的样本不能为空")
    if not 0 <= pct <= 100:
        raise ValueError(f"分位必须在 [0, 100] 内: {pct}")
    ordered = sorted(values)
    rank = pct / 100 * (len(ordered) - 1)
    lower = math.floor(rank)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (rank - lower)
