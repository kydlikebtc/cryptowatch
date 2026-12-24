"""装配管理应用。启动条件（设了 `RELAY_ADMIN_TOKEN`）与监听由中继的启动流程负责。"""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import SecretStr
from starlette.types import ASGIApp

from common.logging import get_logger
from relay.admin.actions import AdminActions
from relay.admin.archivestats import ArchiveStatsReader
from relay.admin.audit import AdminAudit, AuditUnavailableError
from relay.admin.auth import AdminAuth
from relay.admin.context import AdminContext
from relay.admin.facts import FactsCache
from relay.admin.gate import SourceGateMiddleware, allowed_networks
from relay.admin.limits import DEFAULT_LIMITS, AdminLimits
from relay.admin.routes import COOKIE_PATH, install_routes
from relay.admin.store import AdminStore
from relay.admin.versions import VersionObserver
from relay.config import Settings
from relay.db import DatabaseError
from relay.httpkit import error_response, install_error_handlers, install_middleware
from relay.netutil import ip_in_networks
from relay.opsalert.store import OpsStore
from relay.runtime import Runtime
from relay.sharing import load_sharing_rules
from relay.static import SpaStaticFiles

__all__ = ["AdminHandle", "build", "create_admin_app"]

_log = get_logger(__name__)

_UNAVAILABLE: Final = 503


@dataclass(frozen=True, slots=True)
class AdminHandle:
    """交给启动流程的三样东西。`observer` 要挂到写入口用的运行时上（见 `relay.hooks`）。"""

    app: ASGIApp
    observer: VersionObserver
    _store: AdminStore
    _ops: OpsStore
    _drain_s: float

    def close(self) -> None:
        """等旁路队列写完再断开数据库；幂等。应在写入口停下之后调用。"""
        if not self.observer.wait_idle(self._drain_s):
            _log.warning("admin_observer_drain_timeout", timeout_s=self._drain_s)
        self._store.close()
        self._ops.close()
        _log.info("admin_closed")


async def _on_audit_unavailable(_request: Request, _exc: Exception) -> JSONResponse:
    return error_response(_UNAVAILABLE, "audit_unavailable")


async def _on_database_error(_request: Request, _exc: Exception) -> JSONResponse:
    return error_response(_UNAVAILABLE, "storage_unavailable")


async def _to_index() -> RedirectResponse:
    return RedirectResponse(f"{COOKIE_PATH}/")


def _mount_static(app: FastAPI, static_dir: Path | None) -> None:
    if static_dir is None:
        _log.info("admin_static_disabled", hint="没有设置 RELAY_ADMIN_STATIC_DIR，只提供接口")
        return
    if not static_dir.is_dir():
        raise RuntimeError(f"RELAY_ADMIN_STATIC_DIR 不是目录: {static_dir}")
    app.add_api_route("/", _to_index, methods=["GET"])
    app.mount(COOKIE_PATH, SpaStaticFiles(static_dir), name="admin-static")
    _log.info("admin_static_mounted", dir=str(static_dir))


def create_admin_app(context: AdminContext) -> FastAPI:
    """
    Raises:
        RuntimeError: `RELAY_ADMIN_STATIC_DIR` 已设置但不是目录。
    """
    settings = context.settings
    app = FastAPI(title="relay-admin", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.admin = context
    install_error_handlers(app)
    app.add_exception_handler(AuditUnavailableError, _on_audit_unavailable)
    app.add_exception_handler(DatabaseError, _on_database_error)
    # 后加的在外层：安全头 → 异常兜底 → 来源白名单 → 路由。被白名单拒绝的响应同样带安全头。
    app.add_middleware(SourceGateMiddleware, networks=allowed_networks(settings.admin_allow_ips))
    install_middleware(app, hsts_max_age_s=settings.hsts_max_age_s, csp=settings.csp)
    install_routes(app)
    _mount_static(app, settings.admin_static_dir)
    return app


def _warn_if_unreachable(settings: Settings) -> None:
    """绑到了网卡上却没配白名单：只有回环来源进得来，多半是容器部署漏了一项。"""
    host = settings.admin_host
    if settings.admin_allow_ips or host == "localhost":
        return
    if not ip_in_networks(host, allowed_networks(())):
        _log.warning(
            "admin_allowlist_empty_on_wide_bind",
            host=host,
            hint="RELAY_ADMIN_ALLOW_IPS 为空时只接受回环来源，经容器端口转发进来的会被拒绝",
        )


def _context(
    runtime: Runtime,
    settings: Settings,
    token: SecretStr,
    store: AdminStore,
    ops: OpsStore,
    limits: AdminLimits,
) -> AdminContext:
    audit = AdminAudit(store, runtime.clock)
    return AdminContext(
        runtime=runtime,
        settings=settings,
        limits=limits,
        auth=AdminAuth(
            token,
            ttl_s=settings.admin_session_ttl_s,
            limits=limits,
            clock=runtime.clock,
            stats=runtime.login_stats,
        ),
        audit=audit,
        actions=AdminActions(runtime.db, settings, runtime.clock, audit),
        store=store,
        ops=ops,
        facts=FactsCache(),
        archive=ArchiveStatsReader(settings, runtime.clock, ttl_s=limits.archive_stats_ttl_s),
        sharing_rules=load_sharing_rules(),
    )


def build(runtime: Runtime, settings: Settings) -> AdminHandle:
    """建表、装配应用与观察者。

    Raises:
        ValueError: 没有设置 `RELAY_ADMIN_TOKEN`（这时不该调用本函数）。
        ConfigError: 包内的规则文件有误。
        DatabaseError: 建表失败。
        RuntimeError: `RELAY_ADMIN_STATIC_DIR` 不是目录。
    """
    token = settings.admin_token
    if token is None:
        raise ValueError("没有设置 RELAY_ADMIN_TOKEN，不能启动管理应用")
    limits = DEFAULT_LIMITS
    with ExitStack() as undo:
        store = AdminStore(runtime.db, settings.db_url)
        undo.callback(store.close)
        ops = OpsStore(runtime.db, settings.db_url)
        undo.callback(ops.close)
        context = _context(runtime, settings, token, store, ops, limits)
        app = create_admin_app(context)
        undo.pop_all()
    observer = VersionObserver(
        store, context.facts, touch_interval_s=limits.version_touch_interval_s
    )
    observer.seed(runtime.blocks.snapshot())
    _warn_if_unreachable(settings)
    _log.info(
        "admin_ready",
        host=settings.admin_host,
        port=settings.admin_port,
        allow_ips=list(settings.admin_allow_ips) or "loopback",
        session_ttl_s=settings.admin_session_ttl_s,
        archive_enabled=settings.archive_enabled,
    )
    return AdminHandle(app, observer, store, ops, limits.observer_drain_s)
