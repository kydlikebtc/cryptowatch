"""认证服务：登录（含限速、设备上限、审计）、会话校验、登出。同步代码，在线程池里执行。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from relay.auditgate import PruneSchedule, RateLimitedAuditGate
from relay.config import Settings
from relay.credentials import hash_code, hash_token, new_session_token
from relay.db import Database
from relay.eviction import pick_session_to_evict
from relay.models import CodeStatus, LoginResult, Session, SubscriptionCode
from relay.ratelimit import LoginRateLimiter, rate_key
from relay.repository import Repository

_log = get_logger(__name__)
_MS: Final = 1000
_DAY_MS: Final = 86_400_000


@dataclass(frozen=True, slots=True)
class LoginOutcome:
    result: LoginResult
    token: str | None = None
    retry_after_s: int = 0


@dataclass(frozen=True, slots=True)
class AuthContext:
    """一次已通过校验的请求：会话 + 它所属的订阅码。"""

    session: Session
    code: SubscriptionCode


@dataclass(frozen=True, slots=True)
class MeView:
    label: str
    expires_at: int
    max_devices: int
    active_devices: int


class AuthService:
    def __init__(
        self, db: Database, settings: Settings, clock: Clock, limiter: LoginRateLimiter
    ) -> None:
        self._db = db
        self._settings = settings
        self._clock = clock
        self._limiter = limiter
        self._audit_gate = RateLimitedAuditGate(
            window_ms=settings.login_window_s * _MS, max_keys=settings.audit_rate_limited_max_ips
        )
        self._prune_schedule = PruneSchedule(interval_ms=settings.audit_prune_interval_s * _MS)

    # ------------------------------------------------------------ 登录
    def login(self, raw_code: str, *, ip: str, user_agent: str) -> LoginOutcome:
        """处理一次登录尝试。

        放行的尝试（不论验码结果）各写一条 `login_audit`；被限速拒绝的按 IP 每个窗口只落一条，
        其余只打日志（见 `relay.auditgate`）。
        """
        now_ms = self._clock.now_ms()
        self._prune_audit_if_due(now_ms)
        decision = self._limiter.check_and_record(ip, now_ms)
        if not decision.allowed:
            gate = self._audit_gate.check(rate_key(ip), now_ms)
            if gate.write:
                self._audit(None, ip, user_agent, LoginResult.RATE_LIMITED, now_ms)
            _log.warning(
                "login_rate_limited",
                ip=ip,
                scope=decision.scope,
                retry_after_s=decision.retry_after_s,
                audited=gate.write,
                suppressed=gate.suppressed,
            )
            return LoginOutcome(LoginResult.RATE_LIMITED, retry_after_s=decision.retry_after_s)

        code_hash = self._hash_or_none(raw_code)
        # `db.write()` 在进程内串行，所以「数会话 → 淘汰 → 建会话」不会被并发登录穿插。
        with self._db.write() as repo:
            code = None if code_hash is None else repo.get_code_by_hash(code_hash)
            result = _classify(code, now_ms)
            code_id = None if code is None else code.id
            repo.add_audit(
                code_id=code_id, ip=ip, user_agent=user_agent, result=result, now_ms=now_ms
            )
            if code is None or result is not LoginResult.SUCCESS:
                _log.warning("login_rejected", ip=ip, result=result.value, code_id=code_id)
                return LoginOutcome(result)
            token = self._open_session(repo, code, ip, user_agent, now_ms)
            return LoginOutcome(LoginResult.SUCCESS, token=token)

    def _prune_audit_if_due(self, now_ms: int) -> None:
        """按保留期清理 `login_audit`（节流）；失败只记日志，不能挡住登录。"""
        if not self._prune_schedule.due(now_ms):
            return
        before_ms = now_ms - self._settings.audit_retention_days * _DAY_MS
        try:
            with self._db.write() as repo:
                removed = repo.prune_audit(before_ms)
        except Exception:
            _log.exception("audit_prune_failed", before_ms=before_ms)
            return
        _log.info("audit_pruned", before_ms=before_ms, removed=removed)

    def _hash_or_none(self, raw_code: str) -> str | None:
        if not raw_code or len(raw_code) > self._settings.max_code_chars:
            return None
        return hash_code(self._settings.code_pepper.get_secret_value(), raw_code)

    def _open_session(
        self, repo: Repository, code: SubscriptionCode, ip: str, user_agent: str, now_ms: int
    ) -> str:
        remaining = list(repo.list_sessions(code.id))
        evicted: list[int] = []
        while len(remaining) >= code.max_devices:
            victim = pick_session_to_evict(remaining, self._settings.eviction_policy)
            remaining = [s for s in remaining if s.id != victim.id]
            evicted.append(victim.id)
        repo.delete_sessions(evicted)
        token = new_session_token()
        session = repo.create_session(
            code_id=code.id,
            token_hash=hash_token(token),
            now_ms=now_ms,
            user_agent=user_agent,
            ip=ip,
        )
        _log.info(
            "login_ok",
            code_id=code.id,
            session_id=session.id,
            ip=ip,
            active_devices=len(remaining) + 1,
            max_devices=code.max_devices,
            evicted_session_ids=evicted,
            policy=self._settings.eviction_policy.value,
        )
        return token

    def _audit(
        self, code_id: int | None, ip: str, user_agent: str, result: LoginResult, now_ms: int
    ) -> None:
        with self._db.write() as repo:
            repo.add_audit(
                code_id=code_id, ip=ip, user_agent=user_agent, result=result, now_ms=now_ms
            )

    # ------------------------------------------------------------ 会话
    def authenticate(self, token: str | None) -> AuthContext | None:
        """校验 Cookie 里的令牌；通过则（节流地）刷新 `last_seen_at`。"""
        if not token:
            return None
        now_ms = self._clock.now_ms()
        with self._db.read() as repo:
            session = repo.get_session_by_token_hash(hash_token(token))
            code = None if session is None else repo.get_code(session.code_id)
        if session is None or code is None:
            return None
        if not code.is_usable(now_ms):
            self._drop_dead_session(session, code)
            return None
        if now_ms - session.last_seen_at >= self._settings.last_seen_throttle_s * _MS:
            with self._db.write() as repo:
                repo.touch_session(session.id, now_ms)
        return AuthContext(session, code)

    def _drop_dead_session(self, session: Session, code: SubscriptionCode) -> None:
        with self._db.write() as repo:
            repo.delete_sessions([session.id])
        _log.info(
            "session_dropped", session_id=session.id, code_id=code.id, code_status=code.status.value
        )

    def logout(self, token: str | None) -> bool:
        """删除令牌对应的会话；返回是否真的删了。"""
        if not token:
            return False
        with self._db.write() as repo:
            session = repo.get_session_by_token_hash(hash_token(token))
            if session is None:
                return False
            repo.delete_sessions([session.id])
        _log.info("logout", session_id=session.id, code_id=session.code_id)
        return True

    def me(self, context: AuthContext) -> MeView:
        with self._db.read() as repo:
            active = len(repo.list_sessions(context.code.id))
        return MeView(
            label=context.code.label,
            expires_at=context.code.expires_at,
            max_devices=context.code.max_devices,
            active_devices=active,
        )


def _classify(code: SubscriptionCode | None, now_ms: int) -> LoginResult:
    if code is None:
        return LoginResult.INVALID_CODE
    if code.status is CodeStatus.REVOKED:
        return LoginResult.REVOKED
    if code.is_expired(now_ms):
        return LoginResult.EXPIRED
    return LoginResult.SUCCESS
