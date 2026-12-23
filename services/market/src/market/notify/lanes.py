"""一个渠道的待发队列与它的后台任务（`Dispatcher` 的内部构件）。

每个渠道一条 `Lane`：有界队列（满了丢最旧的）、一个逐条处理的循环。对每条事件：

1. 本进程刚处理过（内存里记着）→ 跳过；
2. 库里已有这个渠道的投递记录 → 跳过（重启不重发）；
3. 被过滤（规则不外推 / 严重度不够 / 类别不在白名单）→ 记 `skipped`；
4. 否则带重试地发送，记 `sent` 或 `failed`。

`failed` 是终态，所以不轻易写（评审 S-02 / S-06）：可重试的失败（连不上、429、5xx）在事件还有
时效（`notify.redeliver_window_s`）时**不留记录**，事件放回队首，整条渠道停 `retry.pause_s` 秒
再发——这类失败对后面的事件同样成立，逐条各打一遍只会白白撞限频。过了时效、不可重试、或
结果未知（对方可能已收到，见 `SendResult.uncertain`）才记 `failed`。

查不了重（库读不出来，重试后仍失败）时**不发**：没法确认以前没发过，宁可漏一条也不重复轰炸；
这条事件留下错误日志、不留投递记录。
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Literal

from common.logging import get_logger
from contract import SEVERITIES, SentinelEvent, Severity
from market.domain_p2 import Delivery
from market.notify.retry import Sleep, backoff_s, pause_s, send_with_retry
from market.notify.types import Channel, SendResult
from market.ports import Store
from market.sentinel.types import ChannelCfg, EngineCfg
from netkit.health import SourceHealth

__all__ = ["Lane", "LaneDeps", "SkipReason", "skip_reason"]

_log = get_logger(__name__)
_MS_PER_S: Final = 1000

SkipReason = Literal["rule_notify_off", "severity", "category"]


def skip_reason(
    event: SentinelEvent, channel_cfg: ChannelCfg, default_min_severity: Severity, cfg: EngineCfg
) -> SkipReason | None:
    """事件不该发往该渠道的原因；该发则为 None（纯函数，判定顺序固定）。"""
    rule = cfg.rules.get(event.rule_id)
    if rule is not None and not rule.notify:
        return "rule_notify_off"
    floor = channel_cfg.min_severity or default_min_severity
    if SEVERITIES.index(event.severity) < SEVERITIES.index(floor):
        return "severity"
    if channel_cfg.cats is not None and event.cat not in channel_cfg.cats:
        return "category"
    return None


@dataclass(frozen=True, slots=True)
class LaneDeps:
    """各渠道共用的依赖（与 `Dispatcher.__init__` 的参数一一对应）。"""

    store: Store
    cfg: EngineCfg
    default_min_severity: Severity
    now_ms: Callable[[], int]
    sleep: Sleep


class Lane:
    """一个渠道的队列与处理循环。只在事件循环线程里用。"""

    def __init__(self, channel: Channel, channel_cfg: ChannelCfg, deps: LaneDeps) -> None:
        self.channel = channel
        self._name = channel.name
        self._channel_cfg = channel_cfg
        self._deps = deps
        self._rules = deps.cfg.notify
        self._queue: deque[SentinelEvent] = deque()
        self._recent: deque[str] = deque(maxlen=self._rules.queue_max)
        self._wake = asyncio.Event()
        self._closing = False
        self._log = _log.bind(channel=self._name)
        self._attempts: dict[str, int] = {}
        self._current: SentinelEvent | None = None
        self._failing: tuple[int, str] | None = None
        self._last_ok_ms: int | None = None

    @property
    def pending(self) -> int:
        """队列里还没处理的条数。"""
        return len(self._queue)

    @property
    def unfinished(self) -> tuple[str, ...]:
        """正在发的那条与队列里还没处理的事件 id（停机时记日志，方便事后核对漏发）。"""
        current = () if self._current is None else (self._current.id,)
        return (*current, *(event.id for event in self._queue))

    def health(self) -> SourceHealth | None:
        """渠道正连续失败时给一条「不可用」的健康条目，正常为 None（页面上才看得到推送不通）。"""
        if self._failing is None:
            return None
        rounds, error = self._failing
        return SourceHealth(
            f"notify.{self._name}",
            ok=False,
            last_ok_ms=self._last_ok_ms,
            error=f"推送连续失败 {rounds} 轮：{error}",
        )

    def put(self, event: SentinelEvent) -> None:
        """入队；满了先丢最旧的并记日志。不做 IO。"""
        if len(self._queue) >= self._rules.queue_max:
            dropped = self._queue.popleft()
            self._attempts.pop(dropped.id, None)
            self._log.warning(
                "notify_queue_overflow",
                dropped_event_id=dropped.id,
                dropped_rule_id=dropped.rule_id,
                dropped_severity=dropped.severity,
                queue_max=self._rules.queue_max,
            )
        self._queue.append(event)
        self._wake.set()

    def close(self) -> None:
        """不再等新事件：队列发完就让 `work()` 结束。"""
        self._closing = True
        self._wake.set()

    async def work(self) -> None:
        """逐条处理队列，直到被取消，或 `close()` 之后队列发完。"""
        while True:
            if not self._queue:
                if self._closing:
                    return
                self._wake.clear()
                await self._wake.wait()
                continue
            event = self._queue.popleft()
            self._current = event
            pause: float | None = None
            try:
                pause = await self._handle(event)
            except Exception as exc:  # 任何意外都不许让循环退出
                self._log.exception(
                    "notify_worker_error", event_id=event.id, error=type(exc).__name__
                )
            finally:
                self._current = None
            if pause is None:
                continue
            self._queue.appendleft(event)  # 还有时效：放回队首，渠道停一会儿再发
            if self._closing:
                # 停机时不在收尾里干等：没有投递记录，重启后的补发扫描会接手
                self._log.warning("notify_left_for_restart", event_ids=[e.id for e in self._queue])
                return
            await self._deps.sleep(pause)

    async def _handle(self, event: SentinelEvent) -> float | None:
        """处理一条事件；返回 None 表示处理完了，返回秒数表示「先别记终态，停这么久再发」。"""
        if event.id in self._recent:
            self._log.debug("notify_duplicate_ignored", event_id=event.id, seen_in="memory")
            return None
        try:
            recorded = await self._recorded(event)
        except Exception as exc:
            self._log.error(
                "notify_dedup_unavailable",
                event_id=event.id,
                rule_id=event.rule_id,
                decision="not_sent",
                error=type(exc).__name__,
                detail=str(exc),
            )
            return None
        if recorded:
            self._recent.append(event.id)
            self._log.debug("notify_duplicate_ignored", event_id=event.id, seen_in="store")
            return None
        deps = self._deps
        reason = skip_reason(event, self._channel_cfg, deps.default_min_severity, deps.cfg)
        if reason is None:
            return await self._deliver(event)
        await self._skip(event, reason)
        return None

    async def _skip(self, event: SentinelEvent, reason: SkipReason) -> None:
        self._recent.append(event.id)
        self._log.info(
            "notify_skipped",
            event_id=event.id,
            rule_id=event.rule_id,
            severity=event.severity,
            cat=event.cat,
            reason=reason,
        )
        await self._record(Delivery(event.id, self._name, "skipped", 0, self._deps.now_ms()))

    def _worth_retrying(self, event: SentinelEvent, result: SendResult) -> bool:
        """这次失败是不是暂时的、事件又还有时效：是就不记终态，过一会儿再发。"""
        if result.ok or not result.retryable or result.uncertain:
            return False
        age_ms = self._deps.now_ms() - event.ts_ms
        return age_ms < self._rules.redeliver_window_s * _MS_PER_S

    def _note(self, result: SendResult) -> None:
        """记下渠道的近况（`health()` 用）。"""
        if result.ok:
            self._failing, self._last_ok_ms = None, self._deps.now_ms()
            return
        rounds = 1 if self._failing is None else self._failing[0] + 1
        self._failing = (rounds, result.error or "未知原因")

    def _defer(self, event: SentinelEvent, result: SendResult, attempts: int) -> float:
        self._attempts[event.id] = attempts
        wait_s = pause_s(result, self._rules)
        self._log.warning(
            "notify_delivery_deferred",
            event_id=event.id,
            rule_id=event.rule_id,
            severity=event.severity,
            attempts=attempts,
            status=result.status,
            error=result.error,
            retry_after_s=result.retry_after_s,
            pause_s=wait_s,
            queued=self.pending,
        )
        return wait_s

    async def _deliver(self, event: SentinelEvent) -> float | None:
        outcome = await send_with_retry(self.channel, event, self._rules, self._deps.sleep)
        result = outcome.result
        attempts = self._attempts.pop(event.id, 0) + outcome.attempts
        self._note(result)
        if self._worth_retrying(event, result):
            return self._defer(event, result, attempts)
        self._recent.append(event.id)  # 先记在内存里：哪怕下面落库失败，本进程也不会再发一遍
        status: Literal["sent", "failed"] = "sent" if result.ok else "failed"
        log = self._log.info if result.ok else self._log.error
        log(
            "notify_delivered" if result.ok else "notify_delivery_failed",
            event_id=event.id,
            rule_id=event.rule_id,
            severity=event.severity,
            attempts=attempts,
            status=result.status,
            error=result.error,
            outcome_unknown=result.uncertain,
            queued=self.pending,
        )
        await self._record(
            Delivery(event.id, self._name, status, attempts, self._deps.now_ms(), result.error)
        )
        return None

    async def _recorded(self, event: SentinelEvent) -> bool:
        """库里是否已有这条事件在本渠道的投递记录。"""
        store = self._deps.store
        rows = await self._with_store("deliveries_for", lambda: store.deliveries_for([event.id]))
        return any(row.event_id == event.id and row.channel == self._name for row in rows)

    async def _record(self, delivery: Delivery) -> None:
        store = self._deps.store
        try:
            await self._with_store("record_delivery", lambda: store.record_delivery(delivery))
        except Exception as exc:
            self._log.error(
                "notify_record_failed",
                event_id=delivery.event_id,
                status=delivery.status,
                attempts=delivery.attempts,
                error=type(exc).__name__,
                detail=str(exc),
            )

    async def _with_store[T](self, op: str, call: Callable[[], T]) -> T:
        """在线程里调库；失败按同一套退避重试 `notify.retries` 次，仍失败就把异常抛给调用方。"""
        attempt = 0
        while True:
            attempt += 1
            try:
                return await asyncio.to_thread(call)
            except Exception as exc:
                if attempt > self._rules.retries:
                    raise
                wait_s = backoff_s(attempt, self._rules)
                self._log.warning(
                    "notify_store_retry",
                    op=op,
                    attempt=attempt,
                    wait_s=wait_s,
                    error=type(exc).__name__,
                )
                await self._deps.sleep(wait_s)
