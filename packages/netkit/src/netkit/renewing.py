"""会自己换连接池的 httpx 客户端：补上 `httpcore` 在代理隧道上漏连接的缺口。

`httpcore`（1.0.9）经 HTTP 代理访问 HTTPS 时，若隧道已建好而 TLS 握手失败，那条连接既不关闭
也不归还，一直占着连接池的一个名额。失败次数攒到池上限之后，即使网络恢复，每个请求也只会得到
`PoolTimeout`，对应的数据源从此停更，直到重启进程。出站代理除了配置项，还可能来自环境变量或
系统设置（httpx 默认读取）。

办法：换一个新的连接池，旧池退役。本次请求仍按原来的异常失败，由上层照常退避重试。两种情况会换：

- 取连接超时：名额已经漏光，或者排队太久；
- 同一个池上「可能漏了名额」的请求（建连失败、中途被取消）攒到池上限的一半。只漏一部分时剩下的名额
  还能轮转，等不到取连接超时，吞吐却一直上不去；外层时限比取连接超时短时，请求又总是先被取消。

两种都可能误判（正常排队、对端真的拒绝连接），这时旧池里还有别的请求在途。所以旧池不当场关，
等用着它的最后一个请求结束再关（漏掉的名额随之释放）；误判的代价只是多建几条连接。
流式请求（`stream=True`）在拿到响应头时就算结束，之后的读取不受这层保护：要用流式的调用方请独占客户端。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Final

import httpx

from common.logging import get_logger

__all__ = ["RenewingClient"]

_log: Final = get_logger(__name__)

_SUSPECT_SHARE: Final = 0.5
"""疑似漏掉的名额占到池上限的这个比例就换池（自定基线）。"""
_HTTPX_DEFAULT_MAX: Final = 100
"""没有给 `limits` 时 httpx 自己用的连接上限。"""


@dataclass(slots=True, eq=False)
class _Pool:
    """一代连接池、正在用它的请求数，以及可能漏掉名额的次数。"""

    client: httpx.AsyncClient
    in_flight: int = 0
    suspects: int = 0


def _suspect_limit(limits: httpx.Limits | None) -> float:
    """疑似漏掉多少个名额就换池；没有上限的池不会占满，永远不换。"""
    maximum = _HTTPX_DEFAULT_MAX if limits is None else limits.max_connections
    return float("inf") if maximum is None else max(1, int(maximum * _SUSPECT_SHARE))


class RenewingClient(httpx.AsyncClient):
    """用法与 `httpx.AsyncClient` 相同；真正收发的是内部的客户端，名额可能漏掉时换新。"""

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self._options = options
        self._suspect_limit = _suspect_limit(options.get("limits"))
        self._pool = _Pool(httpx.AsyncClient(**options))
        self._retired: set[_Pool] = set()
        self._replaced = 0
        self._shut = False

    async def send(self, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        """发送一个请求（`get` / `post` / `stream` 都经过这里）。"""
        if self._shut:
            raise RuntimeError("Cannot send a request, as the client has been closed.")
        pool = self._pool
        pool.in_flight += 1
        try:
            response = await pool.client.send(request, **kwargs)
        except httpx.PoolTimeout:
            self._retire(pool, request.url.host, "pool_timeout")
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout, asyncio.CancelledError):
            pool.suspects += 1
            if pool.suspects >= self._suspect_limit:
                self._retire(pool, request.url.host, "suspected_leaks")
            raise
        finally:
            pool.in_flight -= 1
            await self._close_if_drained(pool)
        # 请求由外层拼好，Cookie 却存进了内层；抄回来，下一个请求才带得上。
        for hop in (*response.history, response):
            self.cookies.extract_cookies(hop)
        return response

    def _retire(self, pool: _Pool, host: str, reason: str) -> None:
        if self._shut or pool is not self._pool:
            return  # 已经关闭，或同一个池上的另一个请求已经换过了
        self._pool = _Pool(httpx.AsyncClient(**self._options))
        self._retired.add(pool)
        self._replaced += 1
        _log.warning(
            "http_pool_replaced",
            host=host,
            reason=reason,
            replaced=self._replaced,
            suspects=pool.suspects,
            in_flight=pool.in_flight - 1,  # 不算刚刚失败的这一个
        )

    async def _close_if_drained(self, pool: _Pool) -> None:
        if pool.in_flight == 0 and pool in self._retired:
            self._retired.discard(pool)
            await pool.client.aclose()

    async def aclose(self) -> None:
        """关闭各代连接池与自身；之后再发请求会报错。"""
        self._shut = True
        retired, self._retired = self._retired, set()
        for pool in (self._pool, *retired):
            await pool.client.aclose()
        await super().aclose()

    async def __aexit__(self, *_exc: object) -> None:
        """`async with` 退出时也要关内部的连接池（httpx 自己只关外层那一套）。"""
        await self.aclose()
