"""Bybit：单边持仓量、多空比、费率、K 线与 QQQ；响应录自真实公开接口。"""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest
import respx

from quant.series import DAY_MS, HOUR_MS
from research.collectors._http import HistoryHttp, SourceBlockedError
from research.collectors.base import BarSeries, PointSeries
from research.collectors.bybit_hist import BybitHistory
from research.errors import BackfillError

Serve = Callable[..., respx.Route]
Sent = Callable[..., dict[str, Any]]
Recorded = Callable[[str], Any]
MakeHttp = Callable[..., HistoryHttp]

H = HOUR_MS
T = 1_709_251_200_000
API = "https://api.bybit.com/v5/market"
OI = PointSeries("oi_base:bybit")
BARS = BarSeries("bybit", "perp", "1h")


@pytest.fixture
def source(make_http: MakeHttp) -> BybitHistory:
    return BybitHistory(make_http("bybit", ["public"]))


async def test_open_interest_is_single_sided(
    source: BybitHistory, serve: Serve, sent: Sent, recorded: Recorded
) -> None:
    body = recorded("bybit_hist/oi_1h.json")
    route = serve(f"{API}/open-interest", body)
    page = await source.fetch("BTC", OI, T, T + 5 * H)
    assert sent(route) == {
        "category": "linear", "symbol": "BTCUSDT", "intervalTime": "1h", "startTime": str(T),
        "endTime": str(T + 5 * H - 1), "limit": "200",
    }  # fmt: skip
    assert [p.ts_ms for p in page.points] == [T + i * H for i in range(5)]
    assert all(p.avail_ms == p.ts_ms for p in page.points)
    assert page.points[0].value == 26912.883
    both_sides = float(body["result"]["list"][-1]["openInterest"])
    assert page.points[0].value == pytest.approx(both_sides / 2, abs=1e-3)


async def test_missing_single_side_falls_back_to_half_of_both_sides(
    source: BybitHistory, serve: Serve, recorded: Recorded
) -> None:
    body = copy.deepcopy(recorded("bybit_hist/oi_1h.json"))
    body["result"]["list"][-1].pop("singleOpenInterest")
    serve(f"{API}/open-interest", body)
    page = await source.fetch("BTC", OI, T, T + 5 * H)
    assert page.points[0].value == pytest.approx(26912.883)


async def test_zero_open_interest_is_missing_not_zero(
    source: BybitHistory, serve: Serve, recorded: Recorded
) -> None:
    body = copy.deepcopy(recorded("bybit_hist/oi_1h.json"))
    body["result"]["list"][-1]["singleOpenInterest"] = "0"
    serve(f"{API}/open-interest", body)
    page = await source.fetch("BTC", OI, T, T + 5 * H)
    assert [p.ts_ms for p in page.points] == [T + i * H for i in range(1, 5)]


async def test_open_interest_pages_are_two_hundred_hours(
    source: BybitHistory, serve: Serve, sent: Sent, recorded: Recorded
) -> None:
    route = serve(f"{API}/open-interest", recorded("bybit_hist/oi_1h.json"))
    page = await source.fetch("BTC", OI, T, T + 1000 * H)
    assert page.next_ms == T + 200 * H
    assert sent(route)["endTime"] == str(T + 200 * H - 1)


async def test_account_ratio_is_long_over_short(
    source: BybitHistory, serve: Serve, recorded: Recorded
) -> None:
    serve(f"{API}/account-ratio", recorded("bybit_hist/ratio_1h.json"))
    page = await source.fetch("BTC", PointSeries("ls.acct:bybit"), T, T + 5 * H)
    assert page.points[0].value == pytest.approx(0.6323 / 0.3677)
    assert len(page.points) == 5


async def test_ratio_with_no_shorts_is_dropped(
    source: BybitHistory, serve: Serve, recorded: Recorded
) -> None:
    body = copy.deepcopy(recorded("bybit_hist/ratio_1h.json"))
    body["result"]["list"][-1].update(buyRatio="1", sellRatio="0")
    serve(f"{API}/account-ratio", body)
    page = await source.fetch("BTC", PointSeries("ls.acct:bybit"), T, T + 5 * H)
    assert len(page.points) == 4


async def test_funding_window_leaves_room_for_hourly_settlement(
    source: BybitHistory, serve: Serve, sent: Sent, recorded: Recorded
) -> None:
    route = serve(f"{API}/funding/history", *[recorded("bybit_hist/funding.json")] * 2)
    series = PointSeries("funding_8h_pct:bybit")
    page = await source.fetch("BTC", series, T, T + 2 * DAY_MS)
    assert [p.ts_ms for p in page.points] == [T + i * 8 * H for i in range(6)]
    assert page.points[0].value == pytest.approx(0.03927)
    long = await source.fetch("BTC", series, T, T + 90 * DAY_MS)
    assert int(sent(route)["endTime"]) - int(sent(route)["startTime"]) == 200 * H - 1
    assert long.next_ms == T - DAY_MS + 200 * H


async def test_bars_come_back_ascending_without_taker_volume(
    source: BybitHistory, serve: Serve, recorded: Recorded
) -> None:
    serve(f"{API}/kline", recorded("bybit_hist/perp_1h.json"))
    page = await source.fetch("BTC", BARS, T, T + 3 * H)
    assert [b.close for b in page.bars] == [61565.1, 61265.4, 61038.4]
    assert page.bars[0].vol_base == 5170.855
    assert page.bars[0].buy_base is None


async def test_qqq_uses_the_same_klines(
    source: BybitHistory, serve: Serve, sent: Sent, recorded: Recorded
) -> None:
    route = serve(f"{API}/kline", recorded("bybit_hist/qqq_1h.json"))
    start = 1_797_865_200_000
    page = await source.fetch("BTC", PointSeries("qqq_px:bybit"), start, start + 4 * H)
    assert sent(route)["symbol"] == "QQQUSDT"
    assert (page.points[0].avail_ms, page.points[0].value) == (start + H, 676.93)


async def test_business_codes(
    source: BybitHistory, serve: Serve, sleeps: list[float], recorded: Recorded
) -> None:
    busy = {"retCode": 10016, "retMsg": "svc error", "result": {}}
    bad = {"retCode": 10001, "retMsg": "params error", "result": {}}
    limited = {"retCode": 10006, "retMsg": "Too many visits", "result": {}}
    route = serve(f"{API}/kline", busy, recorded("bybit_hist/perp_1h.json"), bad, limited)
    assert len((await source.fetch("BTC", BARS, T, T + 3 * H)).bars) == 3
    assert sleeps == [1.0]
    with pytest.raises(BackfillError, match="10001"):
        await source.fetch("BTC", BARS, T, T + 3 * H)
    for _ in range(2):
        with pytest.raises(SourceBlockedError):
            await source.fetch("BTC", BARS, T, T + 3 * H)
    assert route.call_count == 4


async def test_empty_range_sends_nothing(source: BybitHistory) -> None:
    for series in (BARS, OI, PointSeries("ls.acct:bybit")):
        assert (await source.fetch("BTC", series, T, T)).next_ms is None


async def test_unknown_series_is_rejected(source: BybitHistory) -> None:
    with pytest.raises(ValueError, match="没有这条序列"):
        await source.fetch("BTC", PointSeries("dvol"), T, T + H)
