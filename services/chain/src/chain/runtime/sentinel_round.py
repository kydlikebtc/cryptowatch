"""一轮哨兵判定：拼快照 → 推进计数 → 求值 → 去重限量。

不落库、不推送、不碰时钟，跨轮状态与近期事件都由调用方给，所以常驻服务（`sentinel_part`）与回放
（`sentinel_replay`）跑的是同一份代码，回放出来的才有资格和线上对照。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Final, Protocol

from chain.domain import SourceHealth
from chain.runtime.counters import (
    INITIAL_COUNTERS,
    SentinelCounters,
    next_counters,
    warm_kinds,
)
from chain.runtime.sentinel_resume import ResumePoint
from chain.runtime.tuning import HOUR_MS, S_MS
from chain.sentinel import (
    LATE_RULES,
    BigTradeWindow,
    ChainDataKind,
    ChainSnapshot,
    FillSpan,
    available_kinds,
    is_late,
    twin_key,
    with_fill_time,
)
from chain.sentinel.texts import fmt_utc
from common.logging import get_logger
from contract import CexPositionsBlock, HlPositionsBlock, LiqEstBlock, SentinelEvent
from sentinelkit import Candidate, EngineCfg, Registry, evaluate_rules, run

__all__ = [
    "ChainRegistry",
    "EventLog",
    "Judged",
    "RoundInputs",
    "RoundMemory",
    "SentinelJudge",
    "recent_events",
]

_log = get_logger(__name__)
_HEALTH_RULE: Final = "chain_data_health"
_COLD_REASON: Final = "这类数据刚出现，历史状态不外推"
_LATE_REASON: Final = "迟到：成交早已过去，只记录不外推"

ChainRegistry = Registry[ChainSnapshot, ChainDataKind]


class EventLog(Protocol):
    """去重、冷却与限量要查的近期事件；`OpsStore` 满足它。"""

    def sentinel_events(self, start_ms: int, end_ms: int) -> tuple[SentinelEvent, ...]:
        """`[start_ms, end_ms)` 内的事件。"""
        ...

    def sentinel_events_by_key(self, dedup_key: str, since_ms: int) -> tuple[SentinelEvent, ...]:
        """某个去重键自 `since_ms` 以来的事件。"""
        ...


@dataclass(frozen=True, slots=True)
class RoundInputs:
    """一轮求值要的东西。

    Attributes:
        market_ok: 只读市场库是否正常；没有配置为 None。
        liq_spans: 强平事件的 id → 实际成交的首末时刻；只有本进程确认过的才有。
    """

    now_ms: int
    hl: HlPositionsBlock | None
    cex: CexPositionsBlock | None
    liq_est: LiqEstBlock | None
    health: tuple[SourceHealth, ...]
    hl_enabled: bool
    market_ok: bool | None
    leaderboard_last_ok_ms: int | None
    hl_429_10m: int
    liq_spans: Mapping[str, FillSpan] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RoundMemory:
    """跨轮状态。

    Attributes:
        prev: 上一轮的快照；刚启动为 None。
        resume: 停机前的那一轮，还有哪几类数据没和它比过；没有为 None。
    """

    counters: SentinelCounters = INITIAL_COUNTERS
    prev: ChainSnapshot | None = None
    resume: ResumePoint | None = None


@dataclass(frozen=True, slots=True)
class Judged:
    """一轮的结果。

    Attributes:
        events: 本轮新事件，还没落库。
        candidates: 去重、冷却、限量之前的全部候选。
        memory: 下一轮要用的跨轮状态；事件落库之后才能换上。
        warm: 本轮之前不久已经具备过的数据种类；依赖别的种类的事件不外推。
    """

    events: tuple[SentinelEvent, ...]
    candidates: tuple[Candidate, ...]
    memory: RoundMemory
    warm: frozenset[str]


def recent_events(
    log: EventLog, candidates: Sequence[Candidate], now_ms: int, cfg: EngineCfg
) -> tuple[SentinelEvent, ...]:
    """引擎要的近期事件：`recent_window_h` 内的全部，加上去重期更长的候选各自按键补查的。

    动向与强平的去重期是 30 天，远长于近期窗口；不补查，重启或窗口滑过之后就会重复报。
    """
    window_ms = round(cfg.engine.recent_window_h * HOUR_MS)
    found = {event.id: event for event in log.sentinel_events(now_ms - window_ms, now_ms + 1)}
    for key, rule_id in {cand.dedup_key: cand.rule_id for cand in candidates}.items():
        rule = cfg.rules.get(rule_id)
        if rule is None or rule.dedup_s * S_MS <= window_ms:
            continue
        for event in log.sentinel_events_by_key(key, now_ms - round(rule.dedup_s * S_MS)):
            found[event.id] = event
    return tuple(found.values())


def _resume_note(seen_ms: int) -> str:
    return f"重启后发现：与重启前 {fmt_utc(seen_ms)} 那一轮对比得出，实际变化可能更早"


class SentinelJudge:
    """规则、引擎与「停机多久算接得上」的口径；自己没有状态。"""

    def __init__(self, cfg: EngineCfg, registry: ChainRegistry) -> None:
        self.cfg = cfg
        self.registry = registry
        self.resume_ms = round(cfg.notify.redeliver_window_s * S_MS)
        self._coverage_min = float(cfg.rule(_HEALTH_RULE).param("coverage_min_pct"))
        self._needs = {spec.rule_id: spec.needs for spec in registry.specs}

    def silent_reason(self, event: SentinelEvent, warm: frozenset[str]) -> str | None:
        """这条事件为什么只记录、不外推；该外推的为 None。

        两种情形：成交早已过去才查到；它依赖的数据刚出现，分不清是历史状态还是新变化。
        """
        if is_late(event.dedup_key):
            return _LATE_REASON
        return None if self._needs[event.rule_id] <= warm else _COLD_REASON

    def judge(
        self,
        inputs: RoundInputs,
        window: BigTradeWindow,
        memory: RoundMemory,
        log: EventLog,
        context: Callable[[int], str | None],
        *,
        paused: bool,
    ) -> Judged:
        """跑一轮；`context` 只在有候选时才调用。

        Args:
            paused: 与上一轮之间自己中断过，见 `next_counters`。

        Raises:
            chain.errors.StorageError: `log` 读库失败。
        """
        now_ms, before = inputs.now_ms, memory.counters
        snapshot, counters, kinds = self._snapshot(inputs, window, before, paused=paused)
        candidates = [
            with_fill_time(cand, snapshot, inputs.liq_spans, self.resume_ms)
            for cand in self._candidates(snapshot, memory, kinds)
        ]
        events: list[SentinelEvent] = []
        if fresh := self._without_twins(candidates, log, now_ms):
            recent = recent_events(log, fresh, now_ms, self.cfg)
            events = self._settle(fresh, recent, now_ms, context(now_ms))
        resume = memory.resume
        if resume is not None:
            resume = resume.after(kinds, now_ms, self.resume_ms)
        return Judged(
            events=tuple(events),
            candidates=tuple(candidates),
            memory=RoundMemory(counters, snapshot, resume),
            warm=warm_kinds(before, now_ms, self.resume_ms),
        )

    def _settle(
        self,
        fresh: Sequence[Candidate],
        recent: Sequence[SentinelEvent],
        now_ms: int,
        context: str | None,
    ) -> list[SentinelEvent]:
        """去重、冷却、限量：先判按时的，再判迟到的。

        迟到的只作记录，不占按时的名额与冷却：隔夜大跌醒来会一下子确认几十条旧强平，混在一起判，
        刚发生的那条会被每小时上限挤掉，而且下一轮它已经不算新消息，补不回来。反过来，迟到的仍受
        全部限量与冷却约束，只有每轮上限是单独计的。
        """
        on_time = run(
            [cand for cand in fresh if not is_late(cand.dedup_key)],
            [event for event in recent if not is_late(event.dedup_key)],
            now_ms, self.cfg, self.registry, context=context,
        )  # fmt: skip
        late = run(
            [cand for cand in fresh if is_late(cand.dedup_key)],
            (*recent, *on_time), now_ms, self.cfg, self.registry, context=context,
        )  # fmt: skip
        return [*on_time, *late]

    def _without_twins(
        self, candidates: Sequence[Candidate], log: EventLog, now_ms: int
    ) -> list[Candidate]:
        """去掉已经用另一个键（带或不带迟到标记）报过的。

        成交时刻只在内存里，重启后同一件事会丢掉标记；引擎按键去重，认不出这是同一件。
        """
        twins = [
            cand
            for cand in candidates
            if cand.rule_id in LATE_RULES
            and log.sentinel_events_by_key(
                twin_key(cand.dedup_key), now_ms - round(self.cfg.rule(cand.rule_id).dedup_s * S_MS)
            )
        ]
        if twins:
            _log.info(
                "sentinel_twin_dropped", now_ms=now_ms, dedup_keys=[c.dedup_key for c in twins]
            )
        return [cand for cand in candidates if cand not in twins]

    def _snapshot(
        self, inputs: RoundInputs, window: BigTradeWindow, before: SentinelCounters, *, paused: bool
    ) -> tuple[ChainSnapshot, SentinelCounters, frozenset[ChainDataKind]]:
        now_ms = inputs.now_ms
        bare = ChainSnapshot(
            now_ms=now_ms,
            hl=inputs.hl,
            cex=inputs.cex,
            liq_est=inputs.liq_est,
            big_trades_window=window,
            health=inputs.health,
            magnet_label_rounds=0,
            coverage_low_since_ms=None,
            leaderboard_last_ok_ms=inputs.leaderboard_last_ok_ms,
            marketdb_bad_since_ms=None,
            hl_429_10m=inputs.hl_429_10m,
        )
        kinds = available_kinds(bare)
        counters = next_counters(
            before,
            now_ms=now_ms,
            hl_enabled=inputs.hl_enabled,
            hl=inputs.hl,
            market_ok=inputs.market_ok,
            coverage_min_pct=self._coverage_min,
            kinds=kinds,
            resume_ms=self.resume_ms,
            paused=paused,
            leaderboard_ok_ms=inputs.leaderboard_last_ok_ms,
        )
        snapshot = replace(
            bare,
            magnet_label_rounds=counters.magnet_label_rounds,
            coverage_low_since_ms=counters.coverage_low_since_ms,
            marketdb_bad_since_ms=counters.marketdb_bad_since_ms,
            leaderboard_last_ok_ms=counters.leaderboard_since_ms,
        )
        return snapshot, counters, kinds

    def _candidates(
        self, snapshot: ChainSnapshot, memory: RoundMemory, kinds: frozenset[ChainDataKind]
    ) -> list[Candidate]:
        """平时一次求完；重启后某类数据第一次出现时，依赖它的规则改和停机前的那一份比。"""
        now_ms, resume = snapshot.now_ms, memory.resume
        arrived = {} if resume is None else resume.arrived(kinds, now_ms, self.resume_ms)
        if resume is None or not arrived:
            return evaluate_rules(
                snapshot, memory.prev, self.cfg, self.registry, ts_ms=now_ms, available=kinds
            )
        found: list[Candidate] = []
        for spec in self.registry.specs:
            seen = [arrived[kind] for kind in spec.needs if kind in arrived]
            before = resume.before(min(seen)) if seen else memory.prev
            one: ChainRegistry = Registry((spec,))
            own = evaluate_rules(snapshot, before, self.cfg, one, ts_ms=now_ms, available=kinds)
            if seen and own:
                own = self._noted(snapshot, own, one, kinds, min(seen))
            found += own
        return found

    def _noted(
        self, snapshot: ChainSnapshot, own: Sequence[Candidate], registry: ChainRegistry,
        kinds: frozenset[ChainDataKind], seen_ms: int,
    ) -> list[Candidate]:  # fmt: skip
        """给「和停机前比才看得出来」的候选加一行说明；没有上一轮也会出的（水位型）原样保留。"""
        now_ms = snapshot.now_ms
        level = evaluate_rules(snapshot, None, self.cfg, registry, ts_ms=now_ms, available=kinds)
        plain, note = {cand.dedup_key for cand in level}, _resume_note(seen_ms)
        noted = [
            cand if cand.dedup_key in plain else replace(cand, lines=(*cand.lines, note))
            for cand in own
        ]
        found = [cand.dedup_key for cand in own if cand.dedup_key not in plain]
        if found:
            _log.info("sentinel_resume_found", now_ms=now_ms, seen_ms=seen_ms, dedup_keys=found)
        return noted
