"""管理命令的参数定义与校验（执行在 `relay.admincli`）。"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from functools import partial
from typing import Any

from relay.admin.limits import DEFAULT_LIMITS
from relay.opsalert.settings import CHANNEL_ENV

__all__ = ["add_arguments", "check_arguments"]


def _positive(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"需要整数: {raw!r}") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError(f"需要正整数: {raw!r}")
    return value


def _audit_hours(raw: str) -> int:
    value = _positive(raw)
    if value > DEFAULT_LIMITS.max_audit_hours:
        raise argparse.ArgumentTypeError(f"最多 {DEFAULT_LIMITS.max_audit_hours} 小时: {raw!r}")
    return value


def _non_blank(raw: str) -> str:
    if not raw.strip():
        raise argparse.ArgumentTypeError("不能为空")
    return raw.strip()


def _require_change(edit: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.devices is None and args.label is None and args.note is None:
        edit.error("至少给出 --devices、--label、--note 中的一项")


def _add_code_commands(codes: Any) -> None:
    create = codes.add_parser("create", help="生成订阅码（明文只打印这一次）")
    create.add_argument("--label", required=True, type=_non_blank, help="显示给用户的订阅标签")
    create.add_argument("--days", required=True, type=_positive, help="有效天数")
    create.add_argument("--devices", required=True, type=_positive, help="设备上限")
    create.add_argument("--count", type=_positive, default=1, help="生成个数（默认 1）")
    create.add_argument("--note", default=None, help="内部备注")
    codes.add_parser("list", help="列出订阅码").add_argument("--json", action="store_true")
    codes.add_parser("revoke", help="吊销并踢掉其全部会话").add_argument("id", type=_positive)
    codes.add_parser(
        "restore", help="恢复误吊销的订阅码（不改到期日，设备要重新登录）"
    ).add_argument("id", type=_positive)
    extend = codes.add_parser("extend", help="延期（已过期的从现在起算）")
    extend.add_argument("id", type=_positive)
    extend.add_argument("--days", required=True, type=_positive)
    edit = codes.add_parser("edit", help="修改设备上限、标签、备注（只改给出的几项）")
    edit.add_argument("id", type=_positive)
    edit.add_argument("--devices", type=_positive, default=None, help="设备上限；调低不会立即踢人")
    edit.add_argument("--label", type=_non_blank, default=None, help="显示给用户的订阅标签")
    edit.add_argument("--note", default=None, help="内部备注；给空串清掉")
    edit.set_defaults(check=partial(_require_change, edit))


def add_arguments(admin: argparse.ArgumentParser) -> None:
    groups = admin.add_subparsers(dest="group", required=True)
    _add_code_commands(
        groups.add_parser("codes", help="订阅码").add_subparsers(dest="action", required=True)
    )
    sessions = groups.add_parser("sessions", help="会话").add_subparsers(
        dest="action", required=True
    )
    listing = sessions.add_parser("list", help="列出在线会话")
    listing.add_argument("--code-id", type=_positive, default=None)
    listing.add_argument("--json", action="store_true")
    sessions.add_parser("kick", help="踢掉一个会话").add_argument("id", type=_positive)

    audit = groups.add_parser("audit", help="审计").add_subparsers(dest="action", required=True)
    logins = audit.add_parser("logins", help="登录记录，末尾列出疑似共享的订阅码")
    logins.add_argument(
        "--hours",
        type=_audit_hours,
        default=DEFAULT_LIMITS.default_audit_hours,
        help=f"最近几小时（默认 {DEFAULT_LIMITS.default_audit_hours}）",
    )
    logins.add_argument("--code-id", type=_positive, default=None, help="只看一个订阅码")
    logins.add_argument("--json", action="store_true", help="每行一条，type 是 login 或 sharing")

    ops_test = groups.add_parser("ops-test", help="给运维告警的一个渠道发一条测试消息")
    ops_test.add_argument("--channel", required=True, choices=tuple(CHANNEL_ENV))


def check_arguments(args: argparse.Namespace) -> None:
    """跨参数的检查；不合格时和 argparse 一样以 `SystemExit(2)` 结束。"""
    check: Callable[[argparse.Namespace], None] | None = getattr(args, "check", None)
    if check is not None:
        check(args)
