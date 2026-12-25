"""`run` 与 `once` 的生命周期：恢复状态 → 常驻任务 → 收到停止信号后依次收尾。"""

from __future__ import annotations

import asyncio
import signal
import threading
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Final

from chain.config import Settings
from chain.ports import BigTradeStream
from chain.rules import ChainRules, load_chain_rules
from chain.rules.outcomes import load_chain_outcome_rules
from chain.runtime.parts import Sources
from chain.runtime.scheduler import keep_running, run_by_clock, run_every
from chain.runtime.tuning import Tuning
from chain.runtime.wiring import (
    App,
    build_app,
    build_http_client,
    build_publisher,
    build_sources,
    close_sources,
)
from chain.storage import open_store
from common.clock import Clock
from common.logging import get_logger
from common.watchdog import service_watchdog
from publish import read_vitals

__all__ = ["install_stop_handlers", "serve"]

_log = get_logger(__name__)
_Job = Callable[[], Awaitable[object]]
_CALIBRATE_CHECK_S: Final = 600.0
"""隔多久看一次自动校准到没到期；第一次在启动后这么久，那时 CEX 历史已经补过一轮。"""


def install_stop_handlers(stop: asyncio.Event) -> None:
    """SIGTERM / SIGINT → 置位 `stop`。"""
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError, ValueError):  # 非主线程或平台不支持
            _log.warning("signal_handler_unavailable", signal=sig.name)


async def serve(
    settings: Settings,
    *,
    forever: bool,
    clock: Clock,
    stop: asyncio.Event | None = None,
    sources: Sources | None = None,
    rules: ChainRules | None = None,
    tuning: Tuning | None = None,
) -> bool:
    """跑到停止信号为止（`forever`），或只跑一轮。

    Args:
        stop: 缺省时自己接管 SIGTERM / SIGINT。
        sources, rules, tuning: 缺省按配置装配；测试可注入。

    Returns:
        常驻模式正常停下为 True；`once` 时表示这一轮的块是否全部发布成功。

    Raises:
        sentinelkit.RuleFileError: 规则文件有误。
        chain.errors.StorageError: `chain.db` 打不开、或启动时读不出来。
    """
    tuning = tuning or Tuning()
    rules = rules or load_chain_rules(settings.rules_dir)  # 先验规则：失败时还没打开任何东西
    outcome_rules = load_chain_outcome_rules(settings.rules_dir)
    halted = threading.Event()  # 计算线程要看它，不能用 asyncio 的事件
    store = await asyncio.to_thread(open_store, settings.db_url)
    try:
        sources = sources or build_sources(settings, rules, clock)
        client = build_http_client(settings)
        try:
            publisher = build_publisher(settings, client, clock)
            app = build_app(
                settings, rules, outcome_rules=outcome_rules, tuning=tuning, clock=clock,
                sources=sources, store=store, publisher=publisher,
                with_notify=forever, halted=halted.is_set, persist=forever,
            )  # fmt: skip
            app.service.vitals = lambda: read_vitals(publisher.counts)
            if forever:
                return await _run_forever(app, settings, _ready(stop), halted)
            return await _run_once(app)
        finally:
            halted.set()
            await close_sources(sources, step_s=tuning.close_step_s)
            await client.aclose()
    finally:
        await asyncio.to_thread(store.close)


def _ready(stop: asyncio.Event | None) -> asyncio.Event:
    if stop is not None:
        return stop
    stop = asyncio.Event()
    install_stop_handlers(stop)
    return stop


async def _restore(app: App) -> None:
    now_ms = app.clock.now_ms()
    parts = app.service.parts
    if parts.budget is not None:
        await parts.budget.restore(now_ms)
    if parts.hl is not None:
        await parts.hl.restore(now_ms)


# ---------------------------------------------------------------- once
async def _run_once(app: App) -> bool:
    """花一点权重普查 → 取一遍 CEX → 三条车道各跑一轮。

    不接任何 WS，也不补 CEX 历史（那是 `backfill` 命令的事），所以批次与清算模型的状态只在内存里算、
    不落库：否则缺着历史的半份状态会留给之后的常驻服务。
    """
    await _restore(app)
    parts = app.service.parts
    if parts.hl is not None:
        try:
            await parts.hl.universe.run_once(app.tuning.once_budget_weight)
        except Exception as exc:
            _log.exception("once_universe_failed", error=type(exc).__name__)
    await app.feed.poll(retry=False)
    slow_ok = await app.service.slow_round()
    fast_ok = await app.service.fast_round()
    stats_ok = await app.service.stats_round()  # 排在快车道后面：这一轮的新事件也登记得到
    if parts.hl is not None:
        await parts.hl.aclose(app.clock.now_ms())
    return slow_ok and fast_ok and stats_ok


