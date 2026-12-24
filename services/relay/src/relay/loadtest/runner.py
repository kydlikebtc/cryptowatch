"""逐级加压：加到这一级的连接数 → 保持一段时间并推送 → 等在途的事件收完 → 记一行。

块按最坏情况推：每分钟一次把全部块接连推完。线上各服务的节奏是错开的，真实的突发比这小。
"""

from __future__ import annotations

import asyncio
import os
import platform
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import httpx

from common.logging import get_logger
from common.signing import sign
from contract import (
    BLOCK_SPECS,
    BlockEnvelope,
    ContractError,
    PriceTick,
    build_envelope,
    canonical_json,
    dump_envelope,
    parse_envelope,
)
from contract.samples import build_all_envelopes
from relay.loadtest.metrics import Deliveries, DeliveryStats, Latency, summarize
from relay.loadtest.procstat import ProcSample, read_process
from relay.loadtest.stack import HOST, LoadTestError, Stack, log_levels, running_stack
from relay.loadtest.wire import FetchPool, SseClient, request_bytes
from relay.priceingest import PRICE_PATH
from relay.prices import PRICE_BLOCK

__all__ = ["Environment", "FetchStats", "LevelResult", "LoadTestError", "Options", "Report", "run"]

_log = get_logger(__name__)

_MS: Final = 1000
_MIB: Final = 1024 * 1024
_PRICE_EVERY_S: Final = 1.0
_BLOCKS_EVERY_S: Final = 60.0
_PROBE_EVERY_S: Final = 1.0
_CONNECTING_AT_ONCE: Final = 100
_CONNECT_TIMEOUT_S: Final = 30.0
_SETTLE_S: Final = 2.0  # 停止推送后，再等在途的事件多久
_FETCH_CONNECTIONS: Final = 64
_FETCH_DRAIN_S: Final = 60.0
_LAG_TICK_S: Final = 0.05
_OK: Final = 200


@dataclass(frozen=True, slots=True)
class Options:
    levels: tuple[int, ...]
    hold_s: float
    fetch: bool = False
    blocks_dir: Path | None = None


@dataclass(frozen=True, slots=True)
class FetchStats:
    latency: Latency
    failed: int
    mib: float
    drained: bool
    """这一级结束后的一分钟内有没有取完。"""


@dataclass(frozen=True, slots=True)
class LevelResult:
    target: int
    connected: int
    refused: int
    """没连上，或状态码不是 200。"""
    cut: int
    """连上之后被服务端断开的（跟不上而被踢、会话失效）。"""
    connect_s: float
    hold_s: float
    price: DeliveryStats
    blocks: DeliveryStats
    api: Latency
    """期间每秒一次 `GET /api/me`，看普通请求受不受影响。"""
    fetch: FetchStats | None
    rss_mib: float | None
    """被测进程的内存，取这一级的最大值。"""
    cpu_pct: float | None
    """被测进程的平均 CPU；它的事件循环只用得上一个核，接近 100 就到头了。"""
    generator_lag: Latency
    """压测端自己的事件循环晚了多久：它大的时候，上面的延迟有一部分是压测端造成的。"""


@dataclass(frozen=True, slots=True)
class Environment:
    system: str
    python: str
    cpus: int
    load_before: tuple[float, float, float]
    load_after: tuple[float, float, float]


@dataclass(frozen=True, slots=True)
class Report:
    environment: Environment
    blocks: int
    block_bytes: int
    """推一轮全部块一共多少字节。"""
    idle_rss_mib: float | None
    levels: tuple[LevelResult, ...]
    log_warnings: tuple[tuple[str, int], ...]
    """被测中继的日志里告警及以上的事件与次数。"""


