"""公开应用（规格 5.1）：登录 / 登出 / me / 块 / 最新价 / SSE / 健康检查，可选托管前端。

`create_public_app(runtime)` 是工厂；模块属性 `app` 惰性地用进程级默认运行时创建，
供 `uvicorn relay.public:app` 使用（正式运行请用 `python -m relay serve`，两个应用才共享内存）。

历史快照回放的路由（P4 规格第 11 节）由 `relay.serve` 当参数传进来：归档包的路由要用这里的
会话校验，本模块不能反过来导入它。
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response, StreamingResponse

from common.logging import get_logger
from contract import BLOCK_SPECS, PriceTick
from relay.auth import AuthContext, LoginOutcome
from relay.broadcast import BlockEvent
from relay.counters import LoginEvent, RequestStatsMiddleware
from relay.httpkit import (
    ApiError,
    install_error_handlers,
    install_middleware,
    read_body_limited,
)
from relay.models import LoginResult
from relay.netutil import (
    etag_matches,
    ip_in_networks,
    is_internal_ip,
    is_json_content_type,
    origin_matches_host,
    resolve_client_ip,
)
from relay.runtime import Runtime, get_default_runtime
from relay.sse import event_stream
from relay.static import SpaStaticFiles

_log = get_logger(__name__)

COOKIE_NAME: Final = "sid"
_MS: Final = 1000
_BLOCK_CACHE: Final = "no-cache"
GENERATED_HEADER: Final = "X-Generated-Ms"
_STREAM_RETRY_AFTER_S: Final = "5"
_SYMBOL_PATTERN: Final = re.compile(r"^[A-Z0-9]{1,20}$")  # 与契约的 Symbol 一致


def iso_utc(ms: int) -> str:
    """UTC 毫秒 → `2027-01-15T08:00:00Z`（秒精度）。"""
    return datetime.fromtimestamp(ms // _MS, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _runtime(request: Request) -> Runtime:
    runtime: Runtime = request.app.state.runtime
    return runtime


def _client_ip(request: Request, runtime: Runtime) -> str:
    peer = request.client.host if request.client else None
    ip = resolve_client_ip(peer, request.headers.get("x-forwarded-for"), runtime.trusted_proxies)
    if ip_in_networks(peer, runtime.trusted_proxies) and is_internal_ip(ip):
        _warn_client_ip_lost(request, runtime, peer, ip)
    return ip


def _warn_client_ip_lost(request: Request, runtime: Runtime, peer: str | None, ip: str) -> None:
    """经可信代理进来、解析出的却是内网地址：代理前面丢了真实来源（如 Docker 没保留源地址）。

    这时所有用户共用一个限速桶，审计里的 IP 也没有意义。节流告警，提醒运维按 README 排查。
    """
    state = request.app.state
    now_ms = runtime.clock.now_ms()
    runtime.login_stats.record(LoginEvent.CLIENT_IP_LOST, now_ms)
    last_ms: int | None = getattr(state, "client_ip_warned_ms", None)
    if (
        last_ms is not None
        and now_ms - last_ms < runtime.settings.client_ip_warning_interval_s * _MS
    ):
        return
    state.client_ip_warned_ms = now_ms
    _log.warning(
        "client_ip_not_preserved",
        peer=peer,
        client_ip=ip,
        hint="代理看到的对端是内网地址：登录限速会按同一个 IP 计数，见 README「真实客户端 IP」",
    )


def require_session(request: Request) -> AuthContext:
    """依赖：校验会话 Cookie（同步函数，FastAPI 放到线程池里跑）。"""
    context = _runtime(request).auth.authenticate(request.cookies.get(COOKIE_NAME))
    if context is None:
        raise ApiError(401, "unauthorized")
    return context


def guard_post(request: Request) -> None:
    """依赖：POST 必须同源（若带 Origin）且是 JSON。两者都是对 CSRF 的防线。"""
    origin, host = request.headers.get("origin"), request.headers.get("host")
    if not origin_matches_host(origin, host):
        _log.warning("origin_rejected", path=request.url.path, origin=origin, host=host)
        raise ApiError(403, "bad_origin")
    if not is_json_content_type(request.headers.get("content-type")):
        raise ApiError(415, "unsupported_media_type")


Authed = Annotated[AuthContext, Depends(require_session)]


def _extract_code(body: bytes) -> str:
    """从登录请求体里取出 code；任何格式问题都当成空码（随后按 invalid_code 计数与审计）。"""
    try:
        data: Any = json.loads(body)
    except ValueError:
        return ""
    code = data.get("code") if isinstance(data, dict) else None
    return code if isinstance(code, str) else ""


def _login_response(outcome: LoginOutcome, runtime: Runtime) -> Response:
    if outcome.result is LoginResult.RATE_LIMITED:
        raise ApiError(429, "rate_limited", {"Retry-After": str(outcome.retry_after_s)})
    if outcome.token is None:
        raise ApiError(401, outcome.result.value)
    response = Response(status_code=204)
    response.set_cookie(
        COOKIE_NAME,
        outcome.token,
        # 会话是否有效由服务端每次请求判定；Cookie 寿命只是个上限，这样延期后不必重新登录。
        max_age=runtime.settings.cookie_max_age_s,
        path="/",
        secure=runtime.settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )
    return response


async def login(request: Request) -> Response:
    runtime = _runtime(request)
    body = await read_body_limited(request, runtime.settings.login_max_body_bytes)
    outcome = await run_in_threadpool(
        runtime.auth.login,
        _extract_code(body),
        ip=_client_ip(request, runtime),
        user_agent=request.headers.get("user-agent", ""),
    )
    return _login_response(outcome, runtime)


def logout(request: Request) -> Response:
    runtime = _runtime(request)
    runtime.auth.logout(request.cookies.get(COOKIE_NAME))
    response = Response(status_code=204)
    response.delete_cookie(
        COOKIE_NAME, path="/", secure=runtime.settings.cookie_secure, httponly=True, samesite="lax"
    )
    return response


def me(request: Request, context: Authed) -> JSONResponse:
    view = _runtime(request).auth.me(context)
    return JSONResponse(
        {
            "label": view.label,
            "expires_at": iso_utc(view.expires_at),
            "max_devices": view.max_devices,
            "active_devices": view.active_devices,
        }
    )


async def get_block(name: str, request: Request, _context: Authed) -> Response:
    if name not in BLOCK_SPECS:
        raise ApiError(404, "unknown_block")
    block = _runtime(request).blocks.get(name)
    if block is None:
        raise ApiError(503, "no_data")
    # ETag 只覆盖 payload（规格 2.1 / 5.1）；payload 不变而生成时刻更新时 304 照常命中，
    # 所以把最新的 generated_ms 放进响应头，前端据此刷新块年龄，不会误报「数据延迟」。
    headers = {
        "ETag": block.etag,
        "Cache-Control": _BLOCK_CACHE,
        GENERATED_HEADER: str(block.generated_ms),
    }
    if etag_matches(request.headers.get("if-none-match"), block.content_hash):
        return Response(status_code=304, headers=headers)
    return Response(block.body, media_type="application/json", headers=headers)


async def get_price(request: Request, _context: Authed) -> JSONResponse:
    """最新价兜底接口（SSE 不可用时轮询）；价格新不新由前端按 `ts_ms` 判定。"""
    symbol = request.query_params.get("symbol", "").strip().upper()
    if not _SYMBOL_PATTERN.fullmatch(symbol):
        raise ApiError(400, "bad_symbol")
    tick = _runtime(request).prices.get(symbol)
    if tick is None:
        raise ApiError(503, "no_data")
    return JSONResponse(tick.model_dump(mode="json"))


async def stream(request: Request, context: Authed) -> Response:
    runtime = _runtime(request)
    key = f"session:{context.session.id}"
    if runtime.broadcaster.key_is_full(key):
        _log.warning("stream_rejected", reason="too_many_streams", session_id=context.session.id)
        raise ApiError(429, "too_many_streams", {"Retry-After": _STREAM_RETRY_AFTER_S})
    if runtime.broadcaster.is_full:
        raise ApiError(503, "stream_busy", {"Retry-After": _STREAM_RETRY_AFTER_S})
    token = request.cookies.get(COOKIE_NAME)

    async def still_valid() -> bool:
        return await run_in_threadpool(runtime.auth.authenticate, token) is not None

    def initial() -> tuple[BlockEvent, ...]:
        return tuple(
            BlockEvent(b.name, b.content_hash, b.generated_ms) for b in runtime.blocks.snapshot()
        )

    def initial_prices() -> tuple[PriceTick, ...]:
        return runtime.prices.snapshot()

    body = event_stream(
        runtime.broadcaster,
        initial=initial,
        ping_s=runtime.settings.sse_ping_s,
        clock=runtime.clock,
        still_valid=still_valid,
        key=key,
        initial_prices=initial_prices,
    )
    return StreamingResponse(
        body,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


async def healthz() -> dict[str, bool]:
    return {"ok": True}


async def _api_not_found() -> None:
    raise ApiError(404, "not_found")


def _mount_static(app: FastAPI, runtime: Runtime) -> None:
    static_dir = runtime.settings.static_dir
    if static_dir is None:
        return
    if not static_dir.is_dir():
        raise RuntimeError(f"RELAY_STATIC_DIR 不是目录: {static_dir}")
    # 未匹配的 /api/* 不能落到静态托管上（否则会回退成 index.html）。
    app.add_api_route("/api/{rest:path}", _api_not_found, methods=["GET", "HEAD"])
    app.mount("/", SpaStaticFiles(static_dir), name="static")
    _log.info("static_mounted", dir=str(static_dir))


def create_public_app(runtime: Runtime, history: APIRouter | None = None) -> FastAPI:
    """
    Args:
        history: 回放接口的路由；不给就没有 `/api/history/*`。

    Raises:
        RuntimeError: `RELAY_STATIC_DIR` 已设置但不是目录。
    """
    app = FastAPI(title="relay-public", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.runtime = runtime
    install_error_handlers(app)
    install_middleware(
        app, hsts_max_age_s=runtime.settings.hsts_max_age_s, csp=runtime.settings.csp
    )
    # 最后加的在最外层：里层拒绝的请求、兜底的 500 也数得到。
    app.add_middleware(RequestStatsMiddleware, stats=runtime.request_stats, clock=runtime.clock)
    guard = [Depends(guard_post)]
    app.add_api_route("/api/auth/login", login, methods=["POST"], dependencies=guard)
    app.add_api_route("/api/auth/logout", logout, methods=["POST"], dependencies=guard)
    app.add_api_route("/api/me", me, methods=["GET"])
    app.add_api_route("/api/blocks/{name}", get_block, methods=["GET"])
    app.add_api_route("/api/price", get_price, methods=["GET"])
    app.add_api_route("/api/stream", stream, methods=["GET"])
    app.add_api_route("/healthz", healthz, methods=["GET"])
    if history is not None:
        app.include_router(history)
    _mount_static(app, runtime)  # 必须最后：里面有 /api/{rest:path} 兜底与整站静态托管
    return app


_apps: dict[str, FastAPI] = {}


def __getattr__(name: str) -> FastAPI:
    """惰性的模块级 `app`：导入本模块不需要环境变量，取 `app` 时才读配置。"""
    if name != "app":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    runtime = get_default_runtime()
    cached = _apps.get(name)
    if cached is None or cached.state.runtime is not runtime:
        cached = create_public_app(runtime)
        _apps[name] = cached
    return cached
