"""记住日历上的事件，供宏观哨兵用（P5 规格 2.5）。

`macro` 块一小时一出，而且只列**未来**的事件：一个事件到点之后，下一份块里就没有它了，公布后的
总结却要在那之后才做。这里把最近一份块里的事件记在内存与 `p4_kv` 里，过去的再留一天；进程在公布
前后重启，第一轮就能接着用。

新旧两份日历怎么合：
- 新块里有的以新块为准（时刻、是否核对过）；同一个事件改了时刻，旧时刻随之作废——即使旧时刻已经
  过去：那次「公布」并没有发生；
- 还没到点、新块里却没有了的，当作取消（改到别的日期也是这样：事件标识带日期，新日期是新事件）；
- 已经到点的留着，满一天忘掉；
- 新块里一个事件都没有，是日历这一轮不可用，不是「没有事件了」：保留原来的。
"""

from __future__ import annotations

from typing import Final

from pydantic import BaseModel, TypeAdapter, ValidationError

from common.logging import get_logger
from contract.macro import MacroBlock, MacroEvent
from market.p4.storage import P4Store
from market.storage import StorageError
from quant.series import DAY_MS

__all__ = ["KEEP_MS", "WATCH_KEY", "MacroWatch"]

_log = get_logger(__name__)
WATCH_KEY: Final = "macro.watch"
"""`p4_kv` 的键：记着的事件，JSON 数组。"""
KEEP_MS: Final = DAY_MS
"""到点之后再记这么久；宏观规则文件的 `max_late_min` 因此不能超过一天。"""
_EVENTS: Final = TypeAdapter(tuple[MacroEvent, ...])

_Events = tuple[MacroEvent, ...]


def _merge(known: _Events, listed: _Events, now_ms: int) -> _Events:
    """`listed` 是新块里的事件（非空）。"""
    fresh = {event.id for event in listed}
    passed = (
        event
        for event in known
        if event.id not in fresh and event.ts_ms <= now_ms <= event.ts_ms + KEEP_MS
    )
    return tuple(sorted((*passed, *listed), key=lambda event: event.ts_ms))


class MacroWatch:
    """`note` 在计算线程里调用；`events` 在事件循环线程里读。主循环保证两者不同时进行。"""

    def __init__(self, store: P4Store) -> None:
        self._store = store
        self._events: _Events = self._load()
        self._saved = bool(self._events)

    @property
    def events(self) -> _Events | None:
        """记着的事件，按时刻升序；从没见过带日程的宏观块为 None。"""
        return self._events or None

    def note(self, block: BaseModel | None, now_ms: int) -> None:
        """看一眼本轮的 `macro` 块；没到它的周期（None）或日历不可用时什么都不改。"""
        if not isinstance(block, MacroBlock):
            return
        if not block.events:
            _log.warning("macro_watch_no_schedule", now_ms=now_ms, kept=len(self._events))
            return
        merged = _merge(self._events, block.events, now_ms)
        if merged == self._events and self._saved:
            return
        self._log_changes(merged, now_ms)
        self._events = merged
        self._save(now_ms)

    def _log_changes(self, merged: _Events, now_ms: int) -> None:
        """改期与取消要能从日志里查到：它们决定了提醒为什么响两次、或者没有响。"""
        before = {event.id: event.ts_ms for event in self._events}
        after = {event.id: event.ts_ms for event in merged}
        moved = {k: (before[k], after[k]) for k in before.keys() & after.keys()
                 if before[k] != after[k]}  # fmt: skip
        gone = sorted(k for k in before.keys() - after.keys() if before[k] > now_ms)
        log = _log.warning if moved or gone else _log.info
        log("macro_watch_updated", now_ms=now_ms, events=len(merged), moved=moved, gone=gone,
            added=sorted(after.keys() - before.keys()))  # fmt: skip

    # ------------------------------------------------------------ 存取：失败只影响重启之后
    def _save(self, now_ms: int) -> None:
        try:
            self._store.kv_set(WATCH_KEY, _EVENTS.dump_json(self._events).decode(), now_ms)
        except StorageError as exc:
            self._saved = False
            _log.error("macro_watch_not_saved", now_ms=now_ms, error=str(exc))
            return
        self._saved = True

    def _load(self) -> _Events:
        try:
            raw = self._store.kv_get(WATCH_KEY)
            events = () if raw is None else _EVENTS.validate_json(raw)
        except (StorageError, ValidationError) as exc:
            _log.warning("macro_watch_unreadable", error=type(exc).__name__)
            return ()
        _log.info("macro_watch_restored", events=[event.id for event in events])
        return events
