"""命令行入口（规格 1.1、3.3、5.1、5.2、6.4、7.4、第 12 节）。

- `run`：常驻，直到 SIGTERM / SIGINT；`once`：花一点权重跑一轮、发布后退出；
- `replay --fixtures <目录>`：把链上各块的契约样例发给中继，不连数据源；
- `backfill`：补齐 CEX 历史，可重复执行；
- `seed-import --file <路径>`：登记冷启动种子（规则文件里启用后才能用）；
- `cex-replay`、`liq-calibrate`、`budget-report`：读历史，输出 JSON 报告；
- `sentinel-replay --archive <副本> --chain-db <副本>`：在归档库与链上库的副本上重跑哨兵，与线上同期
  事件逐条对照；不发布、不推送、不打开线上库；
- `smoke`：对每个外部接口各发一次最小请求。

报告写到标准输出（`--out` 则另存文件），日志写到标准错误。退出码：0 成功；1 运行失败；2 配置错误。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from chain.config import ConfigError, Settings, load_settings
from chain.errors import MarketDbError, StorageError
from chain.runtime import commands
from chain.runtime.replay import ReplayError
from chain.runtime.seed import SeedError
from chain.runtime.tools import Report, ToolError
from common.clock import Clock, SystemClock
from common.logging import configure, get_logger
from sentinelkit import RuleFileError

__all__ = ["EXIT_CONFIG", "EXIT_FAILED", "EXIT_OK", "build_parser", "main"]

_log = get_logger("chain.main")

EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_CONFIG: Final = 2


def _positive(text: str) -> float:
    value = float(text)
    if not value > 0:
        raise argparse.ArgumentTypeError("必须为正数")
    return value


def _positive_int(text: str) -> int:
    value = int(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("必须为正整数")
    return value


def _non_negative_int(text: str) -> int:
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("不能为负数")
    return value


def _utc_ms(text: str) -> int:
    """ISO 8601 时刻 → 毫秒；没写时区的按 UTC。"""
    try:
        at = datetime.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("时刻写成 2026-12-24T08:00，按 UTC") from exc
    return round((at if at.tzinfo else at.replace(tzinfo=UTC)).timestamp() * 1000)


def build_parser() -> argparse.ArgumentParser:
    """全部子命令。"""
    parser = argparse.ArgumentParser(prog="python -m chain", description="链上与交易所持仓")
    sub = parser.add_subparsers(dest="command", required=True)
    out = argparse.ArgumentParser(add_help=False)
    out.add_argument("--out", type=Path, default=None, help="报告另存为这个文件")

    sub.add_parser("run", help="常驻：采集、计算、发布")
    sub.add_parser("once", help="跑一轮、发布后退出")
    replay = sub.add_parser("replay", help="用契约样例发布链上各块（不连数据源）")
    replay.add_argument("--fixtures", required=True, type=Path, help="含 *.envelope.json 的目录")
    replay.add_argument("--keep-times", action="store_true", help="不平移样例里的时刻")
    replay.add_argument(
        "--age-s", type=_non_negative_int, default=0, help="把生成时刻设为多少秒之前"
    )
    sub.add_parser("backfill", parents=[out], help="补齐 CEX 历史（可重复执行）")
    seed = sub.add_parser("seed-import", parents=[out], help="登记冷启动种子地址")
    seed.add_argument("--file", required=True, type=Path, help="每行 地址[,BTC 仓位]")
    cex = sub.add_parser("cex-replay", parents=[out], help="回放各所批次状态机，给出统计")
    cex.add_argument("--days", type=_positive_int, default=30, help="回放近多少天，默认 30")
    _add_sentinel_replay(sub.add_parser(
        "sentinel-replay", parents=[out], help="在归档与链上库的副本上重跑哨兵，并与线上逐条对照"
    ))  # fmt: skip
    liq = sub.add_parser("liq-calibrate", parents=[out], help="用实际强平校准清算估算带")
    liq.add_argument("--days", type=_positive_int, default=None, help="用近多少天，缺省按规则文件")
    sub.add_parser("smoke", parents=[out], help="对每个外部接口各发一次最小请求")
    budget = sub.add_parser("budget-report", parents=[out], help="HL 权重占用报告")
    budget.add_argument("--hours", type=_positive, default=24.0, help="近多少小时，默认 24")
    return parser


def _add_sentinel_replay(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--archive", required=True, type=Path, help="中继归档库的副本")
    parser.add_argument("--chain-db", required=True, type=Path, help="链上库的副本")
    parser.add_argument(
        "--from",
        dest="start_ms",
        type=_utc_ms,
        default=None,
        help="从何时起（UTC），缺省放整份归档",
    )
    parser.add_argument("--to", dest="end_ms", type=_utc_ms, default=None, help="到何时止（UTC）")
    parser.add_argument(
        "--rules", type=Path, default=None, help="另一份 chain_sentinels 规则文件，并排跑一遍作对比"
    )


def _emit(report: Report, out: Path | None) -> int:
    """报告写到标准输出，或写进文件。"""
    text = json.dumps(report.body, ensure_ascii=False, indent=2) + "\n"
    if out is None:
        sys.stdout.write(text)
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        _log.info("report_written", path=str(out))
    return EXIT_OK if report.ok else EXIT_FAILED


def _dispatch(args: argparse.Namespace, settings: Settings, clock: Clock) -> int:
    if args.command in ("run", "once"):
        ok = asyncio.run(commands.serve(settings, forever=args.command == "run", clock=clock))
        return EXIT_OK if ok else EXIT_FAILED
    if args.command == "replay":
        ok = asyncio.run(
            commands.replay(
                settings, args.fixtures, clock, age_s=args.age_s, keep_times=args.keep_times
            )
        )
        return EXIT_OK if ok else EXIT_FAILED
    return _emit(asyncio.run(commands.run_tool(args, settings, clock)), args.out)


def main(argv: Sequence[str] | None = None) -> int:
    """解析参数并执行，返回退出码；不抛异常。"""
    args = build_parser().parse_args(argv)
    configure("chain")
    # httpx 每个请求打一条 INFO：每分钟几百条，淹没业务日志
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        settings = load_settings()
        _log.info("starting", command=args.command, relay=settings.relay_ingest_url)
        return _dispatch(args, settings, SystemClock())
    except (ConfigError, RuleFileError) as exc:
        _log.error("config_error", error=str(exc))
        return EXIT_CONFIG
    except (ReplayError, SeedError, ToolError, StorageError, MarketDbError) as exc:
        _log.error("command_failed", command=args.command, error=str(exc))
        return EXIT_FAILED
    except Exception as exc:
        _log.exception("command_crashed", command=args.command, error=type(exc).__name__)
        return EXIT_FAILED
