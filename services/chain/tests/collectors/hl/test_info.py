"""info 客户端：每次出网先过预算、翻页去重、429 全体退避、健康。HTTP 用内存传输回放。"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from chain.collectors.hl import build_info_source
from chain.collectors.hl import transport as transport_module
from chain.domain import SRC_HL_INFO
from chain.ports import HlInfoSource
from chain.testing import (
    NOW_MS,
    FakeBudget,
    ManualClock,
    default_rules,
    make_settings,
    synthetic_address,
)
from netkit import (
    ExchangeApiError,
    HttpRequestError,
    HttpStatusError,
    RateLimitedError,
    ResponseFormatError,
)

from .hl_replay import load_info

ADDRESS = synthetic_address(1)
Handler = Callable[[dict[str, Any]], httpx.Response]


class Api:
    """记下每个请求体，按 `handler` 应答。"""

    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.bodies: list[dict[str, Any]] = []
        self.requests: list[httpx.Request] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        self.requests.append(request)
        return self.handler(body)


def _ok(body: object) -> httpx.Response:
    return httpx.Response(200, json=body)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(NOW_MS)


@pytest.fixture
def budget(clock: ManualClock) -> FakeBudget:
    return FakeBudget(clock)


@pytest.fixture
def build(
    monkeypatch: pytest.MonkeyPatch, clock: ManualClock, budget: FakeBudget
) -> Callable[[Api], HlInfoSource]:
    """按真实的工厂组装，只把网络换成内存传输、把退避时长调成 0。"""

    def _build(api: Api, **settings: Any) -> HlInfoSource:
        real = transport_module.PostJsonClient

        def _client(**kwargs: Any) -> httpx.AsyncClient:
            kwargs.pop("proxy")
            kwargs.pop("limits")
            return real(transport=httpx.MockTransport(api), **kwargs)

        monkeypatch.setattr(transport_module, "PostJsonClient", _client)
        config = make_settings(http_backoff_base_s=0.0, **settings)
        weights = default_rules().universe.budget.weights
        return build_info_source(config, budget, weights, clock)

    return _build


Build = Callable[..., HlInfoSource]


# ---------------------------------------------------------------- 请求与记账
async def test_fetch_account_posts_and_pays_two(build: Build, budget: FakeBudget) -> None:
    api = Api(lambda _: _ok(load_info("clearinghouseState_long")))
    source = build(api)
    state = await source.fetch_account(ADDRESS, category="hot")
    assert api.bodies == [{"type": "clearinghouseState", "user": ADDRESS}]
    assert (api.requests[0].method, api.requests[0].url.path) == ("POST", "/info")
    assert budget.spent == [(2, "hot")]
    assert state.positions[0].size_base == 10.66271
    health = source.health()
    assert (health.source, health.ok, health.last_ok_ms) == (SRC_HL_INFO, True, NOW_MS)
    await source.aclose()
    await source.aclose()


async def test_host_can_be_overridden(build: Build) -> None:
    api = Api(lambda _: _ok(load_info("clearinghouseState_empty")))
    source = build(api, hl_base_url="https://hl.example.test/")
    await source.fetch_account(ADDRESS, category="cold")
    assert str(api.requests[0].url) == "https://hl.example.test/info"


async def test_invalid_arguments_never_reach_the_network(build: Build, budget: FakeBudget) -> None:
    api = Api(lambda _: _ok({}))
    source = build(api)
    with pytest.raises(ValueError, match="地址"):
        await source.fetch_account("0x1", category="hot")
    with pytest.raises(ValueError, match="地址"):
        await source.fetch_fills("0x1", 0, 1, category="hot")
    with pytest.raises(ValueError, match="symbol"):
        await source.fetch_ctx("btc")
    with pytest.raises(ValueError, match="限流分组"):
        await source.fetch_account(ADDRESS, category="nope")
    assert (api.bodies, budget.spent) == ([], [])


async def test_fetch_ctx_is_always_paid_as_cold(build: Build, budget: FakeBudget) -> None:
    source = build(Api(lambda _: _ok(load_info("metaAndAssetCtxs"))))
    ctx = await source.fetch_ctx("BTC")
    assert (ctx.ts_ms, ctx.mark_price) == (NOW_MS, 47350.0)
    assert budget.spent == [(20, "cold")]
    with pytest.raises(ExchangeApiError):
        await source.fetch_ctx("NOPE")
    assert source.health().ok  # 标的不存在不是数据源的问题


# ---------------------------------------------------------------- 成交明细翻页
def _rows(count: int, *, start: int = 0, step: int = 1) -> list[dict[str, Any]]:
    base = load_info("userFillsByTime")[0]
    return [
        {**base, "time": NOW_MS + start + i * step, "tid": start + i, "oid": start + i}
        for i in range(count)
    ]


def _paged(rows: list[dict[str, Any]], page: int) -> Handler:
    def _handler(body: dict[str, Any]) -> httpx.Response:
        window = [r for r in rows if body["startTime"] <= r["time"] <= body["endTime"]]
        return _ok(window[:page])

    return _handler


async def test_fills_window_is_half_open_and_extra_weight_is_paid(
    build: Build, budget: FakeBudget
) -> None:
    api = Api(_paged(_rows(50), 2000))
    fills = await build(api).fetch_fills(ADDRESS, NOW_MS + 5, NOW_MS + 46, category="profile")
    assert api.bodies == [
        {
            "type": "userFillsByTime",
            "user": ADDRESS,
            "startTime": NOW_MS + 5,
            "endTime": NOW_MS + 45,
            "aggregateByTime": True,
        }
    ]
    assert [f.tid for f in fills] == list(range(5, 46))
    assert budget.spent == [(20, "profile"), (3, "profile")]  # 41 条：每 20 条一档，进一


async def test_fills_paginate_with_overlap_and_no_duplicates(
    build: Build, budget: FakeBudget
) -> None:
    rows = _rows(4_500, step=1)
    # 同一毫秒的几笔恰好落在页边界上：第 1999–2002 笔同一时刻
    rows = [
        {**row, "time": NOW_MS + 1_999} if 1_999 <= row["tid"] <= 2_002 else row for row in rows
    ]
    api = Api(_paged(rows, 2_000))
    fills = await build(api).fetch_fills(ADDRESS, NOW_MS, NOW_MS + 10_000, category="profile")
    assert [f.tid for f in fills] == list(range(4_500))
    assert [b["startTime"] - NOW_MS for b in api.bodies] == [0, 1_999, 3_998]
    assert [cost for cost, _ in budget.spent] == [20, 100, 20, 100, 20, 26]


async def test_extra_weight_above_the_bucket_is_paid_in_parts(
    build: Build, budget: FakeBudget, monkeypatch: pytest.MonkeyPatch
) -> None:
    """满页的附加权重是 100；桶调得比它小时要分几次取，不能让画像一直失败。"""
    small = dataclasses.replace(budget.usage(), capacity=30.0)
    monkeypatch.setattr(FakeBudget, "usage", lambda _: small)
    api = Api(_paged(_rows(2_010), 2_000))
    fills = await build(api).fetch_fills(ADDRESS, NOW_MS, NOW_MS + 9_000, category="profile")
    assert len(fills) == 2_010
    assert [cost for cost, _ in budget.spent] == [20, 30, 30, 30, 10, 20, 1]


async def test_page_stuck_in_one_millisecond_still_advances(build: Build) -> None:
    same = [{**row, "time": NOW_MS} for row in _rows(2_000)]
    api = Api(_paged([*same, *_rows(3, start=5_000)], 2_000))
    fills = await build(api).fetch_fills(ADDRESS, NOW_MS, NOW_MS + 9_000, category="profile")
    assert len(fills) == 2_003
    assert [b["startTime"] - NOW_MS for b in api.bodies] == [0, 1]


async def test_runaway_pagination_is_cut_off(build: Build) -> None:
    def _endless(body: dict[str, Any]) -> httpx.Response:
        first = body["startTime"] - NOW_MS
        return _ok(_rows(2_000, start=first))

    source = build(Api(_endless))
    with pytest.raises(ResponseFormatError, match="仍未取完"):
        await source.fetch_fills(ADDRESS, NOW_MS, NOW_MS + 10**9, category="profile")


async def test_empty_window_and_empty_page(build: Build, budget: FakeBudget) -> None:
    api = Api(lambda _: _ok([]))
    source = build(api)
    assert await source.fetch_fills(ADDRESS, NOW_MS, NOW_MS, category="event") == []
    assert api.bodies == []
    assert await source.fetch_fills(ADDRESS, NOW_MS, NOW_MS + 1, category="event") == []
    assert budget.spent == [(20, "event")]


# ---------------------------------------------------------------- 429 与失败
async def test_every_retry_is_paid_and_429_notifies_the_budget(
    build: Build, budget: FakeBudget
) -> None:
    replies = [httpx.Response(429), httpx.Response(429), _ok(load_info("clearinghouseState_long"))]
    source = build(Api(lambda _: replies.pop(0)))
    await source.fetch_account(ADDRESS, category="event")
    assert budget.spent == [(2, "event")] * 3
    assert budget.rate_limited == 2
    assert source.health().ok


class PausingBudget(FakeBudget):
    """收到 429 后全体暂停，直到测试放行：验证暂停期间没有请求出网。"""

    def __init__(self, clock: ManualClock) -> None:
        super().__init__(clock)
        self.open = asyncio.Event()
        self.open.set()

    async def acquire(self, cost: int, category: str) -> None:
        await self.open.wait()
        await super().acquire(cost, category)

    def note_rate_limited(self) -> None:
        super().note_rate_limited()
        self.open.clear()


async def test_nothing_is_sent_while_the_budget_is_paused(build: Build, clock: ManualClock) -> None:
    budget = PausingBudget(clock)
    limited = {"on": True}

    def _handler(_: dict[str, Any]) -> httpx.Response:
        return httpx.Response(429) if limited["on"] else _ok(load_info("clearinghouseState_empty"))

    api = Api(_handler)
    source = build(api)
    for gate in source._http._limiters.values():  # type: ignore[attr-defined]
        gate._budget = budget
    source._http._client._on_rate_limited = budget.note_rate_limited  # type: ignore[attr-defined]
    tasks = [
        asyncio.create_task(source.fetch_account(synthetic_address(i), category="hot"))
        for i in range(30)
    ]
    await asyncio.sleep(0.05)
    sent = len(api.bodies)
    assert 1 <= sent <= 10  # 只有已经出网的那几个
    await asyncio.sleep(0.05)
    assert len(api.bodies) == sent  # 暂停期间零请求
    limited["on"] = False
    budget.open.set()
    assert len(await asyncio.gather(*tasks)) == 30


async def test_rate_limit_that_never_clears_is_raised(build: Build, budget: FakeBudget) -> None:
    source = build(Api(lambda _: httpx.Response(429)), http_max_retries=1)
    with pytest.raises(RateLimitedError):
        await source.fetch_account(ADDRESS, category="hot")
    assert budget.rate_limited == 2


async def test_server_errors_are_retried_then_raised(build: Build) -> None:
    api = Api(lambda _: httpx.Response(500, json=None))
    source = build(api, http_max_retries=2)
    with pytest.raises(HttpRequestError):
        await source.fetch_account(ADDRESS, category="hot")
    assert len(api.bodies) == 3


async def test_connection_errors_become_collector_errors(build: Build) -> None:
    def _fail(_: dict[str, Any]) -> httpx.Response:
        raise httpx.ConnectError("no route")

    source = build(Api(_fail), http_max_retries=0)
    for _ in range(3):
        with pytest.raises(HttpRequestError):
            await source.fetch_account(ADDRESS, category="tail")
    assert not source.health().ok


async def test_failures_in_one_category_do_not_stick(build: Build) -> None:
    replies = [httpx.Response(500)] * 3
    ok = load_info("clearinghouseState_empty")
    source = build(Api(lambda _: replies.pop() if replies else _ok(ok)), http_max_retries=0)
    for _ in range(3):
        with pytest.raises(HttpRequestError):
            await source.fetch_account(ADDRESS, category="probe")
    assert not source.health().ok
    await source.fetch_account(ADDRESS, category="hot")  # 别的类别成功一次即恢复
    assert source.health().ok


# ---------------------------------------------------------------- 格式变化与健康
async def test_format_change_turns_health_red_for_that_endpoint_only(build: Build) -> None:
    broken = {"on": True}

    def _handler(body: dict[str, Any]) -> httpx.Response:
        if body["type"] == "userFillsByTime":
            return _ok([{"weird": 1}] if broken["on"] else [])
        return _ok(load_info("clearinghouseState_empty"))

    source = build(Api(_handler))
    for _ in range(3):
        with pytest.raises(ResponseFormatError):
            await source.fetch_fills(ADDRESS, 0, 1, category="profile")
        await source.fetch_account(ADDRESS, category="hot")
    health = source.health()
    assert not health.ok
    assert (health.error or "").startswith("userFillsByTime")
    broken["on"] = False
    await source.fetch_fills(ADDRESS, 0, 1, category="profile")
    assert source.health().ok


async def test_removed_request_type_is_reported(build: Build) -> None:
    def _handler(body: dict[str, Any]) -> httpx.Response:
        if body["type"] == "metaAndAssetCtxs":
            return httpx.Response(422, text="Failed to deserialize the JSON body")
        return _ok(load_info("clearinghouseState_empty"))

    source = build(Api(_handler))
    for _ in range(3):
        with pytest.raises(HttpStatusError):
            await source.fetch_ctx("BTC")
    await source.fetch_account(ADDRESS, category="hot")
    assert "metaAndAssetCtxs: HTTP 422" in (source.health().error or "")


def test_implements_the_port(build: Build) -> None:
    assert isinstance(build(Api(lambda _: _ok({}))), HlInfoSource)
