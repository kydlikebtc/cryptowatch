"""会自己换连接池的 httpx 客户端：补上 `httpcore` 在代理隧道上漏连接的缺口。

`httpcore`（1.0.9）经 HTTP 代理访问 HTTPS 时，若隧道已建好而 TLS 握手失败，那条连接既不关闭
也不归还，一直占着连接池的一个名额。失败次数攒到池上限之后，即使网络恢复，每个请求也只会得到
`PoolTimeout`，对应的数据源从此停更，直到重启进程。出站代理除了配置项，还可能来自环境变量或
系统设置（httpx 默认读取）。

前提是调用方把并发压在池上限以内（`HttpClient` 按主机限并发，本服务每个客户端只访问一个主机），
所以取不到连接只可能是名额漏掉了：换一个新的连接池，并关掉旧的（漏掉的套接字随之释放）。
本次请求仍按 `PoolTimeout` 失败，由上层照常退避重试。
"""

from __future__ import annotations

from typing import Any, Final

import httpx

from common.logging import get_logger

__all__ = ["RenewingClient", "build_async_client"]

_log: Final = get_logger(__name__)


class RenewingClient(httpx.AsyncClient):
    """用法与 `httpx.AsyncClient` 相同；真正收发的是内部的客户端，取连接超时后整个换新。"""

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self._options = options
        self._active = httpx.AsyncClient(**options)
        self._replaced = 0

    async def send(self, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        """发送一个请求（`get` / `post` / `stream` 都经过这里）。"""
        used = self._active
        try:
            return await used.send(request, **kwargs)
        except httpx.PoolTimeout:
            await self._replace(used, request.url.host)
            raise

    async def _replace(self, used: httpx.AsyncClient, host: str) -> None:
        if used is not self._active:
            return  # 同一个池上的另一个请求已经换过了
        self._active = httpx.AsyncClient(**self._options)
        self._replaced += 1
        _log.warning("http_pool_replaced", host=host, replaced=self._replaced)
        await used.aclose()

    async def aclose(self) -> None:
        """关闭内部客户端与自身；之后再发请求会报错。"""
        await self._active.aclose()
        await super().aclose()


def build_async_client(
    *, proxy: str | None, timeout_s: float, max_connections: int, user_agent: str
) -> httpx.AsyncClient:
    """参数与 `netkit.build_async_client` 相同，返回会自己换连接池的客户端。

    Args:
        proxy: 出站代理；None 时仍按 httpx 的默认读取环境变量与系统代理。
        timeout_s: 连接 / 读 / 写 / 取连接各阶段的超时，秒。
        max_connections: 连接池上限；调用方的并发不许超过它。
        user_agent: `User-Agent` 头。
    """
    return RenewingClient(
        proxy=proxy,
        timeout=httpx.Timeout(timeout_s),
        limits=httpx.Limits(
            max_connections=max_connections, max_keepalive_connections=max_connections
        ),
        headers={"User-Agent": user_agent},
    )
