"""P2 在事件循环一侧的管家：安排状态重建与断档之后的补算、换上做好的状态、把新事件交给推送。

计算本身在工作线程里（`P2Pipeline.run` 由 `runtime.compute` 调用，`Bootstrap.restore` 由这里丢到
线程里）。这里保证两件事：重建与补算再慢也不耽误主循环照常出块；推送出任何问题（抛异常、卡住）
都不影响主循环。
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from common.clock import SystemClock
from common.logging import get_logger
from contract import SentinelEvent
from market.domain import Venue
from market.ports import Store
from market.runtime.p2.bootstrap import Bootstrap, Restored
from market.runtime.p2.events import already_told, mark_backfilled
from market.runtime.p2.history_watch import HistoryWatch
from market.runtime.p2.late_oi import LateOi
from market.runtime.p2.ledger import LedgerWatch
from market.runtime.p2.pipeline import P2Pipeline
from market.runtime.p2.states import load_meta
from market.runtime.tuning import MINUTE_MS, Tuning
from market.storage import StorageError

__all__ = ["P2Service", "Submit"]

_log = get_logger(__name__)

_S_MS = 1000
_DAY_MS = 86_400_000

Submit = Callable[[Sequence[SentinelEvent]], int]
"""`notify.dispatcher.Dispatcher.submit` 的形状：同步入队、立即返回入队条数。"""


def _never() -> bool:
    return False


def _nothing() -> None:
    return None


@dataclass(slots=True)
class P2Service:
    """P2 的管家。只在事件循环线程里用。

    Attributes:
        pipeline: 线上的 P2（`compute` 每轮调它的 `run`）。
        bootstrap: 状态的准备器（有自己独占的 `Runner`）。
        submit: 把事件交给推送；None 表示没有配置任何渠道。
        monotonic: 单调时钟（秒）；测试可注入。
        hold: 返回 True 时先不启动状态准备（常驻模式下接的是「启动后的第一遍回补、或 `refill`
            要求的那一遍还没跑完」）。停机太久之后重启，库里那段缺口要等回补来填；抢在它前面
            重建，状态里就永远缺了那一段——计算器只处理游标之后的 K 线。缺省从不按住（`once`
            模式没有回补任务）。
        refill: 断档（主机休眠、断网）之后、补算之前调用一次：要求立刻再回补一遍，不等它跑完。
        cycle_s: 主周期，秒；配得长时相邻两轮本来就隔得久，不能当成断档。
        wall_ms: 墙上时钟；推送之前用它看事件是不是已经成了旧闻。
    """

    pipeline: P2Pipeline
    bootstrap: Bootstrap
    store: Store
    tuning: Tuning
    submit: Submit | None = None
    monotonic: Callable[[], float] = time.monotonic
    hold: Callable[[], bool] = _never
    refill: Callable[[], None] = _nothing
    cycle_s: float = 0.0
    wall_ms: Callable[[], int] = SystemClock().now_ms
    _held: bool = False
    _task: asyncio.Future[Restored | None] | None = None
    _retry_at_ms: int = 0
    _aim: tuple[int, bool] = (0, False)
    _stop: threading.Event = field(default_factory=threading.Event)
    _history: HistoryWatch = field(init=False)
    _ledger: LedgerWatch = field(init=False)
    _late_oi: LateOi = field(init=False)

    def __post_init__(self) -> None:
        runner = self.bootstrap.runner
        self._history = HistoryWatch(self.pipeline, self.store, self.tuning, self.monotonic)
        self._ledger = LedgerWatch(self.pipeline, self.store, self.tuning, self.cycle_s)
        self._late_oi = LateOi(self.store, runner.rules, runner.symbol)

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
    def _news(self, events: Sequence[SentinelEvent]) -> tuple[SentinelEvent, ...]:
        """补算交回的事件里去掉不该再推的，它们留在页面的事件流里、按历史事件标记。

        两种：已经成了旧闻的（算完到推送之间主机又睡了一觉，「刚发生」醒来就是几小时前的事）；
        线上那一轮已经推过的（见 `events.already_told`）。
        """
        since_ms = self.wall_ms() - self.tuning.p2_catchup_gap_min * MINUTE_MS
        try:
            stale = [e.id for e in events if e.ts_ms < since_ms or already_told(self.store, e)]
            mark_backfilled(self.store, stale)
        except StorageError:
            _log.exception("notify_mark_failed", events=len(events))
            stale = [event.id for event in events if event.ts_ms < since_ms]
        if stale:
            _log.warning("notify_skipped_old", events=stale, since_ms=since_ms)
        return tuple(event for event in events if event.id not in stale)

    def notify(self, events: Sequence[SentinelEvent], *, walked: bool = False) -> None:
        """把新事件交给推送。只入队、不等待；推送那边抛什么都只记日志。

        Args:
            events: 新事件。
            walked: 是补算交回的，先滤掉旧闻与已经推过的。线上那一轮认出的从不滤：算到一半睡过去、
                醒来才算完也得推，它已经落库，以后各轮都不会再认一次。
        """
        news = self._news(events) if walked and events else tuple(events)
        if not news or self.submit is None:
            return
        try:
            queued = self.submit(news)
        except Exception as exc:  # 推送出问题不许影响主循环
            _log.exception("notify_submit_failed", events=len(news), error=type(exc).__name__)
            return
        _log.info("notify_submitted", events=len(news), queued=queued)

    # ------------------------------------------------------------ 重建与补算
    def _stepped_ms(self) -> int:
        """库里的、或正在做的那份状态最远走到了哪一刻；没有状态为 0。"""
        aimed_ms = 0 if self._task is None else self._aim[0]
        meta = self.pipeline.meta
        if meta is None:
            try:
                meta = load_meta(self.store, self.bootstrap.runner.rules.rule_version)
            except StorageError:
                _log.exception("p2_meta_read_failed")
        return max(aimed_ms, 0 if meta is None else meta.stepped_ms)

    def note_oi(self, venue: Venue, filled: Sequence[int]) -> None:
        """回补刚写进这些时刻的未平仓量；状态已经走过用得到它们的 4H 收盘，就安排从零重建。

        记号立刻落库：等到下一轮的话，这中间重启就丢了，而下次回补不会再说「刚写进」。
        """
        self._late_oi.note(venue, filled, self._stepped_ms())
        self._late_oi.remember(self.pipeline)

    def _harvest(self, now_ms: int) -> None:
        """收下已完成的重建；失败或还没有历史就过一阵再试。"""
        task, self._task = self._task, None
        if task is None:
            return
        error = None if task.cancelled() else task.exception()
        restored = None if task.cancelled() or error is not None else task.result()
        if restored is None:
            self._retry_at_ms = now_ms + round(self.tuning.p2_rebuild_retry_s * _S_MS)
            self._late_oi.owed = self._late_oi.owed or self._aim[1]
            if error is not None:
                _log.error(
                    "p2_restore_failed", error=type(error).__name__, detail=str(error),
                    retry_in_s=self.tuning.p2_rebuild_retry_s,
                )  # fmt: skip
            return
        self.pipeline.adopt(restored)
        self._history.reset()
        self._late_oi.owed = self._late_oi.owed or restored.meta.oi_late
        self.notify(restored.events, walked=True)

    def _start(self, to_ms: int, *, fresh: bool) -> None:
        self._aim = (to_ms, fresh)
        if fresh:  # 这次重建会用上已经补到的持仓量；做的过程中又补到的，做完再来一次
            self._late_oi.owed = False
        _log.info("p2_restore_scheduled", to_ms=to_ms, fresh=fresh)
        self._task = asyncio.ensure_future(
            asyncio.to_thread(
                self.bootstrap.restore, to_ms, fresh=fresh, should_stop=self._stop.is_set
            )
        )

    def _on_hold(self, now_ms: int) -> bool:
        """第一次状态准备是否还得等；开始等与等到头各记一条日志（中间每轮都问，不重复记）。"""
        held = self.hold()
        if held != self._held:
            self._held = held
            _log.info("p2_restore_held" if held else "p2_restore_released", now_ms=now_ms)
        return held

    def _retry_due(self, now_ms: int) -> bool:
        """上次失败后的停顿过了没有。

        按墙上时钟：单调时钟睡着时不走，合盖一夜等不到头。剩下的比整个停顿还长，说明钟被往回拨过，
        也算到点。
        """
        left_ms = self._retry_at_ms - now_ms
        return left_ms <= 0 or left_ms > round(self.tuning.p2_rebuild_retry_s * _S_MS)

    def _advance(self, now_ms: int) -> None:
        """没有重建在做时，看这一轮要不要做：还没有状态、断档之后要补算、或历史变了。"""
        due = self._retry_due(now_ms)
        if not self.pipeline.ready:
            if not self._on_hold(now_ms) and due:
                self._start(self._ledger.first_target(now_ms, self._stepped_ms()), fresh=False)
        elif not due:
            return
        elif self.pipeline.frozen:
            to_ms = self._ledger.target(now_ms, hold=self.hold, refill=self.refill)
            if to_ms is not None:
                self._start(to_ms, fresh=False)
        elif self._late_oi.owed or self._history.grew():
            self._start(now_ms, fresh=True)

    async def prepare(self, now_ms: int, *, wait: bool = False) -> None:
        """每轮采集之后、计算之前调用：收下做完的重建，需要时启动新的重建。

        Args:
            now_ms: 本轮时刻。
            wait: True 时等这次重建做完再返回（`once` 模式：只跑一轮，等不到下一轮）。
        """
        if self._task is not None and self._task.done():
            self._harvest(now_ms)
        self._ledger.observe(now_ms)
        self._late_oi.remember(self.pipeline)
        if self._task is None:
            self._advance(now_ms)
        if wait and self._task is not None:
            await asyncio.wait([self._task])
            self._harvest(now_ms)

    async def aclose(self) -> None:
        """停机：让线程里的重建尽快收手（状态还没写库，下次启动重来），不再等它的结果。"""
        self._stop.set()
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
