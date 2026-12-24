"""管理后台「数据健康」里运维告警那一块的内容。读不出来的部分给 null，不让整页打不开。

进行中的告警取自后台线程的内存（「多久没更新」是新的）；历史取自库；备份与磁盘当场读。
渠道只写名字与通不通，心跳只写状态，令牌与地址不出现在这里。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from typing import Any, Final

from common.logging import get_logger
from relay.config import Settings
from relay.db import DatabaseError
from relay.opsalert.backup import read_backup_status
from relay.opsalert.disks import read_disks
from relay.opsalert.model import Alert
from relay.opsalert.status import OpsPulse, OpsStatus
from relay.opsalert.store import OpsStore
from relay.opsalert.texts import alert_title

__all__ = ["RECENT_ROWS", "ops_view"]

_log = get_logger(__name__)

RECENT_ROWS: Final = 50
_STALLED_MS: Final = 120_000
"""每 30 秒一轮：这么久没有判断成功过，就不能再说它在正常工作。"""


def _state(pulse: OpsPulse, settings: Settings, now_ms: int) -> str:
    if not settings.ops_enabled:
        return "off"
    if not pulse.running:
        return "stopped"
    since_ms = pulse.round_ms if pulse.round_ms is not None else pulse.started_ms
    stalled = since_ms is not None and now_ms - since_ms > _STALLED_MS
    return "stalled" if stalled else "running"


def _heartbeat(pulse: OpsPulse, settings: Settings) -> str:
    if settings.ops_heartbeat_url is None:
        return "off"
    if pulse.heartbeat_ok is None:
        return "pending"
    return "ok" if pulse.heartbeat_ok else "failing"


def _alert_row(alert: Alert) -> dict[str, Any]:
    return {
        "key": alert.key,
        "rule_id": alert.rule_id,
        "severity": alert.severity,
        "title": alert_title(alert),
        "lines": list(alert.lines),
        "opened_ms": alert.opened_ms,
        "resolved_ms": alert.resolved_ms,
    }


def _rows(read: Callable[[], tuple[Alert, ...]]) -> list[dict[str, Any]] | None:
    """库读不了时是 None；`OpsStore` 已经记过日志。"""
    try:
        return [_alert_row(alert) for alert in read()]
    except DatabaseError:
        return None


def _open_rows(store: OpsStore, pulse: OpsPulse, settings: Settings) -> list[dict[str, Any]]:
    if not settings.ops_enabled:
        return []  # 没有人在判断，上次停下时的那些早就作不得数
    if pulse.open_alerts is not None:
        return [_alert_row(alert) for alert in pulse.open_alerts]
    return _rows(store.open_alerts) or []


def _disk_rows(settings: Settings) -> list[dict[str, Any]] | None:
    try:
        return [asdict(disk) for disk in read_disks(settings)]
    except OSError as exc:
        _log.warning("ops_view_disks_unreadable", error=type(exc).__name__)
        return None


def ops_view(store: OpsStore, status: OpsStatus, settings: Settings, now_ms: int) -> dict[str, Any]:
    pulse = status.get()
    return {
        "state": _state(pulse, settings, now_ms),
        "round_ms": pulse.round_ms,
        "channels": [
            {"name": name, "failing": name in pulse.failing} for name in settings.ops_channels()
        ],
        "heartbeat": _heartbeat(pulse, settings),
        "open": _open_rows(store, pulse, settings),
        "recent": _rows(lambda: store.recent(RECENT_ROWS)),
        "backup": asdict(read_backup_status(settings.ops_backup_status_path)),
        "disks": _disk_rows(settings),
    }
