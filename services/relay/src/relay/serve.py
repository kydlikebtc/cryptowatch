"""`python -m relay serve`：公开应用与写入口两个 uvicorn 服务跑在同一个事件循环里，共享运行时。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Protocol

import uvicorn

from common.logging import get_logger
from relay.ingest import create_ingest_app
from relay.public import create_public_app
from relay.runtime import Runtime

_log = get_logger(__name__)


class ServerLike(Protocol):
    should_exit: bool

    async def serve(self) -> None: ...


def _config(app: object, host: str, port: int) -> uvicorn.Config:
    return uvicorn.Config(
        app,  # type: ignore[arg-type]
        host=host,
        port=port,
        # 客户端 IP 由我们自己按 RELAY_TRUSTED_PROXIES 解析，不让 uvicorn 先改写一遍。
        proxy_headers=False,
        server_header=False,
        lifespan="off",
        # 不用 uvicorn 自带的日志格式：它的日志经根 logger 走 common.logging 的 JSON 输出。
        log_config=None,
    )


def build_servers(runtime: Runtime) -> tuple[uvicorn.Server, uvicorn.Server]:
    """（公开, 写入口）两个尚未启动的服务。"""
    settings = runtime.settings
    public = uvicorn.Server(
        _config(create_public_app(runtime), settings.public_host, settings.public_port)
    )
    ingest = uvicorn.Server(
        _config(create_ingest_app(runtime), settings.ingest_host, settings.ingest_port)
    )
    return public, ingest


async def run_servers(servers: Sequence[ServerLike]) -> None:
    """并行运行全部服务；任何一个退出（收到信号或启动失败）就让其余的也优雅退出。

    Raises:
        Exception: 某个服务异常退出时，等其余服务停下后原样抛出第一个异常。
    """
    tasks = [asyncio.create_task(server.serve()) for server in servers]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for server in servers:
            server.should_exit = True
    results = await asyncio.gather(*tasks, return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result


def serve(runtime: Runtime) -> None:
    """阻塞运行直到收到退出信号。"""
    settings = runtime.settings
    _log.info(
        "serve_starting",
        public=f"{settings.public_host}:{settings.public_port}",
        ingest=f"{settings.ingest_host}:{settings.ingest_port}",
    )
    asyncio.run(run_servers(build_servers(runtime)))
    _log.info("serve_stopped")
