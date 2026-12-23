"""审计：管理操作先记「开始」再执行；登录审计的查询与「疑似共享」提示。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from common.clock import Clock
from common.logging import get_logger
from relay.admin.limits import AdminLimits
from relay.admin.store import AdminStore
from relay.db import Database, DatabaseError
from relay.models import SubscriptionCode
from relay.ratelimit import rate_key

__all__ = ["AdminAudit", "AuditUnavailableError", "Done", "login_audit_view"]

_log = get_logger(__name__)
_HOUR_MS: Final = 3_600_000


class AuditUnavailableError(Exception):
    """审计写不进去，操作没有执行。"""


@dataclass(frozen=True, slots=True)
class Done[T]:
    """一次操作的结果：返回给接口的值，加上要写进审计的部分（不许含订阅码明文）。"""

    value: T
    outcome: str = "ok"
    detail: Mapping[str, Any] = field(default_factory=dict)


class AdminAudit:
    """保证「没有审计行就没有改动」。

    先写一行 `outcome=started`，写不进去就拒绝执行；执行完再把结果补到同一行。
    进程中途退出或补写失败时，留下的就是「开始过、结果未知」的一行，不会无声无息。
    """

    STARTED: Final = "started"

    def __init__(self, store: AdminStore, clock: Clock) -> None:
        self._store = store
        self._clock = clock

    def run[T](
        self,
        action: str,
        target: str,
        detail: Mapping[str, Any],
        ip: str,
        operation: Callable[[], Done[T]],
    ) -> T:
        """
        Raises:
            AuditUnavailableError: 审计写不进去，操作没有执行。
            Exception: 操作自己抛出的异常原样抛出（审计记为 failed）。
        """
        log = _log.bind(action=action, target=target, ip=ip)
        started = {**detail, "outcome": self.STARTED}
        try:
            entry_id = self._store.begin_action(action, target, started, ip, self._clock.now_ms())
        except DatabaseError as exc:
            log.error("admin_action_refused", reason="audit_unavailable")
            raise AuditUnavailableError(action) from exc
        try:
            done = operation()
        except Exception as exc:
            error = type(exc).__name__
            self._finish(entry_id, {**detail, "outcome": "failed", "error": error}, action)
            log.error("admin_action", outcome="failed", error=error, audit_id=entry_id)
            raise
        self._finish(entry_id, {**detail, **done.detail, "outcome": done.outcome}, action)
        log.info("admin_action", outcome=done.outcome, audit_id=entry_id)
        return done.value

    def _finish(self, entry_id: int, detail: Mapping[str, Any], action: str) -> None:
        """操作已经有了结果，补写失败不能改变它：只记日志。"""
        try:
            self._store.finish_action(entry_id, detail)
        except DatabaseError:
            _log.error("admin_audit_finish_failed", action=action, audit_id=entry_id, detail=detail)

    def note(self, action: str, outcome: str, ip: str) -> None:
        """登录、退出这类不改数据的动作：记不上只打日志，不挡住管理员进来排查。"""
        try:
            self._store.begin_action(
                action, "admin", {"outcome": outcome}, ip, self._clock.now_ms()
            )
        except DatabaseError:
            _log.error("admin_note_failed", action=action, outcome=outcome, ip=ip)

    def entries(self, limit: int) -> list[dict[str, Any]]:
        return [
            {
                "id": a.id,
                "at_ms": a.at,
                "action": a.action,
                "target": a.target,
                "detail": a.detail,
                "ip": a.ip,
            }
            for a in self._store.list_actions(limit)
        ]


def _sharing(
    sources: tuple[tuple[int, str], ...], codes: Mapping[int, SubscriptionCode]
) -> list[dict[str, Any]]:
    """同一订阅码登录成功过的不同来源数；只列出 2 个及以上的。IPv6 按 /64 归并。

    「疑似共享」= 来源数多于设备上限（自定基线）：换网络、换地点也会增加来源数，只作提示。
    """
    distinct = Counter(code_id for code_id, _ in {(c, rate_key(ip)) for c, ip in sources})
    rows = [
        {
            "code_id": code_id,
            "label": codes[code_id].label,
            "max_devices": codes[code_id].max_devices,
            "distinct_ips": count,
            "suspected": count > codes[code_id].max_devices,
        }
        for code_id, count in distinct.items()
        if count > 1 and code_id in codes
    ]
    return sorted(rows, key=lambda r: (not r["suspected"], -r["distinct_ips"], r["code_id"]))


def login_audit_view(
    db: Database, store: AdminStore, *, now_ms: int, hours: int, limits: AdminLimits
) -> dict[str, Any]:
    """最近 `hours` 小时的登录审计；共享提示固定看 `share_window_h` 小时，与 `hours` 无关。"""
    since_ms = now_ms - hours * _HOUR_MS
    total, entries = store.recent_logins(since_ms, limits.audit_rows)
    sources = store.login_sources(now_ms - limits.share_window_h * _HOUR_MS)
    with db.read() as repo:
        codes = {code.id: code for code in repo.list_codes()}
    return {
        "now_ms": now_ms,
        "hours": hours,
        "since_ms": since_ms,
        "total": total,
        "truncated": total > len(entries),
        "entries": [
            {
                "id": e.id,
                "at_ms": e.at,
                "code_id": e.code_id,
                "label": codes[e.code_id].label if e.code_id in codes else None,
                "ip": e.ip,
                "user_agent": e.user_agent,
                "result": e.result.value,
            }
            for e in entries
        ],
        "sharing": {"window_h": limits.share_window_h, "codes": _sharing(sources, codes)},
    }