# ---------------------------------------------------------------- run
def _background(app: App) -> list[tuple[str, _Job]]:
    """常驻任务：每个都被看护，崩了自己重启，互不影响。"""
    parts, tuning = app.service.parts, app.tuning
    jobs: list[tuple[str, _Job]] = [
        ("cex_feed", lambda: app.feed.run(app.service.slow_round)),
        ("big_flush", lambda: _every(tuning.flush_interval_s, parts.big.flush)),
        ("prune", lambda: run_by_clock(
            app.maintenance.prune, name="prune", clock=app.clock,
            interval_s=tuning.prune_interval_s, first_s=tuning.prune_first_s,
        )),
        *((f"big_{stream.venue}", _consumer(app, stream)) for stream in app.sources.big),
    ]  # fmt: skip
    if app.calibrator is not None:
        calibrator = app.calibrator
        jobs.append(("liq_calibrate", lambda: _every(_CALIBRATE_CHECK_S, calibrator.tick)))
    if parts.hl is not None:
        jobs += [
            ("universe", parts.hl.universe.run),
            ("hl_flush", parts.hl.flush_loop),
            ("profile_queue", lambda: _every(
                tuning.profile_queue_s, app.maintenance.queue_profiles
            )),
        ]  # fmt: skip
    return jobs


def _consumer(app: App, stream: BigTradeStream) -> _Job:
    return lambda: app.service.parts.big.consume(stream)


async def _every(interval_s: float, job: _Job) -> None:
    """先等再做：启动那一刻库里的东西都是上次留下的，不急。"""
    while True:
        await asyncio.sleep(interval_s)
        await job()


async def _run_forever(
    app: App, settings: Settings, stop: asyncio.Event, halted: threading.Event
) -> bool:
    await _restore(app)
    await app.maintenance.begin()
    tasks: list[asyncio.Task[Any]] = [
        asyncio.create_task(keep_running(name, job, restart_s=app.tuning.restart_s), name=name)
        for name, job in _background(app)
    ]
    pusher = None if app.notify is None else asyncio.create_task(app.notify.run(), name="notify")
    dog = service_watchdog(
        settings.watchdog_stall_s, cycle_s=settings.interval_s, status_path=settings.status_path
    )
    app.service.mark = dog.mark
    rounds = [
        asyncio.create_task(
            run_every(job, name=name, interval_s=every_s, stop=stop, beat=beat), name=name
        )
        for name, job, every_s, beat in (  # 看门狗只看快车道：它每分钟都该走完一轮
            ("fast", app.service.fast_round, settings.interval_s, dog.beat),
            ("stats", app.service.stats_round, app.service.cadence.stats_s, lambda: None),
        )
    ]
    _log.info(
        "service_started", interval_s=settings.interval_s, cex_interval_s=settings.cex_interval_s,
        stats_interval_s=app.service.cadence.stats_s,
        tasks=[task.get_name() for task in tasks], hl=app.service.parts.hl is not None,
        notify=pusher is not None,
    )  # fmt: skip
    try:
        with dog:  # 收到停止信号就解除：收尾慢不算卡死，超时由容器处理
            await stop.wait()
    finally:
        _log.info("service_stopping")
        halted.set()
        await _stop(app, rounds, tasks)
        await _stop_notify(app, pusher)
    _log.info("service_stopped")
    return True


async def _stop(
    app: App, rounds: Sequence[asyncio.Task[int]], tasks: Sequence[asyncio.Task[Any]]
) -> None:
    """等在途的一轮发完 → 停采集与后台任务 → 落库内存里的。每一步都限时。"""
    parts, step_s = app.service.parts, app.tuning.close_step_s
    _, late = await asyncio.wait(rounds, timeout=app.tuning.drain_s)
    if late:
        _log.warning("round_abandoned", drain_s=app.tuning.drain_s,
                     lanes=sorted(task.get_name() for task in late))  # fmt: skip
    for task in (*rounds, *tasks):
        task.cancel()
    await asyncio.gather(*rounds, *tasks, return_exceptions=True)
    now_ms = app.clock.now_ms()
    if parts.hl is not None:
        await _step("hl", parts.hl.aclose(now_ms), step_s)
    await _step("big_trades", parts.big.flush(), step_s)
    if parts.budget is not None:
        await _step("budget", parts.budget.drain(now_ms), step_s)


async def _stop_notify(app: App, pusher: asyncio.Task[None] | None) -> None:
    """先让它把队列发完再取消任务：反过来的话，正在发的那条会被打断、重发一遍。"""
    if app.notify is None or pusher is None:
        return
    await app.notify.aclose()
    pusher.cancel()
    await asyncio.gather(pusher, return_exceptions=True)


async def _step(name: str, job: Awaitable[object], timeout_s: float) -> None:
    try:
        await asyncio.wait_for(job, timeout_s)
    except Exception as exc:  # 含超时；后面的步骤还得做
        _log.exception("shutdown_step_failed", step=name, error=type(exc).__name__)
