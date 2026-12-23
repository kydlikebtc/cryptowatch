"""连接池自愈：代理隧道的 TLS 握手失败会漏掉连接池名额，漏光之后要能自己恢复。

网络后端是假的（不联网），但连接池、代理隧道与超时都是 httpx / httpcore 的真实代码，
所以第一个用例同时说明：不处理的话，网络恢复了也永远取不到连接。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpcore
import httpx
import pytest

from netkit import build_async_client

_TUNNEL_OK = b"HTTP/1.1 200 Connection established\r\n\r\n"
_REPLY = b"HTTP/1.1 200 OK\r\nSet-Cookie: sid=abc\r\nContent-Length: 2\r\n\r\n{}"
_URL = "https://exchange.test/data"
_PROXY = "http://proxy.test:8080"
_LIMIT = 2


class _Network:
    """断网时 TLS 握手超时；`sockets` 是还没关闭的连接数，`sent` 是发出去的原始字节。"""

    down = True
    sockets = 0
    gate: asyncio.Event | None = None
    handshake_hangs = False

    def __init__(self) -> None:
        self.sent: list[bytes] = []


class _Stream(httpcore.AsyncNetworkStream):
    def __init__(self, network: _Network, reply: bytes) -> None:
        self._network, self._reply = network, reply
        self._open = True
        network.sockets += 1

    async def read(self, *_args: Any, **_kwargs: Any) -> bytes:
        if self._reply is _REPLY and self._network.gate is not None:
            await self._network.gate.wait()  # 响应迟迟不来：这个请求一直在途
        return self._reply

    async def write(self, buffer: bytes, *_args: Any, **_kwargs: Any) -> None:
        self._network.sent.append(buffer)

    async def aclose(self) -> None:
        self._network.sockets -= int(self._open)  # 可能被关两次：关池一次，请求被取消又一次
        self._open = False

    async def start_tls(self, *_args: Any, **_kwargs: Any) -> httpcore.AsyncNetworkStream:
        if self._network.handshake_hangs:
            await asyncio.Event().wait()
        if self._network.down:
            raise httpcore.ConnectTimeout("tls")
        self._reply = _REPLY
        return self

    def get_extra_info(self, info: str) -> Any:
        return None


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> _Network:
    state = _Network()

    class Backend(httpcore.AsyncNetworkBackend):
        async def connect_tcp(self, *_args: Any, **_kwargs: Any) -> httpcore.AsyncNetworkStream:
            return _Stream(state, _TUNNEL_OK)

        async def sleep(self, seconds: float) -> None:
            await asyncio.sleep(seconds)

    monkeypatch.setattr("httpcore._async.connection_pool.AutoBackend", Backend)
    return state


async def _fetch(client: httpx.AsyncClient) -> str:
    try:
        return str((await client.get(_URL)).status_code)
    except httpx.HTTPError as exc:
        return type(exc).__name__


def _options(timeout_s: float = 0.05, limit: int = _LIMIT) -> dict[str, Any]:
    return {
        "proxy": _PROXY, "timeout_s": timeout_s, "max_connections": limit, "user_agent": "t/0",
    }  # fmt: skip


def _replacements(caplog: pytest.LogCaptureFixture) -> int:
    return sum("http_pool_replaced" in record.getMessage() for record in caplog.records)


async def test_plain_httpx_never_recovers_from_leaked_slots(network: _Network) -> None:
    """上游缺口的记录：哪天这条失败了，说明 httpcore 修好了，`RenewingClient` 可以退役。"""
    client = httpx.AsyncClient(
        proxy=_PROXY, timeout=httpx.Timeout(0.05), limits=httpx.Limits(max_connections=_LIMIT)
    )
    assert [await _fetch(client) for _ in range(3)] == ["ConnectTimeout"] * 2 + ["PoolTimeout"]
    network.down = False
    assert [await _fetch(client) for _ in range(3)] == ["PoolTimeout"] * 3
    await client.aclose()


async def test_an_outage_never_exhausts_the_pool(
    network: _Network, caplog: pytest.LogCaptureFixture
) -> None:
    client = build_async_client(**_options(limit=4))
    with caplog.at_level("WARNING"):
        outage = [await _fetch(client) for _ in range(6)]
    # 漏到一半就换池：断网多久都轮不到 PoolTimeout，漏掉的连接也随旧池关掉。
    assert outage == ["ConnectTimeout"] * 6
    assert network.sockets == 0
    assert _replacements(caplog) == 3
    network.down = False
    assert await asyncio.gather(*(_fetch(client) for _ in range(4))) == ["200"] * 4
    await client.aclose()
    assert network.sockets == 0


async def test_a_partly_leaked_pool_is_replaced_before_it_runs_dry(
    network: _Network, caplog: pytest.LogCaptureFixture
) -> None:
    """只漏一部分时剩下的名额还能轮转，等不到 PoolTimeout，吞吐却一直上不去。"""
    client = build_async_client(**_options(limit=5))
    with caplog.at_level("WARNING"):
        assert await _fetch(client) == "ConnectTimeout"
        assert (network.sockets, _replacements(caplog)) == (1, 0)  # 偶发一次：不值得换
        assert await _fetch(client) == "ConnectTimeout"
    assert (network.sockets, _replacements(caplog)) == (0, 1)
    await client.aclose()


async def test_cancelled_handshakes_count_as_leaks(
    network: _Network, caplog: pytest.LogCaptureFixture
) -> None:
    """外层时限比取连接超时短时，请求总是先被取消，等不到 PoolTimeout。"""
    network.handshake_hangs = True
    client = build_async_client(**_options(timeout_s=60))
    with caplog.at_level("WARNING"):
        for _ in range(3):
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(client.get(_URL), timeout=0.01)
    assert (network.sockets, _replacements(caplog)) == (0, 3)
    network.handshake_hangs = network.down = False
    assert await _fetch(client) == "200"
    await client.aclose()


async def test_concurrent_failures_replace_the_pool_once(
    network: _Network, caplog: pytest.LogCaptureFixture
) -> None:
    network.down = False
    network.gate = asyncio.Event()
    client = build_async_client(**_options())
    slow = [asyncio.create_task(client.get(_URL, timeout=httpx.Timeout(5))) for _ in range(_LIMIT)]
    await asyncio.sleep(0.01)
    with caplog.at_level("WARNING"):
        queued = await asyncio.gather(*(_fetch(client) for _ in range(3)))
    assert queued == ["PoolTimeout"] * 3
    assert _replacements(caplog) == 1
    network.gate.set()
    await asyncio.gather(*slow)
    assert await _fetch(client) == "200"
    await client.aclose()


async def test_streaming_requests_recover_too(network: _Network) -> None:
    client = build_async_client(**{**_options(), "max_connections": 1})

    async def read_stream() -> bytes:
        async with client.stream("GET", _URL) as response:
            return await response.aread()

    for _ in range(3):
        with pytest.raises(httpx.ConnectTimeout):
            await read_stream()
    network.down = False
    assert await read_stream() == b"{}"
    await client.aclose()


async def test_requests_in_flight_survive_the_replacement(
    network: _Network, caplog: pytest.LogCaptureFixture
) -> None:
    """池满只是因为别的请求还没回来（一个客户端访问两个主机）：换池不许掐断它们。"""
    network.down = False
    network.gate = asyncio.Event()
    client = build_async_client(**_options(timeout_s=0.05))
    slow = [asyncio.create_task(client.get(_URL, timeout=httpx.Timeout(5))) for _ in range(_LIMIT)]
    await asyncio.sleep(0.01)
    with caplog.at_level("WARNING"):
        assert await _fetch(client) == "PoolTimeout"
    assert network.sockets == _LIMIT  # 旧池还开着
    assert _replacements(caplog) == 1

    network.gate.set()
    assert [response.status_code for response in await asyncio.gather(*slow)] == [200] * _LIMIT
    assert network.sockets == 0  # 最后一个在途请求结束，旧池随之关闭
    assert await _fetch(client) == "200"
    await client.aclose()


async def test_closing_also_closes_retired_pools(network: _Network) -> None:
    network.down = False
    network.gate = asyncio.Event()
    client = build_async_client(**_options())
    slow = [asyncio.create_task(client.get(_URL, timeout=httpx.Timeout(5))) for _ in range(_LIMIT)]
    await asyncio.sleep(0.01)
    assert await _fetch(client) == "PoolTimeout"
    await client.aclose()
    assert network.sockets == 0
    network.gate.set()
    await asyncio.gather(*slow, return_exceptions=True)


async def test_closing_closes_the_current_pool() -> None:
    client = build_async_client(proxy=None, timeout_s=1, max_connections=1, user_agent="t/0")
    await client.aclose()
    with pytest.raises(RuntimeError, match="closed"):
        await client.get(_URL)


async def test_a_queued_request_does_not_revive_a_closed_client(network: _Network) -> None:
    network.down = False
    network.gate = asyncio.Event()
    client = build_async_client(**_options())
    slow = [asyncio.create_task(client.get(_URL, timeout=httpx.Timeout(5))) for _ in range(_LIMIT)]
    await asyncio.sleep(0.01)
    queued = asyncio.create_task(_fetch(client))
    await asyncio.sleep(0.01)
    await client.aclose()
    assert await queued == "PoolTimeout"  # 关闭之后才轮到它超时：不许再换出一个新池
    for task in slow:
        task.cancel()
    await asyncio.gather(*slow, return_exceptions=True)
    network.gate = None
    with pytest.raises(RuntimeError, match="closed"):
        await client.get(_URL)
    assert network.sockets == 0


async def test_leaving_the_context_closes_the_pool(network: _Network) -> None:
    network.down = False
    async with build_async_client(**_options()) as client:
        assert await _fetch(client) == "200"
        assert network.sockets == 1
    assert network.sockets == 0
    with pytest.raises(RuntimeError, match="closed"):
        await client.get(_URL)


async def test_cookies_are_sent_back_like_plain_httpx(network: _Network) -> None:
    network.down = False
    client = build_async_client(**_options())
    await client.get(_URL)
    network.sent.clear()
    await client.get(_URL)
    assert b"sid=abc" in b"".join(network.sent)
    await client.aclose()


def test_no_service_uses_a_client_that_can_run_dry() -> None:
    """出网的客户端都要能自己换连接池；只有直连自家中继（`trust_env=False`，不走代理）的例外。"""
    root = Path(__file__).resolve().parents[3]
    sources = [*root.glob("packages/*/src/**/*.py"), *root.glob("services/*/src/**/*.py")]
    offenders = [
        f"{path.relative_to(root)}:{number}"
        for path in sorted(
            [*root.glob("packages/*/src/**/*.py"), *root.glob("services/*/src/**/*.py")]
        )
        if path.name != "renewing.py"
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if ("httpx.AsyncClient(" in line and "trust_env=False" not in line)
        or (line.startswith("class ") and "(httpx.AsyncClient)" in line)
    ]
    assert len(sources) > 100
    assert offenders == []
