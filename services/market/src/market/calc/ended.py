"""本轮刚结束的破位跟踪（评审 L-03）。纯函数：不碰时钟、网络、库，不改入参。

破位跟踪在某根 K 线收盘时结束（新箱体成立 / 跟踪期满 / 被新的破位顶替）。结束那一根照常先被
观察——TP 命中、收回箱内都会记进这条跟踪——随后它才进入 `past`，发布的 `range` 块里这次破位
也就不在了（契约规定有箱体时 `breakout` 为 null）。哨兵靠对比前后两轮的块找变化，于是结束那根
上的新事实无处可比。这里把「上一轮还在跟踪、这一轮进了 `past`」的跟踪连同它的**最终视图**
单独给出，由运行时放进 `Snapshot.ended_breakouts`，破位类规则把它当作本轮仍可见的破位来配对。
"""

from __future__ import annotations

from dataclasses import dataclass

from common.logging import get_logger
from contract import Breakout, RangeTimeframe
from market.calc import breakout as breakout_calc
from market.calc.states import BreakoutState, BreakoutTrack
from market.rules.structure_model import StructureRules

__all__ = ["EndedBreakout", "newly_ended"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class EndedBreakout:
    """一条本轮刚结束的破位跟踪。

    Attributes:
        timeframe: 周期。
        box_start_ms: 被破位箱体第一根 K 线的开盘时刻（与破位类事件的去重键一致）。
        high / low: 被破位箱体的上下沿。
        breakout: 结束那一刻的最终视图（`age_h` 按 `ended_ms` 算；含结束那根上记下的命中 / 失败）。
        ended_ms: 跟踪结束的时刻（结束那根 K 线的收盘时刻）。
    """

    timeframe: RangeTimeframe
    box_start_ms: int
    high: float
    low: float
    breakout: Breakout
    ended_ms: int


def _final(track: BreakoutTrack, rules: StructureRules) -> EndedBreakout | None:
    if track.ended_ms is None:
        return None
    view = breakout_calc.to_contract(track, track.ended_ms, rules)
    return EndedBreakout(
        track.timeframe, track.box_start_ms, track.high, track.low, view, track.ended_ms
    )


def newly_ended(
    before: BreakoutState, after: BreakoutState, rules: StructureRules
) -> tuple[EndedBreakout, ...]:
    """`before → after` 这一步里结束的跟踪，按结束时刻升序。

    只认 `after.past` 里**结束时刻晚于 `before` 游标**的跟踪：它们是这一步处理的 K 线结束的。
    没有新 K 线（两个状态游标相同）时为空，所以同一条跟踪只会被给出一次。

    Args:
        before: 这一步之前的破位状态。
        after: 这一步之后的破位状态（同一周期）。
        rules: 结构规则（换算契约视图用）。
    """
    if after.cursor_ms <= before.cursor_ms:
        return ()
    known = {track.brk_ms for track in before.past}
    fresh = (track for track in after.past if track.brk_ms not in known)
    ended = tuple(item for item in (_final(track, rules) for track in fresh) if item is not None)
    for item in ended:
        _log.info(
            "breakout_track_closed",
            timeframe=item.timeframe,
            box_start_ms=item.box_start_ms,
            dir=item.breakout.dir,
            brk_ms=item.breakout.brk_ms,
            ended_ms=item.ended_ms,
            tp1_hit=item.breakout.tp1_hit,
            tp2_hit=item.breakout.tp2_hit,
            failed=item.breakout.failed,
        )
    return tuple(sorted(ended, key=lambda item: item.ended_ms))
