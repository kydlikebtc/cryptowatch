"""三个交换命令的实现：长回放、重叠区间核对、线上面板导出（注册在 `market.p4.cli`）。"""

from __future__ import annotations

import argparse
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

from common.clock import Clock
from common.logging import get_logger
from market.config import Settings
from market.p4._exchange_io import ExchangeFileError, write_lines
from market.p4._longframes import LongSeries
from market.p4._overlap import replay_overlap, report_lines
from market.p4._panel_export import export_panel
from market.p4.longreplay import ReplayRules, load_long_series, run_long_replay
from market.p4.panel_job import load_factors
from market.p4.storage import open_p4_store
from market.runtime.p2.calcs import default_calcs
from market.runtime.tuning import Tuning
from market.runtime.wiring import load_p2_rules
from market.storage.repo import open_repo

__all__ = ["run_export_panel_command", "run_long_replay_command", "run_replay_diff_command"]

_log = get_logger(__name__)
_PER_STEP_LOGGERS: Final = ("market.calc", "market.sentinel", "market.runtime.p2")
"""这几处每一步（甚至每根 K 线）都打 INFO：线上一分钟一次正合适，回放几十万步就把进度淹了。"""


@contextmanager
def _muted(names: tuple[str, ...]) -> Iterator[None]:
    """临时只留 WARNING 以上，退出时恢复。"""
    loggers = [logging.getLogger(name) for name in names]
    levels = [logger.level for logger in loggers]
    try:
        for logger in loggers:
            logger.setLevel(logging.WARNING)
        yield
    finally:
        for logger, level in zip(loggers, levels, strict=True):
            logger.setLevel(level)


def _rules(settings: Settings) -> ReplayRules:
    rules = load_p2_rules(settings)
    return ReplayRules(rules.structure, rules.sentinels, Tuning())


def _series(settings: Settings, rules: ReplayRules, directory: Path) -> LongSeries:
    series = load_long_series(directory, rules.structure)
    if series.symbol != settings.symbol:
        raise ExchangeFileError(f"导出属于 {series.symbol}，当前标的是 {settings.symbol}")
    return series


def run_long_replay_command(settings: Settings, _clock: Clock, args: argparse.Namespace) -> None:
    """`long-replay --bars <导出目录> --out <产物目录>`。"""
    rules = _rules(settings)
    series = _series(settings, rules, args.bars)
    with _muted(_PER_STEP_LOGGERS):
        run_long_replay(series, default_calcs(), rules, args.out)


def run_replay_diff_command(settings: Settings, _clock: Clock, args: argparse.Namespace) -> None:
    """`replay-diff --bars <导出目录> --out <报告文件>`：有意料之外的差异也算成功，只记 warning。"""
    rules = _rules(settings)
    series = _series(settings, rules, args.bars)
    repo = open_repo(settings.db_url, require_write=False)
    try:
        with _muted(_PER_STEP_LOGGERS):
            found = replay_overlap(repo, series, default_calcs(), rules)
    finally:
        repo.close()
    out: Path = args.out
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ExchangeFileError(f"输出目录用不了 {out.parent}: {type(exc).__name__}") from exc
    rows, _ = write_lines(out, report_lines(found, rules))
    log = _log.warning if found.unexpected else _log.info
    log("replay_diff_written", out=str(out), rows=rows, inputs=len(found.inputs),
        differences=len(found.differences), unexpected=found.unexpected)  # fmt: skip


def run_export_panel_command(settings: Settings, clock: Clock, args: argparse.Namespace) -> None:
    """`export-panel --from <时刻> --to <时刻> --out <文件>`。"""
    factors = load_factors(settings.p4_rules_dir)
    now_ms = clock.now_ms()
    repo = open_repo(settings.db_url, require_write=False)
    try:
        store = open_p4_store(repo, settings.symbol, now_ms)
        export_panel(store, factors, (args.from_ms, args.to_ms), args.out, now_ms)
    finally:
        repo.close()
