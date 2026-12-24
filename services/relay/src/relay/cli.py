"""命令行入口：`python -m relay serve` 与 `python -m relay admin ...`。

退出码：0 成功；1 运行失败（目标不存在、数据库或端口出错）；2 用法或配置错误。
订阅码明文只写到标准输出（每行一个），日志走标准错误且不含明文。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, TextIO

from common.clock import Clock, SystemClock
from common.logging import configure, get_logger
from relay import admin_ops, serve
from relay.config import AdminSettings, ConfigError, load_admin_settings, load_settings
from relay.db import Database, DatabaseError
from relay.public import iso_utc
from relay.runtime import build_runtime

_log = get_logger(__name__)

EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_USAGE: Final = 2
_USER_AGENT_SHOWN: Final = 60


@dataclass(frozen=True, slots=True)
class AdminContext:
    db: Database
    settings: AdminSettings
    clock: Clock
    out: TextIO

    def emit(self, line: str) -> None:
        self.out.write(line + "\n")


def _positive(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"需要整数: {raw!r}") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError(f"需要正整数: {raw!r}")
    return value


def _non_blank(raw: str) -> str:
    if not raw.strip():
        raise argparse.ArgumentTypeError("不能为空")
    return raw.strip()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m relay", description="中继服务与管理命令")
    top = parser.add_subparsers(dest="command", required=True)
    top.add_parser("serve", help="启动公开应用与写入口（同进程）")
    admin = top.add_parser("admin", help="订阅码与会话管理").add_subparsers(
        dest="group", required=True
    )

    codes = admin.add_parser("codes", help="订阅码").add_subparsers(dest="action", required=True)
    create = codes.add_parser("create", help="生成订阅码（明文只打印这一次）")
    create.add_argument("--label", required=True, type=_non_blank, help="显示给用户的订阅标签")
    create.add_argument("--days", required=True, type=_positive, help="有效天数")
    create.add_argument("--devices", required=True, type=_positive, help="设备上限")
    create.add_argument("--count", type=_positive, default=1, help="生成个数（默认 1）")
    create.add_argument("--note", default=None, help="内部备注")
    codes.add_parser("list", help="列出订阅码").add_argument("--json", action="store_true")
    codes.add_parser("revoke", help="吊销并踢掉其全部会话").add_argument("id", type=_positive)
    extend = codes.add_parser("extend", help="延期（已过期的从现在起算）")
    extend.add_argument("id", type=_positive)
    extend.add_argument("--days", required=True, type=_positive)

    sessions = admin.add_parser("sessions", help="会话").add_subparsers(
        dest="action", required=True
    )
    listing = sessions.add_parser("list", help="列出在线会话")
    listing.add_argument("--code-id", type=_positive, default=None)
    listing.add_argument("--json", action="store_true")
    sessions.add_parser("kick", help="踢掉一个会话").add_argument("id", type=_positive)
    return parser


def _table(ctx: AdminContext, header: Sequence[str], rows: Sequence[Sequence[object]]) -> None:
    for row in (header, *rows):
        ctx.emit("\t".join(str(cell) for cell in row))


def _json_lines(ctx: AdminContext, rows: Sequence[Mapping[str, object]]) -> None:
    for row in rows:
        ctx.emit(json.dumps(row, ensure_ascii=False))


def _codes_create(ctx: AdminContext, args: argparse.Namespace) -> int:
    created = admin_ops.create_codes(
        ctx.db,
        ctx.settings,
        ctx.clock,
        label=args.label,
        days=args.days,
        devices=args.devices,
        count=args.count,
        note=args.note,
    )
    for item in created:
        ctx.emit(item.plaintext)
    return EXIT_OK


def _codes_list(ctx: AdminContext, args: argparse.Namespace) -> int:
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


def _codes_revoke(ctx: AdminContext, args: argparse.Namespace) -> int:
    kicked = admin_ops.revoke_code(ctx.db, ctx.clock, args.id)
    if kicked is None:
        ctx.emit(f"订阅码 {args.id} 不存在")
        return EXIT_FAILED
    ctx.emit(f"已吊销订阅码 {args.id}，踢出会话 {kicked} 个")
    return EXIT_OK


def _codes_extend(ctx: AdminContext, args: argparse.Namespace) -> int:
    updated = admin_ops.extend_code(ctx.db, ctx.clock, args.id, days=args.days)
    if updated is None:
        ctx.emit(f"订阅码 {args.id} 不存在")
        return EXIT_FAILED
    ctx.emit(f"订阅码 {args.id} 新的到期时间(UTC): {iso_utc(updated.expires_at)}")
    return EXIT_OK


def _sessions_list(ctx: AdminContext, args: argparse.Namespace) -> int:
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
                 str(r["user_agent"])[:_USER_AGENT_SHOWN])
                for r in rows
            ],
        )  # fmt: skip
    return EXIT_OK


def _sessions_kick(ctx: AdminContext, args: argparse.Namespace) -> int:
    if not admin_ops.kick_session(ctx.db, args.id):
        ctx.emit(f"会话 {args.id} 不存在")
        return EXIT_FAILED
    ctx.emit(f"已踢出会话 {args.id}")
    return EXIT_OK


_ADMIN_COMMANDS: Final[
    Mapping[tuple[str, str], Callable[[AdminContext, argparse.Namespace], int]]
] = {
    ("codes", "create"): _codes_create,
    ("codes", "list"): _codes_list,
    ("codes", "revoke"): _codes_revoke,
    ("codes", "extend"): _codes_extend,
    ("sessions", "list"): _sessions_list,
    ("sessions", "kick"): _sessions_kick,
}


# 库写不进时这些命令照样可用：排查故障正需要它们。
_READ_ONLY_COMMANDS: Final = frozenset({("codes", "list"), ("sessions", "list")})


def _run_admin(args: argparse.Namespace, out: TextIO, clock: Clock) -> int:
    settings = load_admin_settings()
    command = (args.group, args.action)
    db = Database(settings.db_url, require_write=command not in _READ_ONLY_COMMANDS)
    try:
        handler = _ADMIN_COMMANDS[command]
        return handler(AdminContext(db, settings, clock, out), args)
    finally:
        db.close()


def _run_serve(clock: Clock) -> int:
    runtime = build_runtime(load_settings(), clock)
    try:
        serve.serve(runtime)
    except KeyboardInterrupt:
        _log.info("serve_interrupted")
    except OSError as exc:
        _log.error("serve_failed", error=str(exc))
        return EXIT_FAILED
    finally:
        runtime.close()
    return EXIT_OK


def main(
    argv: Sequence[str] | None = None, *, out: TextIO | None = None, clock: Clock | None = None
) -> int:
    """解析参数并执行；返回进程退出码（不调用 `sys.exit`）。"""
    configure("relay")
    try:
        args = _build_parser().parse_args(argv)
    except SystemExit as exc:  # argparse 用法错误（或 --help）
        return EXIT_OK if exc.code in (0, None) else EXIT_USAGE
    used_clock: Clock = clock if clock is not None else SystemClock()
    try:
        if args.command == "serve":
            return _run_serve(used_clock)
        return _run_admin(args, out if out is not None else sys.stdout, used_clock)
    except ConfigError as exc:
        _log.error("config_error", error=str(exc))
        return EXIT_USAGE
    except DatabaseError as exc:
        _log.error("database_error", error=str(exc), command=args.command)
        return EXIT_FAILED
