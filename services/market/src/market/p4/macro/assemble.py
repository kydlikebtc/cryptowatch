"""把库里的数据拼成新的 `macro` 块：逐项替换占位条目，任何一项失败只影响它自己。

数据一律从库里读（采集与任务只通过表交换数据），所以重启后不必等新一轮采集就能给出上次的值；
新旧程度由条目自己的 `as_of_ms` 与两级过期说明，不会因为重拼了一次就变新。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from typing import Final

from common.logging import get_logger
from contract.macro import MacroBlock, MacroItem
from market.domain import BarHtf, Venue
from market.p4.api import P4Deps
from market.p4.macro.bitview import OnchainDay
from market.p4.macro.calendar import CalendarView
from market.p4.macro.items import (
    CALENDAR_ID,
    CDD_ID,
    NASDAQ_ID,
    PNL_ID,
    calendar_item,
    nasdaq_item,
    onchain_items,
    unconnected_items,
)
from market.p4.macro.pulls import CDD_METRIC, NRPL_METRIC
from market.p4.macro.qqq import QQQ, close_ms
from market.p4.macro.setup import BITVIEW, QQQ_SOURCE, MacroSetup
from market.p4.macro.state import MacroState
from quant.asof import AsOf
from quant.series import DAY_MS, HOUR_MS, Point

__all__ = ["MacroAssembler"]

_log = get_logger(__name__)
_VENUES: Final[tuple[Venue, ...]] = ("binance", "bybit")
"""同样新时优先用前面的。"""
_SPARE_DAYS: Final = 3


class MacroAssembler:
    """无状态：同样的库、同样的时刻，拼出同样的块。"""

    def __init__(self, setup: MacroSetup) -> None:
        self._setup = setup
        rules = setup.rules
        self._onchain_titles = {PNL_ID: rules.onchain.pnl_title, CDD_ID: rules.onchain.cdd_title}
        # 分位窗口从最新一天往前数，最新一天本身还可能晚 unavailable_after_h
        late_days = int(rules.onchain.unavailable_after_h * HOUR_MS // DAY_MS)
        self._lookback_ms = (rules.onchain.pctile_days + late_days + _SPARE_DAYS) * DAY_MS

    def assemble(
        self, block: MacroBlock, view: CalendarView | None, now_ms: int, deps: P4Deps
    ) -> MacroBlock:
        """原块里能认出来的条目换成新的，其余（如稳定币市值）与顺序保持不变。

        Args:
            view: 当前的日历；没算出来为 None（日历条目标不可用，其余照常）。
        """
        rules, state = self._setup.rules, MacroState(deps.store)
        fresh = {
            item.id: item
            for part in (
                self._part("onchain", self._onchain_titles,
                           lambda: self._onchain(state, now_ms, deps)),
                self._part("nasdaq", {NASDAQ_ID: rules.qqq.title},
                           lambda: (self._nasdaq(state, now_ms, deps),)),
                self._part("calendar", {CALENDAR_ID: rules.calendar.title},
                           lambda: (self._calendar(state, view, now_ms),)),
                unconnected_items(rules),
            )
            for item in part
        }  # fmt: skip
        items = tuple(fresh.get(item.id, item) for item in block.items)
        _log.info(
            "macro_block_assembled",
            now_ms=now_ms,
            available=[item.id for item in items if item.available],
            stale=[item.id for item in items if item.stale],
            unavailable={item.id: item.reason for item in items if not item.available},
            events=0 if view is None else len(view.events),
        )
        return MacroBlock(items=items, events=() if view is None else view.events)

    # ------------------------------------------------------------ 各部分
    def _part(
        self, name: str, titles: Mapping[str, str], build: Callable[[], Iterable[MacroItem]]
    ) -> tuple[MacroItem, ...]:
        """拼一部分；出意外时这部分的条目标不可用，别的部分照常。"""
        try:
            return tuple(build())
        except Exception as exc:
            _log.exception("macro_part_failed", part=name, error=type(exc).__name__)
            return _unavailable(titles, self._setup.wiring.internal_reason)

    def _onchain(self, state: MacroState, now_ms: int, deps: P4Deps) -> tuple[MacroItem, ...]:
        if not self._setup.enabled(BITVIEW):
            return _unavailable(self._onchain_titles, self._setup.wiring.disabled_reason)
        reader = AsOf(deps.reader, now_ms, strict=True)
        start_ms = now_ms - self._lookback_ms
        net = {p.ts_ms: p.value for p in reader.points(NRPL_METRIC, start_ms, now_ms)}
        cdd = {p.ts_ms: p.value for p in reader.points(CDD_METRIC, start_ms, now_ms)}
        days = tuple(
            OnchainDay(day_ms, net.get(day_ms), None, None, cdd.get(day_ms))
            for day_ms in sorted(net.keys() | cdd.keys())
        )
        return onchain_items(
            days, now_ms, self._setup.rules.onchain, error=self._error(state, BITVIEW)
        )

    def _nasdaq(self, state: MacroState, now_ms: int, deps: P4Deps) -> MacroItem:
        rules = self._setup.rules.qqq
        if not self._setup.enabled(QQQ_SOURCE):
            titles = {NASDAQ_ID: rules.title}
            return _unavailable(titles, self._setup.wiring.disabled_reason)[0]
        reader = AsOf(deps.reader, now_ms, strict=True)
        start_ms = now_ms - rules.bars_1h * HOUR_MS
        series = (
            tuple(_close_only(venue, p) for p in reader.points(f"qqq_px:{venue}", start_ms, now_ms))
            for venue in _VENUES
        )
        known = [bars for bars in series if bars]
        newest = max(known, key=lambda bars: close_ms(bars[-1]), default=())
        return nasdaq_item(newest, now_ms, rules, error=self._error(state, QQQ_SOURCE))

    def _calendar(self, state: MacroState, view: CalendarView | None, now_ms: int) -> MacroItem:
        rules = self._setup.rules.calendar
        if view is None:
            return _unavailable({CALENDAR_ID: rules.title}, self._setup.wiring.internal_reason)[0]
        reasons = (self._error(state, name) for name in self._setup.calendars)
        error = "；".join(dict.fromkeys(reason for reason in reasons if reason)) or None
        return calendar_item(view, now_ms, rules, error=error)

    def _error(self, state: MacroState, name: str) -> str | None:
        """最近一次采集失败的原因；只在条目不可用时才会显示。"""
        status = state.status(name)
        return self._setup.wiring.pending_reason if status is None else status.reason


def _close_only(venue: Venue, point: Point) -> BarHtf:
    """读取协议里的纳指序列只有收盘价；其余字段填 NaN，不编造（条目也用不到）。"""
    close = math.nan if point.value is None else point.value
    return BarHtf(
        venue, "perp", QQQ, "1h", point.ts_ms, math.nan, math.nan, math.nan, close, math.nan
    )


def _unavailable(titles: Mapping[str, str], reason: str) -> tuple[MacroItem, ...]:
    return tuple(
        MacroItem(
            id=item_id, title=title, available=False, reason=reason, value=None, unit=None,
            change_7d_pct=None, as_of_ms=None, source=None,
        )
        for item_id, title in titles.items()
    )  # fmt: skip
