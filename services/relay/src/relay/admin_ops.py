"""管理操作：发码、吊销、延期、看会话、踢会话。CLI 只负责解析参数与打印。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from relay.config import AdminSettings
from relay.credentials import generate_code, hash_code
from relay.db import Database
from relay.models import CodeStatus, Session, SubscriptionCode

_log = get_logger(__name__)

DAY_MS: Final = 86_400_000
MAX_BATCH: Final = 1000


@dataclass(frozen=True, slots=True)
class CreatedCode:
    """刚生成的订阅码：`plaintext` 只在这里出现一次，之后无法找回。"""

    plaintext: str
    record: SubscriptionCode

    def __repr__(self) -> str:  # 防止明文被顺手打进日志
        return f"CreatedCode(id={self.record.id}, plaintext=<hidden>)"


@dataclass(frozen=True, slots=True)
class CodeOverview:
    code: SubscriptionCode
    active_devices: int
    state: str  # "active" | "expired" | "revoked"


def _require_positive(**values: int) -> None:
    for name, value in values.items():
        if value <= 0:
            raise ValueError(f"{name} 必须为正整数: {value}")


def _validate_create(label: str, days: int, devices: int, count: int) -> None:
    _require_positive(days=days, devices=devices, count=count)
    if count > MAX_BATCH:
        raise ValueError(f"count 一次最多 {MAX_BATCH}: {count}")
    if not label.strip():
        raise ValueError("label 不能为空")


def create_codes(
    db: Database,
    settings: AdminSettings,
    clock: Clock,
    *,
    label: str,
    days: int,
    devices: int,
    count: int,
    note: str | None,
) -> tuple[CreatedCode, ...]:
    """批量生成订阅码，库里只存哈希。

    Raises:
        ValueError: 参数非法。
        DatabaseError: 写库失败（整批回滚，一个都不生效）。
    """
    _validate_create(label, days, devices, count)
    pepper = settings.code_pepper.get_secret_value()
    plaintexts: set[str] = set()
    while len(plaintexts) < count:
        plaintexts.add(generate_code(settings.code_prefix))
    now_ms = clock.now_ms()
    with db.write() as repo:
        created = tuple(
            CreatedCode(
                plaintext,
                repo.create_code(
                    code_hash=hash_code(pepper, plaintext),
                    label=label.strip(),
                    expires_at=now_ms + days * DAY_MS,
                    max_devices=devices,
                    note=note,
                    now_ms=now_ms,
                ),
            )
            for plaintext in sorted(plaintexts)
        )
    _log.info(
        "codes_created",
        count=count,
        label=label.strip(),
        days=days,
        devices=devices,
        code_ids=[c.record.id for c in created],
    )
    return created


def _state(code: SubscriptionCode, now_ms: int) -> str:
    if code.status is CodeStatus.REVOKED:
        return CodeStatus.REVOKED.value
    return "expired" if code.is_expired(now_ms) else CodeStatus.ACTIVE.value


def list_codes(db: Database, clock: Clock) -> tuple[CodeOverview, ...]:
    now_ms = clock.now_ms()
    with db.read() as repo:
        codes = repo.list_codes()
        counts = repo.count_sessions_by_code()
    return tuple(CodeOverview(c, counts.get(c.id, 0), _state(c, now_ms)) for c in codes)


def revoke_code(db: Database, clock: Clock, code_id: int) -> int | None:
    """吊销订阅码并踢掉它的全部会话；返回踢掉的会话数，码不存在返回 None。"""
    with db.write() as repo:
        if not repo.set_code_status(code_id, CodeStatus.REVOKED):
            _log.warning("code_revoke_missing", code_id=code_id)
            return None
        kicked = repo.delete_sessions_for_code(code_id)
    _log.info("code_revoked", code_id=code_id, sessions_kicked=kicked, at_ms=clock.now_ms())
    return kicked


def extend_code(db: Database, clock: Clock, code_id: int, *, days: int) -> SubscriptionCode | None:
    """延期：未过期的在原到期日上顺延，已过期的从现在起算。码不存在返回 None。

    Raises:
        ValueError: days 不是正整数。
    """
    _require_positive(days=days)
    now_ms = clock.now_ms()
    with db.write() as repo:
        code = repo.get_code(code_id)
        if code is None:
            _log.warning("code_extend_missing", code_id=code_id)
            return None
        new_expiry = max(code.expires_at, now_ms) + days * DAY_MS
        repo.set_code_expiry(code_id, new_expiry)
        updated = repo.get_code(code_id)
    _log.info(
        "code_extended", code_id=code_id, days=days, old_expires_at=code.expires_at,
        new_expires_at=new_expiry,
    )  # fmt: skip
    return updated


def list_sessions(db: Database, code_id: int | None = None) -> tuple[Session, ...]:
    with db.read() as repo:
        return repo.list_sessions(code_id)


def kick_session(db: Database, session_id: int) -> bool:
    """踢掉一个会话；返回它原本是否存在。"""
    with db.write() as repo:
        kicked = repo.delete_sessions([session_id]) > 0
    _log.info("session_kicked", session_id=session_id, existed=kicked)
    return kicked
