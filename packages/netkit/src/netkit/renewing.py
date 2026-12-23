"""会自己换连接池的 httpx 客户端：补上 `httpcore` 在代理隧道上漏连接的缺口。

`httpcore`（1.0.9）经 HTTP 代理访问 HTTPS 时，若隧道已建好而 TLS 握手失败，那条连接既不关闭
也不归还，一直占着连接池的一个名额。失败次数攒到池上限之后，即使网络恢复，每个请求也只会得到
`PoolTimeout`，对应的数据源从此停更，直到重启进程。出站代理除了配置项，还可能来自环境变量或
系统设置（httpx 默认读取）。

办法：取连接超时就换一个新的连接池，旧池退役。本次请求仍按 `PoolTimeout` 失败，由上层照常退避重试。

取连接超时也可能只是并发高于池上限、正常排队排久了，这时旧池里还有别的请求在途。所以旧池不当场关，
等用着它的最后一个请求结束再关（漏掉的名额随之释放）；误判的代价只是多建几条连接。
流式请求（`stream=True`）在拿到响应头时就算结束，之后的读取不受这层保护：要用流式的调用方请独占客户端。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

import httpx

from common.logging import get_logger

__all__ = ["RenewingClient"]

_log: Final = get_logger(__name__)


@dataclass(slots=True, eq=False)
class _Pool:
    """一代连接池，以及正在用它的请求数。"""

    client: httpx.AsyncClient
    in_flight: int = 0


class RenewingClient(httpx.AsyncClient):
    """用法与 `httpx.AsyncClient` 相同；真正收发的是内部的客户端，取连接超时后换新。"""

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self._options = options
        self._pool = _Pool(httpx.AsyncClient(**options))
        self._retired: set[_Pool] = set()
        self._replaced = 0

    async def send(self, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        """发送一个请求（`get` / `post` / `stream` 都经过这里）。"""
        pool = self._pool
        pool.in_flight += 1
        try:
            return await pool.client.send(request, **kwargs)
        except httpx.PoolTimeout:
            self._retire(pool, request.url.host)
            raise
        finally:
            pool.in_flight -= 1
            await self._close_if_drained(pool)

    def _retire(self, pool: _Pool, host: str) -> None:
        if pool is not self._pool:
            return  # 同一个池上的另一个请求已经换过了
        self._pool = _Pool(httpx.AsyncClient(**self._options))
        self._retired.add(pool)
        self._replaced += 1
        _log.warning(
            "http_pool_replaced",
            host=host,
            replaced=self._replaced,
            in_flight=pool.in_flight - 1,  # 不算刚刚超时的这一个
        )

    async def _close_if_drained(self, pool: _Pool) -> None:
        if pool.in_flight == 0 and pool in self._retired:
            self._retired.discard(pool)
            await pool.client.aclose()

    async def aclose(self) -> None:
        """关闭各代连接池与自身；之后再发请求会报错。"""
        retired, self._retired = self._retired, set()
        for pool in (self._pool, *retired):
            await pool.client.aclose()
        await super().aclose()
