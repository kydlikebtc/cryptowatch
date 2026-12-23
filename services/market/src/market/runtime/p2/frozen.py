"""把一帧的 K 线「冻」在各计算器已经处理到的位置（重启补算的基线步用，评审 L-10）。

重启后要先在上次推进到的时刻重建那一轮的快照，作为补算第一步的「上一轮」；这一步不跑哨兵。
如果照常把那一刻库里的全部 K 线交给计算器，上次运行时还没到库、现在已经补上的那几根会在这
一步里被处理掉——没有哨兵在看，它们引出的边沿事件就永久丢了。冻住之后，基线步里每个计算器
都看不到游标之后的条，只按已存状态给出视图；晚到的 K 线留给补算的第一步，照常跑哨兵。
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import replace

from common.logging import get_logger
from market.domain import MarketKind, Venue
from market.domain_p2 import BarAgg, Timeframe
from market.rules.structure_model import StructureRules
from market.runtime.p2.frames import PERP, Frame
from market.runtime.p2.states import P2States

__all__ = ["cursors", "freeze"]

_log = get_logger(__name__)

Series = tuple[Venue, MarketKind, Timeframe]


def cursors(states: P2States, rules: StructureRules) -> Mapping[Series, int]:
    """各条序列上「已处理到的最后一根 K 线的开盘时刻」；同一条序列有多个计算器时取最早的。"""
    primary = rules.primary
    found: dict[Series, int] = {}

    def note(venue: Venue, market: MarketKind, timeframe: Timeframe, cursor_ms: int) -> None:
        key = (venue, market, timeframe)
        found[key] = min(found.get(key, cursor_ms), cursor_ms)

    note(primary.venue, primary.market, "4h", states.box_4h.range.cursor_ms)
    note(primary.venue, primary.market, "1h", states.box_1h.range.cursor_ms)
    for zigzag in states.zigzag:
        note(primary.venue, primary.market, zigzag.timeframe, zigzag.cursor_ms)
    divergence = states.divergence
    note(primary.venue, primary.market, divergence.timeframe, divergence.cursor_ms)
    for trap in states.traps:
        note(trap.venue, PERP, rules.traps.timeframe, trap.cursor_ms)
    return found


def _open_ms(bar: BarAgg) -> int:
    return bar.open_ms


def freeze(frame: Frame, states: P2States, rules: StructureRules) -> Frame:
    """返回一帧：有状态游标的序列只给到游标那一根为止，其余原样。不改入参。"""
    limits = cursors(states, rules)
    hidden: dict[Series, int] = {}

    def bars(venue: Venue, market: MarketKind, timeframe: Timeframe) -> tuple[BarAgg, ...]:
        found = frame.bars(venue, market, timeframe)
        limit = limits.get((venue, market, timeframe))
        if limit is None:
            return found
        kept = found[: bisect_right(found, limit, key=_open_ms)]
        if len(kept) != len(found) and (venue, market, timeframe) not in hidden:
            hidden[(venue, market, timeframe)] = len(found) - len(kept)
            _log.info(
                "p2_baseline_bars_held_back",
                venue=venue,
                market=market,
                timeframe=timeframe,
                cursor_ms=limit,
                held_back=len(found) - len(kept),
                first_held_ms=found[len(kept)].open_ms,
            )
        return kept

    return replace(frame, bars=bars)
