"""多 / 空强平额泳道（只读市场库的强平桶）。"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from chain.calc.panorama.cells import tidy
from chain.calc.panorama.grid import MINUTE_MS, Grid
from chain.domain import CexVenue, LiqMinute

__all__ = ["LiqLanes", "build_liq_lanes"]

_USD_PER_M: Final = 1_000_000.0


@dataclass(frozen=True, slots=True)
class LiqLanes:
    """每列的强平额，长度等于列数；没有任何强平桶的列为 None，有桶但没有强平为 0。

    Attributes:
        lower_bound: 金额是否只是下限；视图里没有强平数据为 None。
    """

    long_usd_m: tuple[float | None, ...]
    short_usd_m: tuple[float | None, ...]
    lower_bound: bool | None


def _is_lower_bound(rows: Sequence[LiqMinute], grid: Grid) -> bool:
    """含抽样流、断过流，或有数据的列里缺了某所的某些分钟，金额就只能当下限。"""
    if any(r.lower_bound or not r.complete for r in rows):
        return True
    columns = {grid.col(r.open_ms) for r in rows}
    venues = {r.venue for r in rows}
    return len(rows) < len(columns) * len(venues) * (grid.col_ms // MINUTE_MS)


def build_liq_lanes(
    minutes: Iterable[LiqMinute] | None, venues: Sequence[CexVenue], grid: Grid, digits: int
) -> LiqLanes:
    """启用场所的强平桶按列求和；`minutes` 为 None（市场库不可用）时全部为 None。"""
    rows = [m for m in minutes or () if m.venue in venues and grid.has(m.open_ms)]
    longs: dict[int, float] = {}
    shorts: dict[int, float] = {}
    for row in rows:
        col = grid.col(row.open_ms)
        longs[col] = longs.get(col, 0.0) + row.long_usd
        shorts[col] = shorts.get(col, 0.0) + row.short_usd

    def lane(sums: dict[int, float]) -> tuple[float | None, ...]:
        cols = range(grid.cols)
        return tuple(tidy(sums[c] / _USD_PER_M, digits) if c in sums else None for c in cols)

    return LiqLanes(lane(longs), lane(shorts), _is_lower_bound(rows, grid) if rows else None)
