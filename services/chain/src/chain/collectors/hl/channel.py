"""一个 WS 频道的驱动：会话事件 → 订阅状态 + 业务数据，并维护该频道的健康快照。

一次迭代用一条连接。上层（`stream`）只关心三种信号：上线、数据、离线。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass, replace
from typing import Final

from chain.collectors.hl.parse_ws import (
    Ack,
    Data,
    Pong,
    Refused,
    Unknown,
    decode,
    subscribe_message,
)
from chain.collectors.hl.ws_session import WsClosed, WsMessage, WsOpened, WsSession, pump
from chain.collectors.hl.ws_transport import WsConfig, WsConnect
from common.clock import Clock
from common.logging import get_logger
from netkit import ResponseFormatError

__all__ = ["Channel", "ChannelStatus", "Offline", "Online", "Payload", "Signal"]

_log = get_logger(__name__)
_NOT_CONNECTED: Final = "尚未连接"
_BAD_STREAK_MAX: Final = 3
"""连续这么多条报文解析不了，就认为格式变了。"""
_MS_PER_S: Final = 1000


@dataclass(frozen=True, slots=True)
class Online:
    """订阅已生效。"""

    at_ms: int


@dataclass(frozen=True, slots=True)
class Offline:
    """连接断开，正在重连。"""

    at_ms: int


@dataclass(frozen=True, slots=True)
class Payload:
    """一条业务数据（还没解析）。"""

    body: object
    at_ms: int


Signal = Online | Offline | Payload


@dataclass(frozen=True, slots=True)
class ChannelStatus:
    """一个频道的健康快照；每次变化整体替换。

    Attributes:
        last_rx_ms: 最近一次收到任何报文（含心跳应答）的时刻。
        lag_ms: 最近一条带时刻的数据，从产生到收到的毫秒数。
        bad_streak: 连续解析失败的条数。
    """

    name: str
    online: bool = False
    last_rx_ms: int | None = None
    lag_ms: int | None = None
    bad_streak: int = 0
    error: str | None = _NOT_CONNECTED

    @property
    def problem(self) -> str | None:
        """不可用的原因；正常为 None。"""
        if self.online and self.bad_streak >= _BAD_STREAK_MAX:
            return f"连续 {self.bad_streak} 条报文无法解析"
        return self.error


class Channel:
    """一次订阅迭代；`signals()` 只能迭代一次。"""

    def __init__(
        self,
        *,
        name: str,
        subscriptions: Sequence[Mapping[str, str]],
        silence_s: float,
        url: str,
        connect: WsConnect,
        config: WsConfig,
        clock: Clock,
    ) -> None:
        """
        Args:
            silence_s: 上线后这么久没有业务数据就重连，哪怕心跳还有应答——订阅可能已经悄悄失效。
        """
        self.status = ChannelStatus(name)
        self._name = name
        self._expected = len(subscriptions)
        self._refused = 0
        self._silence_ms = int(silence_s * _MS_PER_S)
        self._data_ms = 0
        self._clock = clock
        self._tick_s = config.tick_s
        self._log = _log.bind(channel=name)
        self._session = WsSession(
            url=url,
            connect=connect,
            config=config,
            clock=clock,
            name=name,
            subscribe=[subscribe_message(item) for item in subscriptions],
        )

    async def aclose(self) -> None:
        """结束迭代；可重复调用。"""
        await self._session.aclose()

    def note_good(self, lag_ms: int | None = None) -> None:
        """上层解析成功一条数据。"""
        self.status = replace(
            self.status, bad_streak=0, lag_ms=self.status.lag_ms if lag_ms is None else lag_ms
        )

    def note_bad(self, error: str) -> None:
        """上层解析失败一条数据。只在这一串失败的开头告警，格式整体改变时不刷屏。"""
        streak = self.status.bad_streak + 1
        self.status = replace(self.status, bad_streak=streak)
        emit = self._log.warning if streak <= _BAD_STREAK_MAX else self._log.debug
        emit("hl_ws_message_invalid", error=error, streak=streak)

    async def signals(self) -> AsyncGenerator[Signal]:
        """无限信号流，直到 `aclose()` 或被取消。"""
        try:
            async with aclosing(pump(self._session, self._clock, tick_s=self._tick_s)) as events:
                async for event in events:
                    if isinstance(event, WsMessage):
                        async for signal in self._on_message(event):
                            yield signal
                    elif isinstance(event, WsClosed):
                        self._go_offline(f"重连中: {event.reason}")
                        yield Offline(event.at_ms)
                    elif isinstance(event, WsOpened):
                        self._refused, self._data_ms = 0, event.at_ms
                    else:
                        await self._check_silence(event.at_ms)
        finally:
            await self._session.aclose()
            self._go_offline(_NOT_CONNECTED)

    async def _on_message(self, event: WsMessage) -> AsyncGenerator[Signal]:
        self.status = replace(self.status, last_rx_ms=event.recv_ms)
        try:
            frame = decode(event.text)
        except ResponseFormatError as exc:
            self.note_bad(str(exc))
            return
        if isinstance(frame, Ack | Data) and not self.status.online:
            self._go_online()
            yield Online(event.recv_ms)
        if isinstance(frame, Data):
            self._data_ms = event.recv_ms
            yield Payload(frame.payload, event.recv_ms)
        elif isinstance(frame, Refused):
            await self._on_refused(frame.reason)
        elif isinstance(frame, Pong):
            await self._check_silence(event.recv_ms)
        elif isinstance(frame, Unknown):
            self._log.debug("hl_ws_message_ignored", what=frame.channel)

    async def _on_refused(self, reason: str) -> None:
        """部分地址被拒不影响其余（它们由轮询兜底）；全部被拒才重连。"""
        self._refused += 1
        self._log.warning(
            "hl_ws_subscription_refused",
            reason=reason,
            refused=self._refused,
            subscriptions=self._expected,
        )
        if self._refused >= self._expected:
            await self._session.fail(f"订阅被拒: {reason}")

    async def _check_silence(self, now_ms: int) -> None:
        silent_ms = now_ms - self._data_ms
        if self.status.online and silent_ms >= self._silence_ms:
            self._data_ms = now_ms  # 断开是异步的，别在它生效之前重复触发
            await self._session.fail(f"{silent_ms // _MS_PER_S} 秒没有业务数据")

    def _go_online(self) -> None:
        self._session.confirm()
        self.status = replace(self.status, online=True, error=None, bad_streak=0)
        self._log.info("hl_ws_online")

    def _go_offline(self, reason: str) -> None:
        self.status = replace(self.status, online=False, error=reason)
