"""退避时长与带重试的发送循环。"""

from __future__ import annotations

import pytest

from market.notify.retry import Outcome, backoff_s, send_with_retry
from market.notify.types import SendResult

from .fakes import (
    FAKE_TG_URL,
    FakeChannel,
    FakeSleep,
    assert_no_secrets,
    log_dump,
    make_event,
    rules_cfg,
)

RETRYABLE = SendResult(ok=False, retryable=True, status=503, error="HTTP 503")
FATAL = SendResult(ok=False, retryable=False, status=401, error="HTTP 401 Unauthorized")
OK = SendResult(ok=True, status=200)


def test_backoff_doubles_from_the_base_and_is_capped() -> None:
    rules = rules_cfg().notify  # base 1.0、max 30.0
    assert [backoff_s(k, rules) for k in range(1, 8)] == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0]
    assert backoff_s(0, rules) == 1.0  # 不合法的序号按第一次算
    assert backoff_s(5000, rules) == 30.0  # 再大也不溢出


def test_backoff_honours_retry_after_up_to_the_cap() -> None:
    rules = rules_cfg(backoff_base_s=0.5, backoff_max_s=20.0).notify
    assert backoff_s(1, rules, retry_after_s=7.0) == 7.0  # 渠道要求的更久：听渠道的
    assert backoff_s(4, rules, retry_after_s=1.0) == 4.0  # 自己算的更久：按自己的
    assert backoff_s(1, rules, retry_after_s=3600.0) == 20.0  # 仍不超过上限
    assert backoff_s(2, rules, retry_after_s=-5.0) == 1.0
    assert backoff_s(2, rules, retry_after_s=float("nan")) == 1.0


async def test_first_success_needs_no_wait() -> None:
    channel, sleep = FakeChannel(script=[OK]), FakeSleep()
    outcome = await send_with_retry(channel, make_event(), rules_cfg().notify, sleep)
    assert outcome == Outcome(result=OK, attempts=1)
    assert sleep.calls == []


async def test_retryable_failures_back_off_then_succeed() -> None:
    channel, sleep = FakeChannel(script=[RETRYABLE, RETRYABLE, OK]), FakeSleep()
    outcome = await send_with_retry(channel, make_event(), rules_cfg().notify, sleep)
    assert outcome == Outcome(result=OK, attempts=3)
    assert sleep.calls == [1.0, 2.0]


async def test_gives_up_after_the_configured_retries() -> None:
    channel, sleep = FakeChannel(script=[RETRYABLE] * 9), FakeSleep()
    outcome = await send_with_retry(channel, make_event(), rules_cfg(retries=3).notify, sleep)
    assert outcome == Outcome(result=RETRYABLE, attempts=4)  # 首发 + 3 次重试
    assert sleep.calls == [1.0, 2.0, 4.0]
    assert len(channel.sent) == 4


async def test_zero_retries_means_a_single_attempt() -> None:
    channel, sleep = FakeChannel(script=[RETRYABLE, OK]), FakeSleep()
    outcome = await send_with_retry(channel, make_event(), rules_cfg(retries=0).notify, sleep)
    assert (outcome.result.ok, outcome.attempts, sleep.calls) == (False, 1, [])


async def test_non_retryable_failure_stops_immediately() -> None:
    channel, sleep = FakeChannel(script=[FATAL, OK]), FakeSleep()
    outcome = await send_with_retry(channel, make_event(), rules_cfg().notify, sleep)
    assert outcome == Outcome(result=FATAL, attempts=1)
    assert sleep.calls == []


async def test_rate_limit_waits_as_long_as_the_channel_asks() -> None:
    limited = SendResult(ok=False, retryable=True, status=429, error="HTTP 429", retry_after_s=7.0)
    greedy = SendResult(ok=False, retryable=True, status=429, error="HTTP 429", retry_after_s=900.0)
    channel, sleep = FakeChannel(script=[limited, greedy, OK]), FakeSleep()
    outcome = await send_with_retry(channel, make_event(), rules_cfg().notify, sleep)
    # 要求等的比单条退避上限（30 秒）还久：不在限频期里空耗次数，交回调用方让整条渠道暂停
    assert (outcome.attempts, outcome.result) == (2, greedy)
    assert sleep.calls == [7.0]


async def test_a_channel_that_raises_is_folded_into_a_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    channel, sleep = FakeChannel(script=[RuntimeError(f"boom {FAKE_TG_URL}"), OK]), FakeSleep()
    outcome = await send_with_retry(channel, make_event(), rules_cfg().notify, sleep)
    assert outcome == Outcome(
        result=SendResult(ok=False, retryable=False, error="渠道异常: RuntimeError"), attempts=1
    )
    assert sleep.calls == []
    assert_no_secrets(log_dump(caplog), outcome.result.error)  # 异常消息里的地址没被带出来
