"""读备份脚本（`ops/backup.sh`）写的状态文件。脚本与中继不在一个容器里，这个文件是唯一的联系。"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from common.logging import get_logger
from relay.opsalert.model import BackupState, BackupStatus

__all__ = ["read_backup_status"]

_log = get_logger(__name__)


class _StatusFile(BaseModel):
    """不认识的字段忽略：脚本可以先于中继升级。"""

    model_config = ConfigDict(frozen=True, extra="ignore", strict=True)

    finished_ms: int = Field(gt=0)
    ok: bool
    failures: int = Field(ge=0)
    shrunk: list[str] = Field(default_factory=list)
    last_ok_ms: int | None = None


def read_backup_status(path: Path | None) -> BackupStatus:
    """不抛异常：读不出来也是一种要告诉人的状态。"""
    if path is None:
        return BackupStatus(BackupState.OFF)
    try:
        parsed = _StatusFile.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return BackupStatus(BackupState.MISSING)
    except (OSError, ValidationError) as exc:
        # 每 30 秒读一次，不能每次都响；越线的那条告警本身会记日志。
        _log.debug("ops_backup_status_unreadable", path=str(path), error=type(exc).__name__)
        return BackupStatus(BackupState.UNREADABLE)
    return BackupStatus(
        BackupState.PRESENT,
        finished_ms=parsed.finished_ms,
        ok=parsed.ok,
        failures=parsed.failures,
        shrunk=tuple(parsed.shrunk),
        last_ok_ms=parsed.last_ok_ms,
    )
