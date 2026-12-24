"""进程内的滚动计数：用户端请求、写入口、登录异常。只在内存里，重启清零；不记订阅码与 IP。

计数是旁路：出了任何错都只记日志，不影响公开口、写入口与登录（规格 08 第 5.2 节）。
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Hashable
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from common.clock import Clock
from common.logging import get_logger

__all__ = [
    "ROUTE_STATIC",
    "ROUTE_UNMATCHED",
    "IngestStats",
    "IngestSummary",
    "LoginEvent",
    "LoginStats",
    "RequestCount",
    "RequestStats",
    "RequestStatsMiddleware",
    "RequestSummary",
    "RollingCounter",
]

_log = get_logger(__name__)

WINDOW_MIN: Final = 60
ROUTE_STATIC: Final = "static"
ROUTE_UNMATCHED: Final = "unmatched"
_MIN_MS: Final = 60_000
_CATCH_ALL: Final = ":path}"  # 兜底路由（`/api/{rest:path}`）不是真的接口
_PROBE_PATH: Final = "/healthz"  # 容器每隔几秒探活一次，数进来会淹没用户的请求


class RollingCounter[K: Hashable]:
    """按分钟分格的计数，只留最近 `minutes` 格（含当前这一格）。线程安全。"""

    def __init__(self, *, minutes: int) -> None:
        if minutes <= 0:
            raise ValueError("minutes 必须为正")
        self._minutes = minutes
        self._cells: dict[int, Counter[K]] = {}  # 第几分钟 -> 各键的次数
        self._lock = threading.Lock()

    @property
    def minutes_held(self) -> int:
        with self._lock:
            return len(self._cells)

    def add(self, key: K, now_ms: int) -> None:
        current = now_ms // _MIN_MS
        with self._lock:
            for minute in [m for m in self._cells if m <= current - self._minutes]:
                del self._cells[minute]
            self._cells.setdefault(current, Counter())[key] += 1

    def totals(self, now_ms: int, *, minutes: int | None = None) -> dict[K, int]:
        """最近 `minutes` 格的合计；不给就是全部保留的格子。没有发生过的键不出现。"""
        current = now_ms // _MIN_MS
        oldest = current - min(minutes or self._minutes, self._minutes) + 1
        with self._lock:
            total: Counter[K] = Counter()
            for minute, cell in self._cells.items():
                if oldest <= minute <= current:
                    total.update(cell)
            return dict(total)

    def window_start(self, now_ms: int) -> int:
        """`totals()` 从哪一刻算起。"""
        return (now_ms // _MIN_MS - self._minutes + 1) * _MIN_MS


class _GuardedCounter[K: Hashable]:
    """给请求路径用的计数：绝不抛异常。出错只在第一次记日志，免得每个请求打一份堆栈。"""

    def __init__(self, name: str) -> None:
        self._name = name
        self._counter: RollingCounter[K] = RollingCounter(minutes=WINDOW_MIN)
        self._failed = False

    @property
    def cells(self) -> RollingCounter[K]:
        return self._counter

    def add(self, key: K, now_ms: int) -> None:
        try:
            self._counter.add(key, now_ms)
        except Exception:
            if not self._failed:
                self._failed = True
                _log.exception("stats_record_failed", stats=self._name)


# ---------------------------------------------------------------- 用户端请求


@dataclass(frozen=True, slots=True)
class RequestCount:
    route: str
    """接口模板，如 `/api/blocks/{name}`；另有 `static`（前端文件）与 `unmatched`（没有这个路径）"""
    status: str
    """状态码类别，如 `2xx`。"""
    count: int


@dataclass(frozen=True, slots=True)
class RequestSummary:
    since_ms: int
    """从哪一刻算起：不会早于进程启动。"""
    window_min: int
    rows: tuple[RequestCount, ...]


class RequestStats:
    """用户端请求按「接口模板 × 状态码类别」计数，保留最近 60 分钟。"""

    def __init__(self, *, started_ms: int) -> None:
        self._started_ms = started_ms
        self._counts: _GuardedCounter[tuple[str, str]] = _GuardedCounter("requests")

    def record(self, route: str, status: int, now_ms: int) -> None:
        """绝不抛异常。"""
        self._counts.add((route, f"{status // 100}xx"), now_ms)

    def summary(self, now_ms: int) -> RequestSummary:
        cells = self._counts.cells
        rows = (
            RequestCount(route, status, count)
            for (route, status), count in sorted(cells.totals(now_ms).items())
        )
        return RequestSummary(
            since_ms=max(self._started_ms, cells.window_start(now_ms)),
            window_min=WINDOW_MIN,
            rows=tuple(rows),
        )


def _route_of(scope: Scope) -> str:
    """命中的接口模板。只有模板，不含真实路径：键的数量有上限，也不会带进用户输入。"""
    template = getattr(scope.get("route"), "path", None)
    if isinstance(template, str) and not template.endswith(_CATCH_ALL):
        return template
    is_static = template is None and isinstance(scope.get("endpoint"), StaticFiles)
    return ROUTE_STATIC if is_static else ROUTE_UNMATCHED


class RequestStatsMiddleware:
    """在响应开始时计数：事件流几小时不结束，等结束再数就看不到它。

    放在最外层，这样兜底的 500 也数得到。路由在里层匹配，结果写在同一个 scope 里。
    """

    def __init__(self, app: ASGIApp, *, stats: RequestStats, clock: Clock) -> None:
        self._app = app
        self._stats = stats
        self._clock = clock

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") == _PROBE_PATH:
            await self._app(scope, receive, send)
            return

        async def counting_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                self._stats.record(_route_of(scope), int(message["status"]), self._clock.now_ms())
            await send(message)

        await self._app(scope, receive, counting_send)


# ---------------------------------------------------------------- 写入口


@dataclass(frozen=True, slots=True)
class IngestSummary:
    since_ms: int
    """从哪一刻算起：不会早于进程启动。"""
    window_min: int
    accepted: tuple[tuple[str, int], ...]
    """（块名, 次数）；实时价记在 `price` 名下。原样重发也算一次。"""
    rejected: tuple[tuple[tuple[int, str], int], ...]
    """（（状态码, 错误码）, 次数）：写入口应用的全部 4xx / 5xx 响应。"""


class IngestStats:
    """写入口接受与拒绝的次数，保留最近 60 分钟。

    块与实时价都计，两边才是同一批请求，算出来的拒绝比例才有意义。
    """

    def __init__(self, *, started_ms: int) -> None:
        self._started_ms = started_ms
        self._accepted: _GuardedCounter[str] = _GuardedCounter("ingest_accepted")
        self._rejected: _GuardedCounter[tuple[int, str]] = _GuardedCounter("ingest_rejected")

    def accept(self, name: str, now_ms: int) -> None:
        """绝不抛异常。"""
        self._accepted.add(name, now_ms)

    def reject(self, status: int, error: str, now_ms: int) -> None:
        """绝不抛异常。"""
        self._rejected.add((status, error), now_ms)

    def summary(self, now_ms: int) -> IngestSummary:
        accepted, rejected = self._accepted.cells, self._rejected.cells
        return IngestSummary(
            since_ms=max(self._started_ms, accepted.window_start(now_ms)),
            window_min=WINDOW_MIN,
            accepted=tuple(sorted(accepted.totals(now_ms).items())),
            rejected=tuple(sorted(rejected.totals(now_ms).items())),
        )


# ---------------------------------------------------------------- 登录异常


class LoginEvent(StrEnum):
    """审计表里查不出、或只在日志里有的登录异常。"""

    RATE_LIMITED_IP = "rate_limited_ip"
    RATE_LIMITED_GLOBAL = "rate_limited_global"  # 全局名额用满，来源近期又没有登录过
    RATE_LIMITED_RESERVED = "rate_limited_reserved"  # 近期登录过的来源，预留名额也用完了
    CLIENT_IP_LOST = "client_ip_lost"  # 代理没有透传真实来源；每个这样的请求记一次
    ADMIN_INVALID_TOKEN = "admin_invalid_token"  # noqa: S105  事件名，不是口令
    ADMIN_RATE_LIMITED = "admin_rate_limited"


class LoginStats:
    """登录异常的次数，保留最近 60 分钟；给运维告警用。"""

    def __init__(self) -> None:
        self._counts: _GuardedCounter[LoginEvent] = _GuardedCounter("logins")

    def record(self, event: LoginEvent, now_ms: int) -> None:
        """绝不抛异常。"""
        self._counts.add(event, now_ms)

    def count(self, event: LoginEvent, now_ms: int, *, minutes: int) -> int:
        """最近 `minutes` 分钟（按整分钟分格，含当前这一格）发生了几次；最多回看 60 分钟。"""
        return self._counts.cells.totals(now_ms, minutes=minutes).get(event, 0)
