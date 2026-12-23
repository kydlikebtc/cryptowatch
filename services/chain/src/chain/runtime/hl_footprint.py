"""被追踪大户足迹的压缩读取：把一段成交合成「分钟 × 价格桶 × 加减方向」的若干笔再缓存。

被追踪成交平均每天几十万笔、活跃时过百万；全景图要 7 天，逐笔留在内存里有上 GB，每分钟还要按六个
视图各扫一遍。视图的列都是整分钟、价格桶都是落库桶宽的整数倍，所以先按最细的格子合起来，结果不变。
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from typing import Final

from chain.domain import HlTrackedTrade, MoveAction, TakerSide
from chain.runtime.tuning import MINUTE_MS, floor_to

__all__ = ["compact_trades"]

_KINDS: Final[tuple[tuple[TakerSide, MoveAction], ...]] = (
    ("buy", "add"), ("sell", "reduce"), ("sell", "add"), ("buy", "reduce"),
)  # fmt: skip
"""依次为：多头加、多头减、空头加、空头减。"""


def compact_trades(
    trades: Iterable[HlTrackedTrade], symbol: str, *, min_pos_usd: float, bin_usd: float
) -> tuple[HlTrackedTrade, ...]:
    """滤掉成交前后名义额都不到 `min_pos_usd` 的，其余按格子合并；返回按时刻升序的合成成交。

    合成的一笔时刻取所在分钟的起点、价格取桶的中点、数量为该格同方向之和；仓位取一个必定过门槛的
    底数，前后之差就是数量。反手拆成旧方向减、新方向加两部分。地址留空：足迹不分地址。

    Args:
        bin_usd: 须能整除每个视图的价格桶宽（规则文件已校验）。
    """
    cells: dict[tuple[int, int, int], float] = {}
    for trade in trades:
        prev, new = trade.prev_size_base, trade.new_size_base
        if max(abs(prev), abs(new)) * trade.price < min_pos_usd:
            continue
        at = floor_to(trade.ts_ms, MINUTE_MS), math.floor(trade.price / bin_usd)
        for kind, amount in enumerate(_parts(prev, new)):
            if amount > 0:
                cells[(*at, kind)] = cells.get((*at, kind), 0.0) + amount
    return tuple(
        _merged(number, key, amount, symbol, min_pos_usd=min_pos_usd, bin_usd=bin_usd)
        for number, (key, amount) in enumerate(sorted(cells.items()))
    )


def _parts(prev: float, new: float) -> Sequence[float]:
    """与 `_KINDS` 同序的四部分数量，没有的为 0。"""
    longs = max(new, 0.0) - max(prev, 0.0)
    shorts = max(-new, 0.0) - max(-prev, 0.0)
    return longs, -longs, shorts, -shorts


def _merged(
    number: int, key: tuple[int, int, int], amount: float, symbol: str, *,
    min_pos_usd: float, bin_usd: float,
) -> HlTrackedTrade:  # fmt: skip
    minute_ms, index, kind = key
    side, action = _KINDS[kind]
    price = (index + 0.5) * bin_usd
    base = 2 * min_pos_usd / price
    before = base if action == "add" else base + amount
    return HlTrackedTrade(
        tid=number, address="", symbol=symbol, ts_ms=minute_ms, side=side, action=action,
        size_base=amount, price=price, prev_size_base=before if kind < 2 else -before,
    )  # fmt: skip
