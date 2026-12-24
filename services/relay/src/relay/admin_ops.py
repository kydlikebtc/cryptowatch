"""管理操作：发码、吊销、恢复、延期、修改、看会话、踢会话。

这里只管改库。审计由 `relay.admin.actions` 包在外面，网页后台与命令行都从那里进来。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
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


@dataclass(frozen=True, slots=True)
class CodeEdit:
    """要改哪几项；None 表示不改，备注给空串表示清掉。"""

    devices: int | None = None
    label: str | None = None
    note: str | None = None


@dataclass(frozen=True, slots=True)
class EditedCode:
    before: SubscriptionCode
    after: SubscriptionCode
    active_devices: int
    """改的那一刻有几台登录中；可能多于新的上限，下次登录时才踢。"""


@dataclass(frozen=True, slots=True)
class RestoredCode:
    code: SubscriptionCode
    changed: bool
    """False：它本来就没有被吊销。"""
    state: str
    """恢复之后的状态；吊销期间过期了的是 expired，还要延期才能用。"""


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


def _validate_edit(edit: CodeEdit) -> None:
    if edit == CodeEdit():
        raise ValueError("没有给出要修改的内容")
    if edit.devices is not None:
        _require_positive(devices=edit.devices)
    if edit.label is not None and not edit.label.strip():
        raise ValueError("label 不能为空")


def edit_code(db: Database, code_id: int, edit: CodeEdit) -> EditedCode | None:
    """改设备上限、标签、备注；码不存在返回 None。

    调低上限不踢人：在线的设备照常用，这个码下次登录时才按淘汰策略踢到新上限以内。

    Raises:
        ValueError: 参数非法，或一项都没给。
    """
    _validate_edit(edit)
    with db.write() as repo:
        before = repo.get_code(code_id)
        if before is None:
            _log.warning("code_edit_missing", code_id=code_id)
            return None
        after = replace(
            before,
            max_devices=before.max_devices if edit.devices is None else edit.devices,
            label=before.label if edit.label is None else edit.label.strip(),
            note=before.note if edit.note is None else edit.note.strip() or None,
        )
        repo.set_code_details(
            code_id, max_devices=after.max_devices, label=after.label, note=after.note
        )
        active = len(repo.list_sessions(code_id))
    _log.info(
        "code_edited",
        code_id=code_id,
        old_max_devices=before.max_devices,
        max_devices=after.max_devices,
        active_devices=active,
        label_changed=after.label != before.label,
        note_changed=after.note != before.note,
    )
    return EditedCode(before, after, active)


def restore_code(db: Database, clock: Clock, code_id: int) -> RestoredCode | None:
    """撤销误操作的吊销：只改状态，到期日不动，被踢掉的设备要重新登录。码不存在返回 None。"""
    with db.write() as repo:
        before = repo.get_code(code_id)
        if before is None:
            _log.warning("code_restore_missing", code_id=code_id)
            return None
        changed = before.status is CodeStatus.REVOKED
        if changed:
            repo.set_code_status(code_id, CodeStatus.ACTIVE)
    code = replace(before, status=CodeStatus.ACTIVE)
    state = _state(code, clock.now_ms())
    _log.info("code_restored", code_id=code_id, changed=changed, state=state)
    return RestoredCode(code, changed, state)


def list_sessions(db: Database, code_id: int | None = None) -> tuple[Session, ...]:
    with db.read() as repo:
        return repo.list_sessions(code_id)


def kick_session(db: Database, session_id: int) -> bool:
    """踢掉一个会话；返回它原本是否存在。"""
    with db.write() as repo:
        kicked = repo.delete_sessions([session_id]) > 0
    _log.info("session_kicked", session_id=session_id, existed=kicked)
    return kicked
