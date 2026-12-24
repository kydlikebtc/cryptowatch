"""现货主动净买卖：24h 净量与速率、7/30 日基线、$500 集中区、挂单墙与持续性。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace

import pytest

from contract import SPOT_VENUES, SpotRow, SpotVenue, Wall, Zone
from market.calc.spot import spot_rows
from market.calc.types import SpotInputs
from market.domain import Bar1m, BookLevel, BookSnap, FlowHour
from market.rules import MarketRules

NOW = 1_800_000_000_000  # 整点
HOUR_MS = 3_600_000
MIN_MS = 60_000
DAY_H = 24
PRICE = 100_000.0

Flow = tuple[float, float] | None
"""一根 1m 条的 (主动买入, 主动卖出)；None 表示这一分钟没有买卖量（成交桶不完整）。"""


def _bars(
    minutes: int,
    flow: Callable[[int], Flow] = lambda _: (2.0, 1.0),
    close: Callable[[int], float] = lambda _: PRICE,
    *,
    now_ms: int = NOW,
) -> list[Bar1m]:
    """截至 `now_ms` 的最近 `minutes` 根 1m 条；回调的参数是「距现在多少分钟」（1 = 最近一根）。"""
    bars = []
    for ago in range(minutes, 0, -1):
        pair = flow(ago)
        buy, sell = pair if pair is not None else (None, None)
        px = close(ago)
        bars.append(
            Bar1m(
                "binance",
                "spot",
                "BTC",
                now_ms - ago * MIN_MS,
                px,
                px + 5,
                px - 5,
                px,
                10.0,
                buy,
                sell,
            )
        )
    return bars


def _hours(
    count: int, net: Callable[[int], float] = lambda _: 1.0, minutes: int = 60
) -> list[FlowHour]:
    """截至 NOW 的最近 `count` 个整点小时；回调的参数是「距现在多少小时」（1 = 最近一小时）。"""
    return [
        FlowHour(NOW - ago * HOUR_MS, 10.0 + net(ago), 10.0, minutes) for ago in range(count, 0, -1)
    ]


def _inputs(
    venue: SpotVenue = "binance",
    bars: Sequence[Bar1m] = (),
    flow_hours: Sequence[FlowHour] = (),
    book: BookSnap | None = None,
    prev_book: BookSnap | None = None,
) -> SpotInputs:
    return SpotInputs(venue, bars, flow_hours, book, prev_book)


def _row(rows: tuple[SpotRow, ...], venue: str = "binance") -> SpotRow:
    return next(r for r in rows if r.venue == venue)


def _calc(inputs: SpotInputs, rules: MarketRules, price: float | None = PRICE) -> SpotRow:
    return _row(spot_rows([inputs], NOW, price, rules.spot), inputs.venue)


def _null_row(venue: SpotVenue) -> SpotRow:
    return SpotRow(
        venue=venue, net_24h_btc=None, buy_24h_btc=None, sell_24h_btc=None, base_7d_btc=None,
        base_30d_btc=None, rate_1h=None, rate_4h=None, rate_24h=None, zones_24h=(), zones_72h=(),
        walls=(),
    )  # fmt: skip


def test_rows_are_fixed_order_and_null_without_inputs(rules: MarketRules) -> None:
    rows = spot_rows([], NOW, PRICE, rules.spot)
    assert tuple(r.venue for r in rows) == SPOT_VENUES
    assert rows == (_null_row("binance"), _null_row("coinbase"))
    assert spot_rows([_inputs("coinbase")], NOW, None, rules.spot) == rows


def test_duplicate_venue_is_rejected(rules: MarketRules) -> None:
    with pytest.raises(ValueError, match="coinbase"):
        spot_rows([_inputs("coinbase"), _inputs("coinbase")], NOW, PRICE, rules.spot)


def test_net_volume_and_rates_match_hand_calculation(rules: MarketRules) -> None:
    def flow(ago: int) -> Flow:
        if ago <= 60:
            return (5.0, 1.0)  # 最近 1h：每分钟净买 4
        if ago <= 240:
            return (1.0, 2.0)  # 1h–4h 前：每分钟净卖 1
        return (2.0, 1.0)  # 更早：每分钟净买 1

    row = _calc(_inputs(bars=_bars(72 * 60, flow)), rules)
    assert row.buy_24h_btc == pytest.approx(60 * 5 + 180 * 1 + 1200 * 2)
    assert row.sell_24h_btc == pytest.approx(60 * 1 + 180 * 2 + 1200 * 1)
    assert row.net_24h_btc == pytest.approx(240 - 180 + 1200)
    assert row.rate_1h == pytest.approx(240.0)
    assert row.rate_4h == pytest.approx((240 - 180) / 4)
    assert row.rate_24h == pytest.approx(1260 / 24)


def test_bars_outside_the_window_are_ignored(rules: MarketRules) -> None:
    bars = _bars(72 * 60, lambda ago: (2.0, 1.0) if ago <= 1440 else (1000.0, 0.0))
    row = _calc(_inputs(bars=bars), rules)
    assert row.net_24h_btc == pytest.approx(1440.0)


@pytest.mark.parametrize(("with_flow", "has_value"), [(1440, True), (1368, True), (1367, False)])
def test_24h_window_coverage_boundary(rules: MarketRules, with_flow: int, has_value: bool) -> None:
    # 默认 min_window_coverage = 0.95 → 1440 分钟里至少 1368 分钟有买卖量。
    bars = _bars(1440, lambda ago: (2.0, 1.0) if ago <= with_flow else None)
    row = _calc(_inputs(bars=bars), rules)
    if has_value:
        # 没有买卖量的分钟不计入净量：结果只来自有买卖量的那些分钟。
        assert row.net_24h_btc == pytest.approx(with_flow * 1.0)
        assert row.buy_24h_btc == pytest.approx(with_flow * 2.0)
        assert len(row.zones_24h) == 1
    else:
        assert (row.net_24h_btc, row.buy_24h_btc, row.sell_24h_btc, row.rate_24h) == (None,) * 4
        assert row.zones_24h == ()


def test_each_window_is_gated_on_its_own_coverage(rules: MarketRules) -> None:
    # 只有最近 5 小时有买卖量（如 Coinbase 成交流刚接上）：1h / 4h 可用，24h 仍在积累。
    bars = _bars(1440, lambda ago: (3.0, 1.0) if ago <= 300 else None)
    row = _calc(_inputs("coinbase", bars=bars), rules)
    assert row.rate_1h == pytest.approx(120.0)
    assert row.rate_4h == pytest.approx(120.0)
    assert (row.rate_24h, row.net_24h_btc) == (None, None)


@pytest.mark.parametrize(("with_flow", "has_value"), [(57, True), (56, False)])
def test_1h_window_coverage_boundary(rules: MarketRules, with_flow: int, has_value: bool) -> None:
    bars = _bars(60, lambda ago: (2.0, 1.0) if ago <= with_flow else None)
    assert (_calc(_inputs(bars=bars), rules).rate_1h is not None) is has_value


def test_missing_minutes_count_against_coverage(rules: MarketRules) -> None:
    bars = [b for i, b in enumerate(_bars(1440)) if i % 10]  # 每 10 分钟缺一根
    row = _calc(_inputs(bars=bars), rules)
    assert row.net_24h_btc is None


def test_baselines_match_hand_calculation(rules: MarketRules) -> None:
    hours = _hours(31 * DAY_H, lambda ago: 2.0 if ago <= 7 * DAY_H else 1.0)
    row = _calc(_inputs(flow_hours=hours), rules)
    assert row.base_7d_btc == pytest.approx(48.0)
    assert row.base_30d_btc == pytest.approx((168 * 2.0 + 552 * 1.0) / 720 * 24)


def test_baseline_can_be_negative(rules: MarketRules) -> None:
    row = _calc(_inputs(flow_hours=_hours(8 * DAY_H, lambda _: -3.0)), rules)
    assert row.base_7d_btc == pytest.approx(-72.0)
    assert row.base_30d_btc is None  # 只有 8 天历史


@pytest.mark.parametrize(("complete", "has_value"), [(168, True), (160, True), (159, False)])
def test_baseline_coverage_boundary(rules: MarketRules, complete: int, has_value: bool) -> None:
    # 7 日 = 168 小时，覆盖度 0.95 → 至少 160 个完整小时；缺的小时不许按 0 计。
    hours = _hours(complete, lambda _: 2.0)
    row = _calc(_inputs(flow_hours=hours), rules)
    assert row.base_7d_btc == (pytest.approx(48.0) if has_value else None)


@pytest.mark.parametrize(
    ("minutes", "has_value"), [(60, True), (55, True), (54, False), (0, False)]
)
def test_hour_completeness_boundary(rules: MarketRules, minutes: int, has_value: bool) -> None:
    row = _calc(_inputs(flow_hours=_hours(7 * DAY_H, minutes=minutes)), rules)
    assert (row.base_7d_btc is not None) is has_value


def test_incomplete_hours_are_excluded_from_the_baseline(rules: MarketRules) -> None:
    hours = [
        FlowHour(h.open_ms, 500.0, 0.0, 10) if i < 5 else h
        for i, h in enumerate(_hours(7 * DAY_H, lambda _: 2.0))
    ]
    row = _calc(_inputs(flow_hours=hours), rules)
    assert row.base_7d_btc == pytest.approx(48.0)


def test_zones_bucket_by_close_and_rank_by_absolute_net(rules: MarketRules) -> None:
    def close(ago: int) -> float:
        if ago <= 100:
            return 100_500.0  # 恰在桶下沿：归 [100500, 101000)
        if ago <= 300:
            return 100_499.99  # 归 [100000, 100500)
        if ago <= 600:
            return 99_100.0
        return 101_750.0

    def flow(ago: int) -> Flow:
        if ago <= 100:
            return (1.0, 4.0)  # 净卖 3 × 100 = −300
        if ago <= 300:
            return (3.0, 1.0)  # 净买 2 × 200 = +400
        if ago <= 600:
            return (1.0, 1.5)  # 净卖 0.5 × 300 = −150
        return (1.1, 1.0)  # 净买 0.1 × 840 = +84

    row = _calc(_inputs(bars=_bars(1440, flow, close)), rules)
    assert [(z.lo, z.hi, z.side) for z in row.zones_24h] == [
        (100_000.0, 100_500.0, "buy"),
        (100_500.0, 101_000.0, "sell"),
        (99_000.0, 99_500.0, "sell"),
    ]
    assert [z.net_btc for z in row.zones_24h] == pytest.approx([400.0, -300.0, -150.0])
    assert all(isinstance(z, Zone) for z in row.zones_24h)
    assert row.zones_72h == ()  # 只有 24h 的条，72h 窗口覆盖不足


def test_zones_72h_use_the_longer_window(rules: MarketRules) -> None:
    bars = _bars(
        72 * 60,
        lambda ago: (2.0, 1.0) if ago <= 1440 else (1.0, 3.0),
        lambda ago: 100_200.0 if ago <= 1440 else 98_700.0,
    )
    row = _calc(_inputs(bars=bars), rules)
    assert [(z.lo, z.side) for z in row.zones_24h] == [(100_000.0, "buy")]
    assert [(z.lo, z.side) for z in row.zones_72h] == [(98_500.0, "sell"), (100_000.0, "buy")]
    assert row.zones_72h[0].net_btc == pytest.approx(-2.0 * 2880)


def test_zone_ties_are_ordered_by_price(rules: MarketRules) -> None:
    bars = _bars(1440, close=lambda ago: 99_000.0 + 500.0 * (ago % 5))
    zones = _calc(_inputs(bars=bars), rules).zones_24h
    assert [z.lo for z in zones] == [99_000.0, 99_500.0, 100_000.0]


def _book(asks: Sequence[tuple[float, float]], bids: Sequence[tuple[float, float]]) -> BookSnap:
    return BookSnap(
        "binance", "spot", "BTC", NOW,
        tuple(BookLevel(p, q) for p, q in sorted(bids, reverse=True)),
        tuple(BookLevel(p, q) for p, q in sorted(asks)),
        3.0, 3.0,
    )  # fmt: skip


ASKS = [(100_010.0, 1.0), (100_020.0, 2.0), (100_060.0, 5.0), (101_000.0, 4.0),
        (102_999.0, 0.5), (103_000.0, 9.0), (103_001.0, 50.0)]  # fmt: skip
BIDS = [(99_990.0, 2.0), (99_940.0, 6.0), (98_000.0, 1.0), (97_000.0, 7.0), (96_999.0, 100.0)]


def test_walls_aggregate_within_depth_and_rank_per_side(rules: MarketRules) -> None:
    row = _calc(_inputs(book=_book(ASKS, BIDS)), rules)
    assert [(w.side, w.price, w.btc, w.persistence) for w in row.walls] == [
        ("ask", 103_000.0, 9.5, "new"),  # +3% 边界含在内；103001 在范围外
        ("ask", 100_100.0, 5.0, "new"),  # 卖墙标在档上沿：(100050, 100100]
        ("ask", 101_000.0, 4.0, "new"),
        ("bid", 97_000.0, 7.0, "new"),  # −3% 边界含在内；96999 在范围外
        ("bid", 99_900.0, 6.0, "new"),
        ("bid", 99_950.0, 2.0, "new"),
    ]
    assert row.walls[0].usd_m == pytest.approx((102_999.0 * 0.5 + 103_000.0 * 9) / 1e6)
    assert row.walls[1].usd_m == pytest.approx(100_060.0 * 5 / 1e6)


def test_wall_bucket_sums_levels_and_notional(rules: MarketRules) -> None:
    book = _book([(100_010.0, 1.0), (100_020.0, 2.0), (100_049.99, 0.5)], [])
    row = _calc(_inputs(book=book), rules)
    (wall,) = row.walls
    assert isinstance(wall, Wall)
    assert (wall.side, wall.price, wall.persistence) == ("ask", 100_050.0, "new")
    assert wall.btc == pytest.approx(3.5)
    assert wall.usd_m == pytest.approx((100_010.0 + 200_040.0 + 50_024.995) / 1e6)


def test_wall_persistence_compares_with_the_whole_previous_book(rules: MarketRules) -> None:
    """M-7：上一轮同侧同价位存在（不要求也排进 Top N）即 stable。"""
    prev = _book([(103_000.0, 8.0), (100_060.0, 1.0), (101_500.0, 10.0), (102_000.0, 10.0)], BIDS)
    row = _calc(_inputs(book=_book(ASKS, BIDS), prev_book=prev), rules)
    assert [(w.side, w.price, w.persistence) for w in row.walls] == [
        ("ask", 103_000.0, "stable"),
        ("ask", 100_100.0, "stable"),  # 上一轮这档排第 4（1 币），本轮加到 5 币：仍算持续
        ("ask", 101_000.0, "new"),  # 上一轮这档没有挂单
        ("bid", 97_000.0, "stable"),
        ("bid", 99_900.0, "stable"),
        ("bid", 99_950.0, "stable"),
    ]


def test_wall_persistence_ignores_dust_at_the_same_price(rules: MarketRules) -> None:
    """上一轮同价位的量不到本轮的 `wall_stable_min_ratio` 时不算「存在」（零星挂单不是墙）。"""
    ratio = rules.spot.wall_stable_min_ratio
    asks = [(100_060.0, 10.0)]
    at_ratio = _calc(
        _inputs(book=_book(asks, []), prev_book=_book([(100_060.0, 10.0 * ratio)], [])), rules
    )
    below = _calc(
        _inputs(book=_book(asks, []), prev_book=_book([(100_060.0, 10.0 * ratio * 0.99)], [])),
        rules,
    )
    assert [w.persistence for w in at_ratio.walls] == ["stable"]
    assert [w.persistence for w in below.walls] == ["new"]


def test_ask_walls_are_labelled_at_the_bucket_top_and_bids_at_the_bottom(
    rules: MarketRules,
) -> None:
    """M-6：现价 100020 所在档里，卖单 100030 标到 100050（现价上方），买单 100010 标到 100000。"""
    row = _calc(_inputs(book=_book([(100_030.0, 40.0)], [(100_010.0, 30.0)])), rules, 100_020.0)
    assert [(w.side, w.price, w.btc) for w in row.walls] == [
        ("ask", 100_050.0, 40.0),
        ("bid", 100_000.0, 30.0),
    ]
    # 恰在档边界上的卖单属于以它为上沿的档
    edge = _calc(_inputs(book=_book([(100_050.0, 1.0), (100_050.01, 2.0)], [])), rules, 100_020.0)
    assert [(w.price, w.btc) for w in edge.walls] == [(100_100.0, 2.0), (100_050.0, 1.0)]


def test_wall_persistence_is_per_side(rules: MarketRules) -> None:
    prev = _book([(100_010.0, 3.0)], [])
    row = _calc(_inputs(book=_book([], [(100_010.0, 3.0)]), prev_book=prev), rules)
    assert [(w.side, w.price, w.persistence) for w in row.walls] == [("bid", 100_000.0, "new")]


@pytest.mark.parametrize("price", [None, 0.0])
def test_walls_need_price_and_book(rules: MarketRules, price: float | None) -> None:
    assert _calc(_inputs(book=_book(ASKS, BIDS)), rules, price).walls == ()
    assert _calc(_inputs(book=None, prev_book=_book(ASKS, BIDS)), rules).walls == ()


def test_wall_depth_and_bucket_follow_the_rules(rules: MarketRules) -> None:
    narrow = rules.spot.model_copy(
        update={"wall_depth_pct": 1.0, "wall_bucket_usd": 1000.0, "wall_top_n": 1}
    )
    rows = spot_rows([_inputs(book=_book(ASKS, BIDS))], NOW, PRICE, narrow)
    assert [(w.side, w.price, w.btc) for w in _row(rows).walls] == [
        ("ask", 101_000.0, 12.0),
        ("bid", 99_000.0, 8.0),
    ]


def test_full_row_for_both_venues(rules: MarketRules) -> None:
    rows = spot_rows(
        [
            _inputs("coinbase", bars=_bars(1440, lambda ago: None if ago > 60 else (1.0, 2.0))),
            _inputs("binance", _bars(72 * 60), _hours(31 * DAY_H), _book(ASKS, BIDS)),
        ],
        NOW,
        PRICE,
        rules.spot,
    )
    binance, coinbase = rows
    assert binance.net_24h_btc == pytest.approx(1440.0)
    assert binance.base_7d_btc == pytest.approx(24.0)
    assert binance.base_30d_btc == pytest.approx(24.0)
    assert len(binance.zones_72h) == 1
    assert len(binance.walls) == 6
    assert coinbase.rate_1h == pytest.approx(-60.0)
    assert (coinbase.net_24h_btc, coinbase.base_7d_btc, coinbase.base_30d_btc) == (None,) * 3
    assert coinbase.zones_24h == ()
    assert coinbase.walls == ()


def test_low_priced_symbol_never_yields_a_zero_priced_bucket(rules: MarketRules) -> None:
    # 标的参数化：价格低于桶宽时桶下沿为 0，不是合法价位——不输出，而不是抛错。
    bars = _bars(1440, close=lambda _: 42.0)
    book = _book([(42.5, 3.0)], [(41.5, 2.0)])
    row = spot_rows([_inputs(bars=bars, book=book)], NOW, 42.0, rules.spot)[0]
    assert row.net_24h_btc == pytest.approx(1440.0)
    assert row.zones_24h == ()
    assert row.walls == ()


def test_walls_from_a_book_narrower_than_the_wall_depth_are_still_listed(
    rules: MarketRules,
) -> None:
    book = _book(ASKS[:3], BIDS[:2])
    narrow = BookSnap(
        book.venue, book.market, book.symbol, book.ts_ms, book.bids, book.asks, 3.0, 0.06
    )
    row = _calc(_inputs(book=narrow), rules)
    assert [(w.side, w.price) for w in row.walls] == [
        ("ask", 100_100.0),
        ("ask", 100_050.0),
        ("bid", 99_900.0),
        ("bid", 99_950.0),
    ]


# ---------------------------------------------------------------- 挂单墙看到的范围
@pytest.mark.parametrize(
    ("covered", "expected"),
    [(3.0, 3.0), (5.0, 3.0), (2.4149, 2.41), (0.005, 0.01), (0.004, None), (0.0, None)],
)
def test_wall_range_actually_seen(
    rules: MarketRules, covered: float, expected: float | None
) -> None:
    """不超过要看的深度；窄到舍入后是 0 时给 null——契约要求大于 0，给 0 会让整块出不来。"""
    book = replace(_book(ASKS, BIDS), covered_pct=covered)
    assert _calc(_inputs(book=book), rules).wall_covered_pct == expected


@pytest.mark.parametrize("price", [None, 0.0])
def test_wall_range_is_unknown_when_no_walls_were_looked_for(
    rules: MarketRules, price: float | None
) -> None:
    assert _calc(_inputs(book=None), rules).wall_covered_pct is None
    assert _calc(_inputs(book=_book(ASKS, BIDS)), rules, price).wall_covered_pct is None


def test_an_empty_range_is_still_reported(rules: MarketRules) -> None:
    """看过了、范围里没有挂单：没有墙，但范围照给。"""
    row = _calc(_inputs(book=_book([], [])), rules)
    assert (row.walls, row.wall_covered_pct) == ((), 3.0)
