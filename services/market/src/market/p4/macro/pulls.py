"""三类宏观来源各自的「请求一次并落库」（规格 8.1），由 `gate.GatedSource` 决定什么时候跑。

- 纳指：1h / 1d K 线写 `bars_htf`（`symbol="QQQ"`），对齐到整点后几秒，赶在因子面板之前；
- 链上：逐日值写 `onchain.nrpl_usd` / `onchain.loss_usd` / `onchain.cdd`；
- 日程：最近一次成功的结果写进 `p4_kv`，并与兜底表对账。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import Final, Protocol

from common.clock import Clock
from common.logging import get_logger
from market.p4.macro.bitview import OnchainDay
from market.p4.macro.calendar import CalendarEntry, CalendarSource, compare_with_fallback
from market.p4.macro.gate import Pulled
from market.p4.macro.qqq import QqqCollector, close_ms
from market.p4.macro.ruleset import CalendarRules, OnchainRules
from market.p4.macro.state import MacroState
from market.p4.macro.wiring_rules import MacroWiringRules
from market.p4.storage import P4Store
from market.ports import Store
from netkit import CollectorError, SourceHealth
from quant.series import DAY_MS, HOUR_MS, Point

__all__ = [
    "CDD_METRIC",
    "LOSS_METRIC",
    "NRPL_METRIC",
    "CalendarPull",
    "OnchainPull",
    "OnchainSource",
    "QqqPull",
]

_log = get_logger(__name__)
_MS_PER_S: Final = 1000
NRPL_METRIC: Final = "onchain.nrpl_usd"
CDD_METRIC: Final = "onchain.cdd"
LOSS_METRIC: Final = "onchain.loss_usd"
"""已实现亏损，正数；不进因子，只给宏观哨兵 `onchain_loss` 用。"""


class QqqPull:
    """QQQUSDT 永续 K 线。每个整点收盘一根，所以按整点来，而不是按「上次之后多久」来。"""

    def __init__(
        self, collector: QqqCollector, market: Store, wiring: MacroWiringRules, *, interval_s: int
    ) -> None:
        self._collector = collector
        self._market = market
        self._settle_ms = wiring.qqq_settle_s * _MS_PER_S
        self._retry_ms = wiring.paces.qqq.retry_ms(1)
        self._step_ms = max(1, math.ceil(interval_s * _MS_PER_S / HOUR_MS)) * HOUR_MS

    async def run(self, now_ms: int) -> Pulled:
        """取一次并写库；最新一根还没出来就过一会儿再来，否则等下一个整点。"""
        feed = await self._collector.fetch()
        written = self._market.upsert_bars_htf((*feed.bars_1h, *feed.bars_1d))
        expected_ms = (now_ms - self._settle_ms) // HOUR_MS * HOUR_MS
        latest_ms = close_ms(feed.bars_1h[-1])
        if latest_ms < expected_ms:
            _log.info("qqq_bar_late", venue=feed.venue, latest_ms=latest_ms,
                      expected_ms=expected_ms)  # fmt: skip
            return Pulled(written, now_ms + self._retry_ms)
        return Pulled(written, expected_ms + self._step_ms + self._settle_ms, sharp=True)

    def health(self) -> SourceHealth:
        return self._collector.health()

    async def aclose(self) -> None:
        await self._collector.aclose()


class OnchainSource(Protocol):
    """`BitviewCollector` 里这里用到的部分。"""

    async def fetch_daily(self, days: int | None = None) -> tuple[OnchainDay, ...]: ...

    def health(self) -> SourceHealth: ...

    async def aclose(self) -> None: ...


class OnchainPull:
    """链上日度值。

    可得时刻取「名义时刻（日末 + 发布延迟）」与「实际看到的时刻」中较晚的：补来的历史当时并不
    知道，倒填成当天就可得会让历史格重算时用上未来数据。

    来源停更时整批不写：旧日子带着「现在」的可得时刻，因子按可得时刻判断新旧，会把停更的数据
    当成新的。
    """

    def __init__(
        self, collector: OnchainSource, clock: Clock, store: P4Store, rules: OnchainRules,
        wiring: MacroWiringRules, *, interval_s: int,
    ) -> None:  # fmt: skip
        self._collector = collector
        self._clock = clock
        self._store = store
        self._rules = rules
        self._history_days = wiring.onchain_history_days
        self._interval_ms = interval_s * _MS_PER_S
        self._last_ok_ms: int | None = None

    async def run(self, now_ms: int) -> Pulled:
        """取一次并写库；进程第一次、或断了一天以上时取完整历史。"""
        fresh = self._last_ok_ms is not None and now_ms - self._last_ok_ms <= DAY_MS
        days = await self._collector.fetch_daily(None if fresh else self._history_days)
        seen_ms = self._clock.now_ms()
        self._check_alive(days, seen_ms)
        written = self._store.insert_points(
            {
                NRPL_METRIC: self._points(days, seen_ms, lambda day: day.net_usd),
                LOSS_METRIC: self._points(days, seen_ms, lambda day: day.loss_usd),
                CDD_METRIC: self._points(days, seen_ms, lambda day: day.cdd),
            }
        )
        self._last_ok_ms = now_ms
        _log.info("onchain_stored", fetched=len(days), written=written, history=not fresh,
                  latest_day_ms=days[-1].day_ms)  # fmt: skip
        return Pulled(written, now_ms + self._interval_ms)

    def _check_alive(self, days: Sequence[OnchainDay], seen_ms: int) -> None:
        if not days:
            raise CollectorError("链上来源没有返回任何已定稿的日子")
        age_h = (seen_ms - days[-1].end_ms) / HOUR_MS
        if age_h > self._rules.unavailable_after_h:
            raise CollectorError(f"链上来源停更 {age_h:.0f} 小时")

    def _points(
        self, days: Sequence[OnchainDay], seen_ms: int, metric: Callable[[OnchainDay], float | None]
    ) -> tuple[Point, ...]:
        delay_h = self._rules.publish_delay_h
        return tuple(
            Point(day.day_ms, max(day.avail_ms(delay_h), seen_ms), value, None)
            for day in days
            if (value := metric(day)) is not None
        )

    def health(self) -> SourceHealth:
        return self._collector.health()

    async def aclose(self) -> None:
        await self._collector.aclose()


class CalendarPull:
    """一个官方日程来源。"""

    def __init__(
        self, source: CalendarSource, state: MacroState, fallback: Sequence[CalendarEntry],
        rules: CalendarRules, *, interval_s: int,
    ) -> None:  # fmt: skip
        self._source = source
        self._state = state
        self._fallback = tuple(fallback)
        self._rules = rules
        self._interval_ms = interval_s * _MS_PER_S

    async def run(self, now_ms: int) -> Pulled:
        """取一次、与兜底表对账、保存结果。"""
        feed = await self._source.fetch()
        compare_with_fallback(feed, self._fallback, feed.fetched_ms, self._rules)
        self._state.save_feed(feed, now_ms)
        return Pulled(1, now_ms + self._interval_ms)

    def health(self) -> SourceHealth:
        return self._source.health()

    async def aclose(self) -> None:
        await self._source.aclose()
