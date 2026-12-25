"""`python -m relay serve`：公开应用、写入口与可选的管理应用跑在同一个事件循环里，共享运行时。

归档与管理后台只在这里按配置接上（P4 规格 1.5）：

- `RELAY_ARCHIVE_ENABLED`：归档观察者挂到写入口；`RELAY_HISTORY_ENABLED` 时公开应用多两条回放路由；
- `RELAY_ADMIN_TOKEN` 设了才有第三个服务，管理路由只在它自己的端口上。

运维告警（P5 规格 5.2，`RELAY_OPS_ENABLED`）是单独一个后台线程，不占端口；它没能启动也不影响服务。

归档与管理后台都关掉时就是原来的两个服务。模块级的 `relay.public:app` / `relay.ingest:app`
不经过这里，没有归档、回放、管理后台与运维告警。

停机顺序：全部服务停下 → 让运维告警开始收尾 → 「块已接受」的通知送完 → 管理后台写完 → 归档落完 →
等运维告警发完积压的消息 → 关登录库 → 重放信号。
"""

from __future__ import annotations

import asyncio
import signal
import threading
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from types import FrameType
from typing import Final, Protocol, cast

import uvicorn
from fastapi import APIRouter, FastAPI
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from common.logging import get_logger
from relay.accesslog import quiet_blocks_access, quiet_ingest_access
from relay.admin import build as build_admin
from relay.archive import ArchiveHandle
from relay.archive import build as build_archive
from relay.archive.store import ArchiveError
from relay.config import ConfigError
from relay.hooks import BlockNotifier
from relay.ingest import create_ingest_app
from relay.opsalert.runner import build as build_ops
from relay.public import create_public_app
from relay.runtime import Runtime

_log = get_logger(__name__)

# 停机时最多等在途请求多久。事件流不会自己结束，没有这个上限，只要有一个页面开着就停不下来，
# 最后被强杀，归档与审计都来不及收尾。
SHUTDOWN_GRACE_S: Final = 3
NOTIFY_DRAIN_S: Final = 5.0  # 停服务后最多等积压的「块已接受」通知多久
_STOP_SIGNALS: Final = (signal.SIGINT, signal.SIGTERM)


class ServerLike(Protocol):
    should_exit: bool

    async def serve(self) -> None: ...


class _Server(uvicorn.Server):
    """不自己接管信号，由 `_stop_on_signals` 统一处理。

    uvicorn 默认每个服务各装一套处理函数，退出时再把信号抛一次：SIGTERM 的默认动作是立刻结束进程，
    会抢在归档收尾之前；几个服务先后退出时，还会把别人的处理函数装回来。
    """

    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


