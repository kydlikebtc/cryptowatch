"""`python -m relay.loadtest [--levels 500,1000,2000] [--hold-s 125] [--fetch] [--json 路径]`。

退出码：0 跑完；1 中途失败（临时目录与进程照样清掉）；2 参数有误。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final, TextIO

from common.logging import configure, get_logger
from relay.loadtest.report import render_table, to_json
from relay.loadtest.runner import LoadTestError, Options, Report, run
from relay.loadtest.stack import MAX_CONNECTIONS

_log = get_logger(__name__)

_DEFAULT_LEVELS: Final = (500, 1000, 2000)
# 每分钟推一轮全部块：两分钟多一点能盖住三轮。
_DEFAULT_HOLD_S: Final = 125.0
EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2


def _levels(text: str) -> tuple[int, ...]:
    try:
        levels = tuple(int(part) for part in text.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("要写成逗号分隔的整数，如 500,1000,2000") from exc
    if levels != tuple(sorted(set(levels))) or not 0 < levels[0] <= levels[-1] <= MAX_CONNECTIONS:
        raise argparse.ArgumentTypeError(f"要从小到大、不重复，且在 1 到 {MAX_CONNECTIONS} 之间")
    return levels


def _seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("要写成秒数") from exc
    if not 1 <= value <= 3600:
        raise argparse.ArgumentTypeError("要在 1 到 3600 之间")
    return value


def _parse(argv: Sequence[str] | None) -> tuple[Options, Path | None]:
    parser = argparse.ArgumentParser(
        prog="python -m relay.loadtest", description="起一套临时中继，压测实时通道"
    )
    parser.add_argument("--levels", type=_levels, default=_DEFAULT_LEVELS, help="各级的连接数")
    parser.add_argument("--hold-s", type=_seconds, default=_DEFAULT_HOLD_S, help="每级保持多少秒")
    parser.add_argument(
        "--fetch", action="store_true", help="每条连接收到块通知后都去取一遍正文，如同一个页面"
    )
    parser.add_argument("--blocks-dir", type=Path, help="用这个目录里的 <块名>.json 代替样例块")
    parser.add_argument("--json", type=Path, dest="json_path", help="另把结果写成 JSON")
    args = parser.parse_args(argv)
    options = Options(
        levels=args.levels, hold_s=args.hold_s, fetch=args.fetch, blocks_dir=args.blocks_dir
    )
    return options, args.json_path


async def _run_until_signalled(options: Options) -> Report:
    """收到 SIGTERM 或 Ctrl-C 都走取消，保证那套中继被停掉、临时目录被删掉。

    Ctrl-C 也要自己接：脚本里用 `&` 放到后台时，SIGINT 一启动就是被忽略的，
    Python 与 asyncio 都不会再装默认的处理，发多少次都停不下来。
    """
    task = asyncio.ensure_future(run(options))
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, task.cancel)
    return await task


def main(argv: Sequence[str] | None = None, *, out: TextIO | None = None) -> int:
    configure("relay-loadtest")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # 每秒好几条，只会淹没进度
    try:
        options, json_path = _parse(argv)
    except SystemExit as exc:  # argparse 用法错误（或 --help）
        return EXIT_OK if exc.code in (0, None) else EXIT_USAGE
    stdout = out if out is not None else sys.stdout
    try:
        report = asyncio.run(_run_until_signalled(options))
        if json_path is not None:
            json_path.write_text(
                json.dumps(to_json(report), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
    except (LoadTestError, OSError) as exc:
        _log.error("loadtest_failed", error=str(exc))
        return EXIT_FAILED
    except (KeyboardInterrupt, asyncio.CancelledError):
        _log.warning("loadtest_interrupted")
        return EXIT_FAILED
    stdout.write(render_table(report) + "\n")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
