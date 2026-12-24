"""命令行入口：`python -m relay serve` 与 `python -m relay admin ...`（见 `relay.admincli`）。

退出码：0 成功；1 运行失败（目标不存在、数据库或端口出错）；2 用法或配置错误。
订阅码明文只写到标准输出（每行一个），日志走标准错误且不含明文。
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from typing import TextIO

from common.clock import Clock, SystemClock
from common.logging import configure, get_logger
from relay import adminargs, admincli, serve
from relay.admincli import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from relay.config import ConfigError, load_settings
from relay.db import DatabaseError
from relay.runtime import build_runtime

_log = get_logger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m relay", description="中继服务与管理命令")
    top = parser.add_subparsers(dest="command", required=True)
    top.add_parser("serve", help="启动公开应用与写入口（同进程）")
    adminargs.add_arguments(top.add_parser("admin", help="订阅码、会话、登录审计与运维告警自检"))
    return parser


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
        adminargs.check_arguments(args)
    except SystemExit as exc:  # argparse 用法错误（或 --help）
        return EXIT_OK if exc.code in (0, None) else EXIT_USAGE
    used_clock: Clock = clock if clock is not None else SystemClock()
    try:
        if args.command == "serve":
            return _run_serve(used_clock)
        return admincli.run(args, out if out is not None else sys.stdout, used_clock)
    except ConfigError as exc:
        _log.error("config_error", error=str(exc))
        return EXIT_USAGE
    except DatabaseError as exc:
        _log.error("database_error", error=str(exc), command=args.command)
        return EXIT_FAILED
