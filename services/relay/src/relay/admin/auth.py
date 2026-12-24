"""管理后台的登录与会话：一个口令、常数时间比较、会话只在内存里（重启即全部失效）。"""

from __future__ import annotations

import hashlib
import hmac
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import SecretStr

from common.clock import Clock
from common.logging import get_logger
from relay.admin.limits import AdminLimits
from relay.counters import LoginEvent, LoginStats
from relay.credentials import hash_token, new_session_token
from relay.ratelimit import LoginRateLimiter

__all__ = ["AdminAuth", "AdminLogin", "token_matches"]

_log = get_logger(__name__)
_MS: Final = 1000


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.strip().encode("utf-8")).digest()


def token_matches(given: str, expected: SecretStr) -> bool:
    """比较的是摘要：长度一致，耗时与口令内容、长度都无关。首尾空白（复制时带上的换行）忽略。"""
    return hmac.compare_digest(_digest(given), _digest(expected.get_secret_value()))


@dataclass(frozen=True, slots=True)
class AdminLogin:
    outcome: Literal["ok", "invalid_token", "rate_limited"]
    session_token: str | None = None
    retry_after_s: int = 0


class AdminAuth:
    """线程安全。会话表只存令牌的哈希与到期时刻。"""

    def __init__(
        self,
        expected: SecretStr,
        *,
        ttl_s: int,
        limits: AdminLimits,
        clock: Clock,
        stats: LoginStats,
    ) -> None:
        self._expected = expected
        self._ttl_ms = ttl_s * _MS
        self._max_sessions = limits.max_sessions
        self._clock = clock
        self._stats = stats
        self._limiter = LoginRateLimiter(
            ip_limit=limits.login_ip_limit,
            global_limit=limits.login_global_limit,
            window_s=limits.login_window_s,
        )
        self._sessions: Mapping[str, int] = {}  # 令牌哈希 -> 到期时刻，按登录先后
        self._lock = threading.Lock()

    def login(self, token: str, ip: str) -> AdminLogin:
        now_ms = self._clock.now_ms()
        decision = self._limiter.check_and_record(ip, now_ms)
        if not decision.allowed:
            self._stats.record(LoginEvent.ADMIN_RATE_LIMITED, now_ms)
            _log.warning(
                "admin_login_rate_limited",
                ip=ip,
                scope=decision.scope,
                retry_after_s=decision.retry_after_s,
            )
            return AdminLogin("rate_limited", retry_after_s=decision.retry_after_s)
        if not token_matches(token, self._expected):
            self._stats.record(LoginEvent.ADMIN_INVALID_TOKEN, now_ms)
            _log.warning("admin_login_rejected", ip=ip)
            return AdminLogin("invalid_token")
        session_token = new_session_token()
        active = self._remember(hash_token(session_token), now_ms)
        _log.info("admin_login_ok", ip=ip, active_sessions=active, ttl_ms=self._ttl_ms)
        return AdminLogin("ok", session_token=session_token)

    def _remember(self, token_hash: str, now_ms: int) -> int:
        with self._lock:
            alive = {key: until for key, until in self._sessions.items() if until > now_ms}
            alive[token_hash] = now_ms + self._ttl_ms
            keep = list(alive.items())[-self._max_sessions :]
            self._sessions = dict(keep)
            return len(self._sessions)

    def is_valid(self, session_token: str | None) -> bool:
        if not session_token:
            return False
        until = self._sessions.get(hash_token(session_token))
        return until is not None and self._clock.now_ms() < until

    def logout(self, session_token: str | None) -> None:
        if not session_token:
            return
        gone = hash_token(session_token)
        with self._lock:
            self._sessions = {k: v for k, v in self._sessions.items() if k != gone}