class CutAtShutdown:
    """停机到了 `SHUTDOWN_GRACE_S`，uvicorn 会取消还开着的请求；把已经开始的响应正常收尾。

    否则每个开着页面的用户都会在日志里留下一份堆栈，浏览器看到的也是断线而不是流结束。
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self._app(scope, receive, tracking_send)
        except asyncio.CancelledError:
            if not started:
                raise
            _log.info("response_cut_at_shutdown", path=scope.get("path"))
            await send({"type": "http.response.body", "body": b"", "more_body": False})


def _server(app: ASGIApp, host: str, port: int) -> uvicorn.Server:
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        # 客户端 IP 由我们自己按 RELAY_TRUSTED_PROXIES 解析，不让 uvicorn 先改写一遍。
        proxy_headers=False,
        server_header=False,
        lifespan="off",
        # 不用 uvicorn 自带的日志格式：它的日志经根 logger 走 common.logging 的 JSON 输出。
        log_config=None,
        timeout_graceful_shutdown=SHUTDOWN_GRACE_S,
    )
    return _Server(config)


def build_servers(
    runtime: Runtime, history: APIRouter | None = None
) -> tuple[uvicorn.Server, uvicorn.Server]:
    """（公开, 写入口）两个尚未启动的服务；`history` 是要挂到公开应用上的回放路由。"""
    settings = runtime.settings
    public_app = create_public_app(runtime, history)
    public_app.add_middleware(CutAtShutdown)  # 最外层；只有公开应用有长时间不结束的响应
    public = _server(public_app, settings.public_host, settings.public_port)
    ingest = _server(create_ingest_app(runtime), settings.ingest_host, settings.ingest_port)
    return public, ingest


def _build_archive(runtime: Runtime) -> ArchiveHandle | None:
    if not runtime.settings.archive_enabled:
        return None
    try:
        return build_archive(runtime.settings, clock=runtime.clock)
    except ArchiveError as exc:
        raise ConfigError("配置错误: RELAY_ARCHIVE_DB_URL（不是合法的数据库地址）") from exc


def _drain_notifications(ingest: uvicorn.Server) -> None:
    """等写入口把已接受的块都告诉各观察者。要在写入口停下之后、观察者关闭之前做。"""
    notifier: BlockNotifier = cast(FastAPI, ingest.config.app).state.block_notifier
    if not notifier.wait_idle(NOTIFY_DRAIN_S):
        _log.warning("block_notify_drain_timeout", timeout_s=NOTIFY_DRAIN_S)


@contextmanager
def assemble(runtime: Runtime) -> Iterator[tuple[uvicorn.Server, ...]]:
    """按配置装配（公开, 写入口[, 管理]）几个尚未启动的服务；离开时收尾，此前服务应已全部停下。

    中途装配失败或收尾时某一步抛错，其余已经启动的部分照样关闭。

    Raises:
        ConfigError: `RELAY_ARCHIVE_DB_URL` 不是合法的数据库地址。
        DatabaseError: 管理后台建表失败。
        RuntimeError: 静态目录已设置但不是目录。
    """
    settings = runtime.settings
    with ExitStack() as cleanup:  # 后登记的先执行
        ops = build_ops(runtime)
        if ops is not None:
            cleanup.callback(ops.close)
        archive = _build_archive(runtime)
        if archive is not None:
            cleanup.callback(archive.close)
        admin = None if settings.admin_token is None else build_admin(runtime, settings)
        if admin is not None:
            cleanup.callback(admin.close)

        observers = tuple(h.observer for h in (archive, admin) if h is not None)
        history = archive.router if archive is not None and settings.history_enabled else None
        public, ingest = build_servers(replace(runtime, observers=observers), history)
        cleanup.callback(_drain_notifications, ingest)
        if ops is not None:
            cleanup.callback(ops.request_stop)
        if admin is None:
            yield public, ingest
        else:
            yield public, ingest, _server(admin.app, settings.admin_host, settings.admin_port)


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


@contextmanager
def _stop_on_signals(servers: Sequence[uvicorn.Server]) -> Iterator[list[signal.Signals]]:
    """收到 SIGINT / SIGTERM 就让全部服务优雅退出；重复收到没有别的效果，停机本来就有上限。

    产出一个列表，里面是实际收到的信号。信号只能在主线程接管，别的线程里不做任何事。
    """
    received: list[signal.Signals] = []

    def on_signal(signum: int, _frame: FrameType | None) -> None:
        received.append(signal.Signals(signum))
        for server in servers:
            server.should_exit = True

    if threading.current_thread() is not threading.main_thread():
        yield received
        return
    previous = {signum: signal.signal(signum, on_signal) for signum in _STOP_SIGNALS}
    try:
        yield received
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _log_starting(runtime: Runtime, servers: Sequence[uvicorn.Server]) -> None:
    settings = runtime.settings
    names = ("public", "ingest", "admin")
    _log.info(
        "serve_starting",
        **{n: f"{s.config.host}:{s.config.port}" for n, s in zip(names, servers, strict=False)},
        admin_enabled=settings.admin_token is not None,
        archive_enabled=settings.archive_enabled,
        history_enabled=settings.archive_enabled and settings.history_enabled,
        ops_alerts=runtime.ops_status.get().running,
    )


def serve(runtime: Runtime) -> None:
    """阻塞运行直到收到退出信号，收尾之后再把信号按原来的方式重放。

    所以 Ctrl-C 仍以 `KeyboardInterrupt` 返回给调用方，SIGTERM 仍以 143 结束进程——
    后者不会再回到调用方，登录库在这里先关掉（可重复关闭）。

    Raises:
        ConfigError: 归档库地址非法。
        DatabaseError: 管理后台建表失败。
        KeyboardInterrupt: 收到 Ctrl-C。
    """
    with assemble(runtime) as servers:
        _log_starting(runtime, servers)
        quiet_pushes = quiet_ingest_access(enabled=not runtime.settings.ingest_access_log)
        quiet_reads = quiet_blocks_access(enabled=not runtime.settings.blocks_access_log)
        with _stop_on_signals(servers) as received, quiet_pushes, quiet_reads:
            asyncio.run(run_servers(servers))
        _log.info("serve_cleaning_up", signals=[s.name for s in received])
    _log.info("serve_stopped")
    if received:
        runtime.close()
        signal.raise_signal(received[0])
