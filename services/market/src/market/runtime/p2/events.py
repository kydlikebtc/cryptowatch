"""哨兵一轮：取近期事件 → 去重 / 冷却 / 限量 → 记入事件簿。以及两种事件簿。

事件簿把「近期事件从哪来、新事件记到哪」抽出来：线上与重建记进库里（`dedup_key + ts_ms` 唯一，
重启后去重状态自然恢复），历史回放只记在内存里（不写库、不发布、不推送）。
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right, insort
from collections.abc import Sequence
from typing import Final, Protocol, runtime_checkable

from common.logging import get_logger
from contract import SentinelEvent
from market.ports import Store
from market.runtime.p2.calcs import Calcs
from market.sentinel.types import Candidate, EngineCfg, Snapshot

__all__ = [
    "BackfillMarker",
    "EventLog",
    "EventWriteError",
    "MemoryEventLog",
    "StoreEventLog",
    "already_told",
    "grouped_round",
    "mark_backfilled",
    "recent_events",
    "sentinel_round",
]

_log = get_logger(__name__)
_HOUR_MS: Final = 3_600_000
_S_MS: Final = 1000


class EventWriteError(Exception):
    """事件写到一半失败。`saved` 是失败之前已经记进事件簿的那几条。

    它们已经在库里、会出现在页面的事件流里，所以调用方仍要把它们当作本轮的新事件交给推送；
    没写成的那些由下一轮重新比较后补报（去重键保证不重复）。
    """

    def __init__(self, saved: Sequence[SentinelEvent]) -> None:
        super().__init__(f"事件写入中途失败，已写入 {len(saved)} 条")
        self.saved: tuple[SentinelEvent, ...] = tuple(saved)


class EventLog(Protocol):
    """事件簿。"""

    def recent(self, since_ms: int, until_ms: int) -> Sequence[SentinelEvent]:
        """`since_ms ≤ ts_ms ≤ until_ms` 的事件。"""
        ...

    def by_key(self, dedup_key: str, since_ms: int) -> Sequence[SentinelEvent]:
        """某个去重键 `ts_ms ≥ since_ms` 的事件（右端不设限）。"""
        ...

    def add(self, events: Sequence[SentinelEvent]) -> tuple[SentinelEvent, ...]:
        """记入事件，返回其中**真正新记入**的（已存在的不算）。"""
        ...


@runtime_checkable
class BackfillMarker(Protocol):
    """能把事件标成「重建 / 补算期产生」的存储（`MarketRepo` 具备；不在 `Store` 协议里）。"""

    def mark_events_backfilled(self, event_ids: Sequence[str]) -> int: ...


def mark_backfilled(store: Store, event_ids: Sequence[str]) -> None:
    """把这些事件标成「重建 / 补算期产生」；存储不支持就记一条警告。"""
    if not event_ids:
        return
    if not isinstance(store, BackfillMarker):
        _log.warning("backfill_mark_unsupported", store=type(store).__name__)
        return
    store.mark_events_backfilled(event_ids)


def already_told(store: Store, event: SentinelEvent) -> bool:
    """库里已有同一件事（去重键相同）更晚的记录。

    补算与线上那一轮同时在跑，可能前后脚认出同一件事；线上那条已经推过了。
    """
    return bool(store.sentinel_events_by_key(event.dedup_key, event.ts_ms + 1))


def _ts(event: SentinelEvent) -> int:
    return event.ts_ms


class MemoryEventLog:
    """只在内存里的事件簿（历史回放用）。按时刻有序存放，查询用二分（回放要查上万次）。"""

    def __init__(self) -> None:
        self._events: list[SentinelEvent] = []
        self._sorted: list[SentinelEvent] = []
        self._by_key: dict[str, list[SentinelEvent]] = {}
        self._seen: set[tuple[str, int]] = set()

    @property
    def events(self) -> tuple[SentinelEvent, ...]:
        """全部事件，按记入顺序。"""
        return tuple(self._events)

    def recent(self, since_ms: int, until_ms: int) -> Sequence[SentinelEvent]:
        low = bisect_left(self._sorted, since_ms, key=_ts)
        return self._sorted[low : bisect_right(self._sorted, until_ms, key=_ts)]

    def by_key(self, dedup_key: str, since_ms: int) -> Sequence[SentinelEvent]:
        return [e for e in self._by_key.get(dedup_key, ()) if e.ts_ms >= since_ms]

    def add(self, events: Sequence[SentinelEvent]) -> tuple[SentinelEvent, ...]:
        fresh: list[SentinelEvent] = []
        for event in events:
            if (event.dedup_key, event.ts_ms) in self._seen:
                continue
            self._seen.add((event.dedup_key, event.ts_ms))
            self._events.append(event)
            insort(self._sorted, event, key=_ts)
            self._by_key.setdefault(event.dedup_key, []).append(event)
            fresh.append(event)
        return tuple(fresh)


class StoreEventLog:
    """记进库里的事件簿。

    Args:
        store: 存储。
        persist_since_ms: 早于它的事件不写库（已超出保留期），只留在内存里供本次重建去重。
        backfill_before_ms: `ts_ms` 早于它的事件写库后标成 backfilled（重建 / 补算期的历史事件，
            不推外部渠道）；None 表示都不标。
    """

    def __init__(
        self, store: Store, *, persist_since_ms: int = 0, backfill_before_ms: int | None = None
    ) -> None:
        self._store = store
        self._persist_since_ms = persist_since_ms
        self._backfill_before_ms = backfill_before_ms
        self._unsaved = MemoryEventLog()

    def recent(self, since_ms: int, until_ms: int) -> Sequence[SentinelEvent]:
        stored = self._store.sentinel_events(since_ms, until_ms + 1)
        return (*stored, *self._unsaved.recent(since_ms, until_ms))

    def by_key(self, dedup_key: str, since_ms: int) -> Sequence[SentinelEvent]:
        stored = self._store.sentinel_events_by_key(dedup_key, since_ms)
        return (*stored, *self._unsaved.by_key(dedup_key, since_ms))

    def _mark(self, events: Sequence[SentinelEvent]) -> None:
        cutoff = self._backfill_before_ms
        if cutoff is None:
            return
        mark_backfilled(self._store, [event.id for event in events if event.ts_ms < cutoff])

    def add(self, events: Sequence[SentinelEvent]) -> tuple[SentinelEvent, ...]:
        """记入事件。

        Raises:
            EventWriteError: 写库中途失败；`saved` 带着失败之前已经记入的事件。
        """
        old = [event for event in events if event.ts_ms < self._persist_since_ms]
        fresh = list(self._unsaved.add(old))
        saved: list[SentinelEvent] = []
        try:
            for event in events:
                if event.ts_ms < self._persist_since_ms:
                    continue
                # 逐条写：只有真正新写入的那条才算新事件（唯一约束挡住的是重启前已发过的）
                if self._store.insert_sentinel_events([event]) == 1:
                    saved.append(event)
            self._mark(saved)
        except Exception as exc:
            _log.error(
                "p2_event_write_failed",
                error=type(exc).__name__,
                wanted=len(events),
                saved=[event.id for event in saved],
            )
            raise EventWriteError((*fresh, *saved)) from exc
        return (*fresh, *saved)


def recent_events(
    log: EventLog, candidates: Sequence[Candidate], now_ms: int, cfg: EngineCfg
) -> tuple[tuple[SentinelEvent, ...], frozenset[str]]:
    """引擎要的近期事件，以及「库里在本轮之后已经有记录」的去重键。

    近期事件 = `recent_window_h` 内、不晚于本轮、**属于 `cfg` 这一组规则**的，加上去重窗口更长的候选
    各自按键补查到的。两份规则文件的事件在同一张表里，别组的不能算进来：引擎拿它们数每小时限额。
    第二项只在重走历史时非空（重建 / 补算碰上库里以前留下的、时刻更晚的事件）：那件事已经记过，
    这一轮不再重复产生。更晚的事件**不**交给引擎——它们不该占用这一轮的每小时限额。
    """
    window_ms = round(cfg.engine.recent_window_h * _HOUR_MS)
    found = {
        event.id: event
        for event in log.recent(now_ms - window_ms, now_ms)
        if event.rule_id in cfg.rules
    }
    later: set[str] = set()
    asked: set[str] = set()
    for cand in candidates:
        rule = cfg.rules.get(cand.rule_id)
        if rule is None or cand.dedup_key in asked:
            continue
        asked.add(cand.dedup_key)
        since_ms = now_ms - max(rule.dedup_s * _S_MS, window_ms)
        for event in log.by_key(cand.dedup_key, since_ms):
            if event.ts_ms > now_ms:
                later.add(cand.dedup_key)
            else:
                found[event.id] = event
    return tuple(found.values()), frozenset(later)


def sentinel_round(
    calcs: Calcs,
    cfg: EngineCfg,
    log: EventLog,
    candidates: Sequence[Candidate],
    snapshot: Snapshot,
    context: str | None,
) -> tuple[SentinelEvent, ...]:
    """一组规则的一轮：把候选变成事件并记入事件簿，返回真正新记入的事件。"""
    return grouped_round(calcs, ((cfg, candidates),), log, snapshot, context)


def _decide(
    calcs: Calcs, cfg: EngineCfg, log: EventLog, candidates: Sequence[Candidate], now_ms: int,
    context: str | None,
) -> list[SentinelEvent]:  # fmt: skip
    """一组候选经引擎去重、冷却、限量之后要发的事件；不写库。"""
    recent, later = recent_events(log, candidates, now_ms, cfg)
    pending = [cand for cand in candidates if cand.dedup_key not in later]
    events = calcs.run_engine(pending, recent, now_ms, cfg, context=context) if pending else []
    _log.info(
        "p2_sentinel_decided",
        now_ms=now_ms,
        rule_version=cfg.rule_version,
        candidates=len(candidates),
        recorded_later=len(candidates) - len(pending),
        recent=len(recent),
        emitted=len(events),
    )
    return events


def grouped_round(
    calcs: Calcs,
    groups: Sequence[tuple[EngineCfg, Sequence[Candidate]]],
    log: EventLog,
    snapshot: Snapshot,
    context: str | None,
) -> tuple[SentinelEvent, ...]:
    """几组规则（各有自己的规则文件）的一轮：各组各自去重限量，最后**一次**记入事件簿。

    分开写的话，后一组写库失败时，前一组已经写进去的事件就没人交给推送了
    （`EventWriteError.saved` 只知道自己那一次）。

    Raises:
        EventWriteError: 写库中途失败；`saved` 带着失败之前已经记入的事件（不分组）。
    """
    now_ms = snapshot.ts_ms
    events = [
        event
        for cfg, candidates in groups
        if candidates
        for event in _decide(calcs, cfg, log, candidates, now_ms, context)
    ]
    if not events:
        return ()
    fresh = log.add(events)
    _log.info(
        "p2_sentinel_round",
        now_ms=now_ms,
        emitted=len(events),
        new=len(fresh),
        rules=sorted({event.rule_id for event in fresh}),
    )
    return fresh
