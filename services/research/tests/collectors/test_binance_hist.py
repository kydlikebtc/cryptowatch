"""币安：三个市场的 K 线、基差、费率与 QQQ；响应录自真实公开接口（2024-03-01 起一小段）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
import respx

from quant.series import DAY_MS, HOUR_MS
from research.collectors._http import HistoryHttp
from research.collectors.base import BarSeries, PointSeries
from research.collectors.binance_hist import BinanceHistory
from research.errors import BackfillError

Serve = Callable[..., respx.Route]
Sent = Callable[..., dict[str, Any]]
Recorded = Callable[[str], Any]
MakeHttp = Callable[..., HistoryHttp]

H = HOUR_MS
Q = H // 4
T = 1_709_251_200_000
FAPI = "https://fapi.binance.com/fapi/v1"
SPOT = "https://api.binance.com/api/v3/klines"
PERP_15M = BarSeries("binance", "perp", "15m")
BASIS = PointSeries("basis_pct:binance")
FUNDING = PointSeries("funding_8h_pct:binance")


@pytest.fixture
def source(make_http: MakeHttp) -> BinanceHistory:
    return BinanceHistory(make_http("binance", ["fapi", "spot", "funding"]))


async def test_perp_bars_carry_taker_volume(
    source: BinanceHistory, serve: Serve, sent: Sent, recorded: Recorded
) -> None:
    route = serve(f"{FAPI}/klines", recorded("binance_hist/perp_15m.json"))
    page = await source.fetch("BTC", PERP_15M, T, T + H + 7 * 60_000)
    assert sent(route) == {
        "symbol": "BTCUSDT", "interval": "15m", "startTime": str(T), "endTime": str(T + H - 1),
        "limit": "1000",
    }  # fmt: skip
    assert [b.open_ms for b in page.bars] == [T, T + Q, T + 2 * Q, T + 3 * Q]
    first = page.bars[0]
    assert (first.open, first.high, first.low, first.close) == (61203.3, 61413.7, 61199.4, 61288.5)
    assert (first.vol_base, first.buy_base) == (2077.143, 1058.976)
    assert first.sell_base == pytest.approx(2077.143 - 1058.976)
    assert page.next_ms is None


async def test_spot_uses_its_own_host(
    source: BinanceHistory, serve: Serve, recorded: Recorded
) -> None:
    serve(SPOT, recorded("binance_hist/spot_1h.json"))
    page = await source.fetch("BTC", BarSeries("binance", "spot", "1h"), T, T + 3 * H)
    assert [b.close for b in page.bars] == [61501.11, 61214.35, 60980.0]


async def test_mark_price_has_no_taker_volume(
    source: BinanceHistory, serve: Serve, recorded: Recorded
) -> None:
    serve(f"{FAPI}/markPriceKlines", recorded("binance_hist/mark_15m.json"))
    page = await source.fetch("BTC", BarSeries("binance", "mark", "15m"), T, T + H)
    assert len(page.bars) == 4
    assert {b.buy_base for b in page.bars} == {None}


async def test_unclosed_bar_is_never_requested_nor_returned(
    source: BinanceHistory, serve: Serve, sent: Sent, recorded: Recorded
) -> None:
    route = serve(f"{FAPI}/klines", recorded("binance_hist/perp_15m.json"))
    page = await source.fetch("BTC", PERP_15M, T, T + 4 * Q - 1)
    assert sent(route)["endTime"] == str(T + 3 * Q - 1)
    assert [b.close_ms for b in page.bars][-1] == T + 3 * Q
    for series in (PERP_15M, BASIS, PointSeries("qqq_px:binance")):
        empty = await source.fetch("BTC", series, T, T + Q - 1)
        assert (empty.bars, empty.points, empty.next_ms) == ((), (), None)
    assert route.call_count == 1, "没有已收盘的条就不必请求"


async def test_basis_needs_both_legs_of_the_same_bar(
    source: BinanceHistory, serve: Serve, recorded: Recorded
) -> None:
    spot = recorded("binance_hist/spot_15m.json")
    mark = recorded("binance_hist/mark_15m.json")
    serve(f"{FAPI}/markPriceKlines", mark)
    serve(SPOT, [row for row in spot if row[0] != T + Q])
    page = await source.fetch("BTC", BASIS, T, T + H)
    assert [p.ts_ms for p in page.points] == [T, T + 2 * Q, T + 3 * Q]
    assert page.points[0].avail_ms == T + Q, "收盘才可得"
    expected = (float(mark[0][4]) / float(spot[0][4]) - 1) * 100
    assert page.points[0].value == pytest.approx(expected)


async def test_funding_is_eight_hour_percent_with_lookback(
    source: BinanceHistory, serve: Serve, sent: Sent, recorded: Recorded
) -> None:
    route = serve(f"{FAPI}/fundingRate", recorded("binance_hist/funding.json"))
    page = await source.fetch("BTC", FUNDING, T, T + 2 * DAY_MS)
    assert sent(route)["startTime"] == str(T - DAY_MS)
    assert [p.ts_ms for p in page.points] == [T + i * 8 * H for i in range(6)]
    assert page.points[0].value == pytest.approx(0.053322)
    assert page.next_ms is None


async def test_special_funding_is_not_counted(
    source: BinanceHistory, serve: Serve, recorded: Recorded
) -> None:
    rows = recorded("binance_hist/funding.json")
    special = {**rows[4], "fundingTime": T + 9 * H, "rateType": "Special"}
    serve(f"{FAPI}/fundingRate", [*rows, special])
    page = await source.fetch("BTC", FUNDING, T, T + 2 * DAY_MS)
    assert len(page.points) == 6
    assert T + 9 * H not in {p.ts_ms for p in page.points}


async def test_full_funding_page_continues_after_the_last_record(
    make_http: MakeHttp, serve: Serve, recorded: Recorded
) -> None:
    rows = recorded("binance_hist/funding.json")
    source = BinanceHistory(make_http("binance", ["funding"]), page_rows=6)
    serve(f"{FAPI}/fundingRate", rows[:6], rows[3:])
    first = await source.fetch("BTC", FUNDING, T, T + 2 * DAY_MS)
    assert [p.ts_ms for p in first.points] == [T, T + 8 * H, T + 16 * H]
    assert first.next_ms == T + 16 * H + 1
    second = await source.fetch("BTC", FUNDING, first.next_ms, T + 2 * DAY_MS)
    assert [p.ts_ms for p in second.points] == [T + 24 * H, T + 32 * H, T + 40 * H]


async def test_qqq_points_are_known_at_close(
    source: BinanceHistory, serve: Serve, sent: Sent, recorded: Recorded
) -> None:
    rows = recorded("binance_hist/qqq_1h.json")
    route = serve(f"{FAPI}/klines", rows)
    start = rows[0][0]
    page = await source.fetch("BTC", PointSeries("qqq_px:binance"), start, start + 4 * H)
    assert sent(route)["symbol"] == "QQQUSDT"
    first = page.points[0]
    assert (first.ts_ms, first.avail_ms, first.value) == (start, start + H, 677.24)


async def test_malformed_response_is_an_error_not_an_empty_page(
    source: BinanceHistory, serve: Serve
) -> None:
    serve(f"{FAPI}/klines", {"code": -1121, "msg": "Invalid symbol."}, [[T, "1"]])
    for _ in range(2):
        with pytest.raises(BackfillError):
            await source.fetch("BTC", PERP_15M, T, T + H)


async def test_unknown_series_is_rejected(source: BinanceHistory) -> None:
    with pytest.raises(ValueError, match="没有这条序列"):
        await source.fetch("BTC", PointSeries("dvol"), T, T + H)
