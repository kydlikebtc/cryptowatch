"""公共解析工具、分页窗口、订单簿截取、参数校验。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from market.collectors.cex.common_rest import (
    MINUTE_MS,
    as_list,
    as_mapping,
    build_bar_1m,
    build_book,
    closed_end_ms,
    finalize_bars,
    first_item,
    minute_windows,
    need_float,
    need_int,
    need_positive,
    to_float,
    to_int,
)
from market.collectors.cex.options_rest import DEFAULT_REST_OPTIONS, CexRestOptions
from market.domain import Bar1m, MarketKind, Venue
from netkit import ResponseFormatError

T0 = 1_797_658_260_000


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("1.5", 1.5), (2, 2.0), (0.25, 0.25), ("", None), ("abc", None), (None, None), (True, None),
     ("nan", None), ("inf", None), ([1], None)],
)  # fmt: skip
def test_to_float(raw: object, expected: float | None) -> None:
    assert to_float(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(5, 5), ("17", 17), ("-3", -3), (" 8 ", 8), ("1.5", None), (1.5, None), (False, None),
     (None, None)],
)  # fmt: skip
def test_to_int(raw: object, expected: int | None) -> None:
    assert to_int(raw) == expected


def test_need_helpers_raise_on_bad_values() -> None:
    assert need_float("3", "x") == 3.0
    assert need_positive("3", "x") == 3.0
    assert need_int("3", "x") == 3
    for call in (
        lambda: need_float("", "价"),
        lambda: need_positive("0", "价"),
        lambda: need_positive("-1", "价"),
        lambda: need_int("1.2", "时刻"),
        lambda: as_list({}, "行"),
        lambda: as_mapping([], "体"),
        lambda: first_item([], "data"),
        lambda: first_item([1], "data"),
    ):
        with pytest.raises(ResponseFormatError):
            call()


def test_closed_end_only_counts_finished_minutes() -> None:
    assert closed_end_ms(T0 + 10 * MINUTE_MS, T0 + 59_999) == T0
    assert closed_end_ms(T0 + 10 * MINUTE_MS, T0 + MINUTE_MS) == T0 + MINUTE_MS
    assert closed_end_ms(T0, T0 + 10 * MINUTE_MS) == T0


def test_closed_end_keeps_a_grace_after_the_minute_boundary() -> None:
    """U-5：本机时钟可能比交易所快；整分钟刚过的 `grace_ms` 内，上一分钟还不算收盘。"""
    end = T0 + 10 * MINUTE_MS
    assert closed_end_ms(end, T0 + MINUTE_MS + 2_999, grace_ms=3_000) == T0
    assert closed_end_ms(end, T0 + MINUTE_MS + 3_000, grace_ms=3_000) == T0 + MINUTE_MS


def test_minute_windows_align_and_cover_range() -> None:
    windows = list(minute_windows(T0 + 1, T0 + 7 * MINUTE_MS, 3))
    assert windows == [
        (T0 + MINUTE_MS, T0 + 4 * MINUTE_MS),
        (T0 + 4 * MINUTE_MS, T0 + 7 * MINUTE_MS),
    ]
    assert list(minute_windows(T0, T0, 3)) == []
    assert list(minute_windows(T0, T0 + MINUTE_MS, 1000)) == [(T0, T0 + MINUTE_MS)]
    with pytest.raises(ValueError, match="page"):
        list(minute_windows(T0, T0 + MINUTE_MS, 0))


def test_build_bar_fills_sell_only_when_buy_given() -> None:
    plain = build_bar_1m("okx", "perp", "BTC", open_ms=str(T0), ohlc=("1", "3", "0.5", "2"),
                         vol_base="10")  # fmt: skip
    assert (plain.open, plain.high, plain.low, plain.close) == (1.0, 3.0, 0.5, 2.0)
    assert plain.buy_base is None
    assert plain.sell_base is None
    assert plain.net_base is None
    flow = build_bar_1m("binance", "spot", "BTC", open_ms=T0, ohlc=(1, 3, 0.5, 2), vol_base="10",
                        buy_base="4")  # fmt: skip
    assert (flow.buy_base, flow.sell_base, flow.net_base) == (4.0, 6.0, -2.0)
    # 主动买入量因精度略大于总量时截到总量，卖出量不为负。
    clipped = build_bar_1m("binance", "spot", "BTC", open_ms=T0, ohlc=(1, 3, 0.5, 2),
                           vol_base="10", buy_base="10.0000001")  # fmt: skip
    assert (clipped.buy_base, clipped.sell_base) == (10.0, 0.0)


@pytest.mark.parametrize(
    ("ohlc", "vol"),
    [
        ((1, 0.4, 0.5, 2), "1"),
        ((1, 3, 0.5, 2), "-1"),
        ((0, 3, 0.5, 2), "1"),
        ((1, 3, 0.5, ""), "1"),
    ],
)
def test_build_bar_rejects_implausible_rows(ohlc: tuple[object, ...], vol: str) -> None:
    with pytest.raises(ResponseFormatError):
        build_bar_1m("bybit", "perp", "BTC", open_ms=T0, ohlc=ohlc, vol_base=vol)


def test_finalize_bars_filters_dedupes_and_sorts() -> None:
    def bar(open_ms: int, close: float) -> Bar1m:
        return build_bar_1m("okx", "perp", "BTC", open_ms=open_ms, ohlc=(1, 3, 0.5, close),
                            vol_base=1)  # fmt: skip

    raw = [bar(T0 + 2 * MINUTE_MS, 2.0), bar(T0, 1.0), bar(T0, 1.5), bar(T0 - MINUTE_MS, 9.0),
           bar(T0 + 3 * MINUTE_MS, 9.0), bar(T0 + 30_000, 9.0)]  # fmt: skip
    kept = finalize_bars(raw, T0, T0 + 3 * MINUTE_MS)
    assert [(b.open_ms, b.close) for b in kept] == [(T0, 1.5), (T0 + 2 * MINUTE_MS, 2.0)]


KEY: tuple[Venue, MarketKind, str] = ("binance", "spot", "BTC")
BIDS = [(99.0, 1.0), (100.0, 2.0), (98.0, 3.0), (97.5, 0.0)]
ASKS = [(102.0, 1.0), (100.2, 2.0), (101.0, 3.0)]


def test_build_book_sorts_trims_and_reports_full_coverage_when_exhausted() -> None:
    book = build_book(KEY, 7, BIDS, ASKS, 1.0, exhausted=(True, True))
    # 中间价 100.1，±1% = [99.099, 101.101]
    assert [(level.price, level.qty_base) for level in book.bids] == [(100.0, 2.0)]
    assert [(level.price, level.qty_base) for level in book.asks] == [(100.2, 2.0), (101.0, 3.0)]
    assert (book.venue, book.market, book.symbol, book.ts_ms) == ("binance", "spot", "BTC", 7)
    assert (book.depth_pct, book.covered_pct) == (1.0, 1.0)


def test_build_book_reports_real_coverage_when_truncated_by_level_cap() -> None:
    book = build_book(KEY, 7, BIDS, ASKS, 3.0, exhausted=(False, False))
    # 买侧最远 98.0（距中间价 2.098%），卖侧最远 102.0（1.898%）：都没到 ±3%，取小的一侧。
    assert book.covered_pct == pytest.approx((102.0 - 100.1) / 100.1 * 100)
    assert len(book.bids) == 3
    assert len(book.asks) == 3
    # 一侧其实已到头（exhausted），只有另一侧被截断。
    half = build_book(KEY, 7, BIDS, ASKS, 3.0, exhausted=(False, True))
    assert half.covered_pct == pytest.approx((100.1 - 98.0) / 100.1 * 100)
    # 最远一档已经越过边界：覆盖完整。
    full = build_book(KEY, 7, BIDS, ASKS, 1.5, exhausted=(False, False))
    assert full.covered_pct == 1.5


def test_build_book_rejects_empty_side_and_bad_depth() -> None:
    with pytest.raises(ResponseFormatError, match="订单簿"):
        build_book(KEY, 7, [(100.0, 0.0)], ASKS, 1.0, exhausted=(True, True))
    with pytest.raises(ValueError, match="depth_pct"):
        build_book(KEY, 7, BIDS, ASKS, 0.0, exhausted=(True, True))


def test_options_defaults_respect_official_page_caps() -> None:
    o = DEFAULT_REST_OPTIONS
    assert o.binance_spot_kline_page <= 1000
    assert o.binance_perp_kline_page <= 1500
    assert o.binance_depth_limit <= 5000
    assert o.bybit_kline_page <= 1000
    assert o.okx_candle_page <= 100
    assert o.coinbase_candle_page <= 300
    assert replace(o, okx_candle_page=50).okx_candle_page == 50


def test_options_reject_non_positive_values() -> None:
    with pytest.raises(ValueError, match="okx_candle_page"):
        CexRestOptions(okx_candle_page=0)
    with pytest.raises(ValueError, match="binance_spot_weight_per_token"):
        CexRestOptions(binance_spot_weight_per_token=0.0)
