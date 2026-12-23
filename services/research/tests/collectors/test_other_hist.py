"""OKX、Coinbase、Deribit、Hyperliquid、稳定币与链上来源；响应录自真实公开接口。"""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest
import respx

from quant.series import DAY_MS, HOUR_MS
from research.collectors._http import HistoryHttp, SourceBlockedError
from research.collectors.base import BarSeries, PointSeries
from research.collectors.bitview_hist import BitviewHistory
from research.collectors.coinbase_hist import CoinbaseHistory
from research.collectors.deribit_hist import DeribitHistory
from research.collectors.hl_hist import FIRST_MS, HyperliquidHistory, weight_budget_per_min
from research.collectors.okx_hist import FUNDING_RETENTION_MS, TRUSTED_FROM_MS, OkxHistory
from research.collectors.stable_hist import StablecoinHistory
from research.errors import BackfillError

Serve = Callable[..., respx.Route]
Sent = Callable[..., dict[str, Any]]
Recorded = Callable[[str], Any]
MakeHttp = Callable[..., HistoryHttp]

H = HOUR_MS
T = 1_709_251_200_000
OKX = "https://www.okx.com/api/v5"
OKX_BARS = BarSeries("okx", "perp", "1h")
OKX_FUNDING = PointSeries("funding_8h_pct:okx")
DVOL_URL = "https://www.deribit.com/api/v2/public/get_volatility_index_data"
HL_FUNDING = PointSeries("funding_8h_pct:hyperliquid")
HL_URL = "https://api.hyperliquid.xyz/info"
STABLE_URL = "https://stablecoins.llama.fi/stablecoincharts/all"
BULK_URL = "https://bitview.space/api/series/bulk"


# --- OKX --------------------------------------------------------------------


@pytest.fixture
def okx(make_http: MakeHttp) -> OkxHistory:
    return OkxHistory(make_http("okx", ["candles", "funding"]))


async def test_okx_bounds_are_exclusive_and_volume_is_in_base(
    okx: OkxHistory, serve: Serve, sent: Sent, recorded: Recorded
) -> None:
    route = serve(f"{OKX}/market/history-candles", recorded("okx_hist/perp_1h.json"))
    page = await okx.fetch("BTC", OKX_BARS, T, T + 3 * H)
    assert sent(route)["after"] == str(T + 3 * H)
    assert sent(route)["before"] == str(T - 1)
    assert [b.open_ms for b in page.bars] == [T, T + H, T + 2 * H]
    assert page.bars[0].vol_base == 4335.09, "base 币数量，不是张数"


async def test_okx_unconfirmed_candle_is_dropped(
    okx: OkxHistory, serve: Serve, recorded: Recorded
) -> None:
    body = copy.deepcopy(recorded("okx_hist/perp_1h.json"))
    body["data"][0][8] = "0"
    serve(f"{OKX}/market/history-candles", body)
    page = await okx.fetch("BTC", OKX_BARS, T, T + 3 * H)
    assert [b.open_ms for b in page.bars] == [T, T + H]


async def test_okx_skips_the_untrusted_first_weeks(
    okx: OkxHistory, serve: Serve, sent: Sent, recorded: Recorded
) -> None:
    route = serve(f"{OKX}/market/history-candles", {"code": "0", "data": []})
    await okx.fetch("BTC", OKX_BARS, TRUSTED_FROM_MS - 9 * DAY_MS, TRUSTED_FROM_MS + H)
    assert sent(route)["before"] == str(TRUSTED_FROM_MS - 1)


async def test_okx_funding_uses_the_realized_rate(
    okx: OkxHistory, serve: Serve, recorded: Recorded
) -> None:
    body = copy.deepcopy(recorded("okx_hist/funding.json"))
    for row in body["data"]:
        row["fundingRate"] = "9"
    serve(f"{OKX}/public/funding-rate-history", body)
    start = 1_797_811_200_000
    page = await okx.fetch("BTC", OKX_FUNDING, start, start + 2 * DAY_MS)
    assert [p.ts_ms for p in page.points] == [start + i * 8 * H for i in range(6)]
    assert page.points[-1].value == pytest.approx(0.00646769480443)


async def test_okx_funding_skips_what_the_exchange_no_longer_keeps(
    okx: OkxHistory, api: respx.MockRouter
) -> None:
    page = await okx.fetch("BTC", OKX_FUNDING, T, T + 999 * DAY_MS)
    assert page.points == ()
    assert page.next_ms == T + 999 * DAY_MS - FUNDING_RETENTION_MS
    assert not api.calls


