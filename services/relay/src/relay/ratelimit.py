"""登录限速：按 IP 与全局两个滑动窗口，纯内存（单进程）。

只统计被放行的尝试：被拒绝的请求不占名额，否则攻击者可以让窗口永远滑不出去。
"""

from __future__ import annotations

import ipaddress
import math
import threading
from collections import deque
from dataclasses import dataclass
from typing import Final, Literal

_IPV6_GROUP_PREFIX: Final = 64
_MS: Final = 1000


@dataclass(frozen=True, slots=True)
class RateDecision:
    allowed: bool
    retry_after_s: int = 0
    scope: Literal["ip", "global"] | None = None


def rate_key(ip: str) -> str:
    """限速分桶键：IPv4 用地址本身，IPv6 按 /64 归并（同一用户通常拿到整段 /64）。"""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if isinstance(addr, ipaddress.IPv6Address):
        return str(ipaddress.ip_network((addr, _IPV6_GROUP_PREFIX), strict=False))
    return str(addr)


class LoginRateLimiter:
    """线程安全（登录在线程池里执行）。"""

    def __init__(self, *, ip_limit: int, global_limit: int, window_s: int) -> None:
        if min(ip_limit, global_limit, window_s) <= 0:
            raise ValueError("ip_limit / global_limit / window_s 必须为正")
        self._ip_limit = ip_limit
        self._global_limit = global_limit
        self._window_ms = window_s * _MS
        self._global: deque[int] = deque()
        self._by_ip: dict[str, deque[int]] = {}
        self._lock = threading.Lock()

    @property
    def tracked_ips(self) -> int:
        with self._lock:
            return len(self._by_ip)

    def check_and_record(self, ip: str, now_ms: int) -> RateDecision:
        """判断这次尝试是否放行；放行则计入两个窗口。"""
        key = rate_key(ip)
        with self._lock:
            self._prune(now_ms)
            attempts = self._by_ip.get(key)
            if attempts is not None and len(attempts) >= self._ip_limit:
                return RateDecision(False, self._retry_after_s(attempts[0], now_ms), "ip")
            if len(self._global) >= self._global_limit:
                return RateDecision(False, self._retry_after_s(self._global[0], now_ms), "global")
            self._global.append(now_ms)
            self._by_ip.setdefault(key, deque()).append(now_ms)
            return RateDecision(True)

    def _retry_after_s(self, oldest_ms: int, now_ms: int) -> int:
        return max(1, math.ceil((oldest_ms + self._window_ms - now_ms) / _MS))

    def _prune(self, now_ms: int) -> None:
        cutoff = now_ms - self._window_ms
        while self._global and self._global[0] <= cutoff:
            self._global.popleft()
        for key in list(self._by_ip):
            attempts = self._by_ip[key]
            while attempts and attempts[0] <= cutoff:
                attempts.popleft()
            if not attempts:
                del self._by_ip[key]
