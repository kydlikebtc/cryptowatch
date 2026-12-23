"""写入口共用的来源校验：IP 白名单、HMAC 签名与时间窗。块推送与实时价推送都走这里。"""

from __future__ import annotations

import re
from typing import Final

from fastapi import Request

from common.logging import get_logger
from common.signing import verify
from relay.httpkit import ApiError
from relay.netutil import ip_in_networks
from relay.runtime import Runtime

__all__ = ["check_signature", "check_source_ip"]

_log = get_logger(__name__)

_MS: Final = 1000
_SIGNATURE_PATTERN: Final = re.compile(r"^[0-9a-fA-F]{64}$")
_TIMESTAMP_PATTERN: Final = re.compile(r"^[0-9]{1,12}$")


def check_source_ip(request: Request, runtime: Runtime, name: str) -> str:
    """白名单只看直连对端，不看 X-Forwarded-For（写入口前面不该有代理）。

    Raises:
        ApiError: 403 ip_not_allowed。
    """
    peer = request.client.host if request.client else None
    if runtime.ingest_allow and not ip_in_networks(peer, runtime.ingest_allow):
        _log.warning("ingest_rejected", reason="ip_not_allowed", block=name, peer=peer)
        raise ApiError(403, "ip_not_allowed")
    return peer or "unknown"


def check_signature(request: Request, runtime: Runtime, name: str, body: bytes, peer: str) -> str:
    """校验签名与时间窗，返回签名（供防重放登记）。

    Raises:
        ApiError: 401 bad_signature（签名错误、请求头格式不对、时间戳超窗都不区分）。
    """
    timestamp = request.headers.get("x-timestamp", "")
    signature = request.headers.get("x-signature", "")
    well_formed = _TIMESTAMP_PATTERN.fullmatch(timestamp) and _SIGNATURE_PATTERN.fullmatch(
        signature
    )
    if not well_formed or not verify(
        runtime.settings.ingest_secret.get_secret_value(),
        int(timestamp),
        name,
        body,
        signature,
        runtime.clock.now_ms() // _MS,
        runtime.settings.ingest_window_s,
    ):
        _log.warning(
            "ingest_rejected",
            reason="bad_signature",
            block=name,
            peer=peer,
            headers_well_formed=bool(well_formed),
            body_bytes=len(body),
        )
        raise ApiError(401, "bad_signature")
    return signature
