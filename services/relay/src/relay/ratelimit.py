"""登录限速：按 IP 与全局两个滑动窗口，外加一份预留名额，纯内存（单进程）。

全局名额用满之后，近期成功登录过的来源（`relay.knownnets`）改用单独的预留名额：
换着 IP 刷登录的人刷不掉老用户，而尝试总数仍以「全局 + 预留」为上限。按 IP 的上限对谁都一样。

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
    scope: Literal["ip", "global", "reserved"] | None = None
    """被哪一层拒绝；`reserved` 表示来源近期登录过，但预留名额也用完了。"""
    reserved: bool = False
    """放行时占的是不是预留名额。"""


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

    def __init__(
        self, *, ip_limit: int, global_limit: int, window_s: int, reserved_limit: int = 0
    ) -> None:
        if min(ip_limit, global_limit, window_s) <= 0:
            raise ValueError("ip_limit / global_limit / window_s 必须为正")
        if reserved_limit < 0:
            raise ValueError("reserved_limit 不能为负")
        self._ip_limit = ip_limit
        self._global_limit = global_limit
        self._reserved_limit = reserved_limit
        self._window_ms = window_s * _MS
        self._global: deque[int] = deque()
        self._reserved: deque[int] = deque()
        self._by_ip: dict[str, deque[int]] = {}
        self._lock = threading.Lock()

    @property
    def tracked_ips(self) -> int:
        with self._lock:
            return len(self._by_ip)

    def check_and_record(self, ip: str, now_ms: int, *, known: bool = False) -> RateDecision:
        """判断这次尝试是否放行；放行则计入该 IP 与所占名额的窗口。

        Args:
            known: 来源近期成功登录过，全局名额用满时可以改用预留名额。判断它可能要查库，
                所以先不带它问一次，因全局名额被拒了再查、再问。
        """
        key = rate_key(ip)
        with self._lock:
            self._prune(now_ms)
            attempts = self._by_ip.get(key)
            if attempts is not None and len(attempts) >= self._ip_limit:
                return RateDecision(False, self._retry_after_s(attempts[0], now_ms), "ip")
            global_full = len(self._global) >= self._global_limit
            if global_full:
                refused = self._refuse_when_full(now_ms, known=known)
                if refused is not None:
                    return refused
            (self._reserved if global_full else self._global).append(now_ms)
            self._by_ip.setdefault(key, deque()).append(now_ms)
            return RateDecision(True, reserved=global_full)

    def _refuse_when_full(self, now_ms: int, *, known: bool) -> RateDecision | None:
        """全局名额已满时的拒绝理由；可以用预留名额则返回 None。"""
        if not known or self._reserved_limit == 0:
            return RateDecision(False, self._retry_after_s(self._global[0], now_ms), "global")
        if len(self._reserved) < self._reserved_limit:
            return None
        first_free = min(self._global[0], self._reserved[0])  # 哪边先空出来都行
        return RateDecision(False, self._retry_after_s(first_free, now_ms), "reserved")

    def _retry_after_s(self, oldest_ms: int, now_ms: int) -> int:
        return max(1, math.ceil((oldest_ms + self._window_ms - now_ms) / _MS))

    def _prune(self, now_ms: int) -> None:
        cutoff = now_ms - self._window_ms
        for window in (self._global, self._reserved):
            while window and window[0] <= cutoff:
                window.popleft()
        for key in list(self._by_ip):
            attempts = self._by_ip[key]
            while attempts and attempts[0] <= cutoff:
                attempts.popleft()
            if not attempts:
                del self._by_ip[key]
