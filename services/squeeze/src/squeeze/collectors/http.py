"""两个交易所共用的 HTTP 客户端：实现已上移到共享包 `netkit.http`，这里只留按本服务配置的组装。"""

from __future__ import annotations

import httpx

from netkit.http import HttpClient, JsonCheck, Params, RetryPolicy
from netkit.http import build_async_client as _build_async_client
from squeeze.collectors.config import CollectorSettings

__all__ = ["HttpClient", "JsonCheck", "Params", "RetryPolicy", "build_async_client"]


def build_async_client(settings: CollectorSettings) -> httpx.AsyncClient:
    """按配置创建 httpx 异步客户端（超时、代理、连接池、UA）。"""
    return _build_async_client(
        proxy=settings.http_proxy,
        timeout_s=settings.http_timeout_s,
        max_connections=max(settings.binance_max_concurrency, settings.okx_max_concurrency),
        user_agent=settings.http_user_agent,
    )
