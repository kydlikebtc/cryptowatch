"""事件推送的调度（P2 规格 4.4；签名在地基阶段定稿，实现方只填函数体）。

职责：把新事件发往已配置的渠道——按渠道过滤（最低严重度、类别白名单、规则的 `notify` 开关）、
失败指数退避重试、进程内有界队列、落库去重（同一事件每渠道只处理一次，重启不重发）。
**绝不阻塞计算主循环**：`submit` 只入队立即返回，发送在 `run()` 的后台任务里进行。

实现要点：每个渠道一条自己的队列和一个后台任务（`lanes.Lane`），所以一个渠道卡住或在退避，
不耽误其他渠道；同一渠道内按提交顺序逐条处理。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence

from common.logging import get_logger
from contract import SEVERITIES, SentinelEvent, Severity, sentinel_event_id
from market.notify.channels import build_channels
from market.notify.lanes import Lane, LaneDeps, skip_reason
from market.notify.retry import backoff_s, send_with_retry
from market.notify.types import Channel
from market.ports import Store
from market.sentinel.types import ChannelCfg, EngineCfg
from netkit.health import SourceHealth

__all__ = [
    "Dispatcher",
    "backoff_s",
    "build_channels",
    "build_test_event",
    "should_send",
]

_log = get_logger(__name__)

_TEST_RULE_ID = "notify_test"
_ANY = ChannelCfg(min_severity=None, cats=None)
"""规则文件里没写的渠道：不设自己的门槛，类别不限。"""


def should_send(
    event: SentinelEvent, channel_cfg: ChannelCfg, default_min_severity: Severity, cfg: EngineCfg
) -> bool:
    """该事件是否应发往某渠道（纯函数）。

    三个条件同时满足才发：规则的 `cfg.rules[event.rule_id].notify` 为 true；
    `event.severity` 不低于 `channel_cfg.min_severity`（为 None 时用 `default_min_severity`，
    即 `NOTIFY_MIN_SEVERITY`）；`channel_cfg.cats` 为 None 或包含 `event.cat`。
    规则文件里没有的 `rule_id`（如测试事件）视为 `notify=true`。
    """
    return skip_reason(event, channel_cfg, default_min_severity, cfg) is None


def build_test_event(now_ms: int, rule_version: str) -> SentinelEvent:
    """`python -m market notify-test` 用的测试事件（纯函数）。

    `rule_id="notify_test"`、`cat="system"`、`severity="alert"`（保证不被最低严重度过滤）、
    `dedup_key=f"notify_test:{now_ms}"`，标题与要点行说明这是一条自检消息。
    """
    dedup_key = f"{_TEST_RULE_ID}:{now_ms}"
    return SentinelEvent(
        id=sentinel_event_id(dedup_key, now_ms),
        ts_ms=now_ms,
        cat="system",
        rule_id=_TEST_RULE_ID,
        rule_version=rule_version,
        dir=0,
        severity=SEVERITIES[-1],
        price=None,
        title="推送自检：这是一条测试消息",
        lines=(
            "能看到这条消息，说明这个渠道的令牌与地址配置无误。",
            "它由 notify-test 命令手动触发，与行情无关，不需要任何处理。",
        ),
        context=None,
        kv=(("触发方式", "手动自检"),),
        dedup_key=dedup_key,
    )


async def _until_cancelled() -> None:
    """一直等，直到所在的任务被取消。"""
    await asyncio.Event().wait()


class Dispatcher:
    """推送调度器。事件循环里用：`submit()` 同步入队，`run()` 作为后台任务消费。"""

    def __init__(
        self,
        channels: Sequence[Channel],
        store: Store,
        cfg: EngineCfg,
        default_min_severity: Severity,
        *,
        now_ms: Callable[[], int],
        sleep: Callable[[float], Awaitable[None]],
    ) -> None:
        """
        Args:
            channels: 已配置的渠道；为空时 `submit` 直接返回 0。
            store: 用 `Store.deliveries_for` 查重、`Store.record_delivery` 记结果（同步方法，
                调用时丢到线程里，别阻塞事件循环）。
            cfg: 取 `cfg.notify`（重试、队列、渠道过滤）与各规则的 `notify` 开关。
            default_min_severity: `NOTIFY_MIN_SEVERITY`。
            now_ms / sleep: 注入的时钟与等待（测试里用假的）。

        Raises:
            ValueError: `channels` 里有重名的渠道。
        """
        names = [channel.name for channel in channels]
        if len(set(names)) != len(names):
            raise ValueError(f"渠道名重复: {names}")
        deps = LaneDeps(store, cfg, default_min_severity, now_ms, sleep)
        self._rules = cfg.notify
        self._sleep = sleep
        self._lanes: dict[str, Lane] = {
            channel.name: Lane(channel, cfg.notify.channels.get(channel.name, _ANY), deps)
            for channel in channels
        }
        self._workers: tuple[asyncio.Task[None], ...] = ()
        self._closing = False
        self._closed = False

    def submit(self, events: Sequence[SentinelEvent]) -> int:
        """把事件放进待发队列，**立即返回**，返回实际入队的条数。

        队列满（`notify.queue_max`）时丢弃最旧的并记日志。不做任何 IO。
        已经在关闭、或一个渠道都没有时不接收，返回 0。
        """
        if self._closing or not self._lanes:
            return 0
        for event in events:
            for lane in self._lanes.values():
                lane.put(event)
        return len(events)

    def health(self) -> tuple[SourceHealth, ...]:
        """正连续失败的渠道各一条「不可用」的健康条目（`notify.<渠道>`）；都正常为空。

        只读内存里的近况，不做 IO。
        """
        entries = (lane.health() for lane in self._lanes.values())
        return tuple(entry for entry in entries if entry is not None)

    async def run(self) -> None:
        """后台循环：取出事件，对每个渠道依次处理，直到被取消。

        对每个 `(事件, 渠道)`：库里已有投递记录 → 跳过；`should_send` 为假 → 记 `skipped`；
        否则发送，`retryable` 的失败按 `backoff_s` 重试至多 `notify.retries` 次，最终记
        `sent` / `failed`；事件还有时效（`notify.redeliver_window_s`）时可重试的失败不记
        `failed`，该渠道停一会儿再发（见 `lanes`）。一个渠道失败不影响其他渠道；任何异常都记日志后
        继续，不让循环退出。

        只会因为被取消而结束：`aclose()` 之后（或一个渠道都没有时）它不再做事，但仍然等到被
        取消才返回，所以看护它的一方不必区分「正常退出」。

        Raises:
            RuntimeError: 已有一个 `run()` 在跑。
        """
        if self._closing or not self._lanes:
            # 正在关闭时剩下的由 aclose() 发完；这里绝不另起一套任务去取同一条队列
            reason = "closing" if self._closing else "no_channels"
            _log.info("notify_dispatcher_idle", reason=reason)
            await _until_cancelled()
        if self._workers:
            raise RuntimeError("Dispatcher.run() 已经在运行")
        self._workers = self._spawn()
        _log.info(
            "notify_dispatcher_started",
            channels=list(self._lanes),
            queue_max=self._rules.queue_max,
            retries=self._rules.retries,
            queued={name: lane.pending for name, lane in self._lanes.items()},
        )
        workers = self._workers
        try:
            await asyncio.gather(*workers, return_exceptions=True)
            await _until_cancelled()  # 后台任务只在 aclose() 之后才会自己结束
        finally:
            await self._reap(workers)
            if self._workers is workers:
                self._workers = ()
            _log.info(
                "notify_dispatcher_stopped",
                queued={name: lane.pending for name, lane in self._lanes.items()},
            )

    async def send_now(self, event: SentinelEvent, channel: str) -> bool:
        """绕过队列与去重，立即向指定渠道发一条（`notify-test` 用，含重试）；返回是否送达。

        Raises:
            KeyError: 该渠道未配置。
        """
        lane = self._lanes.get(channel)
        if lane is None:
            raise KeyError(f"渠道未配置: {channel}")
        outcome = await send_with_retry(lane.channel, event, self._rules, self._sleep)
        _log.info(
            "notify_send_now",
            channel=channel,
            event_id=event.id,
            ok=outcome.result.ok,
            attempts=outcome.attempts,
            status=outcome.result.status,
            error=outcome.result.error,
        )
        return outcome.result.ok

    async def aclose(self) -> None:
        """停止接收新事件、尽力发完队列里剩下的（有超时），并关闭所有渠道。

        等待上限是 `notify.timeout_s`（够把正在发的那一条发完）；到点还没发完的记日志后放弃。
        可重复调用。
        """
        if self._closed:
            return
        self._closing = True
        for lane in self._lanes.values():
            lane.close()
        try:
            await self._drain()
        finally:
            self._closed = True
            await self._close_channels()

    # ------------------------------------------------------------ 内部
    def _spawn(self) -> tuple[asyncio.Task[None], ...]:
        return tuple(
            asyncio.create_task(lane.work(), name=f"notify-{name}")
            for name, lane in self._lanes.items()
        )

    @staticmethod
    async def _reap(workers: Sequence[asyncio.Task[None]]) -> None:
        """取消还没结束的后台任务并等它们收尾。"""
        for worker in workers:
            if not worker.done():
                worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)

    async def _drain(self) -> None:
        """等各渠道把队列发完；`run()` 没在跑就临时起任务来发。"""
        if not self._workers:
            self._workers = self._spawn()  # 记在自己身上：同一条队列绝不能有两个任务在取
        workers = self._workers
        if not workers:
            return
        try:
            _, unfinished = await asyncio.wait(workers, timeout=self._rules.timeout_s)
            if unfinished:
                _log.warning(
                    "notify_drain_incomplete",
                    timeout_s=self._rules.timeout_s,
                    channels=sorted(task.get_name() for task in unfinished),
                    queued={name: lane.pending for name, lane in self._lanes.items()},
                    event_ids={
                        name: list(lane.unfinished)
                        for name, lane in self._lanes.items()
                        if lane.unfinished
                    },
                )
        finally:
            await self._reap(workers)

    async def _close_channels(self) -> None:
        for name, lane in self._lanes.items():
            try:
                await lane.channel.aclose()
            except Exception as exc:  # 一个渠道关不掉不耽误关其他的
                _log.error("notify_channel_close_failed", channel=name, error=type(exc).__name__)
        _log.info("notify_dispatcher_closed", channels=list(self._lanes))
