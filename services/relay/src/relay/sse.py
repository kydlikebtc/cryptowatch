"""SSE 事件流：`event: block`（块更新通知）、`event: price`（实时价）与周期性的 `event: ping`。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict

from common.clock import Clock
from common.logging import get_logger
from contract import PriceTick
from relay.broadcast import BlockEvent, Broadcaster, TooManySubscribersError

_log = get_logger(__name__)

CONNECTED_COMMENT = b": connected\n\n"


def format_event(event: str, data: Mapping[str, object]) -> bytes:
    """编码一条 SSE 事件（data 是紧凑 JSON，单行）。"""
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {body}\n\n".encode()


def _encode(event: BlockEvent | PriceTick) -> bytes:
    if isinstance(event, PriceTick):
        return format_event("price", event.model_dump(mode="json"))
    return format_event("block", asdict(event))


class _Idle:
    """哨兵：这一拍没有取到事件（到了复查时刻）。"""


_IDLE = _Idle()


def _no_prices() -> Sequence[PriceTick]:
    return ()


async def event_stream(
    broadcaster: Broadcaster,
    *,
    initial: Callable[[], Sequence[BlockEvent]],
    ping_s: float,
    clock: Clock,
    still_valid: Callable[[], Awaitable[bool]],
    key: str | None = None,
    initial_prices: Callable[[], Sequence[PriceTick]] = _no_prices,
    monotonic: Callable[[], float] = time.monotonic,
) -> AsyncIterator[bytes]:
    """一个客户端的事件流。

    先订阅、再发当前全部块与各标的的最新价（`initial` / `initial_prices` 在订阅之后求值，
    所以不会漏掉两者之间的更新），之后转发广播；**不论期间有没有事件**，每 `ping_s` 秒
    （按单调时钟 `monotonic` 计）复查一次会话是否仍然有效并发一次 ping——实时价每秒一条，
    不能指望「空闲超时」来触发复查。会话失效即关流，不再转发排队中的事件。
    无论客户端断开、会话失效还是被广播器关闭，`finally` 都会退订。
    """
    try:
        sub = broadcaster.subscribe(key)
    except TooManySubscribersError:  # 含按归属的上限；路由层已预检，这里只兜并发竞态
        return
    try:
        yield CONNECTED_COMMENT
        for event in initial():
            yield _encode(event)
        for tick in initial_prices():
            yield _encode(tick)
        next_check_s = monotonic() + ping_s
        while True:
            item: BlockEvent | PriceTick | _Idle | None = _IDLE
            wait_s = next_check_s - monotonic()
            if wait_s > 0:
                try:
                    item = await asyncio.wait_for(sub.get(), timeout=wait_s)
                except TimeoutError:
                    item = _IDLE
            if item is None:
                _log.info("sse_closed_slow_consumer", subscriber_id=sub.id)
                return
            if isinstance(item, _Idle) or monotonic() >= next_check_s:
                if not await still_valid():
                    _log.info("sse_closed_session_invalid", subscriber_id=sub.id)
                    return
                next_check_s = monotonic() + ping_s
                yield format_event("ping", {"ts_ms": clock.now_ms()})
            if not isinstance(item, _Idle):
                yield _encode(item)
    finally:
        broadcaster.unsubscribe(sub)
