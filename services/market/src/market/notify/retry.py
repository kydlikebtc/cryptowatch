"""带退避的发送循环（调度器的后台任务与 `notify-test` 共用）。

渠道的 `send` 只发一次；这里负责「失败了要不要再发、隔多久」。等待用注入的 `sleep`，
本模块不碰时钟。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final

from common.logging import get_logger
from contract import SentinelEvent
from market.notify.types import Channel, SendResult
from market.sentinel.types import NotifyRules

__all__ = ["Outcome", "Sleep", "backoff_s", "pause_s", "send_with_retry"]

_log = get_logger(__name__)

Sleep = Callable[[float], Awaitable[None]]
_MAX_EXPONENT: Final = 62
"""2 的幂次上限：只为不让浮点溢出，远在 `backoff_max_s` 截断之后。"""


@dataclass(frozen=True, slots=True)
class Outcome:
    """一条事件在一个渠道上的最终结果。

    Attributes:
        result: 最后一次发送的结果。
        attempts: 实际发送次数（含首次）。
    """

    result: SendResult
    attempts: int


def backoff_s(attempt: int, rules: NotifyRules, retry_after_s: float | None = None) -> float:
    """第 `attempt` 次重试（从 1 起）之前的等待秒数（纯函数，无抖动，便于测试）。

    `min(backoff_max_s, backoff_base_s × 2^(attempt−1))`；渠道给了 `retry_after_s` 时取两者较大值，
    仍不超过 `backoff_max_s`。
    """
    exponent = min(max(attempt, 1) - 1, _MAX_EXPONENT)
    wait_s = rules.backoff_base_s * 2.0**exponent
    if retry_after_s is not None and retry_after_s > wait_s:
        wait_s = retry_after_s
    return min(rules.backoff_max_s, wait_s)


def pause_s(result: SendResult, rules: NotifyRules) -> float:
    """快速重试用完之后，整条渠道停多久再发（纯函数；评审 S-02 / S-06）。

    至少是单条退避的上限 `backoff_max_s`；渠道给了 `retry_after_s` 就等到它要求的时候，
    但不超过 `pause_max_s`。
    """
    asked = result.retry_after_s
    wanted = rules.backoff_max_s if asked is None or not asked > rules.backoff_max_s else asked
    return min(wanted, max(rules.pause_max_s, rules.backoff_max_s))


def _stop_reason(result: SendResult, attempts: int, unknown: int, rules: NotifyRules) -> str | None:
    """这一轮快速重试到此为止的原因；还该接着重试为 None。"""
    if result.ok:
        return "sent"
    if not result.retryable:
        return "not_retryable"
    if attempts > rules.retries:
        return "retries_exhausted"
    if result.uncertain and unknown > rules.uncertain_retries:
        return "outcome_unknown"  # 对方可能已经收到：不再重发，免得群里出现一串相同的消息
    if result.retry_after_s is not None and result.retry_after_s > rules.backoff_max_s:
        return "long_retry_after"  # 渠道要求等很久：交回调用方让整条渠道暂停，不在限频期里空耗次数
    return None


async def _send_once(channel: Channel, event: SentinelEvent) -> SendResult:
    """发一次。渠道按约定不抛异常；真抛了也折成不可重试的失败（只留类型名，不带消息）。"""
    try:
        return await channel.send(event)
    except Exception as exc:
        _log.error(
            "notify_channel_raised",
            channel=channel.name,
            event_id=event.id,
            error=type(exc).__name__,
        )
        return SendResult(ok=False, retryable=False, error=f"渠道异常: {type(exc).__name__}")


async def send_with_retry(
    channel: Channel, event: SentinelEvent, rules: NotifyRules, sleep: Sleep
) -> Outcome:
    """发送一条事件：可重试的失败按 `backoff_s` 退避，至多重试 `rules.retries` 次。

    两种情况提前收手：结果未知的失败超过 `rules.uncertain_retries` 次；渠道要求等的时间比单条
    退避的上限还长（调用方用 `pause_s` 决定整条渠道停多久）。
    """
    attempts = unknown = 0
    while True:
        attempts += 1
        result = await _send_once(channel, event)
        unknown += 1 if result.uncertain else 0
        reason = _stop_reason(result, attempts, unknown, rules)
        if reason is not None:
            if reason in ("outcome_unknown", "long_retry_after"):
                _log.warning(
                    "notify_retry_withheld",
                    channel=channel.name,
                    event_id=event.id,
                    reason=reason,
                    attempts=attempts,
                    error=result.error,
                    retry_after_s=result.retry_after_s,
                )
            return Outcome(result=result, attempts=attempts)
        wait_s = backoff_s(attempts, rules, result.retry_after_s)
        _log.info(
            "notify_retry_scheduled",
            channel=channel.name,
            event_id=event.id,
            attempt=attempts,
            retries=rules.retries,
            wait_s=wait_s,
            status=result.status,
            error=result.error,
            retry_after_s=result.retry_after_s,
        )
        await sleep(wait_s)
