"""WS 会话：建连、订阅、应用层心跳、空闲超时、指数退避重连与优雅关闭。

会话不理解业务报文，只产出事件流（`WsOpened` / `WsMessage` / `WsClosed`），上层据此维护在线状态
与缺口标记。`pump()` 把事件流接到一个队列上，并在没有事件时定时补 `WsTick`，
让消费方即使在断线退避、建连阻塞期间也能按时醒来。
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from market.collectors.cex.transport_ws import (
    WsConfig,
    WsConnect,
    WsConnection,
    WsTransportError,
    backoff_delay,
)
from netkit import CollectorError

__all__ = [
    "WsClosed",
    "WsEvent",
    "WsMessage",
    "WsOpened",
    "WsSession",
    "WsTick",
    "event_ms",
    "pump",
]

_log = get_logger(__name__)
_QUEUE_SIZE: Final = 10_000


@dataclass(frozen=True, slots=True)
class WsOpened:
    """连接已建立且订阅请求已发出（订阅是否成功要看后续报文）。"""

    at_ms: int


@dataclass(frozen=True, slots=True)
class WsMessage:
    """收到一条文本报文。"""

    text: str
    recv_ms: int


@dataclass(frozen=True, slots=True)
class WsClosed:
    """连接断开或建连失败；`last_rx_ms` 是这条连接上最后一次收到报文的时刻（没收到过为 None）。"""

    reason: str
    last_rx_ms: int | None
    at_ms: int


@dataclass(frozen=True, slots=True)
class WsTick:
    """定时唤醒（没有新事件）。"""

    at_ms: int


WsEvent = WsOpened | WsMessage | WsClosed | WsTick


def event_ms(event: WsEvent) -> int:
    """事件发生的时刻（墙上时钟）。"""
    return event.recv_ms if isinstance(event, WsMessage) else event.at_ms


Prepare = Callable[[], Awaitable[None]]


class _DroppedError(Exception):
    """当前连接需要丢弃并重连。"""


class WsSession:
    """一个 URL 上的长连接会话：`events()` 无限产出事件，直到 `aclose()`。"""

    def __init__(
        self,
        *,
        url: str,
        connect: WsConnect,
        config: WsConfig,
        clock: Clock,
        source: str,
        subscribe: Sequence[str] = (),
        heartbeat: str | None = None,
        prepare: Prepare | None = None,
        rng: Callable[[], float] = random.random,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """
        Args:
            subscribe: 建连后依次发送的订阅报文。
            heartbeat: 应用层心跳文本；None 表示该场所不需要（只靠空闲超时判活）。
            prepare: 每次建连前调用（如拉取合约面值）；抛 `CollectorError` 视同建连失败，
                退避后重试。
            rng: 退避抖动的随机源。
            monotonic: 单调时钟（秒），量连接存活时长用。
        """
        self._url = url
        self._connect = connect
        self._cfg = config
        self._clock = clock
        self._subscribe = tuple(subscribe)
        self._heartbeat = heartbeat
        self._prepare = prepare
        self._rng = rng
        self._monotonic = monotonic
        self._confirmed = False
        self._closed = asyncio.Event()
        self._conn: WsConnection | None = None
        self._attempt = 0
        self._last_rx_ms: int | None = None
        self._fail_reason: str | None = None
        self._log = _log.bind(source=source)

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def confirm(self) -> None:
        """上层确认当前连接可用（订阅成功 / 收到数据）。

        退避并不立刻归零：要等这条连接断开时确实稳定存活过 `reconnect_max_s` 才归零。否则
        「每次都能建连并收到首包、随即被对端或代理掐断」会以最小间隔无限重连，撞上交易所的
        建连频率上限。
        """
        self._confirmed = True

    def _settle_backoff(self, opened_s: float) -> None:
        """一条连接结束时：确认过且存活够久，下次重连的退避才从头算。"""
        lifetime_s = self._monotonic() - opened_s
        if self._confirmed and lifetime_s >= self._cfg.reconnect_max_s:
            self._attempt = 0

    async def fail(self, reason: str) -> None:
        """上层判定当前连接不可用（订阅被拒、服务端通知即将断开）：断开并按退避重连。"""
        self._fail_reason = reason
        if self._conn is not None:
            await self._conn.close()

    async def aclose(self) -> None:
        """优雅关闭：`events()` 随即结束；可重复调用。"""
        self._closed.set()
        if self._conn is not None:
            await self._conn.close()

    async def events(self) -> AsyncGenerator[WsEvent]:
        """无限事件流；网络异常全部转成 `WsClosed` 后退避重连，不向外抛。"""
        while not self._closed.is_set():
            self._last_rx_ms = None
            self._fail_reason = None
            self._confirmed = False
            reason = "连接已关闭"
            try:
                conn = await self._open()
            except (CollectorError, TimeoutError, OSError) as exc:
                reason = f"连接失败: {exc}"
            else:
                opened_s = self._monotonic()
                yield WsOpened(self._clock.now_ms())
                try:
                    async for text in self._receive(conn):
                        yield WsMessage(text, self._clock.now_ms())
                except _DroppedError as exc:
                    reason = str(exc)
                finally:
                    self._conn = None
                    self._settle_backoff(opened_s)
                    await conn.close()
            if self._closed.is_set():
                break
            yield WsClosed(reason, self._last_rx_ms, self._clock.now_ms())
            await self._backoff(reason)
        self._log.info("ws_session_closed")

    # ------------------------------------------------------------ 内部
    async def _open(self) -> WsConnection:
        if self._prepare is not None:
            await self._prepare()
        conn = await asyncio.wait_for(self._connect(self._url), self._cfg.open_timeout_s)
        self._conn = conn
        try:
            for text in self._subscribe:
                await conn.send(text)
        except WsTransportError:
            self._conn = None
            await conn.close()
            raise
        self._log.info("ws_connected", attempt=self._attempt, subscriptions=len(self._subscribe))
        return conn

    async def _receive(self, conn: WsConnection) -> AsyncIterator[str]:
        """收报文直到连接该丢弃：断开、空闲超时、心跳发不出去或上层 `fail()`。"""
        loop = asyncio.get_running_loop()
        last_rx = loop.time()
        beat_s = self._cfg.heartbeat_interval_s if self._heartbeat is not None else None
        next_beat = last_rx + beat_s if beat_s is not None else float("inf")
        while True:
            now = loop.time()
            idle_left = last_rx + self._cfg.idle_timeout_s - now
            if idle_left <= 0:
                raise _DroppedError(f"超过 {self._cfg.idle_timeout_s:g} 秒未收到报文")
            try:
                if now >= next_beat and self._heartbeat is not None and beat_s is not None:
                    await conn.send(self._heartbeat)
                    next_beat = now + beat_s
                    continue
                text = await asyncio.wait_for(conn.recv(), min(idle_left, next_beat - now))
            except TimeoutError:
                continue
            except WsTransportError as exc:
                raise _DroppedError(self._fail_reason or str(exc)) from exc
            last_rx = loop.time()
            self._last_rx_ms = self._clock.now_ms()
            yield text

    async def _backoff(self, reason: str) -> None:
        delay = backoff_delay(self._attempt, self._cfg, rand=self._rng())
        self._log.warning(
            "ws_reconnect_scheduled", reason=reason, attempt=self._attempt, delay_s=round(delay, 3)
        )
        self._attempt += 1
        try:
            await asyncio.wait_for(self._closed.wait(), delay)
        except TimeoutError:
            return


async def pump(session: WsSession, clock: Clock, *, tick_s: float) -> AsyncGenerator[WsEvent]:
    """把会话事件经队列转给消费方；`tick_s` 内没有事件就产出一个 `WsTick`。

    会话在后台任务里运行，所以建连阻塞、退避等待都不会让消费方停摆。
    会话关闭（`aclose()`）后迭代结束；消费方提前退出时后台任务被取消。
    """
    queue: asyncio.Queue[WsEvent] = asyncio.Queue(maxsize=_QUEUE_SIZE)

    async def _run() -> None:
        async for event in session.events():
            await queue.put(event)

    task = asyncio.create_task(_run())
    try:
        while not (task.done() and queue.empty()):
            try:
                yield await asyncio.wait_for(queue.get(), tick_s)
            except TimeoutError:
                yield WsTick(clock.now_ms())
        task.result()  # 会话内部的非网络异常（程序错误）照常抛出，不吞掉
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
