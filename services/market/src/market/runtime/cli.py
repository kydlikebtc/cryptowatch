"""命令行入口（P1 规格第 1、2 节）。

- `run`：常驻。每 `MARKET_INTERVAL_S` 一轮采集 / 计算 / 发布；成交流与价格流常驻；
  启动时在后台回补缺的 1m K 线与未平仓量历史，之后周期性重跑（没补齐时进 `data_health`）；
  另有几个 P6 的后台任务（成交回补、小时主动买卖量、原始归档，见 `wiring_p6`）。
  SIGTERM / SIGINT 时停流、落库、退出码 0。
- `once`：跑一轮即退。
- `replay --fixtures <dir> [--age-s N] [--keep-times] [--prices N] [--price-interval-s S]`：
  用样例信封发布九个块（P1 六个 + P2 三个）与一串实时价，不连交易所。
- `backfill [--days N]`：回补 1m K 线（默认 `MARKET_BACKFILL_DAYS`），可断点续传。
- `history-replay --from <UTC 日期> --to <UTC 日期> [--out <jsonl>] [--step-min N]`：
  用库里的历史逐步回放结构引擎与哨兵（P2 规格第 6 节），不发布、不推送。
  和 `run` / `once` / `backfill` 一样，打开版本落后的库会先升级它；旧版服务还开着库时拒绝。
- `notify-test --channel <telegram|feishu|wecom>`：向已配置的渠道发一条自检消息。

退出码：0 成功；1 运行失败；2 配置错误。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any, Final

from common.clock import Clock, SystemClock
from common.logging import configure, get_logger
from common.watchdog import service_watchdog
from market.config import ConfigError, Settings, load_settings
from market.p4.wiring import P4Inputs, P4Link, connect_p4
from market.rules import MarketRules, RulesError, load_rules
from market.rules.macro_sentinels import combined_cfg
from market.runtime.backfill import BackfillKeeper, GapMemory, run_backfill
from market.runtime.cli_p2 import P2_COMMANDS, add_p2_commands, run_p2_command
from market.runtime.cycle import Service
from market.runtime.history_replay import HistoryReplayError
from market.runtime.notify_ops import NotifyRunner, undelivered_events
from market.runtime.oi_seed import OiSeeder
from market.runtime.price import PricePump
from market.runtime.replay import ReplayError, ReplayPlan
from market.runtime.replay import replay as run_replay
from market.runtime.scheduler import run_forever
from market.runtime.sources import Sources, close_sources
from market.runtime.streams import LiqIngest, TradeIngest
from market.runtime.tuning import Tuning
from market.runtime.wiring import (
    P2_COLLECTOR_FACTORIES,
    P2Rules,
    build_dispatcher,
    build_http_client,
    build_price_pump,
    build_publisher,
    build_service,
    build_sources,
    load_p2_rules,
)
from market.runtime.wiring_p6 import build_p6_jobs
from market.storage import StorageError
from market.storage.repo import MarketRepo, open_repo
from publish import Publisher

__all__ = [
    "EXIT_CONFIG",
    "EXIT_FAILED",
    "EXIT_OK",
    "backfill",
    "build_parser",
    "main",
    "serve",
    "watch",
]

_log = get_logger("market.main")

EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_CONFIG: Final = 2


def _non_negative_int(text: str) -> int:
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("不能为负数")
    return value


def _positive_int(text: str) -> int:
    value = int(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("必须为正整数")
    return value


def _positive_float(text: str) -> float:
    value = float(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("必须为正数")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m market", description="BTC 主终端行情")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run", help="常驻：采集、计算、发布，成交流与实时价常驻")
    commands.add_parser("once", help="跑一轮、发布后退出")
    replay = commands.add_parser("replay", help="用样例发布九个块与一串实时价（不连交易所）")
    replay.add_argument("--fixtures", required=True, type=Path, help="含 *.envelope.json 的目录")
    replay.add_argument("--keep-times", action="store_true", help="不平移样例里的时刻")
    replay.add_argument(
        "--age-s", type=_non_negative_int, default=0,
        help="把生成时刻与价格时刻设为多少秒之前（构造「数据延迟」「价格延迟」）",
    )  # fmt: skip
    replay.add_argument("--prices", type=_non_negative_int, default=5, help="推多少条实时价")
    replay.add_argument(
        "--price-interval-s", type=_positive_float, default=1.0, help="相邻两条价格的间隔，秒"
    )
    backfill_cmd = commands.add_parser("backfill", help="回补 1m K 线（可断点续传）")
    backfill_cmd.add_argument(
        "--days", type=_positive_int, default=None, help="回补天数，默认 MARKET_BACKFILL_DAYS"
    )
    add_p2_commands(commands)
    return parser


def _install_stop_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError, ValueError):  # 非主线程或平台不支持
            _log.warning("signal_handler_unavailable", signal=sig.name)


def watch[T](task: asyncio.Future[T], name: str) -> asyncio.Future[T]:
    """给后台任务挂回调：它一旦因异常结束就立刻记 error（而不是等到停机时才发现）。"""

    def _report(done: asyncio.Future[T]) -> None:
        if done.cancelled():
            return
        error = done.exception()
        if error is not None:
            _log.error(
                "background_task_failed", task=name, error=type(error).__name__, detail=str(error)
            )

    task.add_done_callback(_report)
    return task


async def _cancel_all(tasks: Sequence[asyncio.Future[Any]]) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)  # 异常已由 `watch` 的回调记过


@dataclass(frozen=True, slots=True)
class _Runtime:
    """`run` / `once` 要用的一组已装配对象。`p2_rules` 为 None 表示不接 P2。"""

    settings: Settings
    rules: MarketRules
    sources: Sources
    store: MarketRepo
    publisher: Publisher
    clock: Clock
    tuning: Tuning
    p2_rules: P2Rules | None = None
    notify: NotifyRunner | None = None
    p4: P4Link = field(default_factory=P4Link)

    def service(self, sources: Sources, pump: PricePump | None = None) -> Service:
        """按这组对象装配一轮编排（`sources` 可以是裁剪过的）。"""
        service = build_service(
            self.settings, self.rules, sources, self.store, self.publisher, self.clock,
            self.tuning, pump, p2_rules=self.p2_rules,
            submit=None if self.notify is None else self.notify.submit,
        )  # fmt: skip
        service.p4 = self.p4
        self.p4.follow(service.p2)
        return service


async def _stop_p2(
    service: Service, notify: NotifyRunner | None, pushers: Sequence[asyncio.Future[Any]]
) -> None:
    """P2 的收尾：放弃没做完的状态重建；让推送限时发完队列，再停它的后台任务。"""
    if service.p2 is not None:
        await service.p2.aclose()
    if notify is not None:
        await notify.aclose()
    await _cancel_all(pushers)


def _pushers(notify: NotifyRunner | None) -> list[asyncio.Future[Any]]:
    return [] if notify is None else [watch(asyncio.ensure_future(notify.run()), "notify")]


async def _serve_once(rt: _Runtime) -> int:
    """只跑一轮：不启动成交流 / 价格流 / 强平流（它们不参与本轮，也就不该出现在健康里）；

    接了 P2 时先等状态准备好（首次要用全部历史重建，可能要几十秒）。
    """
    rest_only = replace(rt.sources, trade_streams=(), price_stream=None, liq_streams=())
    once = rt.service(rest_only)
    once.p2_wait = True
    pushers = _pushers(rt.notify)
    try:
        report = await once.run_cycle()
    finally:
        await _stop_p2(once, rt.notify, pushers)
    return EXIT_OK if report.ok else EXIT_FAILED


async def _serve_forever(rt: _Runtime, stop: asyncio.Event) -> int:
    """常驻：价格泵、成交流、强平流、回补看护、主调度、推送几类后台任务，等 `stop` 置位后停掉。"""
    settings, sources, tuning = rt.settings, rt.sources, rt.tuning
    pump = build_price_pump(settings, sources, rt.publisher, rt.clock, tuning)
    service = rt.service(sources, pump)
    gaps = GapMemory()
    seeder = OiSeeder(
        sources.rest, rt.store, settings.symbol, rt.clock, tuning,
        filled=None if service.p2 is None else service.p2.note_oi,
    )  # fmt: skip
    fill = partial(
        run_backfill, sources.rest, rt.store, settings.symbol,
        clock=rt.clock, tuning=tuning, stop=stop, gaps=gaps,
    )  # fmt: skip
    days, gate_days = settings.backfill_days, min(settings.backfill_days, tuning.backfill_gate_days)
    keeper = BackfillKeeper(
        lambda: fill(days=gate_days, give_way=lambda: keeper.overtaken),
        rt.clock,
        interval_s=tuning.backfill_interval_s,
        retry_s=tuning.backfill_retry_s,
        oi_history=seeder.run,
        older=None if days <= gate_days else lambda: fill(
            days=days, older_than_days=gate_days, give_way=lambda: not keeper.caught_up
        ),
    )  # fmt: skip
    p6 = build_p6_jobs(
        settings, rt.rules, sources, rt.store, rt.clock, tuning,
        retention_ms=service.retention_ms, ready=lambda: keeper.caught_up,
    )  # fmt: skip
    service.archive = p6.after_cycle
    notify_health = (lambda: ()) if rt.notify is None else rt.notify.health
    service.extra_health = lambda: (
        *pump.health(), *keeper.health(), *p6.health(), *notify_health()
    )  # fmt: skip
    if service.p2 is not None:  # 缺口先由回补填上，再用完整的历史准备 P2 的状态
        service.p2.hold, service.p2.refill = lambda: not keeper.caught_up, keeper.rerun
    _install_stop_handlers(stop)
    trades = [
        TradeIngest(stream, rt.store, settings.symbol, tuning) for stream in sources.trade_streams
    ]
    liqs = [LiqIngest(stream, rt.store, settings.symbol, tuning) for stream in sources.liq_streams]
    dog = service_watchdog(
        settings.watchdog_stall_s, cycle_s=settings.interval_s, status_path=settings.status_path
    )
    service.mark = dog.mark
    scheduler = run_forever(
        service.run_cycle, interval_s=settings.interval_s, clock=rt.clock, stop=stop, beat=dog.beat
    )
    background: list[asyncio.Future[Any]] = [
        watch(asyncio.ensure_future(pump.run()), "price_pump"),
        *(watch(asyncio.ensure_future(i.run()), "trade_ingest") for i in trades),
        *(watch(asyncio.ensure_future(i.run()), "liq_ingest") for i in liqs),
        watch(asyncio.ensure_future(keeper.run_forever(stop)), "backfill"),
        watch(asyncio.ensure_future(scheduler), "scheduler"),
        *(watch(asyncio.ensure_future(loop), name) for name, loop in p6.loops(stop)),
    ]
    pushers = _pushers(rt.notify)
    _log.info(
        "service_started", interval_s=settings.interval_s, streams=len(trades),
        liq_streams=len(liqs), p2=rt.p2_rules is not None, notify=rt.notify is not None,
    )  # fmt: skip
    try:
        with dog:  # 收到停止信号就解除：收尾慢不算卡死，超时由容器处理
            await stop.wait()
    finally:
        # 停流（取消时各流任务会把内存里的桶落库），正在跑的一轮被取消（写库幂等）
        await _cancel_all(background)
        await _stop_p2(service, rt.notify, pushers)
        await p6.aclose()
    _log.info("service_stopped")
    return EXIT_OK


def _notify_runner(
    settings: Settings, store: MarketRepo, p2_rules: P2Rules | None, clock: Clock, tuning: Tuning
) -> NotifyRunner | None:
    """已配置渠道时的推送看护；没接 P2 或一个渠道都没配为 None。"""
    if p2_rules is None:
        return None
    cfg = combined_cfg(p2_rules.sentinels, p2_rules.macro)
    dispatcher = build_dispatcher(settings, store, cfg, clock)
    if dispatcher is None:
        return None
    notify = cfg.notify
    window_ms = int(notify.redeliver_window_s * 1000)
    channels = tuple(settings.notify_channels())
    return NotifyRunner(
        dispatcher,
        restart_s=tuning.notify_restart_s,
        close_s=tuning.notify_close_s,
        recover=lambda: undelivered_events(
            store, channels, now_ms=clock.now_ms(), window_ms=window_ms
        ),
    )


async def serve(
    settings: Settings,
    *,
    forever: bool,
    clock: Clock,
    stop: asyncio.Event | None = None,
    sources: Sources | None = None,
    tuning: Tuning | None = None,
) -> int:
    """`run` / `once` 的实现。`sources` / `tuning` 缺省时按配置装配（测试可注入）。"""
    tuning = tuning or Tuning()
    # 先验规则：失败时还没打开数据库，无需清理
    rules = load_rules(settings.rules_path)
    p2_rules = load_p2_rules(settings) if tuning.p2_enabled else None
    store = open_repo(settings.db_url)
    injected = sources is not None
    if sources is None:
        optional = P2_COLLECTOR_FACTORIES if tuning.p2_enabled else ()
        sources = build_sources(settings, clock, optional=optional)
    client = build_http_client(settings)
    structure = None if p2_rules is None else p2_rules.structure
    p4_rest = None if injected else sources.rest  # 注入了采集器（测试）就不另外连网
    p4 = connect_p4(P4Inputs(settings, rules, structure, store, clock, p4_rest))
    try:
        publisher = build_publisher(settings, client, clock)
        notify = _notify_runner(settings, store, p2_rules, clock, tuning)
        runtime = _Runtime(
            settings, rules, sources, store, publisher, clock, tuning, p2_rules, notify, p4
        )
        if not forever:
            return await _serve_once(runtime)
        return await _serve_forever(runtime, stop if stop is not None else asyncio.Event())
    finally:
        await p4.aclose()
        await close_sources(sources)
        await client.aclose()
        store.close()


async def backfill(
    settings: Settings,
    *,
    days: int | None,
    clock: Clock,
    stop: asyncio.Event | None = None,
    sources: Sources | None = None,
    tuning: Tuning | None = None,
) -> int:
    """`backfill` 的实现：被信号打断算正常退出（下次接着补），有分片失败才返回 1。"""
    tuning = tuning or Tuning()
    store = open_repo(settings.db_url)
    sources = sources if sources is not None else build_sources(settings, clock)
    stop_event = stop if stop is not None else asyncio.Event()
    _install_stop_handlers(stop_event)
    try:
        report = await run_backfill(
            sources.rest,
            store,
            settings.symbol,
            days=days if days is not None else settings.backfill_days,
            clock=clock,
            tuning=tuning,
            stop=stop_event,
        )
        return EXIT_OK if report.failed == 0 else EXIT_FAILED
    finally:
        await close_sources(sources)
        store.close()


async def replay(settings: Settings, fixtures_dir: Path, plan: ReplayPlan, clock: Clock) -> int:
    """`replay` 的实现。"""
    async with build_http_client(settings) as client:
        ok = await run_replay(fixtures_dir, build_publisher(settings, client, clock), clock, plan)
    return EXIT_OK if ok else EXIT_FAILED


def _dispatch(args: argparse.Namespace, settings: Settings, clock: Clock) -> int:
    if args.command == "replay":
        plan = ReplayPlan(
            age_s=args.age_s,
            keep_times=args.keep_times,
            prices=args.prices,
            price_interval_s=args.price_interval_s,
        )
        return asyncio.run(replay(settings, args.fixtures, plan, clock))
    if args.command == "backfill":
        return asyncio.run(backfill(settings, days=args.days, clock=clock))
    if args.command in P2_COMMANDS:
        return run_p2_command(args, settings, clock)
    return asyncio.run(serve(settings, forever=args.command == "run", clock=clock))


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure("market")
    # httpx 默认每个请求打一条 INFO：每轮几十条，淹没业务日志
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        settings = load_settings()
        _log.info("starting", command=args.command, relay=settings.relay_ingest_url)
        return _dispatch(args, settings, SystemClock())
    except (ConfigError, RulesError) as exc:
        _log.error("config_error", error=str(exc))
        return EXIT_CONFIG
    except (ReplayError, StorageError, HistoryReplayError) as exc:
        _log.error("command_failed", command=args.command, error=str(exc))
        return EXIT_FAILED
    except Exception:
        _log.exception("command_crashed", command=args.command)
        return EXIT_FAILED
