"""回放接口（P4 规格第 11 节）：公开应用新增的两条路由，都要登录，按会话限速。

由 `relay.archive.build` 造出 `APIRouter`，收尾接线把它挂到公开应用上，
位置在既有的 `/api/{rest:path}` 兜底路由之前。
"""

from __future__ import annotations

import re
import sys
from typing import Final

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from common.logging import get_logger
from contract import BLOCK_SPECS
from relay.archive.store import ArchiveError, ArchiveStore
from relay.auth import AuthContext
from relay.config import Settings
from relay.httpkit import ApiError
from relay.public import Authed
from relay.ratelimit import LoginRateLimiter
from relay.runtime import Runtime

_log = get_logger(__name__)

HISTORY_PATH: Final = "/api/history"
GENERATED_HEADER: Final = "X-Snapshot-Generated-Ms"
LAST_SEEN_HEADER: Final = "X-Snapshot-Last-Seen-Ms"
_AT_PATTERN: Final = re.compile(r"[0-9]{1,15}")  # 上限约三万年后，仍在 JS 安全整数内
_RATE_WINDOW_S: Final = 60
_MINUTE_MS: Final = 60_000
_DAY_MS: Final = 86_400_000
# 允许回看的下限随时间前移：索引里的起点比它晚这么多，
# 页面拿到范围之后停留一会儿再滑到最左端也不会被拒（页面自己每 5 分钟重读一次索引）。
_INDEX_MARGIN_MS: Final = 10 * _MINUTE_MS


def _parse_at(request: Request) -> int:
    raw = request.query_params.get("at", "")
    if not _AT_PATTERN.fullmatch(raw):
        raise ApiError(400, "bad_at")
    return int(raw)


def _index_since(earliest_ms: int) -> int:
    """索引从哪一刻列起：下限加余量，向上取整到分钟。"""
    return -(-(earliest_ms + _INDEX_MARGIN_MS) // _MINUTE_MS) * _MINUTE_MS


class _HistoryApi:
    """两个处理函数与它们共用的依赖。都是同步函数：FastAPI 放到线程池里跑，查库不占事件循环。"""

    def __init__(self, store: ArchiveStore, settings: Settings) -> None:
        self._store = store
        self._max_age_ms = settings.history_max_days * _DAY_MS
        # 复用登录的滑动窗口限速器：桶键换成会话号；全局那一档不设限。
        self._limiter = LoginRateLimiter(
            ip_limit=settings.history_rate_per_min,
            global_limit=sys.maxsize,
            window_s=_RATE_WINDOW_S,
        )

    def get_snapshot(self, name: str, request: Request, context: Authed) -> Response:
        earliest_ms = self._admit(request, context)
        if name not in BLOCK_SPECS:
            raise ApiError(404, "unknown_block")
        at_ms = _parse_at(request)
        if at_ms < earliest_ms:
            raise ApiError(403, "out_of_range")
        try:
            found = self._store.snapshot_at(name, at_ms)
        except ArchiveError as exc:
            raise _unavailable("snapshot", exc) from exc
        if found is None:
            raise ApiError(404, "no_snapshot")
        _log.debug(
            "history_served",
            block=name,
            at_ms=at_ms,
            generated_ms=found.generated_ms,
            last_seen_ms=found.last_seen_ms,
        )
        headers = {
            GENERATED_HEADER: str(found.generated_ms),
            LAST_SEEN_HEADER: str(found.last_seen_ms),
        }
        return Response(found.body, media_type="application/json", headers=headers)

    def get_index(self, request: Request, context: Authed) -> JSONResponse:
        earliest_ms = self._admit(request, context)
        try:
            spans = self._store.spans(sorted(BLOCK_SPECS), since_ms=_index_since(earliest_ms))
        except ArchiveError as exc:
            raise _unavailable("index", exc) from exc
        blocks = [
            {"name": s.name, "first_ms": s.first_ms, "last_ms": s.last_ms, "count": s.count}
            for s in spans
        ]
        first_ms = min((s.first_ms for s in spans), default=None)
        last_ms = max((s.last_ms for s in spans), default=None)
        return JSONResponse({"range": {"first_ms": first_ms, "last_ms": last_ms}, "blocks": blocks})

    def _admit(self, request: Request, context: AuthContext) -> int:
        """按会话限速；放行则返回此刻允许回看的最早时刻。"""
        runtime: Runtime = request.app.state.runtime
        now_ms = runtime.clock.now_ms()
        decision = self._limiter.check_and_record(f"session:{context.session.id}", now_ms)
        if not decision.allowed:
            _log.warning(
                "history_rate_limited",
                session_id=context.session.id,
                retry_after_s=decision.retry_after_s,
            )
            raise ApiError(429, "rate_limited", {"Retry-After": str(decision.retry_after_s)})
        return now_ms - self._max_age_ms


def _unavailable(operation: str, exc: ArchiveError) -> ApiError:
    _log.error("history_archive_unavailable", operation=operation, error=str(exc))
    return ApiError(503, "archive_unavailable")


def create_history_router(store: ArchiveStore, settings: Settings) -> APIRouter:
    api = _HistoryApi(store, settings)
    router = APIRouter()
    # `index` 必须在前：否则会被 `{name}` 当成块名。
    router.add_api_route(f"{HISTORY_PATH}/index", api.get_index, methods=["GET"])
    router.add_api_route(f"{HISTORY_PATH}/{{name}}", api.get_snapshot, methods=["GET"])
    return router
