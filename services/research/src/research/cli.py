"""命令行：解析参数，再按「模块:函数」惰性分派给各子模块。

退出码：0 成功；1 命令执行失败（含尚未实现）；2 参数或环境变量不对。
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from common.clock import SystemClock
from common.logging import configure, get_logger
from research import commands as c
from research.config import ConfigError, Settings, load_settings
from research.errors import ResearchError

__all__ = ["COMMANDS", "Command", "build_parser", "main", "parse_time", "parse_windows"]

_log = get_logger(__name__)
EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_USAGE: Final = 2
_DEFAULT_WINDOWS: Final = "4,8,24,72"
_DEFAULT_EVENT_WINDOWS: Final = "1,4,24,72"


@dataclass(frozen=True, slots=True)
class Command:
    """一个子命令。

    Attributes:
        path: 命令路径，如 ("export", "bars")。
        help: 帮助文字。
        handler: 处理函数的位置 "模块:函数"，执行到才导入。
        configure: 往子解析器上加参数。
        build: 解析结果 + 配置 → 处理函数的参数对象；取值不合法抛 `ValueError`。
    """

    path: tuple[str, ...]
    help: str
    handler: str
    configure: Callable[[argparse.ArgumentParser], None]
    build: Callable[[argparse.Namespace, Settings], object]


def parse_time(text: str) -> int:
    """ISO 日期 / 时刻（无时区按 UTC）或毫秒时间戳 → UTC 毫秒。

    Raises:
        ValueError: 两种写法都不是。
    """
    if text.isdigit():
        return int(text)
    moment = dt.datetime.fromisoformat(text)
    aware = moment if moment.tzinfo else moment.replace(tzinfo=dt.UTC)
    return int(aware.timestamp() * 1000)


def parse_windows(text: str) -> tuple[int, ...]:
    """逗号分隔的窗口小时数 → 去重升序元组；空或非正抛 `ValueError`。"""
    windows = tuple(sorted({int(part) for part in text.split(",")}))
    if windows[0] <= 0:
        raise ValueError(f"窗口必须为正整数: {text}")
    return windows


def _argtype[T](parse: Callable[[str], T], name: str) -> Callable[[str], T]:
    """让 argparse 报错时给出中文原因。"""

    def convert(text: str) -> T:
        try:
            return parse(text)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"不是合法的{name}: {text}") from exc

    return convert


_TIME: Final = _argtype(parse_time, "时刻（ISO 日期或毫秒）")
_WINDOWS: Final = _argtype(parse_windows, "窗口列表")


def _range_args(parser: argparse.ArgumentParser, *, to_required: bool) -> None:
    parser.add_argument("--from", dest="from_ms", type=_TIME, help="起点，默认取 RESEARCH_FROM")
    parser.add_argument("--to", dest="to_ms", type=_TIME, required=to_required, help="终点")


def _range(ns: argparse.Namespace, settings: Settings) -> tuple[int, int | None]:
    start: int = settings.from_ms if ns.from_ms is None else ns.from_ms
    end: int | None = ns.to_ms
    if end is not None and end <= start:
        raise ValueError("--to 必须晚于 --from")
    return start, end


def _closed_range(ns: argparse.Namespace, settings: Settings) -> tuple[int, int]:
    start, end = _range(ns, settings)
    if end is None:  # pragma: no cover - argparse 已要求必填
        raise ValueError("缺少 --to")
    return start, end


def _panel_arg(parser: argparse.ArgumentParser, *, required: bool = True) -> None:
    parser.add_argument("--panel", dest="panel_id", required=required, help="面板标识")


def _holdout_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--unseal-holdout",
        action="store_true",
        help="读取封存的留出集；每次开封都会登记，报告首页写明已查看次数",
    )


def _backfill_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source", default="all", help="来源名，默认 all")
    _range_args(parser, to_required=False)


def _export_bars_args(parser: argparse.ArgumentParser) -> None:
    _range_args(parser, to_required=True)
    parser.add_argument("--out", type=Path, required=True, help="输出目录")


def _export_panel_args(parser: argparse.ArgumentParser) -> None:
    _panel_arg(parser)
    parser.add_argument("--seedable", action="store_true", help="只导出可回灌基线的因子")
    _out_file(parser)


def _panel_build_args(parser: argparse.ArgumentParser) -> None:
    _range_args(parser, to_required=True)
    _panel_arg(parser, required=False)


def _study_factors_args(parser: argparse.ArgumentParser) -> None:
    _panel_arg(parser)
    parser.add_argument("--windows", type=_WINDOWS, default=_DEFAULT_WINDOWS, help="窗口小时数")
    _holdout_arg(parser)


def _study_events_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--events", dest="events_file", type=Path, help="线上导出的事件文件")
    parser.add_argument("--windows", type=_WINDOWS, default=_DEFAULT_EVENT_WINDOWS)
    parser.add_argument("--split-by", dest="split_factor", help="按该因子的三分位切分")
    _panel_arg(parser, required=False)
    _holdout_arg(parser)


def _build_study_events(ns: argparse.Namespace, _settings: Settings) -> c.StudyEventsArgs:
    if ns.split_factor is not None and ns.panel_id is None:
        raise ValueError("--split-by 需要同时给 --panel")
    return c.StudyEventsArgs(
        events_file=ns.events_file,
        windows_h=ns.windows,
        split_factor=ns.split_factor,
        panel_id=ns.panel_id,
        unseal_holdout=ns.unseal_holdout,
    )


def _fit_args(parser: argparse.ArgumentParser) -> None:
    _panel_arg(parser)
    parser.add_argument("--version", dest="scorer_version", required=True, help="新规则版本名")


def _eval_args(parser: argparse.ArgumentParser) -> None:
    _panel_arg(parser)
    parser.add_argument("--rules", dest="scorer_file", type=Path, required=True)
    parser.add_argument("--baseline", dest="baseline_file", type=Path)
    _holdout_arg(parser)


def _positional(parser: argparse.ArgumentParser, name: str) -> None:
    parser.add_argument(name, type=Path)


def _out_file(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--out", type=Path, required=True, help="输出文件")


def _pivots_args(parser: argparse.ArgumentParser) -> None:
    _panel_arg(parser)
    _out_file(parser)


COMMANDS: Final[tuple[Command, ...]] = (
    Command(
        ("backfill",), "回补长历史（断点续传）", "research.backfill:run_backfill", _backfill_args,
        lambda ns, s: c.BackfillArgs(ns.source, *_range(ns, s)),
    ),
    Command(
        ("status",), "各序列的覆盖范围与缺口", "research.backfill:run_status",
        lambda parser: None, lambda ns, s: c.StatusArgs(),
    ),
    Command(
        ("export", "bars"), "导出 K 线与点序列", "research.transfer:run_export_bars",
        _export_bars_args, lambda ns, s: c.ExportBarsArgs(*_closed_range(ns, s), ns.out),
    ),
    Command(
        ("export", "panel"), "导出面板", "research.transfer:run_export_panel", _export_panel_args,
        lambda ns, s: c.ExportPanelArgs(ns.panel_id, ns.seedable, ns.out),
    ),
    Command(
        ("import", "p2"), "导入长回放产物", "research.transfer:run_import_p2",
        lambda parser: _positional(parser, "directory"),
        lambda ns, s: c.ImportP2Args(ns.directory),
    ),
    Command(
        ("import", "market-panel"), "导入线上面板", "research.transfer:run_import_panel",
        lambda parser: _positional(parser, "file"), lambda ns, s: c.ImportPanelArgs(ns.file),
    ),
    Command(
        ("panel", "build"), "重算长历史面板", "research.panel:run_panel_build", _panel_build_args,
        lambda ns, s: c.PanelBuildArgs(*_closed_range(ns, s), ns.panel_id),
    ),
    Command(
        ("study", "factors"), "因子研究", "research.study.factors:run_study_factors",
        _study_factors_args,
        lambda ns, s: c.StudyFactorsArgs(ns.panel_id, ns.windows, ns.unseal_holdout),
    ),
    Command(
        ("study", "events"), "事件研究", "research.study.events:run_study_events",
        _study_events_args, _build_study_events,
    ),
    Command(
        ("fit", "scorer"), "定权", "research.study.fit:run_fit_scorer", _fit_args,
        lambda ns, s: c.FitScorerArgs(ns.panel_id, ns.scorer_version),
    ),
    Command(
        ("eval", "scorer"), "评估规则文件", "research.study.evaluate:run_eval_scorer", _eval_args,
        lambda ns, s: c.EvalScorerArgs(
            ns.panel_id, ns.scorer_file, ns.baseline_file, ns.unseal_holdout
        ),
    ),
    Command(
        ("pivots", "init"), "生成初始组合库", "research.study.pivots:run_pivots_init",
        _pivots_args, lambda ns, s: c.PivotsInitArgs(ns.panel_id, ns.out),
    ),
)  # fmt: skip
"""全部子命令；路径与处理函数的位置都已定稿。"""


def build_parser() -> argparse.ArgumentParser:
    """按 `COMMANDS` 搭出解析器；两级命令的第一级是分组。"""
    parser = argparse.ArgumentParser(prog="python -m research", description=__doc__)
    top = parser.add_subparsers(required=True, metavar="命令")
    groups: dict[str, Any] = {}
    for command in COMMANDS:
        *group, leaf = command.path
        parent = top
        if group:
            if group[0] not in groups:
                holder = top.add_parser(group[0], help=f"{group[0]} 类命令")
                groups[group[0]] = holder.add_subparsers(required=True, metavar="子命令")
            parent = groups[group[0]]
        child = parent.add_parser(leaf, help=command.help, description=command.help)
        command.configure(child)
        child.set_defaults(command=command)
    return parser


def _resolve(handler: str) -> Callable[[c.CommandContext, object], int]:
    module_name, _, function = handler.partition(":")
    resolved: Callable[[c.CommandContext, object], int] = getattr(
        importlib.import_module(module_name), function
    )
    return resolved


def _dispatch(command: Command, ctx: c.CommandContext, args: object) -> int:
    name = " ".join(command.path)
    _log.info("command_started", command=name, args=repr(args))
    try:
        code = _resolve(command.handler)(ctx, args)
    except NotImplementedError:
        _log.error("command_not_implemented", command=name, handler=command.handler)
        return EXIT_FAILED
    except ResearchError as exc:
        _log.error("command_failed", command=name, error=type(exc).__name__, detail=str(exc))
        return EXIT_FAILED
    except KeyboardInterrupt:
        _log.warning("command_interrupted", command=name)
        return EXIT_FAILED
    except Exception as exc:
        _log.exception("command_crashed", command=name, error=type(exc).__name__)
        return EXIT_FAILED
    _log.info("command_finished", command=name, exit_code=code)
    return code


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口；返回退出码（参数写错时由 argparse 直接以 2 退出）。"""
    ns = build_parser().parse_args(argv)
    configure("research")
    command: Command = ns.command
    try:
        settings = load_settings()
        args = command.build(ns, settings)
    except ConfigError:
        return EXIT_USAGE
    except ValueError as exc:
        _log.error("command_args_invalid", command=" ".join(command.path), detail=str(exc))
        return EXIT_USAGE
    return _dispatch(command, c.CommandContext(settings=settings, clock=SystemClock()), args)
