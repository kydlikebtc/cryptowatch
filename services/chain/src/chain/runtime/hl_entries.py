"""被追踪地址加仓明细的压缩读取：同一分钟、同一地址、同一成交价、同一方向的合成一行再缓存。

合并是无损的：视图的列都是整分钟，均价与被套金额只用到价格和数量，户数只用到地址。大单常被拆成
上百笔同价成交，合并后行数约为原来的五分之一，7 天的量才放得进内存。
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import groupby
from typing import Final

from chain.calc.panorama import EntryFill
from chain.domain import HlTrackedTrade
from chain.runtime.tuning import MINUTE_MS, floor_to
from contract import PositionSide

__all__ = ["MinuteTrades", "by_minute", "compact_entries"]

# 币数量最小到 1e-8：平掉仓位时浮点相减的残差比它小，不能算成反手新开。
_QTY_DECIMALS: Final = 8


@dataclass(frozen=True, slots=True)
class MinuteTrades:
    """一分钟里被追踪成交的两种压缩结果：足迹（不分地址）与加仓明细，同一次读库得到。

    两样都空的分钟也留一行：那一分钟确实有被追踪的成交（只是既不够足迹的门槛、也没有加仓），
    统计从何时起要靠它判断。
    """

    ts_ms: int
    footprint: tuple[HlTrackedTrade, ...]
    entries: tuple[EntryFill, ...]


def _added(trade: HlTrackedTrade) -> tuple[PositionSide, float] | None:
    """这笔成交加了哪一侧、加了多少；只减仓或刚好平掉为 None。反手只算新方向。"""
    prev, new = trade.prev_size_base, trade.new_size_base
    side: PositionSide = "long" if new > 0 else "short"
    sign = 1 if new > 0 else -1
    amount = round(max(new * sign, 0.0) - max(prev * sign, 0.0), _QTY_DECIMALS)
    return (side, amount) if amount > 0 else None


def compact_entries(trades: Iterable[HlTrackedTrade]) -> tuple[EntryFill, ...]:
    """取出加仓部分并合并；返回按分钟升序的行，`ts_ms` 为所在分钟的起点。"""
    sums: dict[tuple[int, str, PositionSide, float], float] = {}
    for trade in trades:
        added = _added(trade)
        if added is None:
            continue
        side, amount = added
        # 每行读出来的地址都是新的字符串对象；几十万行只对应一千多个地址，驻留后各存一份
        key = (floor_to(trade.ts_ms, MINUTE_MS), sys.intern(trade.address), side, trade.price)
        sums[key] = sums.get(key, 0.0) + amount
    return tuple(
        EntryFill(ts_ms, address, side, price, amount)
        for (ts_ms, address, side, price), amount in sorted(sums.items())
    )


def by_minute(
    footprint: Iterable[HlTrackedTrade], entries: Iterable[EntryFill], covered: Iterable[int] = ()
) -> tuple[MinuteTrades, ...]:
    """按分钟配对；两边都须按时刻升序、时刻都是整分钟。

    Args:
        covered: 有被追踪成交的分钟；两边都没有东西的也各出一行。
    """
    marks = {ts_ms: tuple(rows) for ts_ms, rows in groupby(footprint, key=lambda row: row.ts_ms)}
    fills = {ts_ms: tuple(rows) for ts_ms, rows in groupby(entries, key=lambda row: row.ts_ms)}
    return tuple(
        MinuteTrades(ts_ms, marks.get(ts_ms, ()), fills.get(ts_ms, ()))
        for ts_ms in sorted(marks.keys() | fills.keys() | set(covered))
    )
