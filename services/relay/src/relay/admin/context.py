"""管理应用各处理函数共用的依赖，装在 `app.state.admin` 里。"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request

from relay.admin.actions import AdminActions
from relay.admin.archivestats import ArchiveStatsReader
from relay.admin.audit import AdminAudit
from relay.admin.auth import AdminAuth
from relay.admin.facts import FactsCache
from relay.admin.limits import AdminLimits
from relay.admin.store import AdminStore
from relay.config import Settings
from relay.netutil import UNKNOWN_IP
from relay.opsalert.store import OpsStore
from relay.runtime import Runtime
from relay.sharing import SharingRules

__all__ = ["AdminContext", "context_of", "peer_of"]


@dataclass(frozen=True, slots=True)
class AdminContext:
    runtime: Runtime
    settings: Settings
    limits: AdminLimits
    auth: AdminAuth
    audit: AdminAudit
    actions: AdminActions
    store: AdminStore
    ops: OpsStore
    facts: FactsCache
    archive: ArchiveStatsReader
    sharing_rules: SharingRules


def context_of(request: Request) -> AdminContext:
    context: AdminContext = request.app.state.admin
    return context


def peer_of(request: Request) -> str:
    """直连对端的 IP。这个端口前面没有代理，不看任何转发头。"""
    return request.client.host if request.client else UNKNOWN_IP
