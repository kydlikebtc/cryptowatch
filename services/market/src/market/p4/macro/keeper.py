"""日历的持有者：把库里各来源最近一次成功的日程与兜底表合成一份，并维护 `cal.next_high_ms`。

日程一天才变一次，不必每分钟重算；但下一事件一过就要马上换成再下一个。
`cal.next_high_ms` 的每个点是「写入那一刻的下一个高重要度事件」。因子 `E_event_window` 只看近 48
小时的点：没变化也要定期重写一次，否则因子会以为日历断了。
"""

from __future__ import annotations

from typing import Final

from common.logging import get_logger
from market.p4.macro.calendar import CalendarView, build_calendar
from market.p4.macro.setup import MacroSetup
from market.p4.macro.state import MacroState
from market.p4.storage import P4Store
from market.storage import StorageError
from quant.series import HOUR_MS, Point

__all__ = ["NEXT_HIGH_METRIC", "CalendarKeeper"]

_log = get_logger(__name__)
_MS_PER_S: Final = 1000
NEXT_HIGH_METRIC: Final = "cal.next_high_ms"


class CalendarKeeper:
    """只在计算线程里用。"""

    def __init__(self, setup: MacroSetup, store: P4Store) -> None:
        self._setup = setup
        self._store = store
        self._state = MacroState(store)
        self._refresh_ms = setup.wiring.calendar_refresh_s * _MS_PER_S
        self._rewrite_ms = setup.wiring.next_high_refresh_h * HOUR_MS
        self._view: CalendarView | None = None
        self._built_ms = 0
        self._written: Point | None = self._restore()

    def _restore(self) -> Point | None:
        """上次写的点（重启后接着算，不重复写）。"""
        ts_ms = self._store.latest_ts(NEXT_HIGH_METRIC)
        if ts_ms is None:
            return None
        return self._store.points(NEXT_HIGH_METRIC, ts_ms - 1, ts_ms)[-1]

    def view(self, now_ms: int, *, fresh: bool = False) -> CalendarView:
        """当前的日历；`fresh=True` 强制重算（要发布 `macro` 块的那一轮）。"""
        if self._view is None or fresh or self._outdated(self._view, now_ms):
            rules = self._setup.rules.calendar
            feeds = [f for n in self._setup.calendars if (f := self._state.feed(n)) is not None]
            self._view = build_calendar(feeds, self._setup.fallback, now_ms, rules)
            self._built_ms = now_ms
            self._record(self._view.next_high_ms, now_ms)
        return self._view

    def _outdated(self, view: CalendarView, now_ms: int) -> bool:
        passed = view.next_high_ms is not None and view.next_high_ms <= now_ms
        return passed or now_ms - self._built_ms >= self._refresh_ms

    def _record(self, next_ms: int | None, now_ms: int) -> None:
        """写 `cal.next_high_ms`；写不进只影响因子，不影响日历本身。"""
        last = self._written
        if next_ms is None:
            _log.warning("calendar_next_high_unknown", now_ms=now_ms)
            return
        same = last is not None and last.value == next_ms
        if last is not None and same and now_ms - last.ts_ms < self._rewrite_ms:
            return
        point = Point(now_ms, now_ms, float(next_ms), None)
        try:
            self._store.insert_points({NEXT_HIGH_METRIC: (point,)})
        except StorageError as exc:
            _log.error("calendar_next_high_not_saved", now_ms=now_ms, error=str(exc))
            return
        self._written = point
        _log.info("calendar_next_high_saved", now_ms=now_ms, next_ms=next_ms, changed=not same)