def load_payloads(blocks_dir: Path | None) -> tuple[BlockEnvelope[Any], ...]:
    """样例块，或目录里现成的 `<块名>.json`（只读）。

    Raises:
        LoadTestError: 目录里没有能用的块，或某个文件不符合契约。
    """
    if blocks_dir is None:
        return build_all_envelopes()
    files = ((name, blocks_dir / f"{name}.json") for name in BLOCK_SPECS)
    found = tuple(_load_block(name, path) for name, path in files if path.is_file())
    if not found:
        raise LoadTestError("--blocks-dir 里没有块文件")
    return found


def _load_block(name: str, path: Path) -> BlockEnvelope[Any]:
    try:
        return parse_envelope(name, path.read_bytes())
    except (ContractError, OSError) as exc:
        # 最常见的是契约升过版本、文件还是升级前存下的：要说清是哪一个块、为什么。
        raise LoadTestError(f"--blocks-dir 里的 {name}.json 用不了: {_reason(exc)}") from exc


def _reason(exc: ContractError | OSError) -> str:
    """系统错误的原文带着本机路径，只留原因。"""
    return exc.strerror or type(exc).__name__ if isinstance(exc, OSError) else str(exc)


class _Level:
    """一级压力期间的登记；两级之间互不混淆。只在事件循环线程里用。"""

    def __init__(self) -> None:
        self.price = Deliveries()
        self.blocks = Deliveries()
        self.api_ms: list[float] = []
        self.lag_ms: list[float] = []
        self.rss_bytes: list[int] = []
        self.fetch_ms: list[float] = []
        self.fetch_bytes = 0


