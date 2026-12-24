"""启动时把计算器状态准备好：库里没有可用状态就用全部历史从零重建，有就从上次停下的时刻补算到现在。

两种情况走的是同一条路（`runner.walk`）：按步长逐步推进，每一步只看得到那一刻之前的数据，
所以重建出来的状态与一直在线跑到现在的状态一致，途中经过的事件也都按当时的样子产生。
这些事件只落库：从零重建的全部标成 backfilled；补算的里面足够新的（见 `p2_catchup_gap_min`）
交回给调用方照常外推，其余标成 backfilled。补算先在上次推进到的时刻重建一份基线快照（不跑哨兵、
不推进状态：K 线冻在各计算器已处理到的位置），再从它之后逐步推进，所以重启本身不会让任何事件
重发，上次运行时晚到的 K 线也不会被悄悄吞掉。同步、较慢，在工作线程里跑。

补算走过的每个整点还会把那一步交给 `on_hour`（P4 用它补写停机期间缺的结构序列）；从零重建不交。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Literal

from common.logging import get_logger
from contract import SentinelEvent
from market.domain_p2 import TIMEFRAME_MS
from market.ports import Store
from market.runtime.p2.events import StoreEventLog
from market.runtime.p2.frames import Frame
from market.runtime.p2.frozen import freeze
from market.runtime.p2.history import History, HistoryParams, load_history
from market.runtime.p2.runner import Runner, step_times, walk
from market.runtime.p2.snapshot import NO_EXTRAS
from market.runtime.p2.states import Meta, P2States, init_states, load_meta, load_states
from market.runtime.p2.step import StepOutput, without_traps
from market.runtime.tuning import HOUR_MS, MINUTE_MS, Tuning
from market.sentinel.types import Snapshot

__all__ = ["Bootstrap", "HourListener", "Restored", "history_params"]

_log = get_logger(__name__)
_FOREVER_MS: Final = 2**62
_PROGRESS_STEPS: Final = 1000
_DAY_MS: Final = 86_400_000
_SHORTEST_TF_MS: Final = min(TIMEFRAME_MS.values())

HourListener = Callable[[Frame, StepOutput], None]
"""收下停机补算在整点上的一步：当时看得到的输入与计算结果。在补算线程里调用。"""


@dataclass(frozen=True, slots=True)
class Restored:
    """准备好的状态。

    Attributes:
        states / prev: 推进到 `meta.stepped_ms` 的计算器状态与那一步的快照。
        meta: 状态的来历（历史起点、推进到的时刻）。
        events: 补算期里足够新、应当照常外推的事件（从零重建时为空）。
        mode: "fresh" 从零重建；"catchup" 从库里的状态补算。
        steps: 走了多少步。
        to_ms: 准备到哪一刻（`restore` 的 `now_ms`）；比 `meta.stepped_ms` 晚不到一个步长。
    """

    states: P2States
    prev: Snapshot | None
    meta: Meta
    events: tuple[SentinelEvent, ...]
    mode: Literal["fresh", "catchup"]
    steps: int
    to_ms: int


@dataclass(frozen=True, slots=True)
class _Start:
    """从哪里开始走：状态、上一轮快照、第一步不早于的时刻、已推进到的时刻、够新事件的下限。

    `oi_late` 见 `Meta.oi_late`：这份状态里的套单不全。
    """

    mode: Literal["fresh", "catchup"]
    states: P2States
    prev: Snapshot | None
    from_ms: int
    stepped_ms: int
    fresh_since_ms: int
    steps: int
    oi_late: bool = False


@dataclass(frozen=True, slots=True)
class _Walked:
    """走完之后的结果。"""

    states: P2States
    prev: Snapshot | None
    stepped_ms: int
    events: tuple[SentinelEvent, ...]
    steps: int
    failed: tuple[str, ...]


def history_params(now_ms: int, tuning: Tuning) -> HistoryParams:
    """重建 / 补算 / 回放读历史用的参数。"""
    return HistoryParams(
        end_ms=now_ms + 1,
        price_fresh_ms=tuning.p2_price_fresh_min * MINUTE_MS,
        dvol_stale_ms=round(tuning.p2_history_dvol_stale_h * HOUR_MS),
    )


@dataclass(frozen=True, slots=True)
class Bootstrap:
    """状态的准备器。`runner` 必须是它独占的（与线上那一个分开，助推因子缓存互不干扰）。

    `on_hour` 收下停机补算走过的每个整点，按时间升序；恢复中途失败重来时同一个整点会再给一次。
    """

    runner: Runner
    store: Store
    tuning: Tuning
    on_hour: HourListener | None = None

    def _saved(self, fresh: bool) -> tuple[P2States, Meta] | None:
        """库里可用的状态及其来历；`fresh=True`、状态不完整或没有来历记录时为 None。"""
        if fresh:
            return None
        rules = self.runner.rules
        states = load_states(self.store, rules)
        if states is None:
            return None
        meta = load_meta(self.store, rules.rule_version)
        if meta is None:
            _log.warning("p2_states_without_meta", cursor_ms=states.cursor_ms)
            return None
        return states, meta

    def _baseline(
        self, history: History, states: P2States, base_ms: int, log: StoreEventLog
    ) -> tuple[P2States, Snapshot]:
        """补算的起点：在上次推进到的时刻重建那一轮的快照，不跑哨兵。

        没有这一步，补算的第一步就没有「上一轮」可比，边沿触发的规则会把早就存在的东西当成
        新出现的，去重窗口一过就重发一遍。

        这一步**不推进状态**：帧里的 K 线冻在各计算器已处理到的位置（`frozen.freeze`）。上次运行
        时还没到库、现在已经补上的 K 线留给补算的第一步去处理——那一步跑哨兵，它们引出的事件
        才不会丢。
        """
        frame = freeze(history.frame(base_ms), states, self.runner.rules)
        base = self.runner.run(
            states, frame, NO_EXTRAS, None, log,
            isolate=True, eager_profile=False, sentinels=False,
        )  # fmt: skip
        _log.info(
            "p2_restore_baseline",
            at_ms=base_ms,
            failed_parts=list(base.failed),
            cursor_ms=base.states.cursor_ms,
            moved=base.states != states,
        )
        return base.states, base.snapshot

    def _report_hour(self, history: History, start: _Start, out: StepOutput) -> None:
        """这一步落在整点上就交给 `on_hour`；对方抛什么都不影响恢复。

        欠着一次从零重建时不交套单：据此写下的整点值是错的，重建之后也不会回头改。
        """
        if self.on_hour is None or out.now_ms % HOUR_MS:
            return
        try:
            self.on_hour(history.frame(out.now_ms), without_traps(out) if start.oi_late else out)
        except Exception as exc:
            _log.exception("p2_hour_listener_failed", at_ms=out.now_ms, error=type(exc).__name__)

    def _report_last_hour(self, history: History, start: _Start, log: StoreEventLog) -> None:
        """上次停在整点后不久：那一格可能还没来得及写，另算一份交出去，补算用的状态不动。

        只在要往前走时做：启动时没有网、原地准备的那次，这一格的数据多半没到齐，写下就不会再改，
        留给网通之后的补算。
        只在状态里还没有「收盘在整点之后」的 K 线时才算得准，所以限最短周期（15 分钟）以内。
        用另一个 `Runner`：助推因子缓存也不许受影响。算出错只少补这一格，不影响恢复。
        """
        grid_ms = start.stepped_ms // HOUR_MS * HOUR_MS
        if self.on_hour is None or start.stepped_ms - grid_ms >= _SHORTEST_TF_MS:
            return
        own = self.runner
        try:
            side = Runner(own.calcs, own.rules, own.cfg, own.symbol).run(
                start.states, history.frame(grid_ms), NO_EXTRAS, None, log,
                isolate=True, eager_profile=False, sentinels=False,
            )  # fmt: skip
        except Exception as exc:
            _log.exception("p2_last_hour_failed", at_ms=grid_ms, error=type(exc).__name__)
            return
        self._report_hour(history, start, side.out)

    def _advance(
        self, history: History, start: _Start, now_ms: int, log: StoreEventLog,
        should_stop: Callable[[], bool],
    ) -> _Walked | None:  # fmt: skip
        """从 `start` 逐步推进到 `now_ms`；中途被叫停返回 None。"""
        step_ms = self.tuning.p2_step_min * MINUTE_MS
        states, prev, stepped_ms = start.states, start.prev, start.stepped_ms
        events: list[SentinelEvent] = []
        steps, failed = start.steps, set[str]()
        times = step_times(start.from_ms, now_ms, step_ms)
        for result in walk(self.runner, history, states, times, log, isolate=True, prev=prev):
            if should_stop():
                _log.info("p2_restore_abandoned", mode=start.mode, steps=steps, at_ms=stepped_ms)
                return None
            states, prev, stepped_ms = result.states, result.next_prev, result.out.now_ms
            steps += 1
            if start.mode == "catchup":
                self._report_hour(history, start, result.out)
            failed.update(result.failed)
            events.extend(e for e in result.events if e.ts_ms >= start.fresh_since_ms)
            if steps % _PROGRESS_STEPS == 0:
                _log.info("p2_restore_progress", mode=start.mode, steps=steps, at_ms=stepped_ms)
        return _Walked(states, prev, stepped_ms, tuple(events), steps, tuple(sorted(failed)))

    def _start(
        self, history: History, saved: tuple[P2States, Meta] | None, first_ms: int, now_ms: int,
        retention_ms: int,
    ) -> tuple[_Start, StoreEventLog]:  # fmt: skip
        """定下从哪里开始走、哪些事件算「够新」。"""
        runner, tuning = self.runner, self.tuning
        if saved is None:
            log = StoreEventLog(
                self.store, persist_since_ms=now_ms - retention_ms, backfill_before_ms=_FOREVER_MS
            )
            states = init_states(runner.calcs, runner.rules)
            return _Start("fresh", states, None, first_ms, first_ms, _FOREVER_MS, 0), log
        fresh_since_ms = now_ms - tuning.p2_catchup_gap_min * MINUTE_MS
        log = StoreEventLog(
            self.store, persist_since_ms=now_ms - retention_ms, backfill_before_ms=fresh_since_ms
        )
        old, meta = saved
        base_ms = min(meta.stepped_ms, now_ms)
        states, prev = self._baseline(history, old, base_ms, log)
        start = _Start(
            "catchup", states, prev, base_ms + 1, base_ms, fresh_since_ms, 1, meta.oi_late
        )
        return start, log

    def restore(
        self, now_ms: int, *, fresh: bool = False, should_stop: Callable[[], bool] = lambda: False
    ) -> Restored | None:
        """把状态准备到 `now_ms`。库里还没有主序列的 1m 条、或中途被叫停时返回 None。

        Args:
            now_ms: 准备到哪一刻；只读它之前的数据。
            fresh: True 时无视库里的状态，从零重建（后台回补填进了更早的历史时用）。
            should_stop: 每一步之前问一次；返回 True 就放弃（停机时用）。
        """
        runner = self.runner
        saved = self._saved(fresh)
        history = load_history(
            self.store, runner.rules, runner.symbol, history_params(now_ms, self.tuning)
        )
        first_ms = history.first_ms
        if first_ms is None:
            _log.warning("p2_restore_no_history", now_ms=now_ms)
            return None
        retention_ms = round(runner.cfg.engine.retention_days * _DAY_MS)
        start, log = self._start(history, saved, first_ms, now_ms, retention_ms)
        _log.info("p2_restore_started", mode=start.mode, from_ms=start.from_ms, to_ms=now_ms)
        if start.mode == "catchup" and now_ms > start.stepped_ms:
            self._report_last_hour(history, start, log)
        walked = self._advance(history, start, now_ms, log, should_stop)
        if walked is None:
            return None
        _log.info(
            "p2_restore_done",
            mode=start.mode,
            steps=walked.steps,
            stepped_ms=walked.stepped_ms,
            history_from_ms=first_ms,
            cursor_ms=walked.states.cursor_ms,
            failed_parts=list(walked.failed),
            events_to_push=len(walked.events),
        )
        meta = self._meta(history, saved, first_ms, walked.stepped_ms)
        return Restored(
            walked.states, walked.prev, meta, walked.events, start.mode, walked.steps, now_ms
        )

    @staticmethod
    def _meta(
        history: History, saved: tuple[P2States, Meta] | None, first_ms: int, stepped_ms: int
    ) -> Meta:
        """状态的来历，连同「游标之前有多少根 1m 条」的点数（评审 L-06）。

        从零重建：这次读到的历史全部点一遍。补算：沿用库里那份的历史起点，点数**接着**上次的
        往后加这次新走过的那一段——停机期间回补进「游标之前」的条不算进来，线上一查就会发现
        游标之前多出了条，从而安排从零重建。老记录没有点数时只能以这次读到的为准。
        """
        last_ms = history.last_ms
        # 只点到这次推进到的时刻为止：之后才收盘的条还没人处理过，留给下一次接着点
        audit_to = first_ms if last_ms is None else min(last_ms, stepped_ms) - MINUTE_MS
        old = None if saved is None else saved[1]
        if old is None or old.audit_to_ms is None or old.audit_bars is None:
            from_ms = first_ms if old is None else old.history_from_ms
            bars = history.primary_count(from_ms, audit_to + MINUTE_MS)
            return Meta(from_ms, stepped_ms, audit_to, bars, old is not None and old.oi_late)
        walked_bars = history.primary_count(old.audit_to_ms + MINUTE_MS, audit_to + MINUTE_MS)
        return Meta(
            old.history_from_ms,
            stepped_ms,
            max(audit_to, old.audit_to_ms),
            old.audit_bars + walked_bars,
            old.oi_late,
        )
