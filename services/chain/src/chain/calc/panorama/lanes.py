"""多 / 空强平额泳道（只读市场库的强平桶）。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from chain.calc.panorama.cells import tidy
from chain.calc.panorama.grid import MINUTE_MS, Grid
from chain.domain import CexVenue, LiqMinute
from common.logging import get_logger

__all__ = ["LiqLanes", "build_liq_lanes"]

_log = get_logger(__name__)
_USD_PER_M: Final = 1_000_000.0
_PCT: Final = 100.0


@dataclass(frozen=True, slots=True)
class LiqLanes:
    """每列的强平额，长度等于列数。0 表示这一列基本收全、没有强平；不知道为 None。

    没有任何强平桶的列两侧都是 None；收得不全的列（见 `build_liq_lanes`）已收到的强平照给，
    没收到的那一侧为 None。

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


def _whole_columns(rows: Sequence[LiqMinute], grid: Grid, min_cover_pct: float) -> frozenset[int]:
    """收全的列：`complete` 的「场所 × 分钟」够 `min_cover_pct`。

    分母按整个视图里有数据的场所算，一所整列没有也算缺。断流的分钟照样落一行、金额是 0，所以
    不能数行数。
    """
    need = len({r.venue for r in rows}) * (grid.col_ms // MINUTE_MS) * min_cover_pct / _PCT
    whole = Counter(grid.col(r.open_ms) for r in rows if r.complete)
    return frozenset(col for col, count in whole.items() if count >= need)


def build_liq_lanes(
    minutes: Iterable[LiqMinute] | None,
    venues: Sequence[CexVenue],
    grid: Grid,
    digits: int,
    *,
    min_cover_pct: float,
) -> LiqLanes:
    """启用场所的强平桶按列求和；`minutes` 为 None（市场库不可用）时全部为 None。

    收得不全的列分两种情形：某一侧收到过强平，金额是真的，照给（只是下限）；某一侧一笔都没收到，
    说不出「没有强平」，给 None。整列都给 None 会把行情最急、最容易断流的那几列抹掉。

    Args:
        min_cover_pct: 一列里收全的分钟至少要有这么多比例，才能把「没收到」当成「没有」。
    """
    rows = [m for m in minutes or () if m.venue in venues and grid.has(m.open_ms)]
    longs: dict[int, float] = {}
    shorts: dict[int, float] = {}
    for row in rows:
        col = grid.col(row.open_ms)
        longs[col] = longs.get(col, 0.0) + row.long_usd
        shorts[col] = shorts.get(col, 0.0) + row.short_usd
    whole = _whole_columns(rows, grid, min_cover_pct)

    def lane(sums: Mapping[int, float]) -> tuple[float | None, ...]:
        known = {col: usd for col, usd in sums.items() if usd > 0 or col in whole}
        cols = range(grid.cols)
        return tuple(tidy(known[c] / _USD_PER_M, digits) if c in known else None for c in cols)

    partial = longs.keys() - whole
    if partial:
        _log.debug(
            "panorama_liq_partial", view=grid.id, cols=len(partial), of=grid.cols,
            kept=sum(1 for col in partial if longs[col] > 0 or shorts[col] > 0),
        )  # fmt: skip
    return LiqLanes(lane(longs), lane(shorts), _is_lower_bound(rows, grid) if rows else None)
