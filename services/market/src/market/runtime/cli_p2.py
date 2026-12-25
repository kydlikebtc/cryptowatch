"""P2 的两个命令行子命令：`history-replay` 与 `notify-test`（解析与执行；由 `cli` 接入）。"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, TextIO

from common.clock import Clock
from common.logging import get_logger
from market.config import Settings
from market.rules import load_rules
from market.runtime.history_replay import HistoryReplayError, ReplayWindow, run_history_replay
from market.runtime.notify_ops import notify_test
from market.runtime.p2.calcs import default_calcs
from market.runtime.p2.history_extras import ExtrasParams
from market.runtime.tuning import Tuning
from market.runtime.wiring import load_p2_rules
from market.sentinel.types import CHANNEL_NAMES
from market.storage.repo import open_repo

__all__ = ["P2_COMMANDS", "add_p2_commands", "history_replay", "parse_utc_ms", "run_p2_command"]

_log = get_logger("market.main")

HISTORY_REPLAY: Final = "history-replay"
NOTIFY_TEST: Final = "notify-test"
P2_COMMANDS: Final = frozenset({HISTORY_REPLAY, NOTIFY_TEST})
_EXIT_OK: Final = 0
_EXIT_FAILED: Final = 1
_MS: Final = 1000


def parse_utc_ms(text: str) -> int:
    """`YYYY-MM-DD` 或 `YYYY-MM-DDTHH:MM[:SS]` → UTC 毫秒；不带时区的一律按 UTC。

    Raises:
        argparse.ArgumentTypeError: 格式不对。
    """
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"时刻格式应为 YYYY-MM-DD 或 YYYY-MM-DDTHH:MM（UTC）: {text!r}"
        ) from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return int(moment.timestamp() * _MS)


def _positive_int(text: str) -> int:
    value = int(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("必须为正整数")
    return value


def add_p2_commands(commands: Any) -> None:
    """把两个子命令挂到 `argparse` 的子命令集合上。"""
    replay = commands.add_parser(
        HISTORY_REPLAY, help="用库里的历史逐步回放结构引擎与哨兵（不发布、不推送）"
    )
    replay.add_argument(
        "--from", dest="from_ms", required=True, type=parse_utc_ms,
        help="起点，UTC：YYYY-MM-DD 或 YYYY-MM-DDTHH:MM（预热从库里最早的数据开始，只输出此后的）",
    )  # fmt: skip
    replay.add_argument("--to", dest="to_ms", required=True, type=parse_utc_ms, help="终点，UTC")
    replay.add_argument(
        "--out", type=Path, default=None, help="输出的 jsonl 文件；缺省写到标准输出"
    )
    replay.add_argument(
        "--step-min", type=_positive_int, default=None,
        help="步长，分钟（须整除 60 且不大于 15）；缺省 15",
    )  # fmt: skip
    notify = commands.add_parser(NOTIFY_TEST, help="向已配置的推送渠道发一条自检消息")
    notify.add_argument("--channel", required=True, choices=CHANNEL_NAMES, help="渠道名")


@contextmanager
def _output(path: Path | None) -> Iterator[TextIO]:
    if path is None:
        yield sys.stdout
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        yield handle


def _extras_params(settings: Settings, tuning: Tuning) -> ExtrasParams:
    """三类历史输入的口径；两个有效期与线上主循环算的是同一个数。"""
    return ExtrasParams(
        rules=load_rules(settings.rules_path),
        price_fresh_ms=int(tuning.snap_fresh_cycles * settings.interval_s * _MS),
        options_fresh_ms=int(tuning.options_stale_cycles * settings.options_interval_s * _MS),
    )


def history_replay(
    settings: Settings, *, from_ms: int, to_ms: int, out: Path | None, step_min: int | None,
    tuning: Tuning | None = None,
) -> int:  # fmt: skip
    """`history-replay` 的实现。

    Raises:
        HistoryReplayError: 区间或步长不合法、库里没有可回放的历史。
        market.rules.RulesError: 规则文件有误。
    """
    tuning = tuning or Tuning()
    try:
        if step_min is not None:
            tuning = replace(tuning, p2_step_min=step_min)
    except ValueError as exc:
        raise HistoryReplayError(str(exc)) from exc
    window = ReplayWindow(from_ms, to_ms, tuning.p2_step_min)
    rules, extras = load_p2_rules(settings), _extras_params(settings, tuning)
    calcs = default_calcs()
    store = open_repo(settings.db_url, require_write=False)
    try:
        with _output(out) as handle:
            summary = run_history_replay(
                store, calcs, rules.structure, rules.sentinels, settings.symbol, window,
                tuning, handle, extras=extras,
            )  # fmt: skip
    finally:
        store.close()
    _log.info(
        "history_replay_written", out=str(out) if out is not None else "stdout",
        steps=summary["steps"], events=summary["events"]["total"],
    )  # fmt: skip
    return _EXIT_OK


def run_p2_command(args: argparse.Namespace, settings: Settings, clock: Clock) -> int:
    """执行 `P2_COMMANDS` 里的子命令，返回退出码。"""
    if args.command == HISTORY_REPLAY:
        return history_replay(
            settings, from_ms=args.from_ms, to_ms=args.to_ms, out=args.out, step_min=args.step_min
        )
    report = asyncio.run(notify_test(settings, args.channel, clock))
    sys.stdout.write(f"{report.detail}\n")  # 给敲命令的人看的一句结果（日志里也有）
    return _EXIT_OK if report.ok else _EXIT_FAILED
