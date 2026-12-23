"""`python -m market.p4 <命令>`：P4 的离线命令。常驻部分随 `python -m market run` 一起跑，不在这里。

- `long-replay --bars <导出目录> --out <产物目录>`：用研究库导出的长历史 K 线回放结构引擎与哨兵。
- `replay-diff --bars <导出目录> --out <报告.jsonl>`：行情库与导出的重叠区间各回放一次，逐条列差异。
- `export-panel --from <时刻> --to <时刻> --out <文件>`：导出线上因子面板给研究库。
- `import-baseline --file <文件>`：把研究库导出的长历史正式格回灌成标准化基线。
- `outcomes-import --events <events.jsonl> --bars <导出目录>`：导入长回放样本的事后表现。
- `rescore --rules <规则文件> --from <时刻> --to <时刻>`：用一份评分规则重算历史分数。

加命令：往 `COMMANDS` 里加一项。处理函数写成「模块:函数」，执行到才导入，签名为
`(Settings, Clock, argparse.Namespace) -> None`；可预期的失败抛 `_EXPECTED` 里列的异常。

退出码：0 成功；1 运行失败；2 参数或配置错误。
"""

from __future__ import annotations

import argparse
import importlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from common.clock import Clock, SystemClock
from common.logging import configure, get_logger
from market.config import ConfigError, load_settings
from market.p4._exchange_io import ExchangeFileError
from market.rules import RulesError
from market.runtime.cli_p2 import parse_utc_ms
from market.storage import StorageError
from quant.rules import RulesError as QuantRulesError

__all__ = ["COMMANDS", "Command", "build_parser", "main"]

_log = get_logger(__name__)
EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_CONFIG: Final = 2
_EXPECTED: Final = (ExchangeFileError, StorageError)


@dataclass(frozen=True, slots=True)
class Command:
    """一个子命令。

    Attributes:
        name: 命令名。
        help: 帮助文字。
        handler: 处理函数的位置「模块:函数」，执行到才导入。
        configure: 往子解析器上加参数。
    """

    name: str
    help: str
    handler: str
    configure: Callable[[argparse.ArgumentParser], None]


def _bars_to(out_help: str) -> Callable[[argparse.ArgumentParser], None]:
    def configure_parser(parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--bars", required=True, type=Path, help="`research export bars` 的导出目录"
        )
        parser.add_argument("--out", required=True, type=Path, help=out_help)

    return configure_parser


def _span_args(parser: argparse.ArgumentParser) -> None:
    moment = "UTC：YYYY-MM-DD 或 YYYY-MM-DDTHH:MM"
    parser.add_argument(
        "--from", dest="from_ms", required=True, type=parse_utc_ms, help=f"起点（不含），{moment}"
    )
    parser.add_argument(
        "--to", dest="to_ms", required=True, type=parse_utc_ms, help=f"终点（含），{moment}"
    )


def _panel_args(parser: argparse.ArgumentParser) -> None:
    _span_args(parser)
    parser.add_argument("--out", required=True, type=Path, help="输出的 jsonl 文件")


def _rescore_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--rules", required=True, type=Path, help="评分规则文件，文件名是 <版本名>.json"
    )
    _span_args(parser)


def _outcomes_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--events", required=True, type=Path, help="长回放产物里的 events.jsonl（旁边要有汇总）"
    )
    parser.add_argument(
        "--bars", required=True, type=Path, help="那次长回放用的 `research export bars` 导出目录"
    )


def _baseline_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--file", required=True, type=Path, help="`research export panel --seedable` 的导出文件"
    )


_HANDLERS: Final = "market.p4._exchange_commands"
COMMANDS: Final[tuple[Command, ...]] = (
    Command(
        "long-replay", "用研究库导出的长历史 K 线回放结构引擎与哨兵（不发布、不推送、不写库）",
        f"{_HANDLERS}:run_long_replay_command", _bars_to("产物目录，必须不存在或为空"),
    ),
    Command(
        "replay-diff", "行情库与导出的重叠区间各回放一次，逐条列出差异及原因",
        f"{_HANDLERS}:run_replay_diff_command", _bars_to("报告文件（JSON Lines，末行是汇总）"),
    ),
    Command(
        "export-panel", "导出线上因子面板给研究库",
        f"{_HANDLERS}:run_export_panel_command", _panel_args,
    ),
    Command(
        "import-baseline", "回灌标准化基线（只填空格，不改线上算过的格）",
        "market.p4._baseline_import:run_import_baseline_command", _baseline_args,
    ),
    Command(
        "outcomes-import", "导入长回放样本的事后表现（整份替换上一批，统计时归「回放」一栏）",
        "market.p4._outcomes_import:run_outcomes_import_command", _outcomes_args,
    ),
    Command(
        "rescore", "用一份评分规则重算历史分数（只追加回放行，不动线上记录）",
        "market.p4._rescore_command:run_rescore_command", _rescore_args,
    ),
)  # fmt: skip


def build_parser() -> argparse.ArgumentParser:
    """由 `COMMANDS` 生成解析器。"""
    parser = argparse.ArgumentParser(prog="python -m market.p4", description="P4 离线命令")
    commands = parser.add_subparsers(required=True, metavar="<命令>")
    for command in COMMANDS:
        sub = commands.add_parser(command.name, help=command.help, description=command.help)
        command.configure(sub)
        sub.set_defaults(command=command)
    return parser


def _run(command: Command, args: argparse.Namespace, clock: Clock) -> None:
    settings = load_settings()
    module, _, function = command.handler.partition(":")
    _log.info("command_started", command=command.name, symbol=settings.symbol)
    getattr(importlib.import_module(module), function)(settings, clock, args)


def main(argv: Sequence[str] | None = None, *, clock: Clock | None = None) -> int:
    """命令行入口；返回退出码（参数写错时由 argparse 直接以 2 退出）。"""
    args = build_parser().parse_args(argv)
    configure("market")
    command: Command = args.command
    try:
        _run(command, args, clock or SystemClock())
    except (ConfigError, RulesError, QuantRulesError) as exc:
        _log.error("config_error", command=command.name, error=str(exc))
        return EXIT_CONFIG
    except _EXPECTED as exc:
        _log.error("command_failed", command=command.name, error=str(exc))
        return EXIT_FAILED
    except Exception:
        _log.exception("command_crashed", command=command.name)
        return EXIT_FAILED
    return EXIT_OK
