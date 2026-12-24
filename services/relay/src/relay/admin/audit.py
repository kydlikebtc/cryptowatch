"""审计：管理操作先记「开始」再执行；登录审计的查询与「疑似共享」提示。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from common.clock import Clock
from common.logging import get_logger
from relay.admin.limits import AdminLimits
from relay.admin.store import AdminStore
from relay.db import Database, DatabaseError
from relay.sharing import SharingReport, SharingRules, read_sharing

__all__ = ["AdminAudit", "AuditUnavailableError", "Done", "login_audit_view", "sharing_row"]

_log = get_logger(__name__)
_MIN_MS: Final = 60_000
_HOUR_MS: Final = 60 * _MIN_MS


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


def sharing_row(report: SharingReport) -> dict[str, Any]:
    """一条共享提示的 JSON 形状，管理接口与命令行共用。"""
    gap_ms = report.min_gap_ms
    return {
        "code_id": report.code_id,
        "label": report.label,
        "max_devices": report.max_devices,
        "distinct_ips": report.distinct_ips,
        "distinct_nets": report.distinct_networks,
        "min_gap_min": None if gap_ms is None else round(gap_ms / _MIN_MS, 1),
        "evictions": report.evictions,
        "reasons": [reason.value for reason in report.reasons],
        "suspected": report.suspected,
    }


def login_audit_view(
    db: Database,
    *,
    now_ms: int,
    hours: int,
    code_id: int | None,
    limits: AdminLimits,
    rules: SharingRules,
) -> dict[str, Any]:
    """最近 `hours` 小时的登录审计；共享提示固定看规则里的 `window_h` 小时，与 `hours` 无关。

    给了 `code_id` 时两部分都只看这个码。
    """
    since_ms = now_ms - hours * _HOUR_MS
    with db.read() as repo:
        total, entries = repo.recent_audit(since_ms, limits.audit_rows, code_id)
        reports = read_sharing(repo, now_ms=now_ms, rules=rules, code_id=code_id)
        labels = {code.id: code.label for code in repo.list_codes()}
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
                "label": None if e.code_id is None else labels.get(e.code_id),
                "ip": e.ip,
                "user_agent": e.user_agent,
                "result": e.result.value,
                "session_id": e.session_id,
                "evicted": e.evicted,
            }
            for e in entries
        ],
        "sharing": {
            "rule_version": rules.rule_version,
            "window_h": rules.window_h,
            "codes": [sharing_row(report) for report in reports],
        },
    }
