"""把 P2 的一步结果变成长回放的产物行：哨兵事件、新确认的拐点、整点的 `p2.*` 序列。

只看 `Frame` 与 `RoundResult`，不管它们来自长历史还是行情库——重叠区间的对比两边共用这一份。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Protocol

from contract import SentinelEvent
from market.domain import Venue
from market.p4.structure_points import (
    BOOSTER_IDS_FED,
    GridInputs,
    SeriesKey,
    booster_series,
    structure_points,
)
from market.rules.structure_model import StructureRules
from market.runtime.p2.events import MemoryEventLog
from market.runtime.p2.frames import MINUTE_MS, Frame
from market.runtime.p2.runner import RoundResult, Runner
from market.runtime.p2.snapshot import NO_EXTRAS
from market.runtime.p2.states import P2States, init_states
from market.sentinel.types import Snapshot
from quant.exchange import MetricLine, PivotLine
from quant.outcomes import OutcomeEvent
from quant.series import HOUR_MS

__all__ = ["FrameSource", "RowTaker", "StepRows", "outcome_event", "steps"]


class FrameSource(Protocol):
    """能给出任一时刻输入视图的历史（`LongFrames` 或行情库的 `History`）。"""

    def frame(self, t_ms: int) -> Frame:
        """`t_ms` 时刻能看到的输入。"""
        ...


def steps(
    runner: Runner, source: FrameSource, times: Iterable[int]
) -> Iterator[tuple[Frame, RoundResult]]:
    """从空状态起逐步推进，与线上同一个 `Runner`；事件簿只在内存里，不写库、不推送。

    任何计算器或规则抛出的异常原样上抛：回放要么完整、要么失败。
    """
    states: P2States = init_states(runner.calcs, runner.rules)
    prev: Snapshot | None = None
    log = MemoryEventLog()
    for t_ms in times:
        frame = source.frame(t_ms)
        result = runner.run(
            states, frame, NO_EXTRAS, prev, log, isolate=False, eager_profile=False
        )  # fmt: skip
        states, prev = result.states, result.next_prev
        yield frame, result


def outcome_event(event: SentinelEvent) -> OutcomeEvent:
    """哨兵事件 → 交换格式的事件；长回放的来源恒为 replay。"""
    return OutcomeEvent(
        event_id=event.id, rule_id=event.rule_id, rule_version=event.rule_version, cat=event.cat,
        dir=event.dir, severity=event.severity, ts_ms=event.ts_ms, price=event.price,
        source="replay",
    )  # fmt: skip


@dataclass(frozen=True, slots=True)
class StepRows:
    """一步产出的行。"""

    events: tuple[OutcomeEvent, ...]
    pivots: tuple[PivotLine, ...]
    metrics: tuple[MetricLine, ...]


@dataclass(slots=True)
class RowTaker:
    """逐步取行；唯一的状态是已经出过的拐点。"""

    rules: StructureRules
    _seen: set[tuple[str, str, int]] = field(default_factory=set)
    _fed: tuple[SeriesKey, ...] = ()

    def __post_init__(self) -> None:
        used = (booster_series(booster, self.rules) for booster in BOOSTER_IDS_FED)
        self._fed = tuple(sorted(frozenset().union(*used)))

    def _pivots(self, states: P2States) -> Iterator[PivotLine]:
        """状态里新出现的已确认拐点。取状态而不取块：块里每级只有最近 5 枚。"""
        for state in states.zigzag:
            fresh: list[PivotLine] = []
            for pivot in reversed(state.confirmed):  # 只追加在末尾，遇到出过的就可以停
                key = (state.level, pivot.kind, pivot.extreme_ms)
                if key in self._seen:
                    break
                self._seen.add(key)
                fresh.append(
                    PivotLine(
                        state.level, pivot.kind, pivot.price, pivot.extreme_ms, pivot.confirmed_ms
                    )
                )
            yield from reversed(fresh)

    def grid_inputs(self, frame: Frame) -> GridInputs:
        """整点上抽取 `p2.*` 还需要的量，口径同线上的 `structure_feed`。"""
        lagging = frozenset(
            (venue, market)
            for venue, market in self._fed
            if not (bars := frame.bars(venue, market, "1h")) or bars[-1].close_ms != frame.now_ms
        )
        tolerance_ms = round(self.rules.traps.oi_tolerance_min * MINUTE_MS)
        oi: dict[Venue, float] = {}
        for venue in self.rules.traps.venues:
            snaps = frame.oi(venue)
            if snaps and frame.now_ms - snaps[-1].ts_ms <= tolerance_ms:
                oi[venue] = snaps[-1].oi_base
        return GridInputs(frame.price, oi, lagging)

    def _metrics(self, frame: Frame, result: RoundResult) -> tuple[MetricLine, ...]:
        """整点那一步的 `p2.*`；主序列这一小时没有 K 线时整格不写（线上也会放弃这一格）。"""
        t_ms = frame.now_ms
        primary: SeriesKey = (self.rules.primary.venue, self.rules.primary.market)
        if t_ms % HOUR_MS:
            return ()
        grid = self.grid_inputs(frame)
        if primary in grid.lagging:
            return ()
        points = structure_points(result.out, t_ms, grid, self.rules)
        return tuple(MetricLine(name, point) for name in sorted(points) for point in points[name])

    def take(self, frame: Frame, result: RoundResult) -> StepRows:
        """这一步的全部产物行。"""
        return StepRows(
            events=tuple(outcome_event(event) for event in result.events),
            pivots=tuple(self._pivots(result.states)),
            metrics=self._metrics(frame, result),
        )
