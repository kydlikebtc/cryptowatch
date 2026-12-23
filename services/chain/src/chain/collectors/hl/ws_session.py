"""WS 会话：建连、订阅、应用层心跳、空闲超时、指数退避重连。

会话不理解业务报文，只产出事件；`pump()` 把事件接到队列上并定时补 `WsTick`，让消费方在建连阻塞、
退避等待期间也能按时醒来。网络异常全部转成 `WsClosed` 后重连，不向外抛。
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from typing import Final

from chain.collectors.hl.parse_ws import PING
from chain.collectors.hl.ws_transport import (
    WsConfig,
    WsConnect,
    WsConnection,
    WsTransportError,
    backoff_delay,
)
from common.clock import Clock
from common.logging import get_logger

__all__ = ["WsClosed", "WsEvent", "WsMessage", "WsOpened", "WsSession", "WsTick", "pump"]

_log = get_logger(__name__)
_QUEUE_SIZE: Final = 10_000


@dataclass(frozen=True, slots=True)
class WsOpened:
    """连接已建立且订阅请求已发出（是否成功看后续报文）。"""

    at_ms: int


@dataclass(frozen=True, slots=True)
class WsMessage:
    """一条文本报文。"""

    text: str
    recv_ms: int


@dataclass(frozen=True, slots=True)
class WsClosed:
    """连接断开或建连失败。"""

    reason: str
    at_ms: int


@dataclass(frozen=True, slots=True)
class WsTick:
    """定时唤醒（没有新事件）。"""

    at_ms: int


WsEvent = WsOpened | WsMessage | WsClosed | WsTick


class _DroppedError(Exception):
    """当前连接要丢弃并重连。"""


class WsSession:
    """一个 URL 上的长连接：`events()` 无限产出事件，直到 `aclose()`。"""

    def __init__(
        self,
        *,
        url: str,
        connect: WsConnect,
        config: WsConfig,
        clock: Clock,
        name: str,
        subscribe: Sequence[str],
        rng: Callable[[], float] = random.random,
    ) -> None:
        self._url = url
        self._connect = connect
        self._cfg = config
        self._clock = clock
        self._subscribe = tuple(subscribe)
        self._rng = rng
        self._closed = asyncio.Event()
        self._conn: WsConnection | None = None
        self._attempt = 0
        self._confirmed = False
        self._fail_reason: str | None = None
        self._log = _log.bind(channel=name)

    def confirm(self) -> None:
        """上层确认这条连接可用（订阅成功或收到数据）。

        退避并不立刻归零：要等它确实稳定存活过 `reconnect_max_s` 才归零，否则「连上即断」会以最小
        间隔无限重连，撞上每分钟新建 30 条连接的上限。
        """
        self._confirmed = True

    async def fail(self, reason: str) -> None:
        """上层判定这条连接不可用：断开并按退避重连。"""
        self._fail_reason = reason
        if self._conn is not None:
            await self._conn.close()

    async def aclose(self) -> None:
        """结束会话；可重复调用。"""
        self._closed.set()
        if self._conn is not None:
            await self._conn.close()

    async def events(self) -> AsyncGenerator[WsEvent]:
        """无限事件流。"""
        loop = asyncio.get_running_loop()
        while not self._closed.is_set():
            self._confirmed, self._fail_reason = False, None
            try:
                conn = await self._open()
            except (WsTransportError, TimeoutError, OSError) as exc:
                reason = f"连接失败: {str(exc) or type(exc).__name__}"
            else:
                opened_s = loop.time()
                try:
                    yield WsOpened(self._clock.now_ms())
                    async for text in self._receive(conn):
                        yield WsMessage(text, self._clock.now_ms())
                    reason = "连接已关闭"  # pragma: no cover  # _receive 只会以异常结束
                except _DroppedError as exc:
                    reason = str(exc)
                finally:
                    self._conn = None
                    if self._confirmed and loop.time() - opened_s >= self._cfg.reconnect_max_s:
                        self._attempt = 0
                    await conn.close()
            if self._closed.is_set():
                break
            yield WsClosed(reason, self._clock.now_ms())
            await self._backoff(reason)
        self._log.info("hl_ws_session_closed")

    async def _open(self) -> WsConnection:
        conn = await asyncio.wait_for(self._connect(self._url), self._cfg.open_timeout_s)
        self._conn = conn
        try:
            for text in self._subscribe:
                await conn.send(text)
        except WsTransportError:
            self._conn = None
            await conn.close()
            raise
        self._log.info("hl_ws_connected", attempt=self._attempt, subscriptions=len(self._subscribe))
        return conn

    async def _receive(self, conn: WsConnection) -> AsyncIterator[str]:
        """收报文，直到连接该丢弃：断开、空闲超时、心跳发不出去或上层 `fail()`。"""
        loop = asyncio.get_running_loop()
        last_rx = loop.time()
        next_beat = last_rx + self._cfg.heartbeat_s
        while True:
            now = loop.time()
            idle_left = last_rx + self._cfg.idle_timeout_s - now
            if idle_left <= 0:
                raise _DroppedError(f"超过 {self._cfg.idle_timeout_s:g} 秒未收到报文")
            try:
                if now >= next_beat:
                    await conn.send(PING)
                    next_beat = now + self._cfg.heartbeat_s
                    continue
                text = await asyncio.wait_for(conn.recv(), min(idle_left, next_beat - now))
            except TimeoutError:
                continue
            except WsTransportError as exc:
                raise _DroppedError(self._fail_reason or str(exc)) from exc
            last_rx = loop.time()
            yield text

    async def _backoff(self, reason: str) -> None:
        delay = backoff_delay(self._attempt, self._cfg, rand=self._rng())
        self._log.warning(
            "hl_ws_reconnect_scheduled",
            reason=reason,
            attempt=self._attempt,
            delay_s=round(delay, 3),
        )
        self._attempt += 1
        try:
            await asyncio.wait_for(self._closed.wait(), delay)
        except TimeoutError:
            return


async def pump(session: WsSession, clock: Clock, *, tick_s: float) -> AsyncGenerator[WsEvent]:
    """把会话事件经队列转给消费方；`tick_s` 内没有事件就产出 `WsTick`。

    会话关闭后迭代结束；消费方提前退出时后台任务被取消。会话内部的程序错误照常抛出。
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
        task.result()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
