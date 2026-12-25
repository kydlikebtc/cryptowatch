"""多空比采集：录制响应的解析、可得时刻、补洞、两条序列互相隔离、业务错误。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from market.config import Settings
from market.p4.api import P4Source
from market.p4.collectors.lsratio import (
    BYBIT_ACCT,
    GLOBAL_ACCT,
    TOP_POS,
    LsRatioDeps,
    build_lsratio_sources,
    parse_binance,
    parse_bybit,
)
from market.p4.feeds import load_feeds_rules
from market.p4.storage import P4Store
from market.runtime.testing import ManualClock
from netkit import CollectorError, ExchangeApiError, ResponseFormatError
from quant.series import Point

FIXTURES = Path(__file__).resolve().parents[5] / "tests" / "fixtures" / "p4" / "lsratio"
MIN = 60_000
RECORDED_MS = 1_798_017_120_000  # 录制时刻 2026-12-23 09:12:00Z
TOP_URL = "https://fapi.binance.com/futures/data/topLongShortPositionRatio"
GLOBAL_URL = "https://fapi.binance.com/futures/data/globalLongShortAccountRatio"
BYBIT_URL = "https://api.bybit.com/v5/market/account-ratio"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


TOP, GLOBAL, BYBIT = (
    fixture(name)
    for name in ("binance_top_position", "binance_global_account", "bybit_account_ratio")
)


async def _no_sleep(_seconds: float) -> None:
    return None


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(RECORDED_MS)


@pytest.fixture
def deps(clean_env: pytest.MonkeyPatch, clock: ManualClock, store: P4Store) -> LsRatioDeps:
    clean_env.setenv("RELAY_INGEST_SECRET", "unit-test-secret")
    clean_env.setenv("MARKET_HTTP_RETRIES", "0")
    return LsRatioDeps(Settings(), clock, store, load_feeds_rules().lsratio, _no_sleep)


# ---------------------------------------------------------------- 解析
def test_recorded_responses_parse_to_long_over_short() -> None:
    top = parse_binance(TOP, "top")
    assert [ts for ts, _ in top] == [int(row["timestamp"]) for row in TOP]
    assert top[0] == (1_798_015_200_000, 2.3)
    acct = parse_bybit(BYBIT)
    assert [ts for ts, _ in acct] == sorted(ts for ts, _ in acct)  # 接口给的是降序
    newest = BYBIT["result"]["list"][0]
    assert acct[-1][1] == pytest.approx(float(newest["buyRatio"]) / float(newest["sellRatio"]))


@pytest.mark.parametrize(
    "body",
    [
        {"code": -1121, "msg": "Invalid symbol."},
        [{"timestamp": 1, "longShortRatio": "0"}],
        [{"timestamp": 1.5, "longShortRatio": "1"}],
        [{"longShortRatio": "1.2"}],
    ],
)
def test_malformed_binance_bodies_are_rejected(body: object) -> None:
    with pytest.raises(ResponseFormatError):
        parse_binance(body, "top")


def test_malformed_bybit_bodies_are_rejected() -> None:
    with pytest.raises(ExchangeApiError, match="10001"):
        parse_bybit({"retCode": 10001, "retMsg": "params error"})
    row = {"buyRatio": "1", "sellRatio": "0", "timestamp": "1"}
    with pytest.raises(ResponseFormatError):
        parse_bybit({"retCode": 0, "result": {"list": [row]}})


# ---------------------------------------------------------------- 采集
@respx.mock
async def test_collect_stores_three_series_with_first_seen_availability(
    deps: LsRatioDeps, store: P4Store, clock: ManualClock
) -> None:
    top = respx.get(TOP_URL).respond(json=TOP)
    respx.get(GLOBAL_URL).respond(json=GLOBAL)
    bybit = respx.get(BYBIT_URL).respond(json=BYBIT)
    sources = build_lsratio_sources(deps, "BTC")
    assert all(isinstance(source, P4Source) for source in sources)

    assert [await source.collect(clock.now_ms()) for source in sources] == [12, 6]

    for metric in (TOP_POS, GLOBAL_ACCT, BYBIT_ACCT):
        points = store.points(metric, 0, 2**60)
        assert len(points) == 6
        assert {p.avail_ms for p in points} == {RECORDED_MS}
    assert dict(top.calls.last.request.url.params) == {
        "symbol": "BTCUSDT", "period": "5m", "limit": "12",
    }  # fmt: skip
    assert dict(bybit.calls.last.request.url.params) == {
        "category": "linear", "symbol": "BTCUSDT", "period": "5min", "limit": "12",
    }  # fmt: skip
    assert [s.health()[0].source for s in sources] == ["binance.lsratio", "bybit.lsratio"]
    assert all(s.health()[0].ok for s in sources)

    clock.advance(5 * MIN)  # 同样的响应再来一次：什么都不写，可得时刻保持第一次见到的
    assert await sources[0].collect(clock.now_ms()) == 0
    assert store.points(TOP_POS, RECORDED_MS, 2**60) == ()
    for source in sources:
        await source.aclose()


@respx.mock
async def test_a_hole_is_filled_by_the_next_round(
    deps: LsRatioDeps, store: P4Store, clock: ManualClock
) -> None:
    respx.get(GLOBAL_URL).respond(json=GLOBAL)
    route = respx.get(TOP_URL)
    route.side_effect = [httpx.Response(200, json=TOP[:3]), httpx.Response(200, json=TOP)]
    source = build_lsratio_sources(deps, "BTC")[0]
    await source.collect(clock.now_ms())
    clock.advance(15 * MIN)
    assert await source.collect(clock.now_ms()) == 3
    points = store.points(TOP_POS, 0, 2**60)
    assert [p.avail_ms - RECORDED_MS for p in points] == [0, 0, 0, 15 * MIN, 15 * MIN, 15 * MIN]
    await source.aclose()


# ---------------------------------------------------------------- 停过之后取多深
STEP = 5 * MIN
NEWEST = RECORDED_MS // STEP * STEP  # 录制那一刻接口给到的最新一个点（09:10）
LIMIT = 500  # 两家每次最多给这么多


class Exchange:
    """两家的多空比接口：到此刻为止每 5 分钟一个点，给最近 `limit` 个。

    `lost` 按接口登记交易所自己缺的点。
    """

    def __init__(self, clock: ManualClock) -> None:
        self._clock = clock
        self.lag_ms = 0
        self.lost: dict[str, frozenset[int]] = {}
        self.limits: dict[str, list[int]] = {TOP_URL: [], GLOBAL_URL: [], BYBIT_URL: []}
        for url in self.limits:
            respx.get(url).mock(side_effect=self._answer)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        url, limit = str(request.url.copy_with(query=None)), int(request.url.params["limit"])
        self.limits[url].append(limit)
        newest = (self._clock.now_ms() - self.lag_ms) // STEP * STEP
        lost = self.lost.get(url, frozenset())
        slots = (newest - n * STEP for n in range(limit + len(lost)))
        stamps = [ts for ts in slots if ts not in lost][:limit]
        if url == BYBIT_URL:
            rows = [{"timestamp": str(ts), "buyRatio": "0.6", "sellRatio": "0.4"} for ts in stamps]
            return httpx.Response(200, json={"retCode": 0, "result": {"list": rows}})
        return httpx.Response(
            200, json=[{"timestamp": ts, "longShortRatio": "1.5"} for ts in reversed(stamps)]
        )


def stored(store: P4Store, metric: str) -> list[int]:
    return sorted(point.ts_ms for point in store.points(metric, 0, 2**60))


def put(store: P4Store, metric: str, *stamps: int) -> None:
    """早先正常采到的点：周期末就看到了。"""
    store.insert_points({metric: [Point(ts, ts, 1.2, None) for ts in stamps]})


def grid(start_ms: int, end_ms: int) -> list[int]:
    return list(range(start_ms, end_ms + 1, STEP))


@respx.mock
async def test_after_a_long_sleep_each_series_reaches_back_as_far_as_it_missed(
    deps: LsRatioDeps, store: P4Store, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    """睡过 2 小时 25 分：各序列按自己最后一个点算，取到的点一律记「现在」才看到。"""
    caplog.set_level("INFO")
    venue = Exchange(clock)
    put(store, TOP_POS, *grid(NEWEST - 40 * STEP, NEWEST - 29 * STEP))
    put(store, BYBIT_ACCT, *grid(NEWEST - 40 * STEP, NEWEST - 5 * STEP))
    binance, bybit = build_lsratio_sources(deps, "BTC")
    await binance.collect(clock.now_ms())
    await bybit.collect(clock.now_ms())

    assert venue.limits == {TOP_URL: [29], GLOBAL_URL: [12], BYBIT_URL: [12]}  # 空库照旧取 12 个
    assert stored(store, TOP_POS) == grid(NEWEST - 40 * STEP, NEWEST)
    fresh = store.points(TOP_POS, NEWEST - 29 * STEP, 2**60)
    assert (len(fresh), {point.avail_ms for point in fresh}) == (29, {RECORDED_MS})
    (why,) = [vars(r)["ctx"] for r in caplog.records if r.message == "lsratio_reaching_back"]
    assert (why["metric"], why["limit"], why["usual"]) == (TOP_POS, 29, 12)
    assert why["missing_since_ms"] == NEWEST - 28 * STEP
    for source in (binance, bybit):
        await source.aclose()


@respx.mock
@pytest.mark.parametrize("last_n", [LIMIT + 1, 3 * LIMIT])
async def test_reaching_back_stops_at_what_one_request_can_return(
    last_n: int, deps: LsRatioDeps, store: P4Store, clock: ManualClock
) -> None:
    venue = Exchange(clock)
    for metric in (TOP_POS, BYBIT_ACCT):
        put(store, metric, NEWEST - last_n * STEP)
    binance, bybit = build_lsratio_sources(deps, "BTC")
    await binance.collect(clock.now_ms())
    await bybit.collect(clock.now_ms())
    assert venue.limits == {TOP_URL: [LIMIT], GLOBAL_URL: [12], BYBIT_URL: [LIMIT]}
    for metric in (TOP_POS, BYBIT_ACCT):
        assert stored(store, metric)[1:] == grid(NEWEST - (LIMIT - 1) * STEP, NEWEST)
    for source in (binance, bybit):
        await source.aclose()


@respx.mock
async def test_a_hole_behind_the_newest_point_is_filled_too(
    deps: LsRatioDeps, store: P4Store, clock: ManualClock
) -> None:
    """请求在睡前就发出、醒来重试成功：只取回最近几个，前面仍空着一段。下一轮接着补，补完就不再多取。"""
    venue = Exchange(clock)
    put(store, TOP_POS, *grid(NEWEST - 60 * STEP, NEWEST - 40 * STEP))
    put(store, TOP_POS, *grid(NEWEST - 11 * STEP, NEWEST))
    binance, _ = build_lsratio_sources(deps, "BTC")
    clock.advance(STEP)
    await binance.collect(clock.now_ms())
    assert stored(store, TOP_POS) == grid(NEWEST - 60 * STEP, NEWEST + STEP)
    clock.advance(STEP)
    await binance.collect(clock.now_ms())
    assert venue.limits[TOP_URL] == [41, 12]
    await binance.aclose()


@respx.mock
@pytest.mark.parametrize(
    ("last_n", "first_limit"),
    [
        pytest.param(LIMIT - 1, LIMIT - 1, id="睡前最后一点下一轮就滑出范围"),
        pytest.param(LIMIT + 40, LIMIT, id="早已在范围之外"),
    ],
)
async def test_a_hole_longer_than_one_request_is_still_filled_as_far_as_it_reaches(
    last_n: int, first_limit: int, deps: LsRatioDeps, store: P4Store, clock: ManualClock
) -> None:
    """范围里只剩醒来取回的那几个点时，不能把它们当成序列的开始：更早就有点，中间空着的都算缺。"""
    venue = Exchange(clock)
    put(store, TOP_POS, *grid(NEWEST - 700 * STEP, NEWEST - last_n * STEP))
    put(store, TOP_POS, *grid(NEWEST - 11 * STEP, NEWEST))
    binance, _ = build_lsratio_sources(deps, "BTC")
    for _ in range(3):  # 第一轮没有更新的点，只问不写；第二轮新点到了一起写；第三轮不再多取
        await binance.collect(clock.now_ms())
        clock.advance(STEP)
    assert venue.limits[TOP_URL] == [first_limit, LIMIT, 12]
    reached = grid(NEWEST - (LIMIT - 2) * STEP, NEWEST + 2 * STEP)
    assert stored(store, TOP_POS) == [
        *grid(NEWEST - 700 * STEP, NEWEST - last_n * STEP), *reached,
    ]  # fmt: skip
    await binance.aclose()


@respx.mock
async def test_old_points_only_go_in_together_with_a_newer_one(
    deps: LsRatioDeps, store: P4Store, clock: ManualClock
) -> None:
    """因子取「最后看到的点」。刚重启时最新的点库里已经有了，此刻补进旧点，它们反而成了最后看到的：

    整点的面板会把几小时前的多空比当成现在的。等下一个新点到了再一起写。
    """
    Exchange(clock)
    put(store, TOP_POS, *grid(NEWEST - 60 * STEP, NEWEST - 40 * STEP), NEWEST)
    before = stored(store, TOP_POS)
    binance, _ = build_lsratio_sources(deps, "BTC")
    await binance.collect(clock.now_ms())
    assert stored(store, TOP_POS) == before
    clock.advance(STEP)
    await binance.collect(clock.now_ms())
    assert stored(store, TOP_POS) == grid(NEWEST - 60 * STEP, NEWEST + STEP)
    assert store.points(TOP_POS, 0, 2**60)[-1].ts_ms == NEWEST + STEP
    await binance.aclose()


@respx.mock
async def test_a_point_the_exchange_never_had_is_asked_for_only_once(
    deps: LsRatioDeps, store: P4Store, clock: ManualClock
) -> None:
    """交易所自己缺的点永远补不上：问过一次就记住，不然之后 41 小时每轮都取几百个。"""
    venue = Exchange(clock)
    lost = frozenset(grid(NEWEST - 45 * STEP, NEWEST - 43 * STEP))
    venue.lost = {TOP_URL: lost}
    put(store, TOP_POS, NEWEST - 60 * STEP, *grid(NEWEST - 30 * STEP, NEWEST))
    binance, _ = build_lsratio_sources(deps, "BTC")
    for _ in range(3):
        clock.advance(STEP)
        await binance.collect(clock.now_ms())
    assert venue.limits[TOP_URL] == [61, 12, 12]
    assert set(grid(NEWEST - 60 * STEP, NEWEST + 3 * STEP)) - set(stored(store, TOP_POS)) == lost
    await binance.aclose()


@respx.mock
async def test_a_point_lost_in_one_series_is_still_fetched_for_the_other(
    deps: LsRatioDeps, store: P4Store, clock: ManualClock
) -> None:
    """两条都空着同一段，交易所只缺大户持仓比的：不能因为问过大户的，就当全体账户比也没有。"""
    venue = Exchange(clock)
    hole = grid(NEWEST - 45 * STEP, NEWEST - 43 * STEP)
    venue.lost = {TOP_URL: frozenset(hole)}
    have = [ts for ts in grid(NEWEST - 60 * STEP, NEWEST) if ts not in hole]
    put(store, TOP_POS, *have)
    put(store, GLOBAL_ACCT, *have)
    binance, _ = build_lsratio_sources(deps, "BTC")
    for _ in range(2):
        clock.advance(STEP)
        await binance.collect(clock.now_ms())
    assert venue.limits == {TOP_URL: [47, 12], GLOBAL_URL: [47, 12], BYBIT_URL: []}
    whole = grid(NEWEST - 60 * STEP, NEWEST + 2 * STEP)
    assert stored(store, GLOBAL_ACCT) == whole
    assert stored(store, TOP_POS) == [ts for ts in whole if ts not in hole]
    await binance.aclose()


@respx.mock
async def test_a_late_newest_point_is_not_a_hole(
    deps: LsRatioDeps, store: P4Store, clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    """最新的点会晚 7 分钟才出现，这是常态：照旧取 12 个，也不记日志。"""
    caplog.set_level("INFO")
    venue = Exchange(clock)
    venue.lag_ms = 7 * MIN
    put(store, TOP_POS, *grid(NEWEST - 60 * STEP, NEWEST - 2 * STEP))
    binance, _ = build_lsratio_sources(deps, "BTC")
    for _ in range(3):
        clock.advance(STEP)
        await binance.collect(clock.now_ms())
    assert venue.limits[TOP_URL] == [12, 12, 12]
    assert "lsratio_reaching_back" not in caplog.text
    await binance.aclose()


@respx.mock
async def test_one_binance_endpoint_failing_does_not_cost_the_other(
    deps: LsRatioDeps, store: P4Store, clock: ManualClock
) -> None:
    respx.get(TOP_URL).respond(500)
    ok = respx.get(GLOBAL_URL).respond(json=GLOBAL)
    source = build_lsratio_sources(deps, "BTC")[0]
    assert await source.collect(clock.now_ms()) == 6
    assert store.points(TOP_POS, 0, 2**60) == ()

    ok.respond(500)
    with pytest.raises(CollectorError):
        await source.collect(clock.now_ms())
    await source.aclose()


@respx.mock
async def test_bybit_business_errors_and_empty_lists_fail(
    deps: LsRatioDeps, clock: ManualClock
) -> None:
    source = build_lsratio_sources(deps, "BTC")[1]
    route = respx.get(BYBIT_URL).respond(json={"retCode": 10001, "retMsg": "bad"})
    with pytest.raises(ExchangeApiError):
        await source.collect(clock.now_ms())
    route.respond(json={"retCode": 0, "result": {"list": []}})
    with pytest.raises(ResponseFormatError, match="一个点都没有"):
        await source.collect(clock.now_ms())
    route.respond(json={"retCode": 10006, "retMsg": "too many"})
    with pytest.raises(CollectorError):
        await source.collect(clock.now_ms())
    await source.aclose()
