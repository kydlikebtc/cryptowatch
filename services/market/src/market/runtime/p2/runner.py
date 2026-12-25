"""一轮 P2：推进计算器 → 快照 → 哨兵。线上、重建、补算、历史回放共用这一个入口。"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace

from common.logging import get_logger
from contract import SentinelEvent
from market.rules.structure_model import StructureRules
from market.runtime.p2.calcs import Calcs
from market.runtime.p2.events import EventLog, EventWriteError, grouped_round
from market.runtime.p2.frames import Frame
from market.runtime.p2.history import History
from market.runtime.p2.pivot_contexts import PivotContexts
from market.runtime.p2.snapshot import NO_EXTRAS, Extras, build_snapshot, profiled, snapshot_days
from market.runtime.p2.states import P2States
from market.runtime.p2.step import StepOutput, Stepper
from market.sentinel.registry import Registry
from market.sentinel.types import EngineCfg, Snapshot

__all__ = ["PART_SENTINELS", "RoundResult", "Runner", "no_extras", "step_times", "walk"]

_log = get_logger(__name__)
PART_SENTINELS = "sentinels"


@dataclass(frozen=True, slots=True)
class RoundResult:
    """一轮的结果。

    Attributes:
        states: 推进后的计算器状态。
        out: 计算器输出，箱体**未补**成交量分布。
        profiled: 补了分布的输出；没算（回放里本轮没有候选事件）为 None。
        snapshot: 本轮快照。
        events: 本轮**新记入**事件簿的事件（写到一半失败时是已经写进去的那几条）。
        failed: 抛了异常的部分（计算器各部分与 "sentinels"）。
        next_prev: 下一轮该拿来当「上一轮」的快照。平时就是 `snapshot`；哨兵那一部分没跑成时
            是本轮收到的 `prev`——边沿规则靠对比前后两轮找变化，把没比成的这一轮当作上一轮，
            这一轮里发生的变化就再也不会报了（已经落库的靠去重键不会重复）。
    """

    states: P2States
    out: StepOutput
    profiled: StepOutput | None
    snapshot: Snapshot
    events: tuple[SentinelEvent, ...]
    failed: tuple[str, ...]
    next_prev: Snapshot | None


class Runner:
    """一轮的执行器；除 `Stepper` 的助推因子缓存外没有可变状态。

    哨兵规则分两组，各有自己的规则文件、规则版本与总量上限：`cfg` 是主的那一组（事件表与事件流块的
    设置也取自它），`macro` 是宏观那一组。
    """

    def __init__(
        self, calcs: Calcs, rules: StructureRules, cfg: EngineCfg, symbol: str,
        *, macro: EngineCfg | None = None, contexts: PivotContexts | None = None,
    ) -> None:  # fmt: skip
        """
        Args:
            macro: 宏观哨兵规则；None 表示不跑（重建、补算、回放：历史里没有经济日历）。
            contexts: 给已确认拐点补上确认那一刻的盘面；None 表示不补（长回放：长历史里没有
                现货与永续的逐分钟买卖量、强平与费率快照）。
        """
        self.calcs = calcs
        self.rules = rules
        self.cfg = cfg
        self.macro = macro
        self.symbol = symbol
        self._stepper = Stepper(calcs, rules)
        self._contexts = contexts
        self._bars_days = snapshot_days(cfg)
        main: tuple[EngineCfg, Registry] = (cfg, calcs.registry)
        self._groups = (main,) if macro is None else (main, (macro, calcs.macro_registry))

    def _step(
        self, states: P2States, frame: Frame, prev: Snapshot | None, isolate: bool
    ) -> tuple[P2States, StepOutput]:
        """推进计算器，再给拐点补上盘面：之后的快照、哨兵、发布的块看到的是同一份拐点。"""
        states, out = self._stepper.step(states, frame, isolate=isolate)
        if self._contexts is None or out.pivots is None:
            return states, out
        pivots = self._contexts.attach(out.pivots, prev, frame, isolate=isolate)
        return states, replace(out, pivots=pivots)

    def _sentinels(
        self, frame: Frame, out: StepOutput, shown: StepOutput | None, snapshot: Snapshot,
        prev: Snapshot | None, log: EventLog, isolate: bool,
    ) -> tuple[tuple[SentinelEvent, ...], StepOutput | None]:  # fmt: skip
        """规则求值用未补分布的快照；有候选时才（若还没算）补分布，用来写上下文行。"""
        calcs = self.calcs
        found = [
            (cfg, calcs.evaluate_rules(snapshot, prev, cfg, registry))
            for cfg, registry in self._groups
        ]
        if not any(candidates for _, candidates in found):
            return (), shown
        if shown is None:
            shown = profiled(calcs, self.rules, frame, out, isolate=isolate)
        block = shown.range_block(self.rules.rule_version)
        detailed = snapshot if block is None else replace(snapshot, range_block=block)
        context = calcs.context_line(detailed)
        return grouped_round(calcs, found, log, snapshot, context), shown

    def run(
        self, states: P2States, frame: Frame, extras: Extras, prev: Snapshot | None,
        log: EventLog, *, isolate: bool, eager_profile: bool, sentinels: bool = True,
    ) -> RoundResult:  # fmt: skip
        """跑一轮。

        Args:
            states / prev: 上一轮的状态与快照（首轮 `prev` 为 None）。
            frame: 本轮能看到的输入。
            extras: P1 的块、强平桶等（重建 / 补算传 `NO_EXTRAS`，历史回放按时刻从库里取）。
            log: 事件簿。
            isolate: True 时各部分的异常互相隔离（线上、重建）；False 时直接抛出（历史回放）。
            eager_profile: True 时每轮都算箱内成交量分布（线上要发布）；False 时只在有候选事件时算。
            sentinels: False 时不跑哨兵、只出快照（重启补算用它重建「上一轮」的基线，那一刻的
                事件当时已经处理过）。
        """
        states, out = self._step(states, frame, prev, isolate)
        shown = (
            profiled(self.calcs, self.rules, frame, out, isolate=isolate) if eager_profile else None
        )
        snapshot = build_snapshot(
            self.symbol, self.rules, frame, out, extras, prev, self._bars_days
        )
        events: tuple[SentinelEvent, ...] = ()
        failed = out.failed
        if not sentinels:
            return RoundResult(states, out, shown, snapshot, events, failed, snapshot)
        next_prev: Snapshot | None = snapshot
        try:
            events, shown = self._sentinels(frame, out, shown, snapshot, prev, log, isolate)
        except Exception as exc:
            if not isolate:
                raise
            events = exc.saved if isinstance(exc, EventWriteError) else ()
            _log.exception(
                "p2_sentinels_failed",
                now_ms=frame.now_ms,
                error=type(exc).__name__,
                saved=len(events),
                retry_against_ms=None if prev is None else prev.ts_ms,
            )
            failed = (*failed, PART_SENTINELS)
            next_prev = prev  # 这一轮没比成：下一轮仍拿故障前的快照比，把欠的边沿事件补上
        return RoundResult(states, out, shown, snapshot, events, failed, next_prev)


def step_times(start_ms: int, end_ms: int, step_ms: int) -> range:
    """`[start_ms, end_ms]` 内 `step_ms` 的整数倍时刻，升序。"""
    first = -(-start_ms // step_ms) * step_ms
    return range(first, end_ms + 1, step_ms)


def no_extras(_t_ms: int) -> Extras:
    """任何时刻都没有 P2 计算器之外的输入（重建、补算）。"""
    return NO_EXTRAS


def walk(
    runner: Runner, history: History, states: P2States, times: Iterable[int], log: EventLog,
    *, isolate: bool, prev: Snapshot | None = None,
    extras: Callable[[int], Extras] = no_extras,
) -> Iterator[RoundResult]:  # fmt: skip
    """按时刻逐步推进（重建、补算、历史回放共用）。每一步只看得到那一刻之前的数据。

    `extras` 给出某一时刻的基差、强平、期权；只有历史回放给。重建与补算恒为空：它们引出的事件要
    落进线上的事件流，当时线上看到的是 P1 算好的块，不能拿事后重算的去补。
    """
    for t_ms in times:
        result = runner.run(
            states, history.frame(t_ms), extras(t_ms), prev, log,
            isolate=isolate, eager_profile=False,
        )  # fmt: skip
        states, prev = result.states, result.next_prev
        yield result