async def test_okx_business_codes(
    okx: OkxHistory, serve: Serve, sleeps: list[float], recorded: Recorded
) -> None:
    route = serve(
        f"{OKX}/market/history-candles",
        {"code": "50013", "msg": "Systems are busy", "data": []},
        recorded("okx_hist/perp_1h.json"),
        {"code": "51001", "msg": "Instrument ID does not exist", "data": []},
        {"code": "50011", "msg": "Too Many Requests", "data": []},
    )
    assert len((await okx.fetch("BTC", OKX_BARS, T, T + 3 * H)).bars) == 3
    assert sleeps == [1.0]
    with pytest.raises(BackfillError, match="51001"):
        await okx.fetch("BTC", OKX_BARS, T, T + 3 * H)
    for _ in range(2):
        with pytest.raises(SourceBlockedError):
            await okx.fetch("BTC", OKX_BARS, T, T + 3 * H)
    assert route.call_count == 4


# --- Coinbase ---------------------------------------------------------------


async def test_coinbase_columns_are_low_high_open_close(
    make_http: MakeHttp, serve: Serve, sent: Sent, recorded: Recorded
) -> None:
    source = CoinbaseHistory(make_http("coinbase", ["public"]))
    url = "https://api.exchange.coinbase.com/products/BTC-USD/candles"
    route = serve(url, *[recorded("coinbase_hist/spot_15m.json")] * 2)
    series = BarSeries("coinbase", "spot", "15m")
    page = await source.fetch("BTC", series, T, T + H)
    assert sent(route) == {
        "granularity": "900", "start": str(T // 1000), "end": str((T + H * 3 // 4) // 1000),
    }  # fmt: skip
    first = page.bars[0]
    assert (first.open, first.high, first.low, first.close) == (
        61179.03, 61380.42, 61162.83, 61260.77,
    )  # fmt: skip
    assert first.buy_base is None
    long = await source.fetch("BTC", series, T, T + 999 * H)
    assert long.next_ms == T + 75 * H, "一页最多 300 根"
    assert (await source.fetch("BTC", series, T, T)).next_ms is None


# --- Deribit ----------------------------------------------------------------


async def test_dvol_close_is_known_only_at_the_end_of_the_hour(
    make_http: MakeHttp, serve: Serve, sent: Sent, recorded: Recorded
) -> None:
    source = DeribitHistory(make_http("deribit", ["public"]))
    body = recorded("deribit_hist/dvol_1h.json")
    route = serve(DVOL_URL, body)
    page = await source.fetch("BTC", PointSeries("dvol"), T, T + 5 * H)
    assert sent(route)["start_timestamp"] == str(T - H)
    candle = body["result"]["data"][0]
    assert (page.points[0].ts_ms, page.points[0].value) == (candle[0] + H, candle[4])
    assert page.points[0].avail_ms == T
    assert len(page.points) == 5


async def test_dvol_truncated_page_and_errors_are_reported(
    make_http: MakeHttp, serve: Serve, recorded: Recorded
) -> None:
    source = DeribitHistory(make_http("deribit", ["public"]))
    truncated = copy.deepcopy(recorded("deribit_hist/dvol_1h.json"))
    truncated["result"]["continuation"] = T
    invalid = {"jsonrpc": "2.0", "error": {"code": -32602, "message": "Invalid params"}}
    limited = {"jsonrpc": "2.0", "error": {"code": 10028, "message": "too_many_requests"}}
    serve(DVOL_URL, truncated, invalid, limited)
    dvol = PointSeries("dvol")
    with pytest.raises(BackfillError, match="单页上限"):
        await source.fetch("BTC", dvol, T, T + 5 * H)
    with pytest.raises(BackfillError, match="-32602"):
        await source.fetch("BTC", dvol, T, T + 5 * H)
    with pytest.raises(SourceBlockedError):
        await source.fetch("BTC", dvol, T, T + 5 * H)


# --- Hyperliquid ------------------------------------------------------------


async def test_hl_rate_scaling_follows_the_switch_to_hourly_settlement(
    make_http: MakeHttp, serve: Serve, sent: Sent, recorded: Recorded
) -> None:
    source = HyperliquidHistory(make_http("hl", ["info"], post_json=True))
    body = recorded("hl_hist/funding_switch.json")
    route = serve(HL_URL, body, method="POST")
    start = 1_686_009_600_000  # 2023-06-06 00:00 UTC
    page = await source.fetch("BTC", HL_FUNDING, start, start + 3 * DAY_MS)
    assert sent(route) == {
        "type": "fundingHistory", "coin": "BTC", "startTime": start - DAY_MS,
        "endTime": start + 3 * DAY_MS - 1,
    }  # fmt: skip
    points = {p.ts_ms: p.value for p in page.points}
    raw = {row["time"] // 60_000 * 60_000: float(row["fundingRate"]) for row in body}
    eight_hourly, hourly = 1_686_038_400_000, 1_686_265_200_000
    assert points[eight_hourly] == pytest.approx(raw[eight_hourly] * 100)
    assert points[hourly] == pytest.approx(raw[hourly] * 100 * 8)


async def test_hl_full_page_continues_and_early_ranges_cost_nothing(
    make_http: MakeHttp, serve: Serve, recorded: Recorded
) -> None:
    source = HyperliquidHistory(make_http("hl", ["info"], post_json=True), page_rows=20)
    rows = recorded("hl_hist/funding_switch.json")
    route = serve(HL_URL, rows[:20], method="POST")
    start = 1_686_009_600_000
    page = await source.fetch("BTC", HL_FUNDING, start, start + 3 * DAY_MS)
    assert page.next_ms == rows[19]["time"] + 1
    before = await source.fetch("BTC", HL_FUNDING, 0, FIRST_MS)
    assert (before.points, before.next_ms) == ((), None)
    assert route.call_count == 1


@pytest.mark.parametrize(("share", "expected"), [(0.2, 100), (1.0, 100), (0.05, 60)])
def test_hl_weight_budget_never_exceeds_the_fixed_cap(share: float, expected: object) -> None:
    assert weight_budget_per_min(share) == pytest.approx(expected)


# --- 稳定币与链上 -----------------------------------------------------------


async def test_stable_cap_sums_every_peg(
    make_http: MakeHttp, serve: Serve, recorded: Recorded
) -> None:
    source = StablecoinHistory(make_http("stable", ["public"]))
    body = recorded("stable_hist/charts_all.json")
    serve(STABLE_URL, body)
    page = await source.fetch("BTC", PointSeries("stable_cap_usd"), T, T + 5 * DAY_MS)
    row = next(item for item in body if item["date"] == str(T // 1000))
    assert page.points[0].value == pytest.approx(sum(row["totalCirculatingUSD"].values()))
    assert page.points[0].avail_ms == T + DAY_MS + 6 * H
    assert [p.ts_ms for p in page.points] == [T + i * DAY_MS for i in range(4)]


async def test_stable_day_without_value_is_skipped(
    make_http: MakeHttp, serve: Serve, recorded: Recorded
) -> None:
    source = StablecoinHistory(make_http("stable", ["public"]))
    body = [
        {**row, "totalCirculatingUSD": {}} if row["date"] == str(T // 1000) else row
        for row in recorded("stable_hist/charts_all.json")
    ]
    serve(STABLE_URL, body)
    page = await source.fetch("BTC", PointSeries("stable_cap_usd"), T, T + 5 * DAY_MS)
    assert T not in {p.ts_ms for p in page.points}


async def test_onchain_partial_day_is_withheld(
    make_http: MakeHttp, serve: Serve, sent: Sent, recorded: Recorded
) -> None:
    source = BitviewHistory(make_http("bitview", ["public"]))
    body = recorded("bitview_hist/nrpl.json")
    route = serve(BULK_URL, body)
    page = await source.fetch("BTC", PointSeries("onchain.nrpl_usd"), T, T + 6 * DAY_MS)
    assert sent(route) == {
        "series": "net_realized_pnl", "index": "day1", "start": "2024-03-01", "end": "2024-03-07",
    }  # fmt: skip
    assert len(body[0]["data"]) == 6
    assert [p.ts_ms for p in page.points] == [T + i * DAY_MS for i in range(5)]
    assert page.points[0].avail_ms == T + DAY_MS + 3 * H
    assert page.points[0].value == body[0]["data"][0]


@pytest.mark.parametrize("change", [{"start": 5537}, {"type": "Bitcoin"}])
async def test_onchain_mismatched_index_or_unit_is_an_error(
    make_http: MakeHttp, serve: Serve, recorded: Recorded, change: dict[str, object]
) -> None:
    source = BitviewHistory(make_http("bitview", ["public"]))
    serve(BULK_URL, [{**recorded("bitview_hist/cdd.json")[0], **change}])
    with pytest.raises(BackfillError, match=r"onchain\.cdd"):
        await source.fetch("BTC", PointSeries("onchain.cdd"), T, T + 6 * DAY_MS)


async def test_onchain_nulls_stay_missing_and_other_symbols_have_no_series(
    make_http: MakeHttp, serve: Serve, recorded: Recorded
) -> None:
    source = BitviewHistory(make_http("bitview", ["public"]))
    body = copy.deepcopy(recorded("bitview_hist/cdd.json"))
    body[0]["data"][1] = None
    serve(BULK_URL, body)
    page = await source.fetch("BTC", PointSeries("onchain.cdd"), T, T + 6 * DAY_MS)
    assert T + DAY_MS not in {p.ts_ms for p in page.points}
    assert (await source.fetch("BTC", PointSeries("onchain.cdd"), T, T)).next_ms is None
    assert source.series("ETH") == ()


@pytest.mark.parametrize(
    ("cls", "groups"),
    [
        (OkxHistory, ["candles", "funding"]),
        (CoinbaseHistory, ["public"]),
        (DeribitHistory, ["public"]),
        (HyperliquidHistory, ["info"]),
        (StablecoinHistory, ["public"]),
        (BitviewHistory, ["public"]),
    ],
)
async def test_unknown_series_is_rejected(make_http: MakeHttp, cls: Any, groups: list[str]) -> None:
    source = cls(make_http("x", groups))
    with pytest.raises(ValueError, match="没有这条序列"):
        await source.fetch("BTC", PointSeries("oi_base:binance"), T, T + H)
    await source.aclose()
