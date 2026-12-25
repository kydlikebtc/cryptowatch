"""`hl_positions` 块的一轮：读内存快照与近期事件 → 组装 → 汇总行与动向状态落库。"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from functools import partial

from chain.calc import hl as hl_calc
from chain.calc.hl import GroupLedger, HlBlockInputs, MovesState
from chain.domain import (
    HlCohortRow,
    HlPositionCur,
    HlProfile,
    HlTrackedTrade,
    SourceHealth,
)
from chain.ports import ChainStore
from chain.rules import ChainRules
from chain.runtime import states
from chain.runtime.hl_buffer import HlWriteBuffer
from chain.runtime.hl_groups import GroupTracker
from chain.runtime.hl_liq import LiqWatcher
from chain.runtime.hl_moves import HlMemory, MovesTracker
from chain.runtime.hl_sink import HlSink
from chain.runtime.parts import UniverseLike
from chain.runtime.tuning import DAY_MS, HOUR_MS, Tuning
from chain.universe import UniverseSnapshot
from common.logging import get_logger
from contract import HlPositionsBlock, SmartEvent

__all__ = ["HlFlags", "HlPart"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class HlFlags:
    """`was_ok`：覆盖率是否曾经达到过 ok（决定能否进 degraded），重启不丢。"""

    was_ok: bool = False


@dataclass(frozen=True, slots=True)
class _Round:
    """一轮的输入；全部不可变，可以整个交给计算线程。"""

    now_ms: int
    snapshot: UniverseSnapshot
    cohorts: tuple[HlCohortRow, ...]
    cohort_last: tuple[HlPositionCur, ...]
    smart_events: tuple[SmartEvent, ...]
    moves: MovesState
    ledger: GroupLedger
    flushed: bool
    health: tuple[SourceHealth, ...]


@dataclass(slots=True)
class HlPart:
    """HL 持仓层在运行时里的全部状态。"""

    symbol: str
    store: ChainStore
    rules: ChainRules
    tuning: Tuning
    universe: UniverseLike
    sink: HlSink
    buffer: HlWriteBuffer
    moves: MovesTracker
    liq: LiqWatcher
    groups: GroupTracker = field(init=False)
    _flags: HlFlags = HlFlags()
    _saved_flags: HlFlags | None = None
    _saved_moves: MovesState | None = None

    def __post_init__(self) -> None:
        self.groups = GroupTracker(self.symbol, self.store, self.rules)

    # ------------------------------------------------------------ 启动
    async def restore(self, now_ms: int) -> None:
        """从库里恢复动向状态、群体登记、原班登记与没有结论的疑似强平。

        Raises:
            chain.errors.StorageError: 读库失败。
        """
        await asyncio.to_thread(self._restore_moves, now_ms)
        await asyncio.to_thread(self.groups.restore)
        cohorts = await asyncio.to_thread(self.store.cohorts)
        self.sink.restore(cohorts, await asyncio.to_thread(self.store.positions, self.symbol))
        since = now_ms - round(self.tuning.liq_recover_h * HOUR_MS)
        rows = await asyncio.to_thread(self.store.hl_liq_events, self.symbol, since, now_ms + 1)
        self.liq.restore(rows, self.rules.universe.freshness_s.tail)

    def _restore_moves(self, now_ms: int) -> None:
        """动向状态：没有状态（新装、规则改版）时重放整个窗口，逐段读、逐段保存。"""
        memory, trades_from = self._load_memory(now_ms)
        self.moves.restore(
            memory, now_ms, partial(self._trade_segments, trades_from, now_ms + 1),
            save=partial(self.save_moves, now_ms=now_ms),
        )  # fmt: skip

    def _trade_segments(self, start_ms: int, end_ms: int) -> Iterator[Sequence[HlTrackedTrade]]:
        step_ms = self.tuning.moves_segment_h * HOUR_MS
        for lo in range(start_ms, end_ms, step_ms):
            yield self.store.tracked_trades(self.symbol, lo, min(end_ms, lo + step_ms))

    def _load_memory(self, now_ms: int) -> tuple[HlMemory, int]:
        """除成交以外的记忆，以及成交要从什么时候读起。"""
        version = self.rules.profiles.rule_version
        state = states.load_or_none(self.store, states.KEY_MOVES, MovesState, version)
        flags = states.load_or_none(
            self.store, states.KEY_HL_FLAGS, HlFlags, self.rules.hl_calc.rule_version
        )
        self._flags = self._saved_flags = flags or HlFlags()
        window_ms = now_ms - round(self.rules.hl_calc.events.window_h * HOUR_MS)
        cursor_ms = window_ms if state is None else state.cursor_ms
        trades_from = max(window_ms, min(cursor_ms, now_ms - self.tuning.moves_adopt_ms))
        profiles: tuple[HlProfile, ...] = self.store.profiles()
        memory = HlMemory(
            state=state,
            changes=self.store.position_changes(self.symbol, window_ms, now_ms + 1),
            positions=self.store.positions(self.symbol),
            profiles=tuple(p for p in profiles if p.rule_version == version),
        )
        return memory, trades_from

    # ------------------------------------------------------------ 每轮
    async def build(self, now_ms: int, health: tuple[SourceHealth, ...]) -> HlPositionsBlock:
        """算出本轮的块；写库失败只影响这一轮（日志里有原因），下一轮重来。"""
        # 先取快照再落库：快照里看得到的仓位变化，此时一定已经在缓冲里，落库后变动表不会比快照旧。
        # 原班登记与快照同一刻取：落库要等，中间到的轮询只改了其中一边的话，剩仓比例会对不上
        snapshot = self.universe.snapshot()
        cohorts, cohort_last = self.sink.cohorts(), self.sink.cohort_last()
        ledger = self.groups.step(snapshot, self.sink.take_gaps(), now_ms)
        flushed = await self.buffer.flush()  # 失败已记日志，行还在缓冲里；块照样用已落库的部分算
        self.liq.retry()
        self.moves.advance(now_ms)
        inputs = _Round(
            now_ms=now_ms,
            snapshot=snapshot,
            cohorts=cohorts,
            cohort_last=cohort_last,
            smart_events=self.moves.events(now_ms, self.rules.hl_calc.events.max_smart),
            moves=self.moves.state,
            ledger=ledger,
            flushed=flushed,
            health=health,
        )
        block = await asyncio.to_thread(self._compute, inputs)
        if block.coverage.state == "ok" and not self._flags.was_ok:
            _log.info("hl_coverage_reached_ok", pct=block.coverage.pct)
            self._flags = HlFlags(was_ok=True)
        await asyncio.to_thread(self._persist, inputs)
        return block

    def _compute(self, inputs: _Round) -> HlPositionsBlock:
        now_ms, snapshot, calc = inputs.now_ms, inputs.snapshot, self.rules.hl_calc
        flow_from = now_ms - round(calc.cost_band.flow_window_h * HOUR_MS)
        events_from = now_ms - round(calc.events.window_h * HOUR_MS)
        seed = self.rules.universe.seed
        return hl_calc.build_hl_block(
            HlBlockInputs(
                symbol=self.symbol,
                now_ms=now_ms,
                ctx=snapshot.ctx,
                positions=snapshot.positions,
                hot_n=dict(snapshot.tier_counts).get("hot", 0),
                universe_n=snapshot.universe_n,
                was_ok=self._flags.was_ok,
                cohorts=tuple(sorted(inputs.cohorts, key=lambda r: (r.band_lo, r.side, r.address))),
                changes=self.store.position_changes(self.symbol, flow_from, now_ms + 1),
                smart_events=inputs.smart_events,
                liq_events=self.store.hl_liq_events(self.symbol, events_from, now_ms + 1),
                attributions=(seed.attribution,) if seed.enabled else (),
                health=inputs.health,
                cohort_last=inputs.cohort_last,
                cohort_max_age_h=self.tuning.cohort_max_age_h,
                cohort_max_unknown_pct=self.tuning.cohort_max_unknown_pct,
                group_flows=self.groups.flows(
                    inputs.ledger, snapshot, now_ms, flushed=inputs.flushed
                ),
                watched_since_ms=self.groups.watched_since(
                    inputs.ledger, now_ms, flushed=inputs.flushed
                ),
            ),
            calc,
            self.rules.profiles,
            self.rules.universe.freshness_s,
        )

    def _persist(self, inputs: _Round) -> None:
        """汇总行、动向状态、群体登记、`was_ok`；写不进只记日志，不影响已经算好的块。"""
        try:
            fresh, _stale = hl_calc.split_fresh(
                inputs.snapshot.positions, inputs.now_ms, self.rules.universe.freshness_s
            )
            self.store.insert_agg_sample(
                hl_calc.build_agg_sample(
                    fresh, inputs.snapshot.ctx, symbol=self.symbol, now_ms=inputs.now_ms
                )
            )
            if inputs.moves is not self._saved_moves:  # 不可变：没换对象就是没变化
                self.save_moves(inputs.moves, inputs.now_ms)
            self.groups.save(inputs.ledger, inputs.now_ms)
            if self._flags != self._saved_flags:
                states.save(
                    self.store, states.KEY_HL_FLAGS, self._flags,
                    rule_version=self.rules.hl_calc.rule_version, cursor_ms=inputs.now_ms,
                    now_ms=inputs.now_ms,
                )  # fmt: skip
                self._saved_flags = self._flags
        except Exception as exc:
            _log.exception("hl_persist_failed", error=type(exc).__name__, now_ms=inputs.now_ms)

    def save_moves(self, state: MovesState, now_ms: int) -> None:
        """保存动向状态（同步）。"""
        states.save(
            self.store, states.KEY_MOVES, state, rule_version=self.rules.profiles.rule_version,
            cursor_ms=state.cursor_ms, now_ms=now_ms,
        )  # fmt: skip
        self._saved_moves = state

    # ------------------------------------------------------------ 维护与停机
    def forget_closed_cohorts(self, now_ms: int) -> int:
        """按保留期清掉内存里早已关闭的原班登记。"""
        days = self.rules.universe.retention_days.cohorts_closed
        return self.sink.drop_closed_cohorts(now_ms - round(days * DAY_MS))

    async def aclose(self, now_ms: int) -> None:
        """停掉在途的确认，落库剩下的行、动向状态与群体登记。

        最后一轮之后到的查询间隔只在内存里：不登记的话，重启后分不清那几笔变化该不该算加减仓。
        """
        await self.liq.aclose()
        self.moves.advance(now_ms)
        await self.buffer.flush()
        await asyncio.to_thread(self.save_moves, self.moves.state, now_ms)
        ledger = self.groups.step(self.universe.snapshot(), self.sink.take_gaps(), now_ms)
        await asyncio.to_thread(self.groups.save, ledger, now_ms)

    async def flush_loop(self) -> None:
        """常驻：每隔几秒把写缓冲落库。"""
        while True:
            await asyncio.sleep(self.tuning.flush_interval_s)
            await self.buffer.flush()
