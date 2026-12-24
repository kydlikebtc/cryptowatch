"""中继的领域模型（不可变）。时间字段一律是 UTC 毫秒整数。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class CodeStatus(StrEnum):
    """订阅码在库里的状态；「已过期」不落库，由 `expires_at` 与当前时间推出。"""

    ACTIVE = "active"
    REVOKED = "revoked"


class LoginResult(StrEnum):
    """一次登录尝试的结果，写入 `login_audit.result`。"""

    SUCCESS = "success"
    INVALID_CODE = "invalid_code"
    EXPIRED = "expired"
    REVOKED = "revoked"
    RATE_LIMITED = "rate_limited"


class EvictionPolicy(StrEnum):
    """设备超限时踢哪一台。"""

    LEAST_RECENTLY_ACTIVE = "least_recently_active"
    OLDEST_LOGIN = "oldest_login"


@dataclass(frozen=True, slots=True)
class SubscriptionCode:
    id: int
    code_hash: str
    label: str
    expires_at: int
    max_devices: int
    status: CodeStatus
    note: str | None
    created_at: int

    def is_expired(self, now_ms: int) -> bool:
        return now_ms >= self.expires_at

    def is_usable(self, now_ms: int) -> bool:
        return self.status is CodeStatus.ACTIVE and not self.is_expired(now_ms)


@dataclass(frozen=True, slots=True)
class Session:
    id: int
    code_id: int
    token_hash: str
    created_at: int
    last_seen_at: int
    user_agent: str
    ip: str


@dataclass(frozen=True, slots=True)
class LoginAuditEntry:
    id: int
    code_id: int | None
    ip: str
    user_agent: str
    result: LoginResult
    at: int
    session_id: int | None = None
    """登录成功时新建的会话；没有登录成功、验码通过但建会话失败，或库升级之前的行，为 None。"""
    evicted: int = 0
    """这次登录挤下线的设备数。"""


@dataclass(frozen=True, slots=True)
class SuccessfulLogin:
    """判断疑似共享要用的一次成功登录（`relay.sharing`）。"""

    code_id: int
    ip: str
    at: int
    evicted: int


@dataclass(frozen=True, slots=True)
class FailedLogins:
    """一段时间内同一个来源、同一种结果的登录失败次数（运维告警用）。"""

    ip: str
    result: LoginResult
    count: int
