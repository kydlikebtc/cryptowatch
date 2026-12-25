"""推送的运行时外壳：看护后台任务、启动时补发上次没发完的、停机时限时收尾。

过滤、重试、去重都在 `sentinelkit.notify`；这里只保证推送出什么状况都不影响主循环。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from typing import Protocol

from chain.domain import SourceHealth
from chain.ports import OpsStore
from chain.runtime.scheduler import Sleep, keep_running
from chain.sentinel import is_late
from common.logging import get_logger
from contract import SentinelEvent

__all__ = ["DispatcherLike", "NotifyRunner", "undelivered_events"]

_log = get_logger(__name__)


class DispatcherLike(Protocol):
    """`sentinelkit.notify.dispatcher.Dispatcher` 在运行时用到的那部分。"""

    def submit(self, events: Sequence[SentinelEvent]) -> int: ...

    async def run(self) -> None: ...

    async def aclose(self) -> None: ...

    def health(self) -> tuple[SourceHealth, ...]: ...


def undelivered_events(
    store: OpsStore, channels: Sequence[str], *, now_ms: int, window_ms: int
) -> tuple[SentinelEvent, ...]:
    """近 `window_ms` 内落了库、却还有渠道没处理过的事件，时间升序（同步，在线程里调用）。

    事件先落库、后入推送队列；停机落在两步之间，库里就只有事件、没有投递记录。冷启动时只落库不外推
    的那些，落库时已经给每个渠道记了 `skipped`，不会在这里被找回来。

    迟到的事件本来就不外推：停机恰好落在它落库之后、记 `skipped` 之前的，靠去重键上的标记认出来。
    """
    events = store.sentinel_events(now_ms - window_ms, now_ms + 1) if channels else ()
    if not events:
        return ()
    handled: dict[str, set[str]] = {}
    for delivery in store.deliveries_for([event.id for event in events]):
        handled.setdefault(delivery.event_id, set()).add(delivery.channel)
    wanted = set(channels)
    left = [event for event in events if not wanted <= handled.get(event.id, set())]
    late = [event.id for event in left if is_late(event.dedup_key)]
    if late:
        _log.info("notify_recover_late_skipped", now_ms=now_ms, window_ms=window_ms, event_ids=late)
    return tuple(event for event in left if event.id not in late)


class NotifyRunner:
    """`run()` 常驻并自动重启；`submit` 同步入队、立即返回。

    Args:
        recover: 开始服务前在线程里调一次，返回上次没发完的事件；各渠道自己按投递记录去重。
    """

    def __init__(
        self,
        dispatcher: DispatcherLike,
        *,
        restart_s: float,
        close_s: float,
        recover: Callable[[], Sequence[SentinelEvent]],
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._dispatcher = dispatcher
        self._restart_s = restart_s
        self._close_s = close_s
        self._recover = recover
        self._sleep = sleep

    def submit(self, events: Sequence[SentinelEvent]) -> int:
        """入队，返回实际入队的条数；出错只记日志。"""
        try:
            return self._dispatcher.submit(events)
        except Exception as exc:
            _log.exception("notify_submit_failed", error=type(exc).__name__, events=len(events))
            return 0

    def health(self) -> tuple[SourceHealth, ...]:
        """推送不通的渠道各一条；取不到只记日志、按没有算。"""
        try:
            return self._dispatcher.health()
        except Exception as exc:
            _log.exception("notify_health_failed", error=type(exc).__name__)
            return ()

    async def run(self) -> None:
        """常驻，直到被取消。"""
        await self._resubmit()
        await keep_running(
            "notify", self._dispatcher.run, restart_s=self._restart_s, sleep=self._sleep
        )

    async def _resubmit(self) -> None:
        try:
            events = await asyncio.to_thread(self._recover)
        except Exception as exc:  # 补发扫描出问题不许挡住正常的推送
            _log.exception("notify_recover_failed", error=type(exc).__name__)
            return
        queued = self.submit(events) if events else 0
        _log.info("notify_recovered", undelivered=len(events), queued=queued)

    async def aclose(self) -> None:
        """把队列里剩下的尽力发完并关闭渠道；超时或出错只记日志。"""
        try:
            await asyncio.wait_for(self._dispatcher.aclose(), self._close_s)
        except TimeoutError:
            _log.warning("notify_close_timeout", close_s=self._close_s)
        except Exception as exc:
            _log.exception("notify_close_failed", error=type(exc).__name__)
