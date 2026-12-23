"""连接池自愈：代理隧道的 TLS 握手失败会漏掉连接池名额，漏光之后要能自己恢复。

网络后端是假的（不联网），但连接池、代理隧道与超时都是 httpx / httpcore 的真实代码，
所以第一个用例同时说明：不处理的话，网络恢复了也永远取不到连接。
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpcore
import httpx
import pytest

from chain.collectors.hl.transport import PostJsonClient
from chain.collectors.http_client import RenewingClient, build_async_client
from netkit import build_async_client as plain_client

_TUNNEL_OK = b"HTTP/1.1 200 Connection established\r\n\r\n"
_REPLY = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"
_URL = "https://exchange.test/data"
_PROXY = "http://proxy.test:8080"
_LIMIT = 2


class _Network:
    """断网时 TLS 握手超时；`sockets` 是还没关闭的连接数。"""

    down = True
    sockets = 0


class _Stream(httpcore.AsyncNetworkStream):
    def __init__(self, network: _Network, reply: bytes) -> None:
        self._network, self._reply = network, reply
        network.sockets += 1

    async def read(self, *_args: Any, **_kwargs: Any) -> bytes:
        return self._reply

    async def write(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def aclose(self) -> None:
        self._network.sockets -= 1

    async def start_tls(self, *_args: Any, **_kwargs: Any) -> httpcore.AsyncNetworkStream:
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


def _options(timeout_s: float = 0.05) -> dict[str, Any]:
    return {
        "proxy": _PROXY, "timeout_s": timeout_s, "max_connections": _LIMIT, "user_agent": "t/0",
    }  # fmt: skip


async def test_plain_client_never_recovers_from_leaked_slots(network: _Network) -> None:
    client = plain_client(**_options())
    assert [await _fetch(client) for _ in range(3)] == ["ConnectTimeout"] * 2 + ["PoolTimeout"]
    network.down = False
    assert [await _fetch(client) for _ in range(3)] == ["PoolTimeout"] * 3
    await client.aclose()


async def test_leaked_slots_are_released_by_replacing_the_pool(
    network: _Network, caplog: pytest.LogCaptureFixture
) -> None:
    client = build_async_client(**_options())
    with caplog.at_level("WARNING"):
        outage = [await _fetch(client) for _ in range(6)]
    # 名额漏光后换一次池，之后的请求又能真正出网；断网多久都是这样循环，不会越漏越多。
    assert outage == (["ConnectTimeout"] * _LIMIT + ["PoolTimeout"]) * 2
    assert network.sockets == 0
    assert sum("http_pool_replaced" in record.getMessage() for record in caplog.records) == 2
    network.down = False
    assert [await _fetch(client) for _ in range(3)] == ["200"] * 3
    await client.aclose()
    assert network.sockets == 0


async def test_concurrent_pool_timeouts_replace_the_pool_once(
    network: _Network, caplog: pytest.LogCaptureFixture
) -> None:
    client = build_async_client(**_options())
    for _ in range(_LIMIT):
        await _fetch(client)
    network.down = False
    with caplog.at_level("WARNING"):
        assert (
            await asyncio.gather(*(_fetch(client) for _ in range(_LIMIT)))
            == ["PoolTimeout"] * _LIMIT
        )
    assert sum("http_pool_replaced" in record.getMessage() for record in caplog.records) == 1
    assert await _fetch(client) == "200"
    await client.aclose()


async def test_streaming_requests_recover_too(network: _Network) -> None:
    client = build_async_client(**{**_options(), "max_connections": 1})
    assert [await _fetch(client), await _fetch(client)] == ["ConnectTimeout", "PoolTimeout"]
    network.down = False
    async with client.stream("GET", _URL) as response:
        assert await response.aread() == b"{}"
    await client.aclose()


async def test_post_json_client_keeps_its_behaviour_on_the_new_pool(network: _Network) -> None:
    limited: list[int] = []
    client = PostJsonClient(
        on_rate_limited=lambda: limited.append(1),
        proxy=_PROXY,
        timeout=httpx.Timeout(0.05),
        limits=httpx.Limits(max_connections=1),
    )
    assert isinstance(client, RenewingClient)
    assert [await _fetch(client), await _fetch(client)] == ["ConnectTimeout", "PoolTimeout"]
    network.down = False
    response = await client.get(_URL, params={"type": "meta"})
    assert (response.status_code, response.request.method) == (200, "POST")
    assert response.request.content == b'{"type":"meta"}'
    assert limited == []
    await client.aclose()


async def test_closing_closes_the_current_pool() -> None:
    client = build_async_client(proxy=None, timeout_s=1, max_connections=1, user_agent="t/0")
    await client.aclose()
    with pytest.raises(RuntimeError, match="closed"):
        await client.get(_URL)
