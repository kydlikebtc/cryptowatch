"""心跳：定时 GET 一个外部监控的地址。中继整个停掉时自己发不出告警，要靠外面「收不到」来发现。

地址本身就是密钥：日志里只写成功与失败，不写地址；`httpx` 自己打的请求日志用 `guard_logs` 遮住。
"""

from __future__ import annotations

import asyncio
from typing import Final

import httpx
from pydantic import SecretStr

from common.logging import get_logger
from sentinelkit.notify.http import guard_logs, secret_parts

__all__ = ["Heartbeat"]

_log = get_logger(__name__)

_MIN_SECRET_CHARS: Final = 6


def _secrets(url: str) -> tuple[str, ...]:
    """密钥可能在路径的任何一段（`secret_parts` 只管末段），`httpx` 记的又是规范化过的地址。"""
    parsed = httpx.URL(url)
    segments = (part for part in parsed.path.split("/") if len(part) >= _MIN_SECRET_CHARS)
    return (*secret_parts(url), str(parsed), *segments)


class Heartbeat:
    def __init__(self, url: SecretStr, client: httpx.AsyncClient, *, timeout_s: float) -> None:
        self._url = url
        self._client = client
        self._timeout_s = timeout_s
        self._healthy = True
        self._unguard = guard_logs(_secrets(url.get_secret_value()))

    async def beat(self) -> bool:
        """发一次，返回对方有没有收下（2xx）。不抛异常；只在好变坏、坏变好时记日志。"""
        failure = await self._get()
        if failure is not None and self._healthy:
            _log.warning("ops_heartbeat_failed", reason=failure)
        elif failure is None and not self._healthy:
            _log.info("ops_heartbeat_back")
        self._healthy = failure is None
        return self._healthy

    async def _get(self) -> str | None:
        """失败的原因；成功为 None。异常只留类型名：消息里可能带着地址。"""
        try:
            async with (
                asyncio.timeout(self._timeout_s),
                self._client.stream("GET", self._url.get_secret_value()) as response,
            ):
                return None if response.is_success else f"http_{response.status_code}"
        except Exception as exc:
            return type(exc).__name__

    async def aclose(self) -> None:
        """可重复调用。"""
        self._unguard()
        await self._client.aclose()
