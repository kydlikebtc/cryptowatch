"""管理命令 `python -m relay admin ...` 的执行与打印；参数定义在 `relay.adminargs`。

改动类命令与网页后台走同一套审计：先在 `admin_audit` 记一行（来源写 `cli`）再执行，记不上就不执行。
查询类命令只看不改，库写不进、旧库升不了级时照样可用；唯独 `audit logins` 要读升级后才有的列。
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, TextIO

from common.clock import Clock
from common.logging import get_logger
from relay import admin_ops
from relay.admin.actions import CLI_SOURCE, AdminActions
from relay.admin.audit import AdminAudit, AuditUnavailableError, sharing_row
from relay.admin.limits import DEFAULT_LIMITS
from relay.admin.store import AdminStore
from relay.config import AdminSettings, load_admin_settings, load_ops_settings
from relay.db import Database
from relay.models import LoginAuditEntry
from relay.opsalert.opstest import run_ops_test
from relay.public import iso_utc
from relay.sharing import SharingReport, load_sharing_rules, read_sharing, reasons_text

__all__ = ["EXIT_FAILED", "EXIT_OK", "EXIT_USAGE", "run"]

_log = get_logger(__name__)

EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_USAGE: Final = 2
AUDIT_ROWS: Final = DEFAULT_LIMITS.audit_rows
_USER_AGENT_SHOWN: Final = 60
_HOUR_MS: Final = 3_600_000


@dataclass(frozen=True, slots=True)
class CliContext:
    db: Database
    settings: AdminSettings
    clock: Clock
    out: TextIO

    def emit(self, line: str) -> None:
        self.out.write(line + "\n")


# ---------------------------------------------------------------- 打印


def _table(ctx: CliContext, header: Sequence[str], rows: Sequence[Sequence[object]]) -> None:
    for row in (header, *rows):
        ctx.emit("\t".join(str(cell) for cell in row))


def _json_lines(ctx: CliContext, rows: Sequence[Mapping[str, object]]) -> None:
    for row in rows:
        ctx.emit(json.dumps(row, ensure_ascii=False))


def _shown_agent(user_agent: str) -> str:
    """UA 由对方随意填写：控制字符换掉，不让它改动管理员的终端或打乱列。"""
    shown = user_agent[:_USER_AGENT_SHOWN]
    return "".join(char if char.isprintable() else "?" for char in shown)


def _missing_code(ctx: CliContext, code_id: int) -> int:
    ctx.emit(f"订阅码 {code_id} 不存在")
    return EXIT_FAILED


# ---------------------------------------------------------------- 查询


def _codes_list(ctx: CliContext, args: argparse.Namespace) -> int:
    overview = admin_ops.list_codes(ctx.db, ctx.clock)
    rows = [
        {
            "id": o.code.id,
            "label": o.code.label,
            "state": o.state,
            "expires_at": iso_utc(o.code.expires_at),
            "active_devices": o.active_devices,
            "max_devices": o.code.max_devices,
            "created_at": iso_utc(o.code.created_at),
            "note": o.code.note,
        }
        for o in overview
    ]
    if args.json:
        _json_lines(ctx, rows)
    elif not rows:
        ctx.emit("（没有订阅码）")
    else:
        _table(
            ctx,
            ("ID", "标签", "状态", "到期(UTC)", "设备", "备注"),
            [
                (r["id"], r["label"], r["state"], r["expires_at"],
                 f"{r['active_devices']}/{r['max_devices']}", r["note"] or "-")
                for r in rows
            ],
        )  # fmt: skip
    return EXIT_OK


def _sessions_list(ctx: CliContext, args: argparse.Namespace) -> int:
    rows = [
        {
            "id": s.id,
            "code_id": s.code_id,
            "created_at": iso_utc(s.created_at),
            "last_seen_at": iso_utc(s.last_seen_at),
            "ip": s.ip,
            "user_agent": s.user_agent,
        }
        for s in admin_ops.list_sessions(ctx.db, args.code_id)
    ]
    if args.json:
        _json_lines(ctx, rows)
    elif not rows:
        ctx.emit("（没有会话）")
    else:
        _table(
            ctx,
            ("ID", "订阅码ID", "登录(UTC)", "最近活跃(UTC)", "IP", "UA"),
            [
                (r["id"], r["code_id"], r["created_at"], r["last_seen_at"], r["ip"],
                 _shown_agent(str(r["user_agent"])))
                for r in rows
            ],
        )  # fmt: skip
    return EXIT_OK


def _login_row(entry: LoginAuditEntry, labels: Mapping[int, str]) -> dict[str, object]:
    return {
        "type": "login",
        "id": entry.id,
        "at": iso_utc(entry.at),
        "code_id": entry.code_id,
        "label": None if entry.code_id is None else labels.get(entry.code_id),
        "result": entry.result.value,
        "session_id": entry.session_id,
        "evicted": entry.evicted,
        "ip": entry.ip,
        "user_agent": entry.user_agent,
    }


def _print_sharing(ctx: CliContext, reports: Sequence[SharingReport], window_h: int) -> None:
    if not reports:
        ctx.emit(f"疑似共享：没有（最近 {window_h} 小时，仅供参考）")
        return
    ctx.emit(f"疑似共享（最近 {window_h} 小时）。仅供参考，换网络、换地点也会这样：")
    for report in reports:
        ctx.emit(f"  #{report.code_id} {report.label}：{reasons_text(report)}")


def _print_logins(ctx: CliContext, rows: Sequence[Mapping[str, object]], total: int) -> None:
    if not rows:
        ctx.emit("（没有登录记录）")
        return
    _table(
        ctx,
        ("时间(UTC)", "订阅码ID", "标签", "结果", "会话ID", "挤下线", "IP", "UA"),
        [
            (r["at"], r["code_id"] or "-", r["label"] or "-", r["result"], r["session_id"] or "-",
             r["evicted"], r["ip"], _shown_agent(str(r["user_agent"])))
            for r in rows
        ],
    )  # fmt: skip
    if total > len(rows):
        ctx.emit(f"共 {total} 条，只列出最近 {len(rows)} 条")


def _audit_logins(ctx: CliContext, args: argparse.Namespace) -> int:
    """共享提示固定看规则里的时间窗，与 `--hours` 无关。"""
    now_ms, rules = ctx.clock.now_ms(), load_sharing_rules()
    with ctx.db.read() as repo:
        total, entries = repo.recent_audit(now_ms - args.hours * _HOUR_MS, AUDIT_ROWS, args.code_id)
        reports = read_sharing(repo, now_ms=now_ms, rules=rules, code_id=args.code_id)
        labels = {code.id: code.label for code in repo.list_codes()}
    logins = [_login_row(entry, labels) for entry in entries]
    suspected = [report for report in reports if report.suspected]
    if total > len(entries):
        _log.warning("audit_rows_truncated", total=total, shown=len(entries))
    if args.json:
        sharing = [{"type": "sharing", **sharing_row(report)} for report in suspected]
        _json_lines(ctx, [*logins, *sharing])
        return EXIT_OK
    _print_logins(ctx, logins, total)
    _print_sharing(ctx, suspected, rules.window_h)
    return EXIT_OK


# ---------------------------------------------------------------- 改动


def _codes_create(ctx: CliContext, actions: AdminActions, args: argparse.Namespace) -> int:
    created = actions.create_codes(
        CLI_SOURCE,
        label=args.label,
        days=args.days,
        devices=args.devices,
        count=args.count,
        note=args.note,
    )
    for item in created:
        ctx.emit(item.plaintext)
    return EXIT_OK


def _codes_revoke(ctx: CliContext, actions: AdminActions, args: argparse.Namespace) -> int:
    kicked = actions.revoke_code(CLI_SOURCE, args.id)
    if kicked is None:
        return _missing_code(ctx, args.id)
    ctx.emit(f"已吊销订阅码 {args.id}，踢出会话 {kicked} 个")
    return EXIT_OK


def _codes_restore(ctx: CliContext, actions: AdminActions, args: argparse.Namespace) -> int:
    restored = actions.restore_code(CLI_SOURCE, args.id)
    if restored is None:
        return _missing_code(ctx, args.id)
    if not restored.changed:
        ctx.emit(f"订阅码 {args.id} 没有被吊销，没有改动")
        return EXIT_OK
    expires = iso_utc(restored.code.expires_at)
    if restored.state == "expired":
        ctx.emit(f"已恢复订阅码 {args.id}，但它已过期(UTC {expires})，还要用 codes extend 延期")
        return EXIT_OK
    ctx.emit(f"已恢复订阅码 {args.id}，到期时间(UTC): {expires}；被踢出的设备需要重新登录")
    return EXIT_OK


def _codes_extend(ctx: CliContext, actions: AdminActions, args: argparse.Namespace) -> int:
    updated = actions.extend_code(CLI_SOURCE, args.id, days=args.days)
    if updated is None:
        return _missing_code(ctx, args.id)
    ctx.emit(f"订阅码 {args.id} 新的到期时间(UTC): {iso_utc(updated.expires_at)}")
    return EXIT_OK


def _codes_edit(ctx: CliContext, actions: AdminActions, args: argparse.Namespace) -> int:
    edit = admin_ops.CodeEdit(devices=args.devices, label=args.label, note=args.note)
    edited = actions.edit_code(CLI_SOURCE, args.id, edit)
    if edited is None:
        return _missing_code(ctx, args.id)
    before, after = edited.before, edited.after
    ctx.emit(
        f"已修改订阅码 {args.id}：设备上限 {before.max_devices} → {after.max_devices}，"
        f"标签「{after.label}」，备注「{after.note or '-'}」"
    )
    if edited.active_devices > after.max_devices:
        ctx.emit(f"现有 {edited.active_devices} 台在登录中，多出的在这个码下次登录时才会被踢")
    return EXIT_OK


def _sessions_kick(ctx: CliContext, actions: AdminActions, args: argparse.Namespace) -> int:
    if not actions.kick_session(CLI_SOURCE, args.id):
        ctx.emit(f"会话 {args.id} 不存在")
        return EXIT_FAILED
    ctx.emit(f"已踢出会话 {args.id}")
    return EXIT_OK


# ---------------------------------------------------------------- 执行

_Command = tuple[str, str]
# 库写不进时查询照样可用：排查故障正需要它们。
_QUERIES: Final[Mapping[_Command, Callable[[CliContext, argparse.Namespace], int]]] = {
    ("codes", "list"): _codes_list,
    ("sessions", "list"): _sessions_list,
    ("audit", "logins"): _audit_logins,
}
_CHANGES: Final[
    Mapping[_Command, Callable[[CliContext, AdminActions, argparse.Namespace], int]]
] = {
    ("codes", "create"): _codes_create,
    ("codes", "revoke"): _codes_revoke,
    ("codes", "restore"): _codes_restore,
    ("codes", "extend"): _codes_extend,
    ("codes", "edit"): _codes_edit,
    ("sessions", "kick"): _sessions_kick,
}


def _change(ctx: CliContext, command: _Command, args: argparse.Namespace) -> int:
    store = AdminStore(ctx.db, ctx.settings.db_url)
    try:
        audit = AdminAudit(store, ctx.clock)
        actions = AdminActions(ctx.db, ctx.settings, ctx.clock, audit)
        return _CHANGES[command](ctx, actions, args)
    except AuditUnavailableError as exc:
        _log.error("admin_audit_unavailable", action=str(exc), hint="审计写不进去，操作没有执行")
        return EXIT_FAILED
    finally:
        store.close()


def _ops_test(args: argparse.Namespace, out: TextIO, clock: Clock) -> int:
    """不碰登录库：中继停着、库坏了时也要能试渠道。"""
    report = run_ops_test(load_ops_settings(), args.channel, clock.now_ms())
    out.write(f"{report.detail}\n")
    if not report.configured:
        return EXIT_USAGE
    return EXIT_OK if report.ok else EXIT_FAILED


def run(args: argparse.Namespace, out: TextIO, clock: Clock) -> int:
    """执行一条管理命令，返回退出码。

    Raises:
        ConfigError: 配置缺失或非法。
        DatabaseError: 数据库不可用或操作失败。
    """
    if args.group == "ops-test":
        return _ops_test(args, out, clock)
    settings = load_admin_settings()
    command = (args.group, args.action)
    query = _QUERIES.get(command)
    db = Database(settings.db_url, require_write=query is None)
    try:
        ctx = CliContext(db, settings, clock, out)
        return _change(ctx, command, args) if query is None else query(ctx, args)
    finally:
        db.close()
