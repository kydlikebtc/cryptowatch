"""运维告警的后台线程：每 30 秒判断一轮、推送、发心跳。

放在单独一个线程、单独一个事件循环里：判断再慢、渠道再卡，公开口与写入口的事件循环都不受影响；
这里的任何异常都只记日志，不传出去。真正要读的库与磁盘再丢给线程池，不耽误推送。
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Final

import httpx

from common.clock import Clock
from common.logging import get_logger
from relay.config import Settings
from relay.opsalert.facts import FactsReader
from relay.opsalert.heartbeat import Heartbeat
from relay.opsalert.monitor import OpsMonitor
from relay.opsalert.rules import load_ops_rules
from relay.opsalert.status import OpsStatus
from relay.opsalert.store import OpsStore
from relay.runtime import Runtime
from sentinelkit import EngineCfg
from sentinelkit.notify.channels import build_channels
from sentinelkit.notify.dispatcher import Dispatcher
from sentinelkit.notify.http import build_client
from sentinelkit.notify.types import Channel

__all__ = ["THREAD_NAME", "OpsRunner", "OpsTiming", "build"]

_log = get_logger(__name__)

THREAD_NAME: Final = "ops-alerts"
_S: Final = 1_000
_ROUNDS_MISSED: Final = 3
"""连续这么多轮没有判断成功就停发心跳：让外面的监控来报，而不是装作一切正常。"""

ChannelFactory = Callable[[Settings, EngineCfg], Sequence[Channel]]
ClientFactory = Callable[[Settings, float], httpx.AsyncClient]


@dataclass(frozen=True, slots=True)
class OpsTiming:
    round_s: float = 30.0
    grace_s: float = 180.0
    """启动后先不判断：各服务可能也刚重启，等它们把块推上来。"""
    asleep_s: float = 60.0
    """两轮之间隔了这么久，说明整台机器睡过去了：醒来重新给一次宽限。

    取轮询间隔的两倍：合着盖子时系统每隔一两分钟会醒几秒，再宽就认不出这种短睡，会误报停更。
    """
    heartbeat_s: float = 60.0
    heartbeat_timeout_s: float = 10.0
    close_s: float = 5.0
    """停机时最多等多久。`request_stop` 早已让它开始收尾，这里只是最后的上限。"""


def _configured(settings: Settings, cfg: EngineCfg) -> Sequence[Channel]:
    return build_channels(settings.ops_notify(), cfg)


def _client(settings: Settings, timeout_s: float) -> httpx.AsyncClient:
    return build_client(settings.ops_notify(), timeout_s)


class OpsRunner:
    """`start` 之后一直跑到 `request_stop` / `close`。这几个方法都不抛异常、不久等。"""

    def __init__(
        self,
        monitor: OpsMonitor,
        store: OpsStore,
        cfg: EngineCfg,
        clock: Clock,
        status: OpsStatus,
        *,
        channels: Callable[[], Sequence[Channel]],
        heartbeat: Callable[[], Heartbeat | None],
        timing: OpsTiming,
    ) -> None:
        self._monitor = monitor
        self._store = store
        self._cfg = cfg
        self._clock = clock
        self._status = status
        self._open_channels = channels
        self._open_heartbeat = heartbeat
        self._timing = timing
        self._failed = False
        self._loop = asyncio.new_event_loop()
        self._stop = asyncio.Event()
        self._thread = threading.Thread(target=self._run, name=THREAD_NAME, daemon=True)

    def start(self) -> None:
        self._status.update(running=True, started_ms=self._clock.now_ms())
        self._thread.start()

    def request_stop(self) -> None:
        """开始收尾：跑完手上这一轮、发完积压的消息。立刻返回。"""
        with suppress(RuntimeError):  # 循环已经关了：早就停下了
            self._loop.call_soon_threadsafe(self._stop.set)

    def close(self) -> None:
        """等它收尾，到点就不等了（线程是 daemon，拦不住进程退出）。可重复调用。"""
        self.request_stop()
        self._thread.join(self._timing.close_s)
        if self._thread.is_alive():
            _log.warning("ops_alerts_stop_timeout", timeout_s=self._timing.close_s)
        self._store.close()

    # ------------------------------------------------------------ 线程里
    def _run(self) -> None:
        try:
            with asyncio.Runner(loop_factory=lambda: self._loop) as runner:
                runner.run(self._main())
        except Exception:
            _log.exception("ops_alerts_crashed")
        finally:
            self._status.update(running=False)
            _log.info("ops_alerts_stopped")

    async def _main(self) -> None:
        dispatcher = Dispatcher(
            self._channels(),
            self._store,
            self._cfg,
            "info",
            now_ms=self._clock.now_ms,
            sleep=asyncio.sleep,
        )
        sending = asyncio.create_task(dispatcher.run())
        beating = asyncio.create_task(self._beats())
        try:
            await self._rounds(dispatcher)
        finally:
            beating.cancel()
            await dispatcher.aclose()
            sending.cancel()
            await asyncio.gather(sending, beating, return_exceptions=True)

    def _channels(self) -> Sequence[Channel]:
        try:
            return self._open_channels()
        except Exception as exc:  # 只留类型名：消息里可能带着地址或令牌
            _log.error("ops_channels_unavailable", error=type(exc).__name__, decision="log_only")
            return ()

    async def _pause(self, seconds: float) -> bool:
        """歇一会儿；返回是否该停下了。"""
        with suppress(TimeoutError):
            await asyncio.wait_for(self._stop.wait(), seconds)
        return self._stop.is_set()

    async def _rounds(self, dispatcher: Dispatcher) -> None:
        while not self._stop.is_set():
            await self._round(dispatcher)
            if await self._pause(self._timing.round_s):
                return

    async def _round(self, dispatcher: Dispatcher) -> None:
        now_ms = self._clock.now_ms()
        try:
            events = await asyncio.to_thread(self._monitor.tick)
            dispatcher.submit(events)
            self._status.update(round_ms=now_ms, open_alerts=self._monitor.open_alerts)
        except Exception:
            if not self._failed:
                _log.exception("ops_round_failed", decision="retry_next_round")
            self._failed = True
        else:
            if self._failed:
                _log.info("ops_round_back")
            self._failed = False
        failing = tuple(h.source.removeprefix("notify.") for h in dispatcher.health())
        self._status.update(failing=failing)

    # ------------------------------------------------------------ 心跳
    def _rounds_healthy(self) -> bool:
        round_ms = self._status.get().round_ms
        allowed_ms = _ROUNDS_MISSED * self._timing.round_s * _S
        return round_ms is not None and self._clock.now_ms() - round_ms <= allowed_ms

    async def _beats(self) -> None:
        try:
            heartbeat = self._open_heartbeat()
        except Exception as exc:
            _log.error("ops_heartbeat_unavailable", error=type(exc).__name__)
            return
        if heartbeat is None:
            return
        try:
            while True:
                if self._rounds_healthy():
                    self._status.update(heartbeat_ok=await heartbeat.beat())
                    await asyncio.sleep(self._timing.heartbeat_s)
                else:
                    await asyncio.sleep(min(self._timing.round_s, self._timing.heartbeat_s))
        finally:
            await heartbeat.aclose()


def _heartbeat(settings: Settings, timing: OpsTiming, client: ClientFactory) -> Heartbeat | None:
    if settings.ops_heartbeat_url is None:
        return None
    timeout_s = timing.heartbeat_timeout_s
    return Heartbeat(settings.ops_heartbeat_url, client(settings, timeout_s), timeout_s=timeout_s)


def _assemble(
    runtime: Runtime,
    store: OpsStore,
    timing: OpsTiming,
    channels: ChannelFactory,
    client: ClientFactory,
) -> OpsRunner:
    settings, clock, cfg = runtime.settings, runtime.clock, load_ops_rules()
    started_ms = clock.now_ms()
    names = settings.ops_channels()
    monitor = OpsMonitor(
        FactsReader(runtime, cfg, started_ms=started_ms),
        store,
        cfg,
        clock,
        started_ms=started_ms,
        grace_s=timing.grace_s,
        asleep_s=timing.asleep_s,
        has_channels=bool(names),
    )
    _log.info(
        "ops_alerts_started",
        channels=list(names),
        delivery="channels" if names else "log_only",
        heartbeat=settings.ops_heartbeat_url is not None,
        backup_status=settings.ops_backup_status_path is not None,
        rule_version=cfg.rule_version,
        round_s=timing.round_s,
        grace_s=timing.grace_s,
    )
    return OpsRunner(
        monitor,
        store,
        cfg,
        clock,
        runtime.ops_status,
        channels=lambda: channels(settings, cfg),
        heartbeat=lambda: _heartbeat(settings, timing, client),
        timing=timing,
    )


def build(
    runtime: Runtime,
    *,
    timing: OpsTiming | None = None,
    channels: ChannelFactory = _configured,
    heartbeat_client: ClientFactory = _client,
) -> OpsRunner | None:
    """建表、读规则、启动后台线程。关掉了、或者哪一步失败时返回 None：中继照常服务。

    `channels` 与 `heartbeat_client` 给测试换成假的。
    """
    if not runtime.settings.ops_enabled:
        _log.info("ops_alerts_disabled")
        return None
    store: OpsStore | None = None
    try:
        store = OpsStore(runtime.db, runtime.settings.db_url)
        runner = _assemble(runtime, store, timing or OpsTiming(), channels, heartbeat_client)
        runner.start()
    except Exception:
        _log.exception("ops_alerts_unavailable", decision="serve_without_alerts")
        if store is not None:
            store.close()
        return None
    return runner
