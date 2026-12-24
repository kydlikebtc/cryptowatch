"""管理接口（P4 规格第 10 节的表，P5 规格第 5.3 节增补）。改动类操作都经 `relay.admin.actions`。

读写数据库的部分放在线程池里；广播器与写入口计数只在事件循环线程里读。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

from fastapi import Depends, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from relay import admin_ops
from relay.admin.audit import login_audit_view
from relay.admin.context import context_of, peer_of
from relay.admin.gate import ADMIN_API_PREFIX
from relay.admin.payloads import (
    MAX_ID,
    CreateCodesBody,
    EditCodeBody,
    ExtendBody,
    LoginBody,
    parse_body,
    query_int,
)
from relay.admin.stats import health_view, read_loop_counters
from relay.admin.versions import versions_view
from relay.httpkit import ApiError, read_body_limited
from relay.opsalert.view import ops_view
from relay.public import guard_post

__all__ = ["COOKIE_NAME", "COOKIE_PATH", "install_routes"]

COOKIE_NAME: Final = "asid"
COOKIE_PATH: Final = "/admin"
_MS: Final = 1000


async def require_admin(request: Request) -> None:
    """依赖：除登录外的每个接口都要有效会话。"""
    if not context_of(request).auth.is_valid(request.cookies.get(COOKIE_NAME)):
        raise ApiError(401, "unauthorized")


async def _body(request: Request) -> bytes:
    return await read_body_limited(request, context_of(request).limits.max_body_bytes)


def _known_id(raw: int, error: str) -> int:
    """超出数据库整数范围的 id 不可能存在，直接按「找不到」处理。"""
    if raw > MAX_ID:
        raise ApiError(404, error)
    return raw


# ---------------------------------------------------------------- 登录与退出


async def login(request: Request) -> Response:
    context, ip = context_of(request), peer_of(request)
    try:
        token = parse_body(LoginBody, await _body(request)).token
    except ApiError as exc:
        if exc.status_code != 422:
            raise
        token = ""  # 格式不对按口令错误处理：同样计入限速与审计
    result = context.auth.login(token, ip)
    if result.outcome == "rate_limited":  # 只打日志不落库：没登录就能无限触发
        raise ApiError(429, "rate_limited", {"Retry-After": str(result.retry_after_s)})
    await run_in_threadpool(context.audit.note, "login", result.outcome, ip)
    if result.session_token is None:
        raise ApiError(401, result.outcome)
    response = Response(status_code=204)
    # 不设 Secure：经 SSH 隧道访问时是 http://127.0.0.1，部分浏览器不在 http 上存 Secure Cookie。
    response.set_cookie(
        COOKIE_NAME,
        result.session_token,
        max_age=context.settings.admin_session_ttl_s,
        path=COOKIE_PATH,
        httponly=True,
        samesite="strict",
    )
    return response


async def logout(request: Request) -> Response:
    context = context_of(request)
    context.auth.logout(request.cookies.get(COOKIE_NAME))
    await run_in_threadpool(context.audit.note, "logout", "ok", peer_of(request))
    response = Response(status_code=204)
    response.delete_cookie(COOKIE_NAME, path=COOKIE_PATH, httponly=True, samesite="strict")
    return response


# ---------------------------------------------------------------- 订阅码


def list_codes(request: Request) -> JSONResponse:
    runtime = context_of(request).runtime
    rows = [
        {
            "id": item.code.id,
            "label": item.code.label,
            "state": item.state,
            "created_ms": item.code.created_at,
            "expires_ms": item.code.expires_at,
            "max_devices": item.code.max_devices,
            "active_devices": item.active_devices,
            "note": item.code.note,
        }
        for item in admin_ops.list_codes(runtime.db, runtime.clock)
    ]
    return JSONResponse({"now_ms": runtime.clock.now_ms(), "codes": rows})


async def create_codes(request: Request) -> JSONResponse:
    """明文只在这一次响应里出现；日志与审计里只有 id。"""
    body = parse_body(CreateCodesBody, await _body(request))
    created = await run_in_threadpool(
        context_of(request).actions.create_codes,
        peer_of(request),
        label=body.label,
        days=body.days,
        devices=body.devices,
        count=body.count,
        note=body.note,
    )
    rows = [
        {
            "id": item.record.id,
            "code": item.plaintext,
            "label": item.record.label,
            "expires_ms": item.record.expires_at,
            "max_devices": item.record.max_devices,
        }
        for item in created
    ]
    return JSONResponse({"codes": rows}, status_code=201)


def revoke_code(code_id: int, request: Request) -> JSONResponse:
    known = _known_id(code_id, "code_not_found")
    kicked = context_of(request).actions.revoke_code(peer_of(request), known)
    if kicked is None:
        raise ApiError(404, "code_not_found")
    return JSONResponse({"ok": True, "sessions_kicked": kicked})


def restore_code(code_id: int, request: Request) -> JSONResponse:
    """撤销吊销。返回恢复后的状态与到期日：吊销期间过期了的，还要延期才能用。"""
    known = _known_id(code_id, "code_not_found")
    restored = context_of(request).actions.restore_code(peer_of(request), known)
    if restored is None:
        raise ApiError(404, "code_not_found")
    return JSONResponse(
        {"ok": True, "state": restored.state, "expires_ms": restored.code.expires_at}
    )


async def extend_code(code_id: int, request: Request) -> JSONResponse:
    body = parse_body(ExtendBody, await _body(request))
    known = _known_id(code_id, "code_not_found")
    code = await run_in_threadpool(
        context_of(request).actions.extend_code, peer_of(request), known, days=body.days
    )
    if code is None:
        raise ApiError(404, "code_not_found")
    return JSONResponse({"ok": True, "expires_ms": code.expires_at})


async def edit_code(code_id: int, request: Request) -> JSONResponse:
    """改设备上限、标签、备注。带上当前设备数：多于新上限的不会立即踢，页面要说明。"""
    body = parse_body(EditCodeBody, await _body(request))
    known = _known_id(code_id, "code_not_found")
    edited = await run_in_threadpool(
        context_of(request).actions.edit_code, peer_of(request), known, body.to_edit()
    )
    if edited is None:
        raise ApiError(404, "code_not_found")
    return JSONResponse(
        {
            "ok": True,
            "label": edited.after.label,
            "note": edited.after.note,
            "max_devices": edited.after.max_devices,
            "active_devices": edited.active_devices,
        }
    )


# ---------------------------------------------------------------- 会话


def list_sessions(request: Request) -> JSONResponse:
    context = context_of(request)
    runtime, now_ms = context.runtime, context.runtime.clock.now_ms()
    code_id = query_int(request, "code_id", default=None, maximum=MAX_ID)
    sessions = admin_ops.list_sessions(runtime.db, code_id)
    with runtime.db.read() as repo:
        labels = {code.id: code.label for code in repo.list_codes()}
    online_since = now_ms - context.limits.online_window_s * _MS
    rows = [
        {
            "id": s.id,
            "code_id": s.code_id,
            "label": labels.get(s.code_id),
            "created_ms": s.created_at,
            "last_seen_ms": s.last_seen_at,
            "user_agent": s.user_agent,
            "ip": s.ip,
            "online": s.last_seen_at >= online_since,
        }
        for s in sessions
    ]
    return JSONResponse({"now_ms": now_ms, "sessions": rows})


def kick_session(session_id: int, request: Request) -> JSONResponse:
    known = _known_id(session_id, "session_not_found")
    if not context_of(request).actions.kick_session(peer_of(request), known):
        raise ApiError(404, "session_not_found")
    return JSONResponse({"ok": True})


# ---------------------------------------------------------------- 只读页面


def login_audit(request: Request) -> JSONResponse:
    context = context_of(request)
    limits = context.limits
    hours = query_int(
        request, "hours", default=limits.default_audit_hours, maximum=limits.max_audit_hours
    )
    view = login_audit_view(
        context.runtime.db,
        now_ms=context.runtime.clock.now_ms(),
        hours=hours or limits.default_audit_hours,
        code_id=query_int(request, "code_id", default=None, maximum=MAX_ID),
        limits=limits,
        rules=context.sharing_rules,
    )
    return JSONResponse(view)


def admin_audit(request: Request) -> JSONResponse:
    context = context_of(request)
    entries = context.audit.entries(context.limits.audit_rows)
    return JSONResponse({"now_ms": context.runtime.clock.now_ms(), "entries": entries})


async def health(request: Request) -> JSONResponse:
    context = context_of(request)
    counters = read_loop_counters(context.runtime)  # 必须在事件循环线程里读

    def view() -> dict[str, Any]:
        runtime = context.runtime
        body = health_view(runtime, context.facts, context.archive.get(), counters)
        ops = ops_view(context.ops, runtime.ops_status, context.settings, body["now_ms"])
        return {**body, "ops": ops}

    return JSONResponse(await run_in_threadpool(view))


def versions(request: Request) -> JSONResponse:
    context = context_of(request)
    runtime = context.runtime
    return JSONResponse(
        versions_view(
            runtime.blocks.snapshot(), context.facts, context.store, runtime.clock.now_ms()
        )
    )


def install_routes(app: FastAPI) -> None:
    """登录只过同源与 JSON 检查，其余还要会话；改动类接口先查同源再查会话。"""
    guard, session = Depends(guard_post), Depends(require_admin)
    app.add_api_route(f"{ADMIN_API_PREFIX}/login", login, methods=["POST"], dependencies=[guard])
    reads: dict[str, Callable[..., Any]] = {
        "/codes": list_codes,
        "/sessions": list_sessions,
        "/audit/logins": login_audit,
        "/audit/admin": admin_audit,
        "/health": health,
        "/versions": versions,
    }
    writes: dict[str, Callable[..., Any]] = {
        "/logout": logout,
        "/codes": create_codes,
        "/codes/{code_id:int}/revoke": revoke_code,
        "/codes/{code_id:int}/restore": restore_code,
        "/codes/{code_id:int}/extend": extend_code,
        "/codes/{code_id:int}/edit": edit_code,
        "/sessions/{session_id:int}/kick": kick_session,
    }
    for path, reader in reads.items():
        app.add_api_route(
            f"{ADMIN_API_PREFIX}{path}", reader, methods=["GET"], dependencies=[session]
        )
    for path, writer in writes.items():
        app.add_api_route(
            f"{ADMIN_API_PREFIX}{path}", writer, methods=["POST"], dependencies=[guard, session]
        )
