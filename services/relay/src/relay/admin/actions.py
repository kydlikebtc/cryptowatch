"""改动类操作连同它们的审计：网页后台与命令行共用，口径只有一份。

每个方法的第一个参数 `source` 写进审计的来源一栏：网页是对端 IP，命令行是 `CLI_SOURCE`。
审计写不进去就不执行（见 `relay.admin.audit.AdminAudit`）；审计里不出现订阅码明文与备注内容。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from common.clock import Clock
from relay import admin_ops
from relay.admin.audit import AdminAudit, Done
from relay.config import AdminSettings
from relay.db import Database
from relay.models import SubscriptionCode

__all__ = ["CLI_SOURCE", "AdminActions"]

CLI_SOURCE: Final = "cli"
_NOT_FOUND: Final = "not_found"
_UNCHANGED: Final = "unchanged"


def _requested(edit: admin_ops.CodeEdit) -> Mapping[str, Any]:
    """执行之前就写进审计的部分。"""
    given = {"devices": edit.devices, "label": edit.label}
    return {name: value for name, value in given.items() if value is not None}


def _previous(edited: admin_ops.EditedCode, edit: admin_ops.CodeEdit) -> Mapping[str, Any]:
    """给出的那几项改之前是什么；备注是内部信息，只写改没改。"""
    before = {
        "devices_before": None if edit.devices is None else edited.before.max_devices,
        "label_before": None if edit.label is None else edited.before.label,
        "note_changed": None if edit.note is None else edited.after.note != edited.before.note,
    }
    return {name: value for name, value in before.items() if value is not None}


class AdminActions:
    """各方法都可能抛出 `AuditUnavailableError`（没有执行）与 `DatabaseError`（执行失败）。"""

    def __init__(
        self, db: Database, settings: AdminSettings, clock: Clock, audit: AdminAudit
    ) -> None:
        self._db = db
        self._settings = settings
        self._clock = clock
        self._audit = audit

    def create_codes(
        self, source: str, *, label: str, days: int, devices: int, count: int, note: str | None
    ) -> tuple[admin_ops.CreatedCode, ...]:
        def operation() -> Done[tuple[admin_ops.CreatedCode, ...]]:
            created = admin_ops.create_codes(
                self._db,
                self._settings,
                self._clock,
                label=label,
                days=days,
                devices=devices,
                count=count,
                note=note,
            )
            return Done(created, detail={"code_ids": [item.record.id for item in created]})

        detail = {"label": label, "days": days, "devices": devices, "count": count}
        return self._audit.run("codes.create", "codes", detail, source, operation)

    def revoke_code(self, source: str, code_id: int) -> int | None:
        """返回踢掉的会话数；码不存在返回 None。"""

        def operation() -> Done[int | None]:
            kicked = admin_ops.revoke_code(self._db, self._clock, code_id)
            if kicked is None:
                return Done(None, _NOT_FOUND)
            return Done(kicked, detail={"sessions_kicked": kicked})

        return self._audit.run("codes.revoke", f"code:{code_id}", {}, source, operation)

    def restore_code(self, source: str, code_id: int) -> admin_ops.RestoredCode | None:
        def operation() -> Done[admin_ops.RestoredCode | None]:
            restored = admin_ops.restore_code(self._db, self._clock, code_id)
            if restored is None:
                return Done(None, _NOT_FOUND)
            outcome = "ok" if restored.changed else _UNCHANGED
            return Done(restored, outcome, {"state": restored.state})

        return self._audit.run("codes.restore", f"code:{code_id}", {}, source, operation)

    def extend_code(self, source: str, code_id: int, *, days: int) -> SubscriptionCode | None:
        def operation() -> Done[SubscriptionCode | None]:
            code = admin_ops.extend_code(self._db, self._clock, code_id, days=days)
            if code is None:
                return Done(None, _NOT_FOUND)
            return Done(code, detail={"expires_ms": code.expires_at})

        detail = {"days": days}
        return self._audit.run("codes.extend", f"code:{code_id}", detail, source, operation)

    def edit_code(
        self, source: str, code_id: int, edit: admin_ops.CodeEdit
    ) -> admin_ops.EditedCode | None:
        def operation() -> Done[admin_ops.EditedCode | None]:
            edited = admin_ops.edit_code(self._db, code_id, edit)
            if edited is None:
                return Done(None, _NOT_FOUND)
            return Done(edited, detail=_previous(edited, edit))

        detail = _requested(edit)
        return self._audit.run("codes.edit", f"code:{code_id}", detail, source, operation)

    def kick_session(self, source: str, session_id: int) -> bool:
        """返回它原本是否存在。"""

        def operation() -> Done[bool]:
            existed = admin_ops.kick_session(self._db, session_id)
            return Done(existed, "ok" if existed else _NOT_FOUND)

        return self._audit.run("sessions.kick", f"session:{session_id}", {}, source, operation)
