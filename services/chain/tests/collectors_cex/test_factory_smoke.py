"""组装、主机覆盖、限流与冒烟的失败隔离。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from chain.collectors import cex
from chain.collectors.cex.factory import OKX_WS_AUX_SOURCE, Wiring, build_big_stream, build_rest
from chain.collectors.cex.smoke import rest_checks, run_checks, ws_check
from chain.domain import CEX_BIG_SOURCES, CEX_REST_SOURCES, CexVenue
from chain.ports import BigTradeStream, CexCollector
from chain.testing import (
    FakeBinance,
    FakeBybit,
    FakeOkx,
    ManualClock,
    default_rules,
    make_settings,
)

from .rest_support import NO_WAIT, NOW_MS, FakeServer, no_sleep, recorded
from .ws_support import FAST, Drop, FakeConn, FakeConnect, Msg, Step, recorded_ws

VENUES: tuple[CexVenue, ...] = ("binance", "bybit", "okx")


async def test_public_factories_follow_configured_venues() -> None:
    settings = make_settings(cex_venues=("okx", "binance"))
    clock = ManualClock(NOW_MS)
    collectors = cex.build_cex_collectors(settings, default_rules().cex, clock)
    streams = cex.build_big_trade_streams(settings, default_rules().panorama.big, clock)
    assert [c.venue for c in collectors] == [s.venue for s in streams] == ["okx", "binance"]
    assert all(isinstance(c, CexCollector) for c in collectors)
    assert all(isinstance(s, BigTradeStream) for s in streams)
    assert [c.health().source for c in collectors] == [
        CEX_REST_SOURCES["okx"],
        CEX_REST_SOURCES["binance"],
    ]
    assert streams[0].health().source == CEX_BIG_SOURCES["okx"]
    assert streams[0].health().source != OKX_WS_AUX_SOURCE
    for item in (*collectors, *streams):
        await item.aclose()
        await item.aclose()


def _wiring(server: Callable[[httpx.Request], httpx.Response], **settings: Any) -> Wiring:
    client = httpx.AsyncClient(transport=httpx.MockTransport(server))
    merged = make_settings(**{**NO_WAIT, **settings})
    return Wiring(merged, ManualClock(NOW_MS), client=client, sleep=no_sleep)


async def test_base_url_override_and_side_factor() -> None:
    hosts: list[str] = []

    def serve(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        row = {"timestamp": NOW_MS // 300_000 * 300_000, "sumOpenInterest": "100"}
        return httpx.Response(200, json=[{**row, "sumOpenInterestValue": "200"}])

    rules = default_rules().cex
    halved = rules.model_copy(update={"oi_side_factor": {**rules.oi_side_factor, "binance": 0.5}})
    source = build_rest(
        "binance", _wiring(serve, binance_fapi_base_url="https://mirror.test/"), halved
    )
    (point,) = await source.fetch_oi_history("BTC", NOW_MS - 90_000, NOW_MS, "5m")  # type: ignore[attr-defined]
    assert hosts == ["mirror.test"]
    assert (point.oi_base, point.oi_usd) == (50, 100)


async def test_binance_stays_within_shared_ip_budget() -> None:
    """三个分组共用一个桶：5 分钟内最多 15 + 0.6 × 300 = 195 次，不到 1000 的两成。"""
    waits: list[float] = []

    async def record(seconds: float) -> None:
        waits.append(seconds)

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=[]))
    )
    wiring = Wiring(make_settings(**NO_WAIT), ManualClock(NOW_MS), client=client, sleep=record)
    source = build_rest("binance", wiring, default_rules().cex)
    for _ in range(6):
        await source.fetch_oi_history("BTC", NOW_MS - 90_000, NOW_MS, "5m")  # type: ignore[attr-defined]
        for kind in ("top_position", "top_account", "all_account"):
            await source.fetch_ratios("BTC", kind, NOW_MS - 90_000, NOW_MS, "5m")  # type: ignore[attr-defined]
    assert len(waits) == 24 - 15


async def test_stream_url_override() -> None:
    wiring = _wiring(FakeServer({}), okx_ws_url="wss://mirror.test/public")
    stream = build_big_stream("okx", wiring, default_rules().panorama.big)
    assert stream.codec.url("BTC") == "wss://mirror.test/public"
    await stream.aclose()


async def test_rest_checks_cover_every_capability() -> None:
    clock = ManualClock(NOW_MS)
    names = {
        fake.venue: [name for name, _ in rest_checks(fake, "BTC", NOW_MS)]
        for fake in (FakeBinance(clock), FakeBybit(clock), FakeOkx(clock))
    }
    assert names["bybit"] == ["bybit.oi_history", "bybit.ratio_all_account", "bybit.position_tiers"]
    assert len(names["binance"]) == 4
    assert {"okx.taker_volume", "okx.liq_orders"} <= set(names["okx"])
    results = await run_checks(rest_checks(FakeOkx(clock), "BTC", NOW_MS), clock)
    assert all(r.ok for r in results)


async def test_one_failing_check_does_not_stop_others() -> None:
    clock = ManualClock(NOW_MS)
    empty = FakeServer(
        {
            "/futures/data/openInterestHist": lambda _q: (200, []),
            "/futures/data/globalLongShortAccountRatio": lambda _q: (
                200,
                recorded("binance", "ratio_all_account_5m").exchanges[0]["body"],
            ),
        }
    )
    now_ms = recorded("binance", "ratio_all_account_5m").now_ms
    client = httpx.AsyncClient(transport=httpx.MockTransport(empty))
    wiring = Wiring(make_settings(**NO_WAIT), ManualClock(now_ms), client=client, sleep=no_sleep)
    source = build_rest("binance", wiring, default_rules().cex)
    results = await run_checks(rest_checks(source, "BTC", now_ms), clock)
    by_name = {r.name: r for r in results}
    assert "返回为空" in by_name["binance.oi_history"].detail
    assert not by_name["binance.ratio_top_position"].ok
    assert by_name["binance.ratio_all_account"].ok


async def _ws_result(steps: list[Step], timeout_s: float = 2.0) -> tuple[bool, str]:
    clock = ManualClock(NOW_MS)
    stream = build_big_stream("bybit", _wiring(FakeServer({})), default_rules().panorama.big)
    check = ws_check(
        stream,
        "BTC",
        connect=FakeConnect(clock, [FakeConn(clock, steps)]),
        config=FAST,
        clock=clock,
        timeout_s=timeout_s,
    )
    (result,) = await run_checks([check], clock)
    assert result.name == "bybit.big_trades_ws"
    return result.ok, result.detail


async def test_ws_check() -> None:
    ok, detail = await _ws_result(list(recorded_ws("bybit")))
    assert ok
    assert "首笔成交" in detail
    assert await _ws_result([Drop("reset")]) == (False, "连接已断开: reset")
    denied = Msg('{"success":false,"op":"subscribe","ret_msg":"no"}')
    assert await _ws_result([denied]) == (False, "订阅被拒: no")
    assert await _ws_result([], timeout_s=0.02) == (False, "TimeoutError")


async def test_public_smoke_reports_every_venue_when_offline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """全部连不上时：每项一行失败，不抛异常。"""
    clock = ManualClock(NOW_MS)
    refuse = httpx.MockTransport(lambda _r: httpx.Response(503))

    def offline(settings: Any, _clock: Any) -> Wiring:
        connect = FakeConnect(clock, [OSError("offline")] * 10)
        client = httpx.AsyncClient(transport=refuse)
        return Wiring(settings, clock, client=client, connect=connect, sleep=no_sleep)

    monkeypatch.setattr(cex, "Wiring", offline)
    settings = make_settings(**NO_WAIT, cex_venues=("binance",))
    results = await cex.smoke(settings, default_rules().cex, clock)
    assert [r.name for r in results][-1] == "binance.big_trades_ws"
    assert len(results) == 5
    assert not any(r.ok for r in results)
