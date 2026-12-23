"""单边 OI 的合并、5 分钟变化量与列末合计。

OKX 的 5 分钟历史只有约 5 天，更早只有 1 小时点（规格 3.3）：两个相邻已知点相隔不超过 1 小时时，
把其间的 ΔOI 按各 5 分钟桶的成交量分摊；相隔更久视为缺数据，不分摊。分摊只用到右端点已经公布的
区间，所以不含未来数据；分摊之和恒等于实测的 ΔOI。
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from itertools import pairwise
from typing import Final

from chain.calc.panorama.cells import tidy
from chain.calc.panorama.grid import MINUTE_MS, Grid
from chain.domain import OiPoint

__all__ = ["SLOT_MS", "combine", "merge_points", "oi_lane", "slot_deltas"]

SLOT_MS: Final = 5 * MINUTE_MS
"""四象限归因的时间单位：5 分钟。"""
_HOUR_MS: Final = 60 * MINUTE_MS
"""最粗的 OI 粒度（1h 点）；相邻点的间隔超过它就是缺数据。"""


def merge_points(points: Iterable[OiPoint], now_ms: int) -> dict[int, float]:
    """时刻 → 单边 OI，按时刻升序；同一时刻以 5m 为准。

    `now_ms` 之后的点与没有落在 5 分钟边界上的点忽略。
    """
    kept = [p for p in points if p.ts_ms <= now_ms and p.ts_ms % SLOT_MS == 0]
    # 同一时刻 1h 排在 5m 前面，后写入的 5m 覆盖它。
    return {p.ts_ms: p.oi_base for p in sorted(kept, key=lambda p: (p.ts_ms, p.res == "5m"))}


def slot_deltas(points: Mapping[int, float], volumes: Mapping[int, float]) -> dict[int, float]:
    """一所的 5 分钟桶起点 → ΔOI。

    Args:
        points: `merge_points` 的结果（升序）。
        volumes: 5 分钟桶起点 → 成交量，只作分摊权重；区间内合计为 0 则该区间没有结果。
    """
    out: dict[int, float] = {}
    for (left, before), (right, after) in pairwise(points.items()):
        delta = after - before
        if right - left == SLOT_MS:
            out[left] = delta
        elif right - left <= _HOUR_MS:
            slots = range(left, right, SLOT_MS)
            total = math.fsum(volumes.get(s, 0.0) for s in slots)
            if total > 0:
                out.update({s: delta * volumes.get(s, 0.0) / total for s in slots})
    return out


def combine(per_venue: Sequence[Mapping[int, float]]) -> dict[int, float]:
    """各所按时刻相加，只留**每一所都有值**的时刻，升序；没有启用的场所为空。"""
    if not per_venue:
        return {}
    shared = set(per_venue[0]).intersection(*per_venue[1:])
    return {key: math.fsum(values[key] for values in per_venue) for key in sorted(shared)}


def oi_lane(totals: Mapping[int, float], grid: Grid, digits: int) -> tuple[float | None, ...]:
    """每列**列末**时刻的 OI 合计；那一刻没有合计的列为 None（不插值）。"""
    ends = (grid.start_ms + (col + 1) * grid.col_ms for col in range(grid.cols))
    return tuple(tidy(totals[end], digits) if end in totals else None for end in ends)
