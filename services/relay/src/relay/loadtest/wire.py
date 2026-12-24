"""事件流连接与取块连接的原始 HTTP/1.1。

几千条连接都在压测端这一个进程里，用通用 HTTP 客户端的话，先跑满的会是压测端自己。
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any, Final

from relay.sse import CONNECTED_COMMENT

__all__ = ["FetchPool", "SseClient", "SseParser", "request_bytes"]

type OnEvent = Callable[["SseClient", str, dict[str, Any]], None]
type OnFetched = Callable[[float, int], None]
type _Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]

_EVENT_END: Final = b"\n\n"  # 响应头以 \r\n 换行，不会误认
_EVENT: Final = b"event: "
_DATA: Final = b"\ndata: "
_STATUS_OK: Final = 200
_FETCH_ERRORS: Final = (OSError, ValueError, IndexError, EOFError, asyncio.LimitOverrunError)


def request_bytes(host: str, path: str, token: str, *, accept: str = "application/json") -> bytes:
    return (
        f"GET {path} HTTP/1.1\r\nHost: {host}\r\nCookie: sid={token}\r\nAccept: {accept}\r\n\r\n"
    ).encode("ascii")


class SseParser:
    """从收到的字节里切出事件，不管它们被拆在几次读取里。

    服务端每条事件单独写成一个分块，所以分块的长度行只会落在两条事件之间，跳过即可。
    """

    def __init__(self) -> None:
        self._buffer = b""

    def feed(self, data: bytes) -> list[tuple[str, dict[str, Any]]]:
        *complete, self._buffer = (self._buffer + data).split(_EVENT_END)
        found = (_parse_event(piece) for piece in complete)
        return [event for event in found if event is not None]


def _parse_event(piece: bytes) -> tuple[str, dict[str, Any]] | None:
    start = piece.find(_EVENT)
    if start < 0:
        return None  # 响应头、注释
    kind, _, data = piece[start + len(_EVENT) :].partition(_DATA)
    return kind.decode(), json.loads(data)


class SseClient(asyncio.Protocol):
    """一条事件流连接。`opened` 给出状态码：200 要等到服务端说已经订阅上了才算。"""

    def __init__(self, request: bytes, token: str, on_event: OnEvent) -> None:
        self.token = token
        self.closed = False
        self.since_s = 0.0
        """从哪一刻起算「在听」：服务端订阅之后的第一句是 `: connected`，响应头则更早。"""
        self.opened: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        self._request = request
        self._on_event = on_event
        self._parser = SseParser()
        self._head = b""
        self._transport: asyncio.Transport | None = None

    @property
    def listening(self) -> bool:
        return self.since_s > 0 and not self.closed

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        if isinstance(transport, asyncio.Transport):
            self._transport = transport
            transport.write(self._request)

    def data_received(self, data: bytes) -> None:
        if self.since_s == 0:
            self._read_head(data)
        for kind, payload in self._parser.feed(data):
            self._on_event(self, kind, payload)

    def _read_head(self, data: bytes) -> None:
        self._head += data
        line, found, _ = self._head.partition(b"\r\n")
        if not found or self.opened.done():
            return
        status = int(line.split()[1])
        if status != _STATUS_OK:
            self.opened.set_result(status)
        elif CONNECTED_COMMENT in self._head:
            self.since_s = time.monotonic()
            self.opened.set_result(status)

    def connection_lost(self, exc: Exception | None) -> None:
        self.closed = True
        if not self.opened.done():
            self.opened.set_exception(exc or ConnectionResetError("还没连好就断开了"))

    def close(self) -> None:
        if self._transport is not None:
            self._transport.abort()


class FetchPool:
    """一组长连接，依次取排队中的块，如同反向代理到中继的连接池。"""

    def __init__(self, host: str, port: int, *, size: int, on_fetched: OnFetched) -> None:
        self._host, self._port, self._size = host, port, size
        self._on_fetched = on_fetched
        self._queue: asyncio.Queue[tuple[bytes, float]] = asyncio.Queue()
        self._workers: tuple[asyncio.Task[None], ...] = ()
        self.failed = 0

    def start(self) -> None:
        self._workers = tuple(asyncio.create_task(self._work()) for _ in range(self._size))

    def submit(self, path: str, token: str) -> None:
        request = request_bytes(f"{self._host}:{self._port}", path, token)
        self._queue.put_nowait((request, time.monotonic()))

    async def drain(self, timeout_s: float) -> bool:
        """等积压取完；超时返回 False。"""
        try:
            await asyncio.wait_for(self._queue.join(), timeout_s)
        except TimeoutError:
            return False
        return True

    async def aclose(self) -> None:
        for worker in self._workers:
            worker.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)

    async def _work(self) -> None:
        streams: _Streams | None = None
        try:
            while True:
                request, queued_s = await self._queue.get()
                try:
                    size, streams = await self._fetch(streams, request)
                    self._on_fetched(queued_s, size)
                except _FETCH_ERRORS:
                    self.failed += 1
                    streams = None
                finally:
                    self._queue.task_done()
        finally:
            _hang_up(streams)

    async def _fetch(self, reused: _Streams | None, request: bytes) -> tuple[int, _Streams]:
        """在现成的连接上取；连接闲置太久会被服务端收回，这时换一条新的再试一次。"""
        if reused is not None:
            try:
                return await _exchange(*reused, request), reused
            except _FETCH_ERRORS:
                _hang_up(reused)
        fresh = await asyncio.open_connection(self._host, self._port)
        try:
            return await _exchange(*fresh, request), fresh
        except _FETCH_ERRORS:
            _hang_up(fresh)
            raise


def _hang_up(streams: _Streams | None) -> None:
    if streams is not None:
        streams[1].close()


async def _exchange(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, request: bytes
) -> int:
    """发一个请求、读完响应，返回正文字节数。

    Raises:
        ValueError: 状态码不是 200。
        OSError, EOFError: 连接断了。
    """
    writer.write(request)
    head = (await reader.readuntil(b"\r\n\r\n")).lower()
    length = int(head.split(b"content-length:", 1)[1].split(b"\r\n", 1)[0])
    await reader.readexactly(length)
    if int(head.split()[1]) != _STATUS_OK:
        raise ValueError("取块没有成功")
    return length
