"""解析函数对残缺 / 异常数据的容错：坏行跳过，不抛异常、不产出 NaN。"""

from __future__ import annotations

import pytest

from squeeze.collectors import binance_parse as bp
from squeeze.collectors import okx_parse as op
from squeeze.collectors.errors import ResponseFormatError
from squeeze.collectors.health import HealthTracker
from squeeze.domain import OiPoint

BN_FILTER = bp.PerpFilter("USDT", ("PERPETUAL",), ("COIN",), ("1000",))
OKX_FILTER = op.SwapFilter("USDT", ("1",), ("1000",))
GOOD_SYMBOL = {
    "symbol": "AUSDT",
    "baseAsset": "A",
    "status": "TRADING",
    "quoteAsset": "USDT",
    "contractType": "PERPETUAL",
    "underlyingType": "COIN",
}
GOOD_SWAP = {
    "instId": "A-USDT-SWAP",
    "instFamily": "A-USDT",
    "state": "live",
    "settleCcy": "USDT",
    "ctType": "linear",
    "instCategory": "1",
    "ctVal": "10",
    "ctMult": "2",
}


def test_binance_symbols_skip_junk_and_reject_wrong_shape() -> None:
    info = {"symbols": [GOOD_SYMBOL, "junk", {**GOOD_SYMBOL, "symbol": None}]}
    assert bp.parse_perp_symbols(info, BN_FILTER) == {"AUSDT": "A"}
    with pytest.raises(ResponseFormatError):
        bp.parse_perp_symbols(["not", "a", "dict"], BN_FILTER)


def test_binance_market_rows_skip_invalid_prices() -> None:
    tickers = [
        {"symbol": "AUSDT", "lastPrice": "0", "priceChangePercent": "1", "quoteVolume": "5"},
        {"symbol": "BUSDT", "lastPrice": "2", "priceChangePercent": "", "quoteVolume": "5"},
        {"symbol": "CUSDT", "lastPrice": "2", "priceChangePercent": "1", "quoteVolume": "5"},
    ]
    premium = [{"symbol": "CUSDT", "markPrice": "0", "indexPrice": "x", "lastFundingRate": ""}]
    rows = bp.build_market_rows({"AUSDT": "A", "BUSDT": "B", "CUSDT": "C"}, tickers, premium)
    assert [r.inst_id for r in rows] == ["CUSDT"]
    assert (rows[0].funding_pct, rows[0].mark_price, rows[0].index_price) == (None, None, None)
    assert bp.parse_mark_prices(premium) == {}


def test_binance_series_skip_junk_rows() -> None:
    assert bp.parse_oi_hist(
        ["junk", {"timestamp": 1}, {"timestamp": 2, "sumOpenInterestValue": "5"}]
    ) == (OiPoint(2, 5.0),)
    assert (
        bp.latest_ratio(["junk", {"timestamp": 1, "longShortRatio": ""}], "longShortRatio", "x")
        is None
    )
    rows = [
        "junk",
        [1, "1", "1", "1"],
        [0, "1", "2", "0.5", "x", "9", 899_999, "9"],
        [900_000, "1", "2", "0.5", "1.5", "9", None, "9"],
        [1_800_000, "1", "2", "0.5", "1.5", "9", 2_699_999, ""],
    ]
    klines = bp.parse_klines(rows, now_ms=10_000_000)
    assert [(k.open_ms, k.vol_usd) for k in klines] == [(1_800_000, None)]
    assert bp.last_open_ms([]) is None
    assert bp.parse_funding_intervals([{"symbol": "A", "fundingIntervalHours": 0}, "junk"]) == {}
    assert bp.parse_spot_bases(
        {"symbols": ["junk", {"baseAsset": "A", "status": "BREAK"}]}, "USDT", ()
    ) == (frozenset())


def test_okx_swaps_and_volume_fallback_use_contract_size() -> None:
    swaps = op.parse_swaps(
        [GOOD_SWAP, "junk", {**GOOD_SWAP, "instId": "B-USD-SWAP", "ctType": "inverse"}], OKX_FILTER
    )
    assert set(swaps) == {"A-USDT-SWAP"}
    assert swaps["A-USDT-SWAP"].contract_size == 20.0
    tickers = [
        {"instId": "A-USDT-SWAP", "last": "3", "open24h": "2", "volCcy24h": "", "vol24h": "5"}
    ]
    rows = op.build_market_rows(swaps, tickers, {}, {}, {})
    # 没有 volCcy24h 时：张数 5 × 面值 20 × 最新价 3。
    assert rows[0].vol_24h_usd == pytest.approx(300.0)
    assert rows[0].chg_24h_pct == pytest.approx(50.0)


@pytest.mark.parametrize(
    "ticker",
    [
        {"instId": "A-USDT-SWAP", "last": "", "open24h": "2", "volCcy24h": "1"},
        {"instId": "A-USDT-SWAP", "last": "3", "open24h": "0", "volCcy24h": "1"},
        {"instId": "A-USDT-SWAP", "last": "3", "open24h": "2", "volCcy24h": "", "vol24h": ""},
        {"instId": "OTHER", "last": "3", "open24h": "2", "volCcy24h": "1"},
    ],
)
def test_okx_market_rows_skip_invalid(ticker: dict[str, str]) -> None:
    swaps = op.parse_swaps([GOOD_SWAP], OKX_FILTER)
    assert op.build_market_rows(swaps, [ticker], {}, {}, {}) == []


def test_okx_swap_without_contract_size_or_family() -> None:
    bare = {**GOOD_SWAP, "instFamily": "", "ctVal": "", "ctMult": ""}
    meta = op.parse_swaps([bare], OKX_FILTER)["A-USDT-SWAP"]
    assert (meta.sym, meta.index_id, meta.contract_size) == ("A", "A-USDT", None)


def test_okx_series_skip_junk_rows() -> None:
    assert op.parse_oi_hist([["2", "1", "1", "9"], ["x", "1", "1", "9"], ["1"]]) == (
        OiPoint(2, 9.0),
    )
    assert op.latest_ratio([["1", ""], ["x", "2"], "junk"]) is None
    assert (
        op.latest_taker_ratio([["0", "0", "5"], ["0", "", "5"]], now_ms=10**9, period_ms=1) is None
    )
    assert op.parse_candles([["0", "1", "2", "0.5", "x", "1", "1", "1", "1"]]) == ()
    assert op.oldest_ts(["junk"]) is None
    assert op.parse_spot_bases(
        ["junk", {"baseCcy": "A", "quoteCcy": "USDT", "state": "suspend"}], "USDT", ()
    ) == (frozenset())


def test_health_tracker_rejects_bad_threshold() -> None:
    with pytest.raises(ValueError, match="fail_threshold"):
        HealthTracker("x", fail_threshold=0)
