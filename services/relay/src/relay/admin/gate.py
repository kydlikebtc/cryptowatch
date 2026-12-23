"""管理应用最靠外的一道闸：来源白名单、禁止缓存接口响应。

白名单只看直连对端，不看 `X-Forwarded-For`：这个端口前面不应该有任何代理。
留空表示只接受回环来源（SSH 隧道进来的就是回环）；填了就以填的为准，回环也要自己写进去。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from common.logging import get_logger
from relay.httpkit import error_response
from relay.netutil import UNKNOWN_IP, Network, ip_in_networks, parse_networks

__all__ = ["ADMIN_API_PREFIX", "SourceGateMiddleware", "allowed_networks"]

_log = get_logger(__name__)

ADMIN_API_PREFIX: Final = "/admin/api"
_LOOPBACK: Final = ("127.0.0.0/8", "::1/128")
_FORBIDDEN: Final = 403
_POLICY_VIOLATION: Final = 1008


def allowed_networks(configured: Sequence[str]) -> tuple[Network, ...]:
    return parse_networks(configured or _LOOPBACK)


class SourceGateMiddleware:
    def __init__(self, app: ASGIApp, *, networks: Sequence[Network]) -> None:
        self._app = app
        self._networks = tuple(networks)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":  # 后台没有 WebSocket 接口
            await send({"type": "websocket.close", "code": _POLICY_VIOLATION})
            return
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        client = scope.get("client")
        peer = client[0] if client else None
        path = str(scope.get("path", ""))
        if not ip_in_networks(peer, self._networks):
            _log.warning(
                "admin_source_rejected",
                peer=peer or UNKNOWN_IP,
                method=scope.get("method"),
                path=path,
                hint="来源不在 RELAY_ADMIN_ALLOW_IPS 里",
            )
            await error_response(_FORBIDDEN, "ip_not_allowed")(scope, receive, send)
            return
        is_api = path.startswith(ADMIN_API_PREFIX)

        async def send_uncached(message: Message) -> None:
            # 接口响应里有订阅码明文、会话与审计，一律不许任何缓存留存。
            if is_api and message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        await self._app(scope, receive, send_uncached)
