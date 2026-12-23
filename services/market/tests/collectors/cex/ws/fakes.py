"""WS 测试替身：可手动拨动的时钟、按脚本回放的假连接、录制报文加载。单测不连网。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable, Sequence
from contextlib import aclosing
from dataclasses import dataclass, replace
from pathlib import Path

from market.collectors.cex.trade_agg import AggConfig
from market.collectors.cex.trades_ws import TradeCodec, WsTradeStream
from market.collectors.cex.transport_ws import WsConfig, WsConnection, WsTransportError
from market.domain import TradeBucket

FIXTURES = Path(__file__).resolve().parents[6] / "tests" / "fixtures" / "market"
MINUTE_MS = 60_000
_YIELDS = 5

FAST = WsConfig(
    open_timeout_s=0.2,
    heartbeat_interval_s=5.0,
    idle_timeout_s=5.0,
    reconnect_base_s=0.001,
    reconnect_max_s=0.002,
    reconnect_jitter=0.0,
    tick_s=0.005,
)
"""退避与唤醒都是毫秒级的配置，保证单测不等待。"""


class ManualClock:
    """只往前走的可拨时钟。"""

    def __init__(self, ms: int) -> None:
        self.ms = ms

    def now_ms(self) -> int:
        return self.ms

    def set(self, ms: int) -> None:
        self.ms = max(self.ms, ms)


@dataclass(frozen=True, slots=True)
class Msg:
    """在 `at_ms` 收到一条报文（`at_ms=None` 不拨时钟）。"""

    text: str
    at_ms: int | None = None


@dataclass(frozen=True, slots=True)
class Drop:
    """连接在 `at_ms` 断开。"""

    reason: str = "connection reset"
    at_ms: int | None = None


@dataclass(frozen=True, slots=True)
class Jump:
    """把时钟拨到 `at_ms`，并真实等待 `pause_s`（让消费方的定时唤醒看到新时间）。"""

    at_ms: int
    pause_s: float = 0.03


Step = Msg | Drop | Jump


class FakeConn:
    """按脚本回放的连接；脚本放完后挂起，直到被关闭。"""

    def __init__(self, clock: ManualClock, steps: Iterable[Step] = ()) -> None:
        self._clock = clock
        self._steps = list(steps)
        self._closed = asyncio.Event()
        self.sent: list[str] = []
        self.send_error: str | None = None

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    async def recv(self) -> str:
        while True:
            for _ in range(_YIELDS):  # 让消费方先处理完上一条，再拨时钟（否则断言会受调度顺序影响）
                await asyncio.sleep(0)
            if self.closed:
                raise WsTransportError("连接已断开: closed by client")
            if not self._steps:
                await self._closed.wait()
                continue
            step = self._steps.pop(0)
            if step.at_ms is not None:
                self._clock.set(step.at_ms)
            if isinstance(step, Msg):
                return step.text
            if isinstance(step, Drop):
                self._closed.set()
                raise WsTransportError(f"连接已断开: {step.reason}")
            await asyncio.sleep(step.pause_s)

    async def send(self, text: str) -> None:
        if self.closed or self.send_error is not None:
            raise WsTransportError(f"发送失败: {self.send_error or 'closed'}")
        self.sent.append(text)

    async def close(self) -> None:
        self._closed.set()


class FakeConnect:
    """依次交出预置的连接或异常；用完后交出一直挂起的空连接。"""

    def __init__(self, clock: ManualClock, outcomes: Sequence[FakeConn | Exception] = ()) -> None:
        self._clock = clock
        self._outcomes = list(outcomes)
        self.urls: list[str] = []
        self.conns: list[FakeConn] = []

    async def __call__(self, url: str) -> WsConnection:
        self.urls.append(url)
        outcome = self._outcomes.pop(0) if self._outcomes else FakeConn(self._clock)
        if isinstance(outcome, Exception):
            raise outcome
        self.conns.append(outcome)
        return outcome


def recorded(venue: str, name: str) -> list[Msg]:
    """读取 `tests/fixtures/market/<venue>/ws/<name>.jsonl`（每行 `{"recv_ms", "text"}`）。"""
    path = FIXTURES / venue / "ws" / f"{name}.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return [Msg(text=row["text"], at_ms=row["recv_ms"]) for row in rows]


def minute_of(ms: int) -> int:
    return ms - ms % MINUTE_MS


async def replay_minute(codec: TradeCodec, steps: list[Step], start_ms: int) -> list[TradeBucket]:
    """从 `start_ms`（上一分钟）起回放，取「上一分钟 + 录制所在分钟」两个桶。"""
    clock = ManualClock(start_ms)
    stream = WsTradeStream(
        codec,
        connect=FakeConnect(clock, [FakeConn(clock, steps)]),
        config=replace(FAST, idle_timeout_s=300.0),
        clock=clock,
        agg=AggConfig(grace_ms=2_000),
    )
    buckets: list[TradeBucket] = []
    async with asyncio.timeout(3), aclosing(stream.buckets("BTC")) as iterator:
        async for bucket in iterator:
            buckets.append(bucket)
            if len(buckets) == 2:
                break
    return buckets
