"""写入口留给归档与管理后台的旁路：块被接受后的通知、写入口计数（P4 规格 1.5）。

两个模块各给一个装配入口，由收尾接线（R2）调用，本文件只定接口：

- `relay.archive.build(settings) -> ArchiveHandle{observer, router, close()}`
- `relay.admin.build(runtime, settings) -> AdminHandle{app, observer, close()}`

约定：

- 顺序：先 `build_runtime`，再构造两个句柄，最后用 `dataclasses.replace(runtime, observers=(...))`
  挂上观察者，并用替换后的运行时创建写入口。`replace` 共享 `db` / `auth` / `blocks` /
  `broadcaster` / `ingest_stats` 这些对象，所以管理应用拿着替换前的 `runtime` 也读得到实时状态；
  但它看到的 `runtime.observers` 是空的，不要依赖那个字段。
- `on_accepted` 在专用的后台线程里被调用（不是事件循环线程），全部观察者共用、逐块依次执行；
  这个线程会随队列清空而结束、下次再新建：不能碰 asyncio 对象，数据库连接不要绑死在某个线程上。
- 只有真正改变了当前块的写入才通知；内容与生成时刻都没变的重发不通知。
- 通知器在写入口应用的 `app.state.block_notifier`。退出时先停服务，再调它的 `wait_idle`，
  再各自 `close()`，最后 `runtime.close()`。
"""

from __future__ import annotations

import json
import threading
import time
from collections import Counter, deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final, Protocol

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from common.logging import get_logger
from relay.blocks import StoredBlock

__all__ = ["BlockNotifier", "BlockObserver", "IngestStats", "RejectionCounterMiddleware"]

_log = get_logger(__name__)

THREAD_NAME: Final = "relay-block-observers"
UNKNOWN_ERROR: Final = "unknown"
_FIRST_ERROR_STATUS: Final = 400
_MAX_PENDING: Final = 64  # 观察者卡住时最多压着多少个块：信封可能有几百 KB，不能无限攒
_SLOW_MS: Final = 200
_MS: Final = 1000


class BlockObserver(Protocol):
    """块被接受并广播之后的旁路通知。"""

    def on_accepted(self, block: StoredBlock) -> None:
        """必须立即返回（入队即可）、绝不抛异常。

        违反约定也不影响写入响应（见 `BlockNotifier`），但会拖慢其他观察者，积压过多时丢通知。
        """


@dataclass
class IngestStats:
    """进程内计数，重启清零。

    只在事件循环线程里累加；别的线程要遍历时先 `dict(...)` 复制一份。
    `accepted` 只数块（不含实时价），原样重发也算一次；
    `rejected` 数写入口应用的全部 4xx / 5xx 响应（含实时价）。
    """

    accepted: Counter[str] = field(default_factory=Counter)  # 按块名
    rejected: Counter[tuple[int, str]] = field(default_factory=Counter)  # 按（状态码, 错误码）


class BlockNotifier:
    """把「块已接受」依次告诉各个观察者，与事件循环隔离。

    `notify` 只入队：观察者抛异常只记日志，卡住时只占一条有界队列，满了丢弃新通知并计数。
    后台线程按需启动、队列空了就结束，所以没有需要关闭的东西；没有观察者时什么都不做。
    """

    def __init__(
        self, observers: Sequence[BlockObserver], *, max_pending: int = _MAX_PENDING
    ) -> None:
        self._observers = tuple(observers)
        self._max_pending = max_pending
        self._state = threading.Condition()
        self._pending: deque[StoredBlock] = deque()
        self._running = False
        self._dropped = 0

    @property
    def dropped(self) -> int:
        """因队列已满而没有送出的通知数。"""
        return self._dropped

    def notify(self, block: StoredBlock) -> None:
        """入队后立即返回，不抛异常。"""
        if not self._observers:
            return
        with self._state:
            pending = len(self._pending)
            accepted = pending < self._max_pending
            if accepted:
                self._pending.append(block)
            else:
                self._dropped += 1
            must_start = not self._running
            self._running = True
        if not accepted:
            _log.warning(
                "block_notify_dropped",
                block=block.name,
                generated_ms=block.generated_ms,
                pending=pending,
                dropped_total=self._dropped,
            )
        if must_start:
            self._start_worker()

    def wait_idle(self, timeout_s: float) -> bool:
        """阻塞等到积压全部送完；超时返回 False。退出流程与测试用，不要在事件循环里直接调。"""
        with self._state:
            return self._state.wait_for(lambda: not self._running and not self._pending, timeout_s)

    def _start_worker(self) -> None:
        try:
            threading.Thread(target=self._drain, name=THREAD_NAME, daemon=True).start()
        except RuntimeError:
            # 起不了线程（资源耗尽或进程正在退出）：块留在队列里，下一次通知时再试。
            _log.exception("block_notify_thread_failed")
            with self._state:
                self._running = False

    def _drain(self) -> None:
        while (block := self._take()) is not None:
            for observer in self._observers:
                _call_observer(observer, block)

    def _take(self) -> StoredBlock | None:
        with self._state:
            if self._pending:
                return self._pending.popleft()
            self._running = False
            self._state.notify_all()
            return None


def _call_observer(observer: BlockObserver, block: StoredBlock) -> None:
    name = type(observer).__name__
    started = time.perf_counter()
    try:
        observer.on_accepted(block)
    except Exception:
        _log.exception(
            "block_observer_failed",
            observer=name,
            block=block.name,
            generated_ms=block.generated_ms,
        )
    elapsed_ms = int((time.perf_counter() - started) * _MS)
    if elapsed_ms >= _SLOW_MS:
        _log.warning("block_observer_slow", observer=name, block=block.name, elapsed_ms=elapsed_ms)


def _error_code(body: bytes) -> str:
    """从 `{"error": "<code>"}` 里取错误码；不是这种格式的一律记成 unknown。"""
    try:
        data = json.loads(body)
    except ValueError:
        return UNKNOWN_ERROR
    code = data.get("error") if isinstance(data, dict) else None
    return code if isinstance(code, str) else UNKNOWN_ERROR


class RejectionCounterMiddleware:
    """按响应的状态码与错误码累计拒绝次数；响应原样转发。

    放在最外层，这样兜底的 500 `internal` 与框架给的 404 / 405 也数得到。
    """

    def __init__(self, app: ASGIApp, *, stats: IngestStats) -> None:
        self._app = app
        self._stats = stats

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        status = 0
        body = b""

        async def counting_send(message: Message) -> None:
            nonlocal status, body
            if message["type"] == "http.response.start":
                status = int(message["status"])
            elif message["type"] == "http.response.body" and status >= _FIRST_ERROR_STATUS:
                body += message.get("body", b"")
                if not message.get("more_body", False):
                    self._stats.rejected[(status, _error_code(body))] += 1
            await send(message)

        await self._app(scope, receive, counting_send)
