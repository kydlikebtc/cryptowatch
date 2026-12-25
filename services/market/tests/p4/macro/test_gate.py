"""闸门：没到时刻不请求、失败逐次拉长间隔、公开原因里不带网址与响应内容。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

import httpx
import pytest
import respx

from market.config import Settings
from market.p4.api import P4Source
from market.p4.macro.gate import GatedSource, Pulled
from market.p4.macro.reasons import public_reason
from market.p4.macro.state import MacroState, SourceStatus
from market.p4.macro.transport import GROUP, MacroHttp, NotConnectedError, build_macro_http
from market.p4.macro.wiring_rules import PaceRules, load_wiring_rules
from market.p4.scheduler import SourceScheduler, Timing
from market.p4.storage import P4Store
from market.runtime.testing import ManualClock
from market.storage import StorageError
from netkit import (
    CollectorError,
    ExchangeApiError,
    HttpClient,
    HttpRequestError,
    HttpStatusError,
    RateLimitedError,
    ResponseFormatError,
    SourceHealth,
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


NOT_CONNECTED = NotConnectedError("连不上", path="/", attempts=4)
QUICK = PaceRules(check_s=300, timeout_s=240, retry_base_s=300, retry_max_s=3600)


async def _tries(source: GatedSource, pull: FakePull, start: int, until: int) -> list[int]:
    """像主循环那样每分钟看一眼，返回真正去试了的时刻（相对 `start`，秒）。"""
    before = len(pull.calls)
    for now_ms in range(start, start + until * 1000, 60_000):
        with contextlib.suppress(CollectorError):
            await source.collect(now_ms)
    return [(at - start) // 1000 for at in pull.calls[before:]]


async def test_not_even_connected_is_retried_every_minute_at_first(
    state: MacroState, caplog: pytest.LogCaptureFixture
) -> None:
    """请求没送出去、健康又已经报「不可用」：先每分钟试一次，用完原来第一次的间隔就回到原节奏。"""
    pull = FakePull(error=NOT_CONNECTED)
    source = _gate(pull, state, QUICK)
    with caplog.at_level(logging.WARNING):
        assert await _tries(source, pull, 10**12, 1500) == [0, 60, 120, 180, 240, 300, 600, 1200]
    said = [r.ctx for r in caplog.records if r.message == "macro_source_backoff"]  # type: ignore[attr-defined]
    assert [(item["quick_tries"], item["failures"], item["retry_in_s"]) for item in said[4:7]] == [
        (5, 0, 60), (6, 1, 300), (7, 2, 600),
    ]  # fmt: skip
    assert {item["connected"] for item in said} == {False}
    assert state.status("qqq") == SourceStatus(False, 10**12 + 1_200_000, "网络请求失败")


@pytest.mark.parametrize(
    "error",
    [
        HttpRequestError("x", path="/", attempts=4),
        HttpStatusError("x", path="/", status=403, body=""),
        RateLimitedError("x", path="/", attempts=1, status=429, retry_after_s=None),
        ResponseFormatError("x"),
    ],
)
async def test_an_answered_failure_keeps_the_usual_pace(
    state: MacroState, error: Exception
) -> None:
    """对方有响应就已经用掉额度：劳工统计局每天只给约 25 次，不能加快。"""
    pull = FakePull(error=error)
    assert await _tries(_gate(pull, state, QUICK), pull, 10**12, 1500) == [0, 300, 900]


async def test_no_hurry_while_health_is_still_fine(state: MacroState) -> None:
    """健康还没报「不可用」时不加快：连着失败三次它就会翻过去，加快反而让告警来得更早。"""

    class Fine(FakePull):
        def health(self) -> SourceHealth:
            return SourceHealth("fake.rest", len(self.calls) < 3)

    pull = Fine(error=NOT_CONNECTED)
    tries = await _tries(_gate(pull, state, QUICK), pull, 10**12, 1200)
    assert tries == [0, 300, 900, 960, 1020, 1080, 1140]


async def test_quick_tries_start_over_after_a_sleep(state: MacroState) -> None:
    """夜里短暂唤醒几次就把次数用完的话，早上真正醒来时又要等很久。"""
    pull = FakePull(error=NOT_CONNECTED)
    source = _gate(pull, state, QUICK)
    assert await _tries(source, pull, 10**12, 240) == [0, 60, 120, 180]
    awake = 10**12 + 8 * 3_600_000
    assert await _tries(source, pull, awake, 420) == [0, 60, 120, 180, 240, 300]


async def test_success_gives_the_quick_tries_back(state: MacroState) -> None:
    pull = FakePull(error=NOT_CONNECTED)
    source = _gate(pull, state, QUICK)
    await _tries(source, pull, 10**12, 240)
    pull.error, pull.next_ms = None, 10**12 + 300_000
    assert await source.collect(10**12 + 240_000) == 7
    pull.error = NOT_CONNECTED
    assert await _tries(source, pull, 10**12 + 300_000, 420) == [0, 60, 120, 180, 240, 300]


async def test_the_scheduler_really_comes_back_every_minute(state: MacroState) -> None:
    """调度器自己也有节奏：闸门说一分钟后，它就真的一分钟后来，网络一通当轮就取到。"""

    class Waking(FakePull):
        async def run(self, now_ms: int) -> Pulled:
            self.error = NOT_CONNECTED if len(self.calls) < 2 else None
            self.next_ms = now_ms + 3_600_000
            return await super().run(now_ms)

    pull = Waking(error=NOT_CONNECTED)
    source = _gate(pull, state, QUICK)
    scheduler = SourceScheduler([source], Timing(wait_s=1, retry_s=60, slack_ms=SLACK))
    start = 10**12
    for now_ms in range(start, start + 600_000, 60_000):
        await scheduler.collect(now_ms)
    assert [(at - start) // 1000 for at in pull.calls] == [0, 60, 120]
    assert [item.ok for item in scheduler.health()] == [True]


class Page:
    """真的 HTTP 客户端与健康统计，每 `cycle_s` 取一次；只有对方是假的。"""

    def __init__(self, http: HttpClient, cycle_s: int) -> None:
        self._http, self._cycle_ms = http, cycle_s * 1000
        self.calls: list[int] = []

    async def run(self, now_ms: int) -> Pulled:
        self.calls.append(now_ms)
        await self._http.get_json("https://example.test/page", group=GROUP)
        return Pulled(written=1, next_ms=now_ms + self._cycle_ms)

    def health(self) -> SourceHealth:
        return self._http.health()

    async def aclose(self) -> None:
        await self._http.aclose()


@pytest.mark.parametrize(
    ("kind", "cycle_s", "tried", "healthy"),
    [
        # 睡醒时已经超过 3 小时没成功，健康一开始就是「不可用」：两分钟后网络一通就恢复，
        # 赶在中继开始判断（醒来 180 秒）之前。
        ("onchain", 3600, [0, 60, 120], [False, False, True]),
        # 一天一次的日程要三天没成功才算过旧：醒来失败一次不会报，也就不必着急。
        ("calendar", 86_400, [0, 960], [True, True, True]),
    ],
)
@respx.mock
async def test_waking_up_before_the_network_does(
    state: MacroState, settings: Settings, fake_sleep: Any,
    kind: str, cycle_s: int, tried: list[int], healthy: list[bool],
) -> None:  # fmt: skip
    """睡一夜、醒来两分钟后网络才通：真的客户端、真的健康统计、真的节奏规则与调度器。"""
    clock = ManualClock(10**12)
    awake = clock.ms + 24 * 3_600_000

    def answer(request: httpx.Request) -> httpx.Response:
        if awake <= clock.ms < awake + 120_000:
            raise httpx.ConnectTimeout("还没联网", request=request)
        return httpx.Response(200, json={})

    respx.get("https://example.test/page").mock(side_effect=answer)
    deps = MacroHttp(settings, clock, fake_sleep)
    page = Page(build_macro_http(deps, "bitview", source="x.rest", cycle_s=cycle_s), cycle_s)
    pace = getattr(load_wiring_rules().paces, kind)
    scheduler = SourceScheduler(
        [GatedSource(kind, page, pace, state, slack_ms=SLACK)],
        Timing(wait_s=1, retry_s=60, slack_ms=SLACK),
    )
    await scheduler.collect(clock.ms)
    seen = []
    for minute in range(20):
        clock.ms = awake + minute * 60_000
        await scheduler.collect(clock.ms)
        seen.append(scheduler.health()[0].ok)
    await scheduler.aclose()
    assert [(at - awake) // 1000 for at in page.calls[1:]] == tried
    assert seen == [*healthy, *[True] * 17]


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
