"""推送的运行时外壳：后台任务的看护、启动时的补发扫描、停机时的限时收尾，以及 `notify-test`
自检命令的入口。

调度器本身（过滤、重试、去重）在 `market.notify.dispatcher`，自检的实现在
`market.notify.selftest`；这里只保证推送出什么状况都不影响行情主循环。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Protocol

from common.clock import Clock
from common.logging import get_logger
from contract import SentinelEvent
from market.config import Settings
from market.domain_p2 import Delivery
from netkit.health import SourceHealth

if TYPE_CHECKING:
    from market.notify.selftest import NotifyTestReport

__all__ = ["DeliveryLog", "DispatcherLike", "NotifyRunner", "notify_test", "undelivered_events"]

_log = get_logger(__name__)


class DeliveryLog(Protocol):
    """补发扫描要读的那部分库。"""

    def sentinel_events(self, start_ms: int, end_ms: int) -> tuple[SentinelEvent, ...]: ...

    def deliveries_for(self, event_ids: Sequence[str]) -> tuple[Delivery, ...]: ...

    def backfilled_event_ids(self, event_ids: Sequence[str]) -> frozenset[str]: ...


def undelivered_events(
    store: DeliveryLog, channels: Sequence[str], *, now_ms: int, window_ms: int
) -> tuple[SentinelEvent, ...]:
    """近 `window_ms` 内落了库、却还有渠道没处理过的事件，时间升序（评审 S-05）。

    事件先落库、后入推送队列；停机落在两步之间、收尾超时、或渠道不通时事件没发完，库里就
    只有事件没有投递记录。重启后把它们重新入队——各渠道自己按投递记录去重，已处理过的
    渠道不会再发。补算 / 重建期产生的历史事件（`backfilled`）只落库不外推，不在此列。
    """
    if not channels:
        return ()
    events = store.sentinel_events(now_ms - window_ms, now_ms + 1)
    if not events:
        return ()
    ids = [event.id for event in events]
    historical = store.backfilled_event_ids(ids)
    handled: dict[str, set[str]] = {}
    for delivery in store.deliveries_for(ids):
        handled.setdefault(delivery.event_id, set()).add(delivery.channel)
    wanted = set(channels)
    left = tuple(
        event
        for event in events
        if event.id not in historical and not wanted <= handled.get(event.id, set())
    )
    _log.info(
        "notify_undelivered_scanned",
        window_ms=window_ms,
        events=len(events),
        historical=len(historical),
        undelivered=len(left),
        event_ids=[event.id for event in left],
    )
    return left


class DispatcherLike(Protocol):
    """`notify.dispatcher.Dispatcher` 在运行时用到的那部分。"""

    def submit(self, events: Sequence[SentinelEvent]) -> int: ...

    async def run(self) -> None: ...

    async def aclose(self) -> None: ...

    def health(self) -> tuple[SourceHealth, ...]: ...


class NotifyRunner:
    """推送后台任务的看护：`run()` 意外结束或抛异常就隔一会儿重启；停机时限时收尾。

    `recover` 在开始服务前调用一次（在线程里，同步读库）：返回上次运行落了库却没发完的事件，
    重新入队。它出什么错都只记日志。
    """

    def __init__(
        self,
        dispatcher: DispatcherLike,
        *,
        restart_s: float,
        close_s: float,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        recover: Callable[[], Sequence[SentinelEvent]] | None = None,
    ) -> None:
        self._dispatcher = dispatcher
        self._restart_s = restart_s
        self._close_s = close_s
        self._sleep = sleep
        self._recover = recover

    def submit(self, events: Sequence[SentinelEvent]) -> int:
        """入队（同步、立即返回）。"""
        return self._dispatcher.submit(events)

    def health(self) -> tuple[SourceHealth, ...]:
        """推送不通的渠道的健康条目（并入数据健康，页面上看得到）。取不到只记日志、按没有算。"""
        try:
            return self._dispatcher.health()
        except Exception as exc:  # 主循环每轮都会调这里：绝不往外抛
            _log.exception("notify_health_failed", error=type(exc).__name__)
            return ()

    async def _resubmit(self) -> None:
        """把上次运行没发完的事件重新入队；只做一次。"""
        recover, self._recover = self._recover, None
        if recover is None:
            return
        try:
            events = await asyncio.to_thread(recover)
            queued = self._dispatcher.submit(events) if events else 0
        except Exception as exc:  # 补发扫描出问题不许挡住正常的推送
            _log.exception("notify_recover_failed", error=type(exc).__name__)
            return
        _log.info("notify_recovered", undelivered=len(events), queued=queued)

    async def run(self) -> None:
        """常驻，直到被取消。"""
        await self._resubmit()
        while True:
            try:
                await self._dispatcher.run()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # 推送循环崩了只重启它自己
                _log.exception("notify_run_crashed", error=type(exc).__name__)
            else:
                _log.warning("notify_run_exited")
            await self._sleep(self._restart_s)

    async def aclose(self) -> None:
        """让调度器把队列里剩下的尽力发完并关闭渠道；超时或出错只记日志。"""
        try:
            await asyncio.wait_for(self._dispatcher.aclose(), self._close_s)
        except TimeoutError:
            _log.warning("notify_close_timeout", close_s=self._close_s)
        except Exception as exc:
            _log.exception("notify_close_failed", error=type(exc).__name__)


async def notify_test(settings: Settings, channel: str, clock: Clock) -> NotifyTestReport:
    """向指定渠道发一条自检消息（绕过队列、过滤与去重，不碰数据库），返回结果。

    渠道没配置、发送失败都体现在返回值里（`ok=False` 与一句说明），不抛网络异常。
    延迟导入推送模块：别的命令不必加载各渠道的实现。

    Raises:
        market.rules.RulesError: 哨兵规则文件读不到或内容有误。
    """
    from market.notify.selftest import run_notify_test

    report = await run_notify_test(settings, channel, now_ms=clock.now_ms())
    _log.info("notify_test_done", channel=channel, ok=report.ok, detail=report.detail)
    return report
