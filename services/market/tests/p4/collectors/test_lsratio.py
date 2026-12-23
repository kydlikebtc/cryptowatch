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
