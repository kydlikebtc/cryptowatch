"""给拐点块里的已确认拐点补上确认那一刻的盘面：线上、启动重建、历史回放共用这一份。

盘面只由「库里确认时刻及之前的数据」决定（计算见 `calc.pivot_context`），所以不进计算器状态：线上
在拐点刚确认的那一轮算出来，之后各轮沿用；重启后从库里重算，得到同一组数。

刚确认的几分钟里，现货的最后一根 1m 条、强平的最后一分钟桶可能还没落库，线上这段时间每轮重算，
过了 `settle_ms` 才定下来不再动；历史里的数据早已落定，`settle_ms` 给 0。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from common.logging import get_logger
from contract import PivotContext, PivotLevel, PivotPoint, PivotsBlock
from market.calc.pivot_context import FUNDING_DAYS, ContextInputs, pivot_context
from market.domain import FundingSnap, OiSnap, Venue
from market.domain_p2 import BarAgg
from market.ports import Store
from market.rules.structure_model import StructureRules
from market.runtime.p2.frames import DAY_MS, MINUTE_MS, PERP, SPOT, Frame
from market.runtime.p2.sliding import SlidingWindow
from market.sentinel.types import Snapshot

__all__ = ["LIVE_SETTLE_MS", "PivotContexts"]

_log = get_logger(__name__)
LIVE_SETTLE_MS: Final = 10 * MINUTE_MS
"""线上确认之后多久才把盘面定下来：强平桶的修订期、现货 1m 条晚到的一两轮都在这以内。"""

_Key = tuple[str, str, int, int]


def _key(level: PivotLevel, point: PivotPoint) -> _Key:
    return level.level, point.kind, point.extreme_ms, point.confirmed_ms


@dataclass(slots=True)
class PivotContexts:
    """按拐点从库里取数、算盘面。已经定下来的那些从上一轮快照里沿用。

    Attributes:
        settle_ms: 确认之后这么久才沿用上一轮的值；之前每轮重算。
        blank: 这一份亲自算成过、七项确实都没有的拐点。上一轮留空的只有在这里面才算定下来：空着也
            可能是读库出错，而且未必是这一份的错——重建与线上各有一份，换上重建的状态时跟着带过来。
        failing: 上一次没算成的拐点；只用来决定要不要再记一条带堆栈的日志。
    """

    store: Store
    rules: StructureRules
    symbol: str
    settle_ms: int = 0
    blank: set[_Key] = field(default_factory=set)
    failing: set[_Key] = field(default_factory=set)
    _funding: SlidingWindow[FundingSnap] = field(init=False)

    def __post_init__(self) -> None:
        venue = self.rules.primary.venue
        self._funding = SlidingWindow(
            "funding",
            lambda start_ms, end_ms: self.store.funding_snaps(venue, self.symbol, start_ms, end_ms),
            lambda snap: snap.ts_ms,
            full_every_ms=None,  # 费率快照采到就写下，没有事后回补
        )

    def _oi(self, start_ms: int, end_ms: int) -> dict[Venue, tuple[OiSnap, ...]]:
        """各所在窗口两端各取一小段快照（容差之内、不晚于那一刻），不读整个窗口。"""
        slack_ms = int(self.rules.traps.oi_tolerance_min * MINUTE_MS)
        return {
            venue: tuple(
                snap
                for at_ms in (start_ms, end_ms)
                for snap in self.store.oi_snaps(venue, self.symbol, at_ms - slack_ms, at_ms + 1)
            )
            for venue in self.rules.traps.venues
        }

    def _compute(self, point: PivotPoint, bars: Sequence[BarAgg]) -> PivotContext | None:
        """取数并计算一个拐点的盘面。每一次读库都以确认时刻为右端。"""
        store, symbol, venue = self.store, self.symbol, self.rules.primary.venue
        start_ms, end_ms = point.extreme_ms, point.confirmed_ms
        inputs = ContextInputs(
            start_ms=start_ms,
            end_ms=end_ms,
            bars=bars,
            perp=store.flow_hours(venue, PERP, symbol, start_ms, end_ms),
            spot=store.flow_hours(venue, SPOT, symbol, start_ms, end_ms),
            oi=self._oi(start_ms, end_ms),
            liq=store.liq_buckets(symbol, start_ms, end_ms),
            funding=self._funding.read(end_ms - FUNDING_DAYS * DAY_MS, end_ms + 1),
        )
        return pivot_context(inputs, self.rules)

    def _fresh(
        self, level: PivotLevel, point: PivotPoint, frame: Frame, isolate: bool
    ) -> PivotContext | None:
        primary, key = self.rules.primary, _key(level, point)
        try:
            bars = frame.bars(primary.venue, primary.market, level.timeframe)
            context = self._compute(point, bars)
        except Exception as exc:  # 盘面只是附注：算不出不许拖垮拐点块
            if not isolate:
                raise
            self._note_failure(key, frame.now_ms, exc)
            return None
        if key in self.failing:
            self.failing.discard(key)
            _log.info("pivot_context_recovered", level=level.level,
                      confirmed_ms=point.confirmed_ms, now_ms=frame.now_ms)  # fmt: skip
        if context is None:
            self.blank.add(key)
        _log.debug(
            "pivot_context_built", level=level.level, kind=point.kind, now_ms=frame.now_ms,
            extreme_ms=point.extreme_ms, confirmed_ms=point.confirmed_ms,
            context=None if context is None else context.model_dump(),
        )  # fmt: skip
        return context

    def _note_failure(self, key: _Key, now_ms: int, exc: Exception) -> None:
        """在 except 块内调用。没算成的下一轮还会再算；一直算不成时只在第一次记全，免得刷屏。"""
        level, kind, extreme_ms, confirmed_ms = key
        if key in self.failing:
            _log.debug("pivot_context_still_failing", level=level, confirmed_ms=confirmed_ms,
                       now_ms=now_ms, error=type(exc).__name__)  # fmt: skip
            return
        self.failing.add(key)
        _log.exception(
            "pivot_context_failed", level=level, kind=kind, extreme_ms=extreme_ms,
            confirmed_ms=confirmed_ms, now_ms=now_ms, error=type(exc).__name__,
        )  # fmt: skip

    def _settled(self, prev: Snapshot | None) -> Mapping[_Key, PivotContext | None]:
        """上一轮已经定下来的盘面（含确实「七项都没有」的 None）。"""
        if prev is None or prev.pivots is None:
            return {}
        return {
            _key(level, point): point.context
            for level in prev.pivots.levels
            for point in level.confirmed
            if prev.ts_ms >= point.confirmed_ms + self.settle_ms
            and (point.context is not None or _key(level, point) in self.blank)
        }

    def attach(
        self, block: PivotsBlock, prev: Snapshot | None, frame: Frame, *, isolate: bool
    ) -> PivotsBlock:
        """返回补好盘面的拐点块；价位、确认时刻等一概不动。

        Args:
            prev: 上一轮的快照；已经定下来的从它那里沿用。
            isolate: True 时某个拐点算不出只记日志、留空；False 时直接抛出（历史回放）。
        """
        settled = self._settled(prev)
        levels = []
        for level in block.levels:
            points = tuple(
                point.model_copy(
                    update={
                        "context": settled[_key(level, point)]
                        if _key(level, point) in settled
                        else self._fresh(level, point, frame, isolate)
                    }
                )
                for point in level.confirmed
            )
            levels.append(level.model_copy(update={"confirmed": points}))
        return block.model_copy(update={"levels": tuple(levels)})
