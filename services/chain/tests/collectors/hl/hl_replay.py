"""HL 采集测试的公共件：读夹具、可编排的假 WS 连接、把异步迭代器跑到指定条数。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

from chain.collectors.hl.ws_transport import WsConfig, WsConnection, WsTransportError

FIXTURES = Path(__file__).parents[5] / "tests" / "fixtures" / "chain" / "hl"
FAST = WsConfig(
    open_timeout_s=0.5,
    heartbeat_s=5.0,
    idle_timeout_s=10.0,
    reconnect_base_s=0.001,
    reconnect_max_s=0.002,
    jitter=0.0,
    tick_s=0.01,
)
"""不会触发心跳与空闲超时、重连几乎不等待的参数。"""
ACK = json.dumps({"channel": "subscriptionResponse", "data": {}})
PONG = json.dumps({"channel": "pong"})
DROP = "<drop>"
"""脚本里的特殊项：连接在这里断开。"""


def load_info(name: str) -> Any:
    """`info/<name>.json` 的内容。"""
    return json.loads((FIXTURES / "info" / f"{name}.json").read_text(encoding="utf-8"))


def load_ws(name: str) -> list[dict[str, Any]]:
    """`ws/<name>.jsonl`：每行 `{recv_ms, msg}`。"""
    lines = (FIXTURES / "ws" / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def ws_texts(name: str) -> list[str]:
    """录制的一次会话的全部报文原文。"""
    return [json.dumps(row["msg"]) for row in load_ws(name)]


def data_message(channel: str, data: object) -> str:
    """手工拼一条业务报文。"""
    return json.dumps({"channel": channel, "data": data})


def raw_trade(tid: int, ts_ms: int, **overrides: Any) -> dict[str, Any]:
    """一笔成交的原始形态。"""
    base = {
        "coin": "BTC",
        "side": "B",
        "px": "97000.0",
        "sz": "0.5",
        "time": ts_ms,
        "hash": "0x" + "0" * 64,
        "tid": tid,
        "users": ["0x" + "a" * 40, "0x" + "b" * 40],
    }
    return {**base, **overrides}


class ScriptedConnection:
    """按脚本放报文；放完后一直等待，直到被关闭。"""

    def __init__(self, script: Sequence[str]) -> None:
        self._script = list(script)
        self._closed = asyncio.Event()
        self.sent: list[str] = []

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    async def recv(self) -> str:
        if self._closed.is_set():
            raise WsTransportError("连接已断开: closed")
        if self._script:
            item = self._script.pop(0)
            if item == DROP:
                self._closed.set()
                raise WsTransportError("连接已断开: 1006")
            return item
        await self._closed.wait()
        raise WsTransportError("连接已断开: closed")

    async def send(self, text: str) -> None:
        if self._closed.is_set():
            raise WsTransportError("发送失败: closed")
        self.sent.append(text)

    async def close(self) -> None:
        self._closed.set()


class ScriptedServer:
    """依次给出预先编排好的连接；脚本项是异常则建连失败。脚本用完后给永远沉默的连接。"""

    def __init__(self, *scripts: Sequence[str] | Exception) -> None:
        self._scripts = list(scripts)
        self.connections: list[ScriptedConnection] = []
        self.urls: list[str] = []

    async def connect(self, url: str) -> WsConnection:
        self.urls.append(url)
        script = self._scripts.pop(0) if self._scripts else []
        if isinstance(script, Exception):
            raise script
        connection = ScriptedConnection(script)
        self.connections.append(connection)
        return connection


async def take[T](items: AsyncIterator[T], count: int, *, timeout_s: float = 2.0) -> list[T]:
    """取前 `count` 条后关闭迭代器；超时说明实现卡住了。"""
    found: list[T] = []
    async with asyncio.timeout(timeout_s):
        async for item in items:
            found.append(item)
            if len(found) >= count:
                break
    await items.aclose()  # type: ignore[attr-defined]
    return found


async def until(condition: Any, *, timeout_s: float = 2.0) -> None:
    """轮询等到 `condition()` 为真。"""
    async with asyncio.timeout(timeout_s):
        while not condition():  # noqa: ASYNC110
            await asyncio.sleep(0.002)
