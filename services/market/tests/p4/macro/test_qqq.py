"""纳指代理：币安优先、Bybit 备用；停更与失败都换源，两路都不行才报错。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
import respx

from common.clock import FixedClock
from market.collectors.cex.factory_rest import build_binance_rest
from market.config import Settings
from market.domain import BarHtf, HtfInterval, MarketKind
from market.p4.macro.qqq import (
    BybitQqqClient,
    QqqCollector,
    build_bybit_qqq,
    build_qqq,
    close_ms,
)
from market.p4.macro.ruleset import MacroV2Rules
from market.p4.macro.transport import MacroHttp
from market.ports import KlinesHtfSource
from netkit import CollectorError, ExchangeApiError, HttpRequestError, ResponseFormatError

from ..scorer_rig import logged

BINANCE = "https://fapi.binance.com/fapi/v1/klines"
BYBIT = "https://api.bybit.com/v5/market/kline"
HOUR_MS = 3_600_000
LAST_OPEN_MS = 1_798_012_800_000  # 2026-12-23 08:00 UTC：录制时最后一根已收盘的 1h 条


@pytest.fixture
def deps(settings: Settings, clock: FixedClock, fake_sleep: Any) -> MacroHttp:
    return MacroHttp(settings, clock, fake_sleep)


@pytest.fixture
async def bybit(deps: MacroHttp) -> Any:
    built = build_bybit_qqq(deps, cycle_s=3600)
    yield built
    await built.aclose()


# ------------------------------------------------------------------ Bybit 客户端
@respx.mock
async def test_bybit_hourly(bybit: BybitQqqClient, load_json: Any) -> None:
    route = respx.get(BYBIT).respond(json=load_json("qqq", "bybit_kline_60.json"))
    bars = await bybit.fetch_klines_htf("perp", "QQQ", "1h", 200)
    assert dict(route.calls.last.request.url.params) == {
        "category": "linear", "symbol": "QQQUSDT", "interval": "60", "limit": "201",
    }  # fmt: skip
    assert isinstance(bybit, KlinesHtfSource)
    assert len(bars) == 200
    assert [b.open_ms for b in bars] == [LAST_OPEN_MS - HOUR_MS * i for i in range(199, -1, -1)]
    assert bars[-1] == BarHtf(
        venue="bybit", market="perp", symbol="QQQ", interval="1h", open_ms=LAST_OPEN_MS,
        open=671.18, high=671.18, low=669.0, close=669.76, vol_base=2231.46,
    )  # fmt: skip


@respx.mock
async def test_bybit_daily_drops_the_open_day(bybit: BybitQqqClient, load_json: Any) -> None:
    respx.get(BYBIT).respond(json=load_json("qqq", "bybit_kline_D.json"))
    bars = await bybit.fetch_klines_htf("perp", "QQQ", "1d", 30)
    assert len(bars) == 30
    assert close_ms(bars[-1]) == 1_797_984_000_000  # 2026-12-23 00:00 UTC


@respx.mock
async def test_bybit_errors(bybit: BybitQqqClient) -> None:
    respx.get(BYBIT).respond(json={"retCode": 10001, "retMsg": "Not supported symbols"})
    with pytest.raises(ExchangeApiError, match="10001"):
        await bybit.fetch_klines_htf("perp", "QQQ", "1h", 10)
    route = respx.get(BYBIT).respond(json={"retCode": 10006, "retMsg": "Too many visits"})
    before = route.call_count
    with pytest.raises(HttpRequestError):
        await bybit.fetch_klines_htf("perp", "QQQ", "1h", 10)
    assert route.call_count - before == 2  # 限流业务码按退避重试
    route = respx.get(BYBIT).respond(json={"retCode": 10016, "retMsg": "svc error"})
    before = route.call_count
    with pytest.raises(HttpRequestError):
        await bybit.fetch_klines_htf("perp", "QQQ", "1h", 10)
    assert route.call_count - before == 2  # 服务端内部错误同样重试
    short = [["1798012800000", "671.18"]]
    respx.get(BYBIT).respond(json={"retCode": 0, "result": {"list": short}, "time": 1})
    with pytest.raises(ResponseFormatError):
        await bybit.fetch_klines_htf("perp", "QQQ", "1h", 10)


async def test_bybit_rejects_unsupported_arguments(bybit: BybitQqqClient) -> None:
    with pytest.raises(ValueError, match="perp"):
        await bybit.fetch_klines_htf("spot", "QQQ", "1h", 10)
    for limit in (0, 1000):
        with pytest.raises(ValueError, match="limit"):
            await bybit.fetch_klines_htf("perp", "QQQ", "1h", limit)


# ------------------------------------------------------------------ 双源采集
class FakeKlines:
    """按脚本返回 K 线或抛错的数据源。"""

    def __init__(self, bars: dict[str, list[BarHtf]] | None, daily_fails: bool = False) -> None:
        self._bars = bars
        self._daily_fails = daily_fails
        self.calls: list[tuple[str, str, str, int]] = []

    async def fetch_klines_htf(
        self, market: MarketKind, symbol: str, interval: HtfInterval, limit: int
    ) -> list[BarHtf]:
        self.calls.append((market, symbol, interval, limit))
        if self._bars is None or (self._daily_fails and interval == "1d"):
            raise CollectorError("连不上")
        return self._bars.get(interval, [])[-limit:]


def _bars(venue: Any, last_open_ms: int, n: int = 200) -> dict[str, list[BarHtf]]:
    def make(interval: HtfInterval, step: int, last: int, count: int) -> list[BarHtf]:
        return [
            BarHtf(venue, "perp", "QQQ", interval, last - step * i, 1, 1, 1, 1, 1)
            for i in range(count - 1, -1, -1)
        ]

    day = 24 * HOUR_MS
    return {
        "1h": make("1h", HOUR_MS, last_open_ms, n),
        "1d": make("1d", day, last_open_ms // day * day - day, 30),
    }


def _collector(
    deps: MacroHttp, rules: MacroV2Rules, primary: FakeKlines, fallback: FakeKlines
) -> QqqCollector:
    return build_qqq(deps, rules.qqq, primary, cycle_s=3600, fallback=fallback)


async def test_primary_is_enough(deps: MacroHttp, rules: MacroV2Rules, now_ms: int) -> None:
    primary, fallback = FakeKlines(_bars("binance", LAST_OPEN_MS)), FakeKlines(None)
    collector = _collector(deps, rules, primary, fallback)
    feed = await collector.fetch()
    assert (feed.venue, feed.fetched_ms, feed.switched_because) == ("binance", now_ms, None)
    assert (len(feed.bars_1h), len(feed.bars_1d)) == (200, 30)
    assert primary.calls == [("perp", "QQQ", "1h", 200), ("perp", "QQQ", "1d", 30)]
    assert fallback.calls == []
    assert collector.health().source == "qqq.rest"
    assert collector.health().ok is True


@pytest.mark.parametrize(
    ("primary", "reason"),
    [
        (FakeKlines(None), "连不上"),
        (FakeKlines({}), "没有"),
        # 合约停更时接口照样返回旧 K 线：按最近一根的收盘时刻判断，而不是看有没有报错。
        (FakeKlines(_bars("binance", LAST_OPEN_MS - 2 * HOUR_MS)), "停更"),
    ],
)
async def test_falls_back_when_primary_is_unusable(
    deps: MacroHttp, rules: MacroV2Rules, primary: FakeKlines, reason: str
) -> None:
    collector = _collector(deps, rules, primary, FakeKlines(_bars("bybit", LAST_OPEN_MS)))
    feed = await collector.fetch()
    assert feed.venue == "bybit"
    assert reason in (feed.switched_because or "")
    assert collector.health().ok is True


async def test_both_sources_down(deps: MacroHttp, rules: MacroV2Rules) -> None:
    collector = _collector(deps, rules, FakeKlines(None), FakeKlines({}))
    with pytest.raises(CollectorError, match=r"binance.*bybit"):
        await collector.fetch()
    assert collector.health().ok is False


@respx.mock
async def test_health_never_shows_paths_or_response_bodies(
    deps: MacroHttp, settings: Settings, rules: MacroV2Rules, clock: FixedClock, fake_sleep: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """健康项会下发到页面：两路都被拒时只写公开说法，原始报错（路径、响应正文）留在异常与日志里。"""
    respx.get(BINANCE).respond(403, text="<html>primary-body-marker</html>")
    respx.get(BYBIT).respond(403, text="<html>fallback-body-marker</html>")
    binance = build_binance_rest(settings, clock=clock, sleep=fake_sleep)
    collector = build_qqq(deps, rules.qqq, binance, cycle_s=3600)
    with pytest.raises(CollectorError, match="primary-body-marker"):
        await collector.fetch()
    assert collector.health().error == "binance: HTTP 403; bybit: HTTP 403"
    assert "fallback-body-marker" in str(logged(caplog, "qqq_source_unusable")["reason"])
    await collector.aclose()
    await binance.aclose()


async def test_missing_daily_bars_do_not_lose_the_hourly(
    deps: MacroHttp, rules: MacroV2Rules
) -> None:
    primary = FakeKlines(_bars("binance", LAST_OPEN_MS), daily_fails=True)
    feed = await _collector(deps, rules, primary, FakeKlines(None)).fetch()
    assert (feed.venue, len(feed.bars_1h), feed.bars_1d) == ("binance", 200, ())


@respx.mock
async def test_with_the_real_binance_collector(
    deps: MacroHttp, settings: Settings, rules: MacroV2Rules, clock: FixedClock,
    fake_sleep: Any, load_json: Any,
) -> None:  # fmt: skip
    respx.get(BINANCE, params={"interval": "1h"}).respond(
        json=load_json("qqq", "binance_klines_1h.json")
    )
    respx.get(BINANCE, params={"interval": "1d"}).respond(
        json=load_json("qqq", "binance_klines_1d.json")
    )
    binance = build_binance_rest(settings, clock=clock, sleep=fake_sleep)
    collector = build_qqq(deps, rules.qqq, binance, cycle_s=3600)
    feed = await collector.fetch()
    assert feed.venue == "binance"
    assert (feed.bars_1h[-1].open_ms, feed.bars_1h[-1].close) == (LAST_OPEN_MS, 670.02)
    assert len(feed.bars_1h) == 200
    await collector.aclose()
    await binance.aclose()  # 共用的币安采集器归运行时管，QqqCollector 不替它关
    assert replace(feed, venue="bybit").venue == "bybit"
