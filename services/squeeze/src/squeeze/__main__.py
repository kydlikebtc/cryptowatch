"""命令行入口（规格 4.4）。

- `python -m squeeze run`：常驻，每 `SQUEEZE_INTERVAL_S` 扫一轮。
- `python -m squeeze once`：扫一轮即退。
- `python -m squeeze replay --fixtures <dir> [--keep-times] [--age-s N]`：
  用夹具信封生成并发布，不连交易所。

退出码：0 成功；1 运行失败（扫描异常、一所都没采到或发布失败）；2 配置错误。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Final

from common.clock import Clock, SystemClock
from common.logging import configure, get_logger
from common.watchdog import service_watchdog
from squeeze.app import run_cycle, run_round
from squeeze.autofill import build_auto_filler, running_alongside
from squeeze.config import ConfigError, Settings, load_settings
from squeeze.replay import ReplayError, load_fixture_envelopes, restamp
from squeeze.rules import RulesError
from squeeze.scheduler import run_forever
from squeeze.storage import SqueezeRepo, StorageError
from squeeze.wiring import (
    build_app,
    build_collectors,
    build_http_client,
    build_publisher,
    close_collectors,
)

_log = get_logger("squeeze.main")

EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_CONFIG: Final = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m squeeze", description="妖币雷达")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="常驻：按 SQUEEZE_INTERVAL_S 周期扫描并发布")
    commands.add_parser("once", help="扫描一轮、发布后退出")
    replay = commands.add_parser("replay", help="用夹具信封生成并发布（不连交易所）")
    replay.add_argument("--fixtures", required=True, type=Path, help="含 *.envelope.json 的目录")
    replay.add_argument("--keep-times", action="store_true", help="不平移夹具里的时间戳")
    replay.add_argument(
        "--age-s",
        type=_non_negative_int,
        default=0,
        help="把生成时刻设为多少秒之前（演示 / 测试「数据延迟」「数据过期」告警用）",
    )
    return parser


def _non_negative_int(text: str) -> int:
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("不能为负数")
    return value


def _install_stop_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError, ValueError):  # 非主线程或平台不支持
            _log.warning("signal_handler_unavailable", signal=sig.name)


async def serve(
    settings: Settings, *, forever: bool, clock: Clock, stop: asyncio.Event | None = None
) -> int:
    """`run` / `once` 的实现。"""
    collectors = build_collectors(clock)
    client = build_http_client(settings)
    repo: SqueezeRepo | None = None
    try:
        app = build_app(settings, collectors, client, clock)
        repo = app.repo
        if not forever:
            report = await run_cycle(app)
            return EXIT_OK if report.collected and report.published else EXIT_FAILED
        stop_event = stop if stop is not None else asyncio.Event()
        _install_stop_handlers(stop_event)
        _log.info("scheduler_started", interval_s=settings.interval_s)
        dog = service_watchdog(
            settings.watchdog_stall_s, cycle_s=settings.interval_s, status_path=settings.status_path
        )
        watched = replace(app, mark=dog.mark)
        filler = build_auto_filler(
            app.repo, app.rules.prefilter, clock,
            max_age_ms=app.archive.prices_keep_ms, interval_s=settings.benchfill_interval_s,
        )  # fmt: skip
        with dog:
            async with running_alongside(filler):
                await run_forever(
                    lambda: run_round(watched), interval_s=settings.interval_s, clock=clock,
                    stop=stop_event, beat=dog.beat,
                )  # fmt: skip
        return EXIT_OK
    finally:
        await close_collectors(collectors)
        await client.aclose()
        if repo is not None:
            repo.close()


async def replay(
    settings: Settings, fixtures_dir: Path, *, keep_times: bool, clock: Clock, age_s: int = 0
) -> int:
    """`replay` 的实现：校验夹具 → 换成当前时刻（可再倒退 `age_s` 秒）→ 签名发布。"""
    envelopes = load_fixture_envelopes(fixtures_dir)
    now_ms = clock.now_ms() - age_s * 1000
    fresh = [restamp(e, now_ms=now_ms, keep_times=keep_times) for e in envelopes]
    async with build_http_client(settings) as client:
        published = await build_publisher(settings, client, clock).publish_all(fresh)
    _log.info(
        "replay_done",
        fixtures=str(fixtures_dir),
        blocks=[e.block for e in fresh],
        keep_times=keep_times,
        age_s=age_s,
        published=published,
    )
    return EXIT_OK if published else EXIT_FAILED


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure("squeeze")
    # httpx 默认每个请求打一条 INFO：一轮扫描上千条，淹没业务日志
    logging.getLogger("httpx").setLevel(logging.WARNING)
    clock = SystemClock()
    try:
        settings = load_settings()
        _log.info("starting", command=args.command, relay=settings.relay_ingest_url)
        if args.command == "replay":
            return asyncio.run(
                replay(
                    settings,
                    args.fixtures,
                    keep_times=args.keep_times,
                    clock=clock,
                    age_s=args.age_s,
                )
            )
        return asyncio.run(serve(settings, forever=args.command == "run", clock=clock))
    except (ConfigError, RulesError) as exc:
        _log.error("config_error", error=str(exc))
        return EXIT_CONFIG
    except (ReplayError, StorageError) as exc:
        _log.error("command_failed", command=args.command, error=str(exc))
        return EXIT_FAILED
    except Exception:
        _log.exception("command_crashed", command=args.command)
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
