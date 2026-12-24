"""P2 在事件循环一侧的管家：安排状态重建、换上重建好的状态、把新事件交给推送。

计算本身在工作线程里（`P2Pipeline.run` 由 `runtime.compute` 调用，`Bootstrap.restore` 由这里丢到
线程里）。这里保证两件事：重建再慢也不耽误主循环照常出 P1 的块；推送出任何问题（抛异常、卡住）
都不影响主循环。
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from common.logging import get_logger
from contract import SentinelEvent
from market.ports import Store
from market.runtime.p2.bootstrap import Bootstrap, Restored
from market.runtime.p2.pipeline import P2Pipeline
from market.runtime.p2.states import Meta
from market.runtime.tuning import MINUTE_MS, Tuning
from market.storage import StorageError

__all__ = ["P2Service", "Submit"]

_log = get_logger(__name__)

_DAY_MS = 86_400_000

Submit = Callable[[Sequence[SentinelEvent]], int]
"""`notify.dispatcher.Dispatcher.submit` 的形状：同步入队、立即返回入队条数。"""


def _never() -> bool:
    return False


@dataclass(slots=True)
class P2Service:
    """P2 的管家。只在事件循环线程里用。

    Attributes:
        pipeline: 线上的 P2（`compute` 每轮调它的 `run`）。
        bootstrap: 状态的准备器（有自己独占的 `Runner`）。
        submit: 把事件交给推送；None 表示没有配置任何渠道。
        monotonic: 单调时钟（秒）；测试可注入。
        hold: 返回 True 时先不启动第一次状态准备（常驻模式下接的是「启动后的第一遍回补还没
            跑完」）。停机太久之后重启，库里那段缺口要等回补来填；抢在它前面重建，状态里就永远
            缺了那一段——计算器只处理游标之后的 K 线。缺省从不按住（`once` 模式没有回补任务）。
    """

    pipeline: P2Pipeline
    bootstrap: Bootstrap
    store: Store
    tuning: Tuning
    submit: Submit | None = None
    monotonic: Callable[[], float] = time.monotonic
    hold: Callable[[], bool] = _never
    _held: bool = False
    _task: asyncio.Future[Restored | None] | None = None
    _retry_at_s: float = 0.0
    _grown: tuple[tuple[int, int], float] | None = None
    _audit_due_s: float = 0.0
    _extra_behind: int = 0
    _stop: threading.Event = field(default_factory=threading.Event)

    @property
    def dvol_days(self) -> float:
        """要保有多少天的 DVOL 日度历史（规则里的分位回看天数）。"""
        return self.bootstrap.runner.rules.wave.boosters.dvol_days

    @property
    def sentinel_retention_ms(self) -> int:
        """事件的保留期，毫秒（哨兵规则 `engine.retention_days`）。"""
        return round(self.bootstrap.runner.cfg.engine.retention_days * _DAY_MS)

    @property
    def dvol_stale_ms(self) -> int:
        """线上把多旧的 DVOL 点当作没有，毫秒。"""
        return self.pipeline.frames.params.dvol_stale_ms

    # ------------------------------------------------------------ 推送
    def notify(self, events: Sequence[SentinelEvent]) -> None:
        """把新事件交给推送。只入队、不等待；推送那边抛什么都只记日志。"""
        if not events or self.submit is None:
            return
        try:
            queued = self.submit(events)
        except Exception as exc:  # 推送出问题不许影响主循环
            _log.exception("notify_submit_failed", events=len(events), error=type(exc).__name__)
            return
        _log.info("notify_submitted", events=len(events), queued=queued)

    # ------------------------------------------------------------ 重建
    def _count(self, start_ms: int, end_ms: int) -> int:
        primary, symbol = self.bootstrap.runner.rules.primary, self.bootstrap.runner.symbol
        return self.store.count_bars_1m(primary.venue, primary.market, symbol, start_ms, end_ms)

    def _filled_behind(self, meta: Meta, last_ms: int) -> int:
        """游标之前比状态算出来时多了多少根主序列 1m 条（0 = 没有；评审 L-06）。

        每 `p2_history_audit_s` 秒点一次数：没变多就把基准推进到库里最新一根（之后那一段也纳入
        看管）；变多了保持基准不动，直到重建换上新的来历。读库失败只记日志，按没变多处理。
        """
        now_s = self.monotonic()
        if now_s < self._audit_due_s:
            return self._extra_behind
        self._audit_due_s = now_s + self.tuning.p2_history_audit_s
        try:
            if meta.audit_to_ms is None or meta.audit_bars is None:
                # 老的来历记录没有点数：以现在的库为准补记，之后才查得出变化
                bars = self._count(meta.history_from_ms, last_ms + MINUTE_MS)
                self.pipeline.note_audit(last_ms, bars)
                _log.info("p2_history_audit_started", audit_to_ms=last_ms, bars=bars)
                return 0
            counted = self._count(meta.history_from_ms, meta.audit_to_ms + MINUTE_MS)
            extra = counted - meta.audit_bars
            if extra <= 0 and last_ms > meta.audit_to_ms:
                tail = self._count(meta.audit_to_ms + MINUTE_MS, last_ms + MINUTE_MS)
                self.pipeline.note_audit(last_ms, counted + tail)
        except StorageError:
            _log.exception("p2_history_audit_failed")
            return self._extra_behind
        if extra > 0 and extra != self._extra_behind:
            _log.warning(
                "p2_history_filled_behind_cursor",
                extra_bars=extra,
                counted=counted,
                expected=meta.audit_bars,
                audit_to_ms=meta.audit_to_ms,
                history_from_ms=meta.history_from_ms,
            )
        self._extra_behind = max(extra, 0)
        return self._extra_behind

    def _history_grew(self) -> bool:
        """后台回补是否改动了状态已经走过的历史，并且已经停下来一阵（停稳了才值得从零重建）。

        两种改动：往前填了更早的历史（最早一根 1m 条前移超过 `p2_history_grow_min`），或在游标
        之前填进了当时缺的 K 线（那一段的条数变多）。
        """
        meta, primary = self.pipeline.meta, self.bootstrap.runner.rules.primary
        if meta is None:
            return False
        try:
            bounds = self.store.bar_1m_bounds(
                primary.venue, primary.market, self.bootstrap.runner.symbol
            )
        except StorageError:
            _log.exception("p2_history_bounds_failed")
            return False
        if bounds is None:
            self._grown = None
            return False
        grow_ms = self.tuning.p2_history_grow_min * MINUTE_MS
        earlier = bounds[0] < meta.history_from_ms - grow_ms
        extra = self._filled_behind(meta, bounds[1])
        if not earlier and extra == 0:
            self._grown = None
            return False
        seen, now_s = (bounds[0], extra), self.monotonic()
        if self._grown is None or self._grown[0] != seen:
            self._grown = (seen, now_s)
            _log.info(
                "p2_history_growing",
                first_ms=bounds[0],
                built_from_ms=meta.history_from_ms,
                extra_behind_cursor=extra,
            )
            return False
        return now_s - self._grown[1] >= self.tuning.p2_history_settle_s

    def _harvest(self) -> None:
        """收下已完成的重建；失败或还没有历史就过一阵再试。"""
        task, self._task = self._task, None
        if task is None:
            return
        error = None if task.cancelled() else task.exception()
        restored = None if task.cancelled() or error is not None else task.result()
        if restored is None:
            self._retry_at_s = self.monotonic() + self.tuning.p2_rebuild_retry_s
            if error is not None:
                _log.error(
                    "p2_restore_failed", error=type(error).__name__, detail=str(error),
                    retry_in_s=self.tuning.p2_rebuild_retry_s,
                )  # fmt: skip
            return
        self.pipeline.adopt(restored)
        self._grown, self._extra_behind, self._audit_due_s = None, 0, 0.0
        self.notify(restored.events)

    def _start(self, now_ms: int, *, fresh: bool) -> None:
        _log.info("p2_restore_scheduled", now_ms=now_ms, fresh=fresh)
        self._task = asyncio.ensure_future(
            asyncio.to_thread(
                self.bootstrap.restore, now_ms, fresh=fresh, should_stop=self._stop.is_set
            )
        )

    def _on_hold(self, now_ms: int) -> bool:
        """第一次状态准备是否还得等；开始等与等到头各记一条日志（中间每轮都问，不重复记）。"""
        held = self.hold()
        if held != self._held:
            self._held = held
            _log.info("p2_restore_held" if held else "p2_restore_released", now_ms=now_ms)
        return held

    async def prepare(self, now_ms: int, *, wait: bool = False) -> None:
        """每轮采集之后、计算之前调用：收下做完的重建，需要时启动新的重建。

        Args:
            now_ms: 本轮时刻。
            wait: True 时等这次重建做完再返回（`once` 模式：只跑一轮，等不到下一轮）。
        """
        if self._task is not None and self._task.done():
            self._harvest()
        if self._task is None:
            if not self.pipeline.ready:
                if self._on_hold(now_ms):
                    return
                if self.monotonic() >= self._retry_at_s:
                    self._start(now_ms, fresh=False)
            elif self._history_grew():
                self._start(now_ms, fresh=True)
        if wait and self._task is not None:
            await asyncio.wait([self._task])
            self._harvest()

    async def aclose(self) -> None:
        """停机：让线程里的重建尽快收手（状态还没写库，下次启动重来），不再等它的结果。"""
        self._stop.set()
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
