"""宏观来源的状态与日历结果，存在 `p4_kv` 里：采集（事件循环线程）写，任务（计算线程）读。

- `macro.status.<来源>`：最近一次采集的结果。原因只写可公开的短句，不写原始报错；
- `macro.calendar.<来源>`：最近一次成功的日程。重启后还能沿用（规则里 36 小时内有效），
  不至于一重启又恰好拉取失败，就把已核对过的日程降成「未校验」。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Final

from pydantic import TypeAdapter, ValidationError

from common.logging import get_logger
from market.p4.macro.calendar import CalendarFeed
from market.p4.storage import P4Store
from market.storage import StorageError

__all__ = ["MacroState", "SourceStatus"]

_log = get_logger(__name__)
_STATUS_KEY: Final = "macro.status."
_CALENDAR_KEY: Final = "macro.calendar."


@dataclass(frozen=True, slots=True)
class SourceStatus:
    """一个来源最近一次采集的结果；`reason` 只在失败时有值，会原样显示在页面上。"""

    ok: bool
    at_ms: int
    reason: str | None = None


_STATUS: Final = TypeAdapter(SourceStatus)
_FEED: Final = TypeAdapter(CalendarFeed)


class MacroState:
    """读写上面两类键。读到坏数据当作没有，并记告警。"""

    def __init__(self, store: P4Store) -> None:
        self._store = store

    def record(self, name: str, status: SourceStatus) -> None:
        """记下来源状态。状态只是说明文字，写不进库不能影响采集本身，所以不抛异常。"""
        try:
            raw = _STATUS.dump_json(status).decode()
            self._store.kv_set(f"{_STATUS_KEY}{name}", raw, status.at_ms)
        except StorageError as exc:
            _log.warning("macro_status_not_saved", source=name, error=str(exc))

    def status(self, name: str) -> SourceStatus | None:
        """最近一次采集的结果；从没采集过为 None。"""
        return self._load(_STATUS, f"{_STATUS_KEY}{name}")

    def save_feed(self, feed: CalendarFeed, now_ms: int) -> None:
        """保存一次成功的日程，只留还没到的。

        Raises:
            market.storage.StorageError: 写库失败。
        """
        kept = replace(feed, entries=tuple(e for e in feed.entries if e.ts_ms > now_ms))
        self._store.kv_set(f"{_CALENDAR_KEY}{feed.source}", _FEED.dump_json(kept).decode(), now_ms)

    def feed(self, name: str) -> CalendarFeed | None:
        """最近一次成功的日程；没有为 None。"""
        found = self._load(_FEED, f"{_CALENDAR_KEY}{name}")
        if found is not None and found.source != name:
            _log.warning("macro_state_unreadable", key=f"{_CALENDAR_KEY}{name}", found=found.source)
            return None
        return found

    def _load[T](self, adapter: TypeAdapter[T], key: str) -> T | None:
        raw = self._store.kv_get(key)
        if raw is None:
            return None
        try:
            return adapter.validate_json(raw)
        except ValidationError as exc:
            _log.warning("macro_state_unreadable", key=key, errors=exc.error_count())
            return None
