"""闸门：没到时刻不请求、失败逐次拉长间隔、公开原因里不带网址与响应内容。"""

from __future__ import annotations

import asyncio

import pytest

from market.p4.api import P4Source
from market.p4.macro.gate import GatedSource
from market.p4.macro.reasons import public_reason
from market.p4.macro.state import MacroState, SourceStatus
from market.p4.macro.wiring_rules import PaceRules
from market.p4.storage import P4Store
from market.storage import StorageError
from netkit import (
    CollectorError,
    ExchangeApiError,
    HttpRequestError,
    HttpStatusError,
    RateLimitedError,
    ResponseFormatError,
)

from .wiring_rig import PACE, FakePull

SLACK = 30_000
SECRET_URL = "https://internal.example.test/path?token=abc"


@pytest.fixture
def state(store: P4Store) -> MacroState:
    return MacroState(store)


def _gate(pull: FakePull, state: MacroState, pace: PaceRules = PACE) -> GatedSource:
    return GatedSource("qqq", pull, pace, state, slack_ms=SLACK)


async def test_first_call_runs_then_waits_for_the_next_moment(state: MacroState) -> None:
    pull = FakePull(next_ms=1_000_000)
    source = _gate(pull, state)
    assert isinstance(source, P4Source)
    assert (source.name, source.interval_s) == ("macro.qqq", PACE.check_s)
    assert await source.collect(10) == 7
    assert await source.collect(1_000_000 - SLACK - 1) == 0
    assert await source.collect(1_000_000 - SLACK) == 7
    assert pull.calls == [10, 970_000]
    assert state.status("qqq") == SourceStatus(True, 970_000)


async def test_a_sharp_moment_is_never_early(state: MacroState) -> None:
    source = _gate(FakePull(next_ms=1_000_000, sharp=True), state)
    await source.collect(10)
    assert await source.collect(999_999) == 0
    assert await source.collect(1_000_000) == 7


async def test_failures_back_off_and_success_resets(state: MacroState) -> None:
    pull = FakePull(error=HttpRequestError("x", path="/", attempts=1))
    source = _gate(pull, state)
    due = 0
    for delay_s in (100, 200, 350, 350):
        with pytest.raises(HttpRequestError):
            await source.collect(due)
        due += delay_s * 1000
        assert await source.collect(due - SLACK - 1) == 0  # 退避期内一个请求都不发
    assert len(pull.calls) == 4
    pull.error, pull.next_ms = None, due
    assert await source.collect(due) == 7
    pull.error = CollectorError("又断了")
    with pytest.raises(CollectorError):
        await source.collect(due)
    assert await source.collect(due + 100_000 - SLACK - 1) == 0
    with pytest.raises(CollectorError):  # 成功过一次，间隔从头数起
        await source.collect(due + 100_000 - SLACK)


async def test_failure_leaves_a_public_reason(state: MacroState) -> None:
    pull = FakePull(error=HttpStatusError(SECRET_URL, path="/x", status=403, body="内部细节"))
    with pytest.raises(HttpStatusError):
        await _gate(pull, state).collect(5)
    assert state.status("qqq") == SourceStatus(False, 5, "HTTP 403")


async def test_a_hanging_source_times_out_by_itself(state: MacroState) -> None:
    class Hanging(FakePull):
        async def run(self, now_ms: int):  # type: ignore[no-untyped-def]
            await asyncio.sleep(60)

    source = _gate(Hanging(), state)
    source.timeout_s = 0.01
    with pytest.raises(TimeoutError):
        await source.collect(5)
    assert state.status("qqq") == SourceStatus(False, 5, "请求超时")


async def test_shutdown_is_not_recorded_as_a_failure(state: MacroState) -> None:
    pull = FakePull(error=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await _gate(pull, state).collect(5)
    assert state.status("qqq") is None


async def test_a_broken_database_does_not_hide_the_real_error(
    state: MacroState, store: P4Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise StorageError("磁盘满")

    monkeypatch.setattr(store, "kv_set", broken)
    with pytest.raises(CollectorError, match="来源断了"):
        await _gate(FakePull(error=CollectorError("来源断了")), state).collect(5)
    assert await _gate(FakePull(), state).collect(5) == 7  # 状态没写上不影响这次采集


async def test_health_and_close_are_passed_through(state: MacroState) -> None:
    pull = FakePull()
    source = _gate(pull, state)
    assert [h.source for h in source.health()] == ["fake.rest"]
    await source.aclose()
    assert pull.closed == 1


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (TimeoutError(), "请求超时"),
        (
            RateLimitedError(SECRET_URL, path="/", attempts=1, status=429, retry_after_s=None),
            "被来源限流",
        ),
        (HttpStatusError(SECRET_URL, path="/", status=404, body=""), "HTTP 404"),
        (HttpRequestError(SECRET_URL, path="/", attempts=4), "网络请求失败"),
        (ResponseFormatError(SECRET_URL), "返回内容与约定的格式不符"),
        (ExchangeApiError(SECRET_URL, path="/", code="10001"), "来源返回业务错误"),
        (CollectorError(SECRET_URL), "来源暂时不可用"),
        (StorageError(SECRET_URL), "写入本地库失败"),
        (KeyError(SECRET_URL), "内部错误"),
    ],
)
def test_public_reason_never_carries_the_raw_message(error: Exception, expected: str) -> None:
    assert public_reason(error) == expected