class _Run:
    """一次压测的全部可变状态：开着的连接，以及当前这一级的登记。"""

    def __init__(
        self,
        stack: Stack,
        options: Options,
        payloads: Sequence[BlockEnvelope[Any]],
        http: httpx.AsyncClient,
    ) -> None:
        self._stack = stack
        self._options = options
        self._payloads = payloads
        self._http = http
        self._clients: list[SseClient] = []
        self._level = _Level()
        self._pool = FetchPool(
            HOST, stack.public_port, size=_FETCH_CONNECTIONS, on_fetched=self._on_fetched
        )

    async def __aenter__(self) -> _Run:
        self._pool.start()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self._pool.aclose()
        for client in self._clients:
            client.close()

    # ------------------------------------------------------------ 连接
    async def _connect_one(self, token: str, gate: asyncio.Semaphore) -> SseClient | None:
        loop, port = asyncio.get_running_loop(), self._stack.public_port
        request = request_bytes(f"{HOST}:{port}", "/api/stream", token, accept="text/event-stream")
        async with gate:
            try:
                async with asyncio.timeout(_CONNECT_TIMEOUT_S):
                    _, client = await loop.create_connection(
                        lambda: SseClient(request, token, self._on_event), HOST, port
                    )
                    status = await client.opened
            except OSError:  # 含超时
                return None
        if status != _OK:
            client.close()
            return None
        return client

    async def _grow_to(self, target: int) -> tuple[int, int]:
        """补到 `target` 条连接，返回（新连上几条, 没连上几条）。"""
        gate = asyncio.Semaphore(_CONNECTING_AT_ONCE)
        tokens = self._stack.tokens[len(self._clients) : target]
        found = await asyncio.gather(*(self._connect_one(token, gate) for token in tokens))
        opened = [client for client in found if client is not None]
        self._clients.extend(opened)
        return len(opened), len(found) - len(opened)

    @property
    def _listening(self) -> int:
        return sum(client.listening for client in self._clients)

    # ------------------------------------------------------------ 收
    def _on_event(self, client: SseClient, kind: str, data: dict[str, Any]) -> None:
        now_s = time.monotonic()
        if kind == "price":
            self._level.price.received(data["ts_ms"], now_s, client.since_s)
        elif kind == "block":
            name = data["name"]
            self._level.blocks.received((name, data["generated_ms"]), now_s, client.since_s)
            if self._options.fetch:
                self._pool.submit(f"/api/blocks/{name}", client.token)

    def _on_fetched(self, queued_s: float, size: int) -> None:
        self._level.fetch_ms.append((time.monotonic() - queued_s) * _MS)
        self._level.fetch_bytes += size

    # ------------------------------------------------------------ 推
    async def _push(self, path: str, block: str, body: bytes) -> None:
        """
        Raises:
            LoadTestError: 中继没有收下。
        """
        ts_s = int(time.time())
        headers = {
            "X-Timestamp": str(ts_s),
            "X-Signature": sign(self._stack.ingest_secret, ts_s, block, body),
            "Content-Type": "application/json",
        }
        url = f"http://{HOST}:{self._stack.ingest_port}{path}"
        try:
            response = await self._http.post(url, content=body, headers=headers)
        except httpx.HTTPError as exc:
            self._stack.ensure_alive()
            raise LoadTestError(f"推送 {block} 失败: {type(exc).__name__}") from exc
        if response.status_code != _OK:
            raise LoadTestError(f"推送 {block} 被拒: HTTP {response.status_code}")

    async def push_price(self, index: int) -> None:
        tick = PriceTick(symbol="BTC", price=90_000 + index % 100, ts_ms=int(time.time() * _MS))
        body = canonical_json(tick).encode()
        self._level.price.sent(tick.ts_ms, time.monotonic(), self._listening)
        await self._push(PRICE_PATH, PRICE_BLOCK, body)

    async def push_blocks(self) -> None:
        """正文不变、生成时刻往前走：中继照样落盘并通知每条连接。"""
        for sample in self._payloads:
            now_ms = int(time.time() * _MS)
            envelope = build_envelope(
                sample.block, sample.payload, generated_ms=now_ms, cadence_s=sample.cadence_s
            )
            body = dump_envelope(envelope)
            self._level.blocks.sent((sample.block, now_ms), time.monotonic(), self._listening)
            await self._push(f"/ingest/blocks/{sample.block}", sample.block, body)

    # ------------------------------------------------------------ 旁路测量
    async def _probe_api(self) -> None:
        started = time.monotonic()
        try:
            response = await self._http.get(
                f"http://{HOST}:{self._stack.public_port}/api/me",
                headers={"Cookie": f"sid={self._clients[0].token}"},
            )
        except (httpx.HTTPError, IndexError):
            return
        if response.status_code == _OK:
            self._level.api_ms.append((time.monotonic() - started) * _MS)

    async def _sample(self) -> None:
        sample = await asyncio.to_thread(read_process, self._stack.process.pid)
        if sample is not None:
            self._level.rss_bytes.append(sample.rss_bytes)

    async def _watch_lag(self) -> None:
        while True:
            due_s = time.monotonic() + _LAG_TICK_S
            await asyncio.sleep(_LAG_TICK_S)
            self._level.lag_ms.append(max(0.0, time.monotonic() - due_s) * _MS)

    # ------------------------------------------------------------ 一级
    async def _hold(self) -> float:
        """保持并推送，返回实际用时。各项互不等待：块推得慢，不能把实时价也拖慢。

        Raises:
            LoadTestError: 推送失败。
        """
        started_s = time.monotonic()
        end_s = started_s + self._options.hold_s
        try:
            async with asyncio.TaskGroup() as group:
                lag = group.create_task(self._watch_lag())
                jobs = [
                    group.create_task(_repeat(action, every_s, end_s))
                    for action, every_s in (
                        (self.push_price, _PRICE_EVERY_S),
                        (lambda _index: self.push_blocks(), _BLOCKS_EVERY_S),
                        (lambda _index: self._probe_api(), _PROBE_EVERY_S),
                        (lambda _index: self._sample(), _PROBE_EVERY_S),
                    )
                ]
                await asyncio.wait(jobs)
                await asyncio.sleep(max(0.0, end_s - time.monotonic()))
                lag.cancel()
        except ExceptionGroup as failed:
            raise failed.exceptions[0] from failed
        return time.monotonic() - started_s

    async def level(self, target: int) -> LevelResult:
        started_s = time.monotonic()
        _, refused = await self._grow_to(target)
        connect_s = time.monotonic() - started_s
        await self._pool.drain(_FETCH_DRAIN_S)  # 刚连上时补发的那一轮不算在这一级里
        connected = self._listening
        self._level, failed_before = _Level(), self._pool.failed
        pid = self._stack.process.pid
        before = await asyncio.to_thread(read_process, pid)
        hold_s = await self._hold()
        after = await asyncio.to_thread(read_process, pid)
        await asyncio.sleep(_SETTLE_S)
        drained = await self._pool.drain(_FETCH_DRAIN_S)
        level = self._level
        return LevelResult(
            target=target,
            connected=connected,
            refused=refused,
            cut=connected - self._listening,
            connect_s=round(connect_s, 1),
            hold_s=round(hold_s, 1),
            price=level.price.summary(),
            blocks=level.blocks.summary(),
            api=summarize(level.api_ms),
            fetch=FetchStats(
                latency=summarize(level.fetch_ms),
                failed=self._pool.failed - failed_before,
                mib=round(level.fetch_bytes / _MIB, 1),
                drained=drained,
            )
            if self._options.fetch
            else None,
            rss_mib=round(max(level.rss_bytes) / _MIB, 1) if level.rss_bytes else None,
            cpu_pct=_cpu_pct(before, after, hold_s),
            generator_lag=summarize(level.lag_ms),
        )


