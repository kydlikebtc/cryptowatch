"""被追踪地址的加仓统计：每侧的加仓均价、加仓量、处在亏损一侧的金额与户数（P6 规格 1.4 / 4.1）。

只看窗口内的加仓，**不扣之后的减仓**：回答的是「这段时间里加的仓平均在什么价位」，不是当前持仓的成本。
与 `hl` 足迹层不同，这里不设名义额门槛：均价按量加权，小户几乎影响不了它；
样本太少的情况由户数下限挡住。
"""

from __future__ import annotations

import math
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from chain.calc.mathx import round_sig
from chain.calc.panorama.cells import tidy
from chain.calc.panorama.grid import Grid
from common.logging import get_logger
from contract import PositionSide
from contract.panorama import EntrySide, HlEntryStats

__all__ = ["EntryFill", "build_entry_stats"]

_log = get_logger(__name__)
_USD_M: Final = 1e6
# 价格比数量多留几位：4 位有效数字在十万美元附近会差出几十美元。
_PX_DIGITS: Final = 7


@dataclass(frozen=True, slots=True)
class EntryFill:
    """一笔加仓（可以是同一地址同一分钟同一价位的若干笔合起来的）。

    Attributes:
        ts_ms: 成交时刻，或所在分钟的起点。
        address: 只用来数户数，不进入输出。
        side: 加的是哪个方向；反手时为新方向。
        size_base: 加仓量，> 0；反手只含新方向的那部分。
    """

    ts_ms: int
    address: str
    side: PositionSide
    price: float
    size_base: float


def _fill_ms(fill: EntryFill) -> int:
    return fill.ts_ms


def build_entry_stats(
    fills: Sequence[EntryFill], grid: Grid, ref_px: float, min_addresses: int, digits: int,
    covered_ms: int | None = None,
) -> HlEntryStats | None:  # fmt: skip
    """视图窗口内两侧的加仓统计；两侧都不够 `min_addresses` 户为 None。

    Args:
        fills: 按 `ts_ms` 升序。
        ref_px: 判断加仓价位盈亏的参考价（HL 标记价），也用来折算金额。
        digits: 数量与金额保留的有效数字。
        covered_ms: 从哪一刻起有被追踪的成交；晚于视图左边界时，统计实际从它算起。
            不知道为 None，`since_ms` 也就给 null。
    """
    left = bisect_left(fills, grid.start_ms, key=_fill_ms)
    inside = fills[left : bisect_left(fills, grid.end_ms, lo=left, key=_fill_ms)]
    longs = _side(inside, "long", grid, ref_px, min_addresses, digits)
    shorts = _side(inside, "short", grid, ref_px, min_addresses, digits)
    if longs is None and shorts is None:
        return None
    since_ms = None if covered_ms is None else max(grid.start_ms, covered_ms)
    return HlEntryStats(
        ref_px=ref_px, long=longs, short=shorts, since_ms=since_ms, min_addresses=min_addresses
    )


def _side(
    fills: Sequence[EntryFill], side: PositionSide, grid: Grid,
    ref_px: float, min_addresses: int, digits: int,
) -> EntrySide | None:  # fmt: skip
    """一侧的统计。加仓价正好等于参考价不算亏损一侧。"""
    rows = [fill for fill in fills if fill.side == side]
    holders = len({fill.address for fill in rows})
    if holders < min_addresses:
        if holders:
            _log.debug("panorama_entries_thin", view=grid.id, side=side, holders=holders,
                       min_addresses=min_addresses)  # fmt: skip
        return None
    total = math.fsum(fill.size_base for fill in rows)
    cost = math.fsum(fill.size_base * fill.price for fill in rows)
    losing = [
        fill.size_base
        for fill in rows
        if (fill.price > ref_px if side == "long" else fill.price < ref_px)
    ]
    return EntrySide(
        avg_px=round_sig(cost / total, _PX_DIGITS),
        add_btc=tidy(total, digits),
        trapped_usd_m=tidy(math.fsum(losing) * ref_px / _USD_M, digits),
        n=holders,
    )
