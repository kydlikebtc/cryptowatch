"""两个应用共用的 HTTP 件：统一错误格式、限长读请求体、安全头中间件。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from common.logging import get_logger

_log = get_logger(__name__)

API_PREFIX: Final = "/api/"
_STATUS_ERRORS: Final[Mapping[int, str]] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    413: "payload_too_large",
    415: "unsupported_media_type",
}


class ApiError(Exception):
    """带稳定错误码的 HTTP 错误，统一渲染成 `{"error": "<code>"}`。"""

    def __init__(
        self, status_code: int, error: str, headers: Mapping[str, str] | None = None
    ) -> None:
        super().__init__(error)
        self.status_code = status_code
        self.error = error
        self.headers = dict(headers or {})


def error_response(
    status_code: int, error: str, headers: Mapping[str, str] | None = None
) -> JSONResponse:
    return JSONResponse({"error": error}, status_code=status_code, headers=dict(headers or {}))


async def _on_api_error(_request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, ApiError):  # pragma: no cover - 只会以 ApiError 注册
        raise exc
    return error_response(exc.status_code, exc.error, exc.headers)


async def _on_http_exception(_request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):  # pragma: no cover - 同上
        raise exc
    error = _STATUS_ERRORS.get(exc.status_code, "error")
    return error_response(exc.status_code, error, exc.headers)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _on_api_error)
    app.add_exception_handler(StarletteHTTPException, _on_http_exception)


async def read_body_limited(request: Request, max_bytes: int) -> bytes:
    """读请求体，超过 `max_bytes` 立即中止（先看 Content-Length，再边读边数）。

    Raises:
        ApiError: 413 payload_too_large。
    """
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > max_bytes:
        _log.warning(
            "body_too_large", path=request.url.path, declared=int(declared), limit=max_bytes
        )
        raise ApiError(413, "payload_too_large")
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            _log.warning("body_too_large", path=request.url.path, received=total, limit=max_bytes)
            raise ApiError(413, "payload_too_large")
        chunks.append(chunk)
    return b"".join(chunks)


class SecurityHeadersMiddleware:
    """纯 ASGI 中间件（不缓冲响应体，SSE 可用）：给每个响应补安全头与默认缓存策略。"""

    def __init__(self, app: ASGIApp, *, hsts_max_age_s: int, csp: str) -> None:
        self._app = app
        self._static = {
            "Strict-Transport-Security": f"max-age={hsts_max_age_s}",
            "Content-Security-Policy": csp,
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
        }

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        is_api = str(scope.get("path", "")).startswith(API_PREFIX)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in self._static.items():
                    headers[name] = value
                if is_api and "cache-control" not in headers:
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self._app(scope, receive, send_with_headers)


class ErrorBoundaryMiddleware:
    """兜底：处理函数里漏出来的异常记完整堆栈，对外只回 `{"error":"internal"}`。

    放在安全头中间件里面，这样 500 响应同样带安全头；响应已经开始发送时只能中断连接。
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self._app(scope, receive, tracking_send)
        except Exception:
            _log.exception(
                "unhandled_error",
                method=scope.get("method"),
                path=scope.get("path"),
                response_started=started,
            )
            if started:
                raise
            await error_response(500, "internal")(scope, receive, send)


def install_middleware(app: FastAPI, *, hsts_max_age_s: int, csp: str) -> None:
    """后加的在外层：安全头包住错误兜底，兜底包住路由。"""
    app.add_middleware(ErrorBoundaryMiddleware)
    app.add_middleware(SecurityHeadersMiddleware, hsts_max_age_s=hsts_max_age_s, csp=csp)
