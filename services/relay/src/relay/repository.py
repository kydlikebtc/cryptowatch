"""仓储：把 ORM 行转换成不可变领域对象；调用方不接触 SQLAlchemy。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session as OrmSession

from relay.models import (
    CodeStatus,
    FailedLogins,
    LoginAuditEntry,
    LoginResult,
    Session,
    SubscriptionCode,
    SuccessfulLogin,
)
from relay.tables import AuditRow, CodeRow, SessionRow

_USER_AGENT_MAX = 300
_IP_MAX = 64


def _code(row: CodeRow) -> SubscriptionCode:
    return SubscriptionCode(
        id=row.id,
        code_hash=row.code_hash,
        label=row.label,
        expires_at=row.expires_at,
        max_devices=row.max_devices,
        status=CodeStatus(row.status),
        note=row.note,
        created_at=row.created_at,
    )


def _session(row: SessionRow) -> Session:
    return Session(
        id=row.id,
        code_id=row.code_id,
        token_hash=row.token_hash,
        created_at=row.created_at,
        last_seen_at=row.last_seen_at,
        user_agent=row.user_agent,
        ip=row.ip,
    )


def _audit(row: AuditRow) -> LoginAuditEntry:
    return LoginAuditEntry(
        id=row.id,
        code_id=row.code_id,
        ip=row.ip,
        user_agent=row.user_agent,
        result=LoginResult(row.result),
        at=row.at,
        session_id=row.session_id,
        evicted=row.evicted,
    )


class Repository:
    """一个事务内的全部数据访问。"""

    def __init__(self, session: OrmSession) -> None:
        self._s = session

    # ------------------------------------------------------------ 订阅码
    def create_code(
        self,
        *,
        code_hash: str,
        label: str,
        expires_at: int,
        max_devices: int,
        note: str | None,
        now_ms: int,
    ) -> SubscriptionCode:
        row = CodeRow(
            code_hash=code_hash,
            label=label,
            expires_at=expires_at,
            max_devices=max_devices,
            status=CodeStatus.ACTIVE.value,
            note=note,
            created_at=now_ms,
        )
        self._s.add(row)
        self._s.flush()
        return _code(row)

    def get_code(self, code_id: int) -> SubscriptionCode | None:
        row = self._s.get(CodeRow, code_id)
        return None if row is None else _code(row)

    def get_code_by_hash(self, code_hash: str) -> SubscriptionCode | None:
        row = self._s.scalars(select(CodeRow).where(CodeRow.code_hash == code_hash)).first()
        return None if row is None else _code(row)

    def list_codes(self) -> tuple[SubscriptionCode, ...]:
        return tuple(_code(r) for r in self._s.scalars(select(CodeRow).order_by(CodeRow.id)))

    def _update_code(self, code_id: int, values: Mapping[str, object]) -> bool:
        result = self._s.execute(update(CodeRow).where(CodeRow.id == code_id).values(**values))
        return bool(result.rowcount)  # type: ignore[attr-defined]

    def set_code_status(self, code_id: int, status: CodeStatus) -> bool:
        return self._update_code(code_id, {"status": status.value})

    def set_code_expiry(self, code_id: int, expires_at: int) -> bool:
        return self._update_code(code_id, {"expires_at": expires_at})

    def set_max_devices(self, code_id: int, max_devices: int) -> bool:
        return self._update_code(code_id, {"max_devices": max_devices})

    def set_code_details(
        self, code_id: int, *, max_devices: int, label: str, note: str | None
    ) -> bool:
        return self._update_code(
            code_id, {"max_devices": max_devices, "label": label, "note": note}
        )

    # ------------------------------------------------------------ 会话
    def create_session(
        self, *, code_id: int, token_hash: str, now_ms: int, user_agent: str, ip: str
    ) -> Session:
        row = SessionRow(
            code_id=code_id,
            token_hash=token_hash,
            created_at=now_ms,
            last_seen_at=now_ms,
            user_agent=user_agent[:_USER_AGENT_MAX],
            ip=ip[:_IP_MAX],
        )
        self._s.add(row)
        self._s.flush()
        return _session(row)

    def get_session_by_token_hash(self, token_hash: str) -> Session | None:
        stmt = select(SessionRow).where(SessionRow.token_hash == token_hash)
        row = self._s.scalars(stmt).first()
        return None if row is None else _session(row)

    def list_sessions(self, code_id: int | None = None) -> tuple[Session, ...]:
        stmt = select(SessionRow).order_by(SessionRow.id)
        if code_id is not None:
            stmt = stmt.where(SessionRow.code_id == code_id)
        return tuple(_session(r) for r in self._s.scalars(stmt))

    def count_sessions_by_code(self) -> dict[int, int]:
        stmt = select(SessionRow.code_id, func.count()).group_by(SessionRow.code_id)
        return {int(code_id): int(count) for code_id, count in self._s.execute(stmt)}

    def touch_session(self, session_id: int, now_ms: int) -> None:
        self._s.execute(
            update(SessionRow).where(SessionRow.id == session_id).values(last_seen_at=now_ms)
        )

    def delete_sessions(self, session_ids: Sequence[int]) -> int:
        if not session_ids:
            return 0
        result = self._s.execute(delete(SessionRow).where(SessionRow.id.in_(session_ids)))
        return int(result.rowcount)  # type: ignore[attr-defined]

    def delete_sessions_for_code(self, code_id: int) -> int:
        result = self._s.execute(delete(SessionRow).where(SessionRow.code_id == code_id))
        return int(result.rowcount)  # type: ignore[attr-defined]

    # ------------------------------------------------------------ 审计
    def add_audit(
        self,
        *,
        code_id: int | None,
        ip: str,
        user_agent: str,
        result: LoginResult,
        now_ms: int,
        session_id: int | None = None,
        evicted: int = 0,
    ) -> None:
        self._s.add(
            AuditRow(
                code_id=code_id,
                ip=ip[:_IP_MAX],
                user_agent=user_agent[:_USER_AGENT_MAX],
                result=result.value,
                at=now_ms,
                session_id=session_id,
                evicted=evicted,
            )
        )

    def list_audit(self) -> tuple[LoginAuditEntry, ...]:
        return tuple(_audit(r) for r in self._s.scalars(select(AuditRow).order_by(AuditRow.id)))

    def recent_audit(
        self, since_ms: int, limit: int, code_id: int | None = None
    ) -> tuple[int, tuple[LoginAuditEntry, ...]]:
        """（区间内总条数, 最近的 `limit` 条，新的在前）；`code_id` 只看一个码。

        不用 `list_audit()`：它把 30 天的行全部读进内存，被刷登录时可能有上百万行。
        """
        within = [AuditRow.at >= since_ms]
        if code_id is not None:
            within.append(AuditRow.code_id == code_id)
        total = self._s.scalar(select(func.count()).select_from(AuditRow).where(*within)) or 0
        rows = select(AuditRow).where(*within).order_by(AuditRow.id.desc()).limit(limit)
        return total, tuple(_audit(row) for row in self._s.scalars(rows))

    def successful_logins(
        self, since_ms: int, code_id: int | None = None
    ) -> tuple[SuccessfulLogin, ...]:
        """区间内登录成功的记录，旧的在前；`code_id` 只看一个码。"""
        stmt = (
            select(AuditRow.code_id, AuditRow.ip, AuditRow.at, AuditRow.evicted)
            .where(
                AuditRow.at >= since_ms,
                AuditRow.result == LoginResult.SUCCESS.value,
                AuditRow.code_id.is_not(None) if code_id is None else AuditRow.code_id == code_id,
            )
            .order_by(AuditRow.id)
        )
        return tuple(
            SuccessfulLogin(int(owner), ip, at, evicted)
            for owner, ip, at, evicted in self._s.execute(stmt)
            if owner is not None
        )

    def recent_login_sources(self, since_ms: int, limit: int) -> tuple[tuple[str, int], ...]:
        """区间内成功登录的（来源 IP, 时刻），新的在前，最多 `limit` 条。

        验码通过就算，不看会话有没有建成：手里有有效的码就够了。只走覆盖索引，不碰失败的行。
        """
        stmt = (
            select(AuditRow.ip, AuditRow.at)
            .where(AuditRow.result == LoginResult.SUCCESS.value, AuditRow.at >= since_ms)
            .order_by(AuditRow.at.desc())
            .limit(limit)
        )
        return tuple((ip, int(at)) for ip, at in self._s.execute(stmt))

    def failed_logins(self, since_ms: int) -> tuple[FailedLogins, ...]:
        """区间内「订阅码无效」与「被限速」的次数，按来源 IP 与结果归并。

        只取计数：被刷登录时这段时间的行可能很多。
        """
        kinds = (LoginResult.INVALID_CODE.value, LoginResult.RATE_LIMITED.value)
        stmt = (
            select(AuditRow.ip, AuditRow.result, func.count())
            .where(AuditRow.at >= since_ms, AuditRow.result.in_(kinds))
            .group_by(AuditRow.ip, AuditRow.result)
        )
        return tuple(
            FailedLogins(ip, LoginResult(result), count)
            for ip, result, count in self._s.execute(stmt)
        )

    def prune_audit(self, before_ms: int) -> int:
        """删除 `before_ms` 之前的审计行，返回删掉的行数。"""
        result = self._s.execute(delete(AuditRow).where(AuditRow.at < before_ms))
        return int(result.rowcount)  # type: ignore[attr-defined]