def _cpu_pct(before: ProcSample | None, after: ProcSample | None, wall_s: float) -> float | None:
    if before is None or after is None or wall_s <= 0:
        return None
    return round((after.cpu_s - before.cpu_s) / wall_s * 100, 1)


async def _repeat(
    action: Callable[[int], Awaitable[None]],
    every_s: float,
    end_s: float,
    *,
    first_after_s: float = 0.5,
) -> None:
    """每隔 `every_s` 做一次，直到 `end_s`。上一次没做完就跳过错过的拍子，不会堆在一起补做。"""
    index, due_s = 0, time.monotonic() + first_after_s
    while due_s < end_s:
        await asyncio.sleep(max(0.0, due_s - time.monotonic()))
        await action(index)
        index += 1
        missed = max(0.0, time.monotonic() - due_s) // every_s
        due_s += every_s * (missed + 1)


async def run(options: Options) -> Report:
    """
    Raises:
        LoadTestError: 中继起不来、中途退出或拒收推送。
    """
    payloads = load_payloads(options.blocks_dir)
    load_before = os.getloadavg()
    results: tuple[LevelResult, ...] = ()
    async with (
        running_stack(options.levels[-1]) as stack,
        httpx.AsyncClient(trust_env=False, timeout=30) as http,
        _Run(stack, options, payloads, http) as session,
    ):
        await session.push_blocks()  # 每条新连接都会先收到当前全部块的通知，与线上一致
        idle = await asyncio.to_thread(read_process, stack.process.pid)
        for target in options.levels:
            result = await session.level(target)
            stack.ensure_alive()
            results = (*results, result)
            _log.info(
                "loadtest_level_done",
                target=target,
                connected=result.connected,
                cut=result.cut,
                price_p99_ms=result.price.latency.p99,
                rss_mib=result.rss_mib,
                cpu_pct=result.cpu_pct,
            )
        warnings = await asyncio.to_thread(log_levels, stack.log_file)
    return Report(
        environment=Environment(
            system=f"{platform.system()} {platform.machine()}",
            python=platform.python_version(),
            cpus=os.cpu_count() or 0,
            load_before=load_before,
            load_after=os.getloadavg(),
        ),
        blocks=len(payloads),
        block_bytes=sum(len(dump_envelope(item)) for item in payloads),
        idle_rss_mib=None if idle is None else round(idle.rss_bytes / _MIB, 1),
        levels=results,
        log_warnings=tuple(warnings.most_common()),
    )
