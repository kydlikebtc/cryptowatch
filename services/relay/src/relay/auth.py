"""认证服务：登录（含限速、设备上限、审计）、会话校验、登出。同步代码，在线程池里执行。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from relay.auditgate import PruneSchedule, RateLimitedAuditGate
from relay.config import Settings
from relay.counters import LoginEvent, LoginStats
from relay.credentials import hash_code, hash_token, new_session_token
from relay.db import Database
from relay.eviction import pick_session_to_evict
from relay.knownnets import KnownNetworks
from relay.models import CodeStatus, LoginResult, Session, SubscriptionCode
from relay.ratelimit import LoginRateLimiter, RateDecision, rate_key
from relay.repository import Repository

_log = get_logger(__name__)
_MS: Final = 1000
_DAY_MS: Final = 86_400_000
_LIMITED_EVENTS: Final[Mapping[str | None, LoginEvent]] = {
    "ip": LoginEvent.RATE_LIMITED_IP,
    "global": LoginEvent.RATE_LIMITED_GLOBAL,
    "reserved": LoginEvent.RATE_LIMITED_RESERVED,
}


@dataclass(frozen=True, slots=True)
class LoginOutcome:
    result: LoginResult
    token: str | None = None
    retry_after_s: int = 0


@dataclass(frozen=True, slots=True)
class _Verdict:
    """验码结论。"""

    code: SubscriptionCode | None
    result: LoginResult

    @property
    def code_id(self) -> int | None:
        return None if self.code is None else self.code.id


@dataclass(frozen=True, slots=True)
class _OpenedSession:
    session: Session
    token: str
    kept: int
    """建会话之前留下的设备数。"""
    evicted: tuple[int, ...]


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
        self,
        db: Database,
        settings: Settings,
        clock: Clock,
        limiter: LoginRateLimiter,
        stats: LoginStats,
    ) -> None:
        self._db = db
        self._settings = settings
        self._clock = clock
        self._limiter = limiter
        self._stats = stats
        self._known = KnownNetworks(db)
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
        decision = self._admit(ip, now_ms)
        if not decision.allowed:
            self._stats.record(_LIMITED_EVENTS[decision.scope], now_ms)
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

        return self._verify_and_open(self._hash_or_none(raw_code), ip, user_agent, now_ms)

    def _admit(self, ip: str, now_ms: int) -> RateDecision:
        """过限速。只有因全局名额被拒、又确有预留名额时才去认来源，平时登录不多查一次库。"""
        decision = self._limiter.check_and_record(ip, now_ms)
        if decision.scope != "global" or self._settings.login_reserved_limit == 0:
            return decision
        if not self._known.contains(ip, now_ms):
            return decision
        retried = self._limiter.check_and_record(ip, now_ms, known=True)
        if retried.reserved:
            _log.info(
                "login_reserved_slot_used",
                reserved_limit=self._settings.login_reserved_limit,
                global_limit=self._settings.login_global_limit,
            )
        return retried

    def _verify_and_open(
        self, code_hash: str | None, ip: str, user_agent: str, now_ms: int
    ) -> LoginOutcome:
        """验码、建会话、写审计在同一个事务里：审计行要带上会话 id 与挤掉的台数。

        事务里任何一步（包括提交）失败，会话与淘汰一起回滚，审计行再单独补写一次：
        有人拿着什么码来登录过，不能因为后面的步骤出错而查不到。
        """
        verdict: _Verdict | None = None
        opened: _OpenedSession | None = None
        try:
            # `db.write()` 在进程内串行，所以「数会话 → 淘汰 → 建会话」不会被并发登录穿插。
            with self._db.write() as repo:
                code = None if code_hash is None else repo.get_code_by_hash(code_hash)
                verdict = _Verdict(code, _classify(code, now_ms))
                if code is not None and verdict.result is LoginResult.SUCCESS:
                    opened = self._open_session(repo, code, ip, user_agent, now_ms)
                repo.add_audit(
                    code_id=verdict.code_id,
                    ip=ip,
                    user_agent=user_agent,
                    result=verdict.result,
                    now_ms=now_ms,
                    session_id=None if opened is None else opened.session.id,
                    evicted=0 if opened is None else len(opened.evicted),
                )
        except Exception:
            self._audit_failed_login(verdict, ip, user_agent, now_ms)
            raise
        if verdict.code is None or opened is None:
            _log.warning(
                "login_rejected", ip=ip, result=verdict.result.value, code_id=verdict.code_id
            )
            return LoginOutcome(verdict.result)
        self._known.remember(ip, now_ms)
        self._log_login_ok(verdict.code, opened, ip)
        return LoginOutcome(LoginResult.SUCCESS, token=opened.token)

    def _audit_failed_login(
        self, verdict: _Verdict | None, ip: str, user_agent: str, now_ms: int
    ) -> None:
        """登录事务失败后补写审计行；结果写的是验码结论，会话 id 留空表示没有建成。

        绝不抛异常：调用方要把原来的错误抛出去，不能被这里的盖掉。
        """
        audited = False
        if verdict is not None:
            try:
                self._audit(verdict.code_id, ip, user_agent, verdict.result, now_ms)
                audited = True
            except Exception as exc:
                _log.error("login_audit_failed", ip=ip, code_id=verdict.code_id, error=str(exc))
        _log.error(
            "login_failed",
            ip=ip,
            code_id=None if verdict is None else verdict.code_id,
            result=None if verdict is None else verdict.result.value,
            audited=audited,
        )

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
    ) -> _OpenedSession:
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
        return _OpenedSession(session, token, kept=len(remaining), evicted=tuple(evicted))

    def _log_login_ok(self, code: SubscriptionCode, opened: _OpenedSession, ip: str) -> None:
        """提交成功之后才记：事务可能在最后一步失败。"""
        _log.info(
            "login_ok",
            code_id=code.id,
            session_id=opened.session.id,
            ip=ip,
            active_devices=opened.kept + 1,
            max_devices=code.max_devices,
            evicted_session_ids=list(opened.evicted),
            policy=self._settings.eviction_policy.value,
        )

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
