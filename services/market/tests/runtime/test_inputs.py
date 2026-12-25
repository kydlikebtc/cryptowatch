"""取数窗口：结构回看起点、现价的新鲜度、各计算器输入、1m 条增量缓存。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from market.domain import (
    Bar1m,
    BarHtf,
    BookLevel,
    BookSnap,
    HtfInterval,
    LastPrice,
    OiSnap,
    PriceSnap,
    StablecoinCap,
    Venue,
)
from market.domain_p6 import TakerHour
from market.rules import MarketRules
from market.runtime.barcache import BarCache
from market.runtime.inputs import Reader, flow_inputs, structure_start_ms
from market.runtime.testing import make_bar
from market.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, floor_minute
from market.storage.repo import MarketRepo

from .conftest import NOW_MS


def ms(year: int, month: int, day: int) -> int:
    return int(datetime(year, month, day, tzinfo=UTC).timestamp()) * 1000


def reader(repo: MarketRepo, rules: MarketRules, now_ms: int = NOW_MS) -> Reader:
    return Reader(repo, rules, "BTC", now_ms, fresh_ms=180_000, htf_atr_factor=10,
                  book_prev_gap_ms=150_000, pair_skew_ms=15_000, bars=BarCache(repo))  # fmt: skip


def _book(ts_ms: int, venue: Venue = "binance") -> BookSnap:
    levels = (BookLevel(97_000.0, 1.0),)
    return BookSnap(venue, "spot", "BTC", ts_ms, levels, levels, 3.0, 3.0)


def _htf(interval: HtfInterval, open_ms: int) -> BarHtf:
    return BarHtf("binance", "perp", "BTC", interval, open_ms, 1.0, 2.0, 0.5, 1.5, 10.0)


def test_structure_start_is_the_earliest_lookback(rules: MarketRules) -> None:
    # 规则：日 30 个、周 12 个、月 6 个 → 月线回看最远：2026-12 往前 6 个月 = 2026-06-01
    assert structure_start_ms(ms(2026, 12, 17) + 5 * HOUR_MS, rules) == ms(2026, 6, 1)
    # 跨年：2027-02 往前 6 个月 = 2026-08-01
    assert structure_start_ms(ms(2027, 2, 3), rules) == ms(2026, 8, 1)


def test_price_prefers_fresh_live_tick_then_falls_back_to_snapshot(
    repo: MarketRepo, rules: MarketRules
) -> None:
    r = reader(repo, rules)
    assert r.price(None) is None
    repo.insert_prices([PriceSnap("binance", "BTC", NOW_MS - 400_000, last_price=1.0)])
    assert r.price(None) is None  # 过旧的快照不冒充现价
    repo.insert_prices([PriceSnap("binance", "BTC", NOW_MS - 60_000, mark_price=97_100.0)])
    assert r.price(None) == 97_100.0  # 没有最新价时用标记价
    repo.insert_prices([PriceSnap("binance", "BTC", NOW_MS - 1_000, 97_100.0, None, 97_105.0)])
    assert r.price(None) == 97_105.0
    assert r.price(LastPrice("binance", "BTC", 97_200.0, NOW_MS - 500)) == 97_200.0
    assert r.price(LastPrice("binance", "BTC", 97_200.0, NOW_MS - 600_000)) == 97_105.0


def test_market_inputs_use_24h_ago_bar_and_both_spot_prices(
    repo: MarketRepo, rules: MarketRules
) -> None:
    ago = floor_minute(NOW_MS - 24 * HOUR_MS)
    repo.upsert_bars_1m([make_bar("binance", "perp", "BTC", ago)])
    repo.insert_prices([
        PriceSnap("binance", "BTC", NOW_MS, spot_price=97_000.0),
        PriceSnap("coinbase", "BTC", NOW_MS, spot_price=97_030.0),
    ])  # fmt: skip
    inputs = reader(repo, rules).market(97_010.0, None, ())
    assert inputs.price_24h_ago == make_bar("binance", "perp", "BTC", ago).close
    assert (inputs.spot_binance, inputs.spot_coinbase) == (97_000.0, 97_030.0)
    assert (inputs.bars_1h, inputs.bars_1d, inputs.options, inputs.health) == ((), (), None, ())

    empty = reader(repo, rules, NOW_MS + 10 * DAY_MS).market(None, None, ())
    assert (empty.price_24h_ago, empty.spot_binance) == (None, None)


def test_derivatives_inputs_cover_every_contract_venue(
    repo: MarketRepo, rules: MarketRules
) -> None:
    repo.insert_oi([
        OiSnap("binance", "BTC", NOW_MS - 3 * HOUR_MS, 1.0, 1.0),
        OiSnap("binance", "BTC", NOW_MS - 30 * HOUR_MS, 9.0, 9.0),  # 窗口之外
        OiSnap("binance_coinm", "BTC", NOW_MS, 2.0, 2.0),
    ])  # fmt: skip
    repo.upsert_bars_1m([make_bar("coinbase", "spot", "BTC", floor_minute(NOW_MS) - MINUTE_MS)])
    r = reader(repo, rules)

    funding = r.funding()
    assert [f.venue for f in funding] == ["binance", "bybit", "okx", "hyperliquid"]
    assert len(funding[0].oi) == 1
    assert funding[1].oi == ()

    oi = r.oi()
    assert [o.venue for o in oi] == ["binance_usdm", "bybit", "okx", "binance_coinm", "hyperliquid"]
    assert len(oi[0].snaps) == 1
    assert len(oi[3].snaps) == 1

    assert [o.taker_hours for o in oi] == [()] * 5

    spot = r.spot()
    assert [s.venue for s in spot] == ["binance", "coinbase"]
    assert len(spot[1].bars) == 1
    assert spot[1].book is None
    assert spot[1].prev_book is None

    basis = r.basis()
    assert basis.prices == {}
    assert basis.perp_closes == ()
    assert r.tolerance_ms == int(rules.funding.lookback_tolerance_min * MINUTE_MS)


def _minutes_around(target_ms: int, venue: Venue = "bybit") -> list[Bar1m]:
    """`target_ms` 前后各几分钟的永续 1 分钟条。"""
    base = floor_minute(target_ms)
    return [
        make_bar(venue, "perp", "BTC", base + i * MINUTE_MS) for i in range(-3, 4)
    ]  # fmt: skip


def test_funding_price_four_hours_ago_falls_back_to_the_minute_bar(
    repo: MarketRepo, rules: MarketRules
) -> None:
    """停过机：4 小时前没有价格快照，而 K 线已经补齐，就用那一刻收盘的那根。"""
    target = NOW_MS - 4 * HOUR_MS
    bars = _minutes_around(target)
    repo.upsert_bars_1m(bars)
    repo.insert_prices([PriceSnap("bybit", "BTC", NOW_MS, last_price=97_000.0)])
    prices = {f.venue: f.prices for f in reader(repo, rules).funding()}

    closes = {b.open_ms + MINUTE_MS: b.close for b in bars}
    assert {p.ts_ms: p.last_price for p in prices["bybit"]} == {**closes, NOW_MS: 97_000.0}
    assert [p.ts_ms for p in prices["bybit"]] == sorted(p.ts_ms for p in prices["bybit"])
    assert prices["okx"] == ()  # 没有 K 线的场所照旧为空


def test_funding_price_keeps_the_snapshot_when_there_is_one(
    repo: MarketRepo, rules: MarketRules
) -> None:
    target = NOW_MS - 4 * HOUR_MS
    repo.upsert_bars_1m(_minutes_around(target))
    snap = PriceSnap("bybit", "BTC", target + 9 * MINUTE_MS, mark_price=96_000.0)
    repo.insert_prices([snap])
    assert {f.venue: f.prices for f in reader(repo, rules).funding()}["bybit"] == (snap,)

    # 没有任何价格的快照不算数，照样用 K 线
    empty = PriceSnap("bybit", "BTC", target, index_price=1.0)
    repo.insert_prices([PriceSnap("bybit", "BTC", snap.ts_ms), empty])
    prices = {f.venue: f.prices for f in reader(repo, rules).funding()}["bybit"]
    assert any(p.last_price is not None for p in prices)


def test_official_hours_reach_the_oi_inputs(repo: MarketRepo, rules: MarketRules) -> None:
    hour = NOW_MS - NOW_MS % HOUR_MS
    old, recent = (TakerHour("okx", "perp", "BTC", hour - h * HOUR_MS, 5.0, 4.0) for h in (30, 2))
    repo.upsert_taker_hours([old, recent])
    by_venue = {o.venue: o.taker_hours for o in reader(repo, rules).oi()}
    assert by_venue["okx"] == (recent,)
    assert by_venue["bybit"] == ()


def test_flow_inputs_reuse_the_binance_bars_already_read(
    repo: MarketRepo, rules: MarketRules
) -> None:
    """同窗口净流只用币安两条序列，且就是现货 / OI 输入里的那两份，不再读库。"""
    t = floor_minute(NOW_MS) - MINUTE_MS
    repo.upsert_bars_1m(
        [
            make_bar("binance", "spot", "BTC", t),
            make_bar("binance", "perp", "BTC", t),
            make_bar("coinbase", "spot", "BTC", t),
            make_bar("okx", "perp", "BTC", t),
        ]
    )
    r = reader(repo, rules)
    spot, oi = r.spot(), r.oi()
    flow = flow_inputs(spot, oi)
    assert flow.spot_bars is spot[0].bars
    assert flow.perp_bars is oi[0].bars
    assert {(b.venue, b.market) for b in flow.spot_bars} == {("binance", "spot")}
    assert {(b.venue, b.market) for b in flow.perp_bars} == {("binance", "perp")}
    assert flow_inputs((), ()).spot_bars == ()


def test_structure_inputs_skip_venues_without_bars(repo: MarketRepo, rules: MarketRules) -> None:
    t = floor_minute(NOW_MS) - MINUTE_MS
    repo.upsert_bars_1m([make_bar("bybit", "perp", "BTC", t), make_bar("okx", "perp", "BTC", t)])
    inputs = reader(repo, rules).structure(97_000.0)
    assert set(inputs.bars_by_venue) == {"bybit", "okx"}
    assert inputs.price == 97_000.0


def test_macro_inputs_report_failure_instead_of_reusing_old_caps(
    repo: MarketRepo, rules: MarketRules
) -> None:
    r = reader(repo, rules)
    assert r.macro(None).stablecoin_error == "尚未取到稳定币市值"
    repo.upsert_stablecoin_caps([StablecoinCap(NOW_MS - DAY_MS, 3.0e11)])
    ok = r.macro(None)
    assert len(ok.stablecoin_caps) == 1
    assert ok.stablecoin_error is None
    failed = r.macro("stablecoin_caps: 超时")
    assert failed.stablecoin_caps == ()
    assert failed.stablecoin_error == "stablecoin_caps: 超时"


def test_bar_cache_reads_only_the_new_tail_and_reloads_after_backfill(repo: MarketRepo) -> None:
    calls: list[tuple[int, int]] = []
    original = repo.bars_1m

    def spying(venue: str, market: str, symbol: str, start_ms: int, end_ms: int):  # type: ignore[no-untyped-def]
        calls.append((start_ms, end_ms))
        return original(venue, market, symbol, start_ms, end_ms)  # type: ignore[arg-type]

    repo.bars_1m = spying  # type: ignore[method-assign]
    t0 = floor_minute(NOW_MS) - 100 * MINUTE_MS
    repo.upsert_bars_1m(
        [make_bar("bybit", "perp", "BTC", t0 + i * MINUTE_MS) for i in range(10, 20)]
    )
    cache = BarCache(repo)

    first = cache.window("bybit", "perp", "BTC", t0, t0 + HOUR_MS)
    assert len(first) == 10

    repo.upsert_bars_1m([make_bar("bybit", "perp", "BTC", t0 + 20 * MINUTE_MS)])
    second = cache.window("bybit", "perp", "BTC", t0, t0 + HOUR_MS)
    assert len(second) == 11
    # 只读了尾部：新的一根，连同重读的最近 5 根（买卖量可能晚到，评审 L-07）
    assert calls[-1] == (t0 + 15 * MINUTE_MS, t0 + HOUR_MS)

    repo.upsert_bars_1m([make_bar("bybit", "perp", "BTC", t0 + i * MINUTE_MS) for i in range(5)])
    third = cache.window("bybit", "perp", "BTC", t0, t0 + HOUR_MS)  # 回补往前填了历史
    assert [b.open_ms for b in third] == sorted(b.open_ms for b in third)
    assert len(third) == 16
    assert calls[-1] == (t0, t0 + HOUR_MS)

    trimmed = cache.window("bybit", "perp", "BTC", t0 + 12 * MINUTE_MS, t0 + HOUR_MS)
    assert trimmed[0].open_ms == t0 + 12 * MINUTE_MS
    assert len(trimmed) == 9


def test_stale_order_book_is_not_used_for_walls(repo: MarketRepo, rules: MarketRules) -> None:
    """M-3 / U-3：订单簿采集连续失败时，库里最后两份旧簿不许再拿来出挂单墙。"""
    repo.insert_book(_book(NOW_MS - 31 * MINUTE_MS))
    repo.insert_book(_book(NOW_MS - 30 * MINUTE_MS))
    stale = reader(repo, rules).spot()[0]
    assert (stale.book, stale.prev_book) == (None, None)

    repo.insert_book(_book(NOW_MS - 180_000))  # 恰在有效期边界上
    edge = reader(repo, rules).spot()[0]
    assert edge.book is not None
    assert edge.book.ts_ms == NOW_MS - 180_000
    assert edge.prev_book is None  # 上一份簿是 27 分钟前的：不相邻，不能用来判 stable


@pytest.mark.parametrize(("gap_ms", "has_prev"), [(150_000, True), (150_001, False)])
def test_previous_book_must_be_adjacent_to_the_current_one(
    repo: MarketRepo, rules: MarketRules, gap_ms: int, has_prev: bool
) -> None:
    repo.insert_book(_book(NOW_MS - 1_000 - gap_ms))
    repo.insert_book(_book(NOW_MS - 1_000))
    spot = reader(repo, rules).spot()[0]
    assert spot.book is not None
    assert (spot.prev_book is not None) is has_prev


@pytest.mark.parametrize(("skew_ms", "has_coinbase"), [(15_000, True), (15_001, False)])
def test_premium_legs_must_be_from_the_same_moment(
    repo: MarketRepo, rules: MarketRules, skew_ms: int, has_coinbase: bool
) -> None:
    """M-8：两条腿的快照时刻相差太远时 Coinbase 一侧记为缺失（溢价输出 null）。"""
    repo.insert_prices([
        PriceSnap("binance", "BTC", NOW_MS - 1_000, spot_price=97_300.0),
        PriceSnap("coinbase", "BTC", NOW_MS - 1_000 - skew_ms, spot_price=97_000.0),
    ])  # fmt: skip
    inputs = reader(repo, rules).market(97_010.0, None, ())
    assert inputs.spot_binance == 97_300.0
    assert (inputs.spot_coinbase is not None) is has_coinbase


def test_htf_bars_must_end_at_the_latest_closed_bar(repo: MarketRepo, rules: MarketRules) -> None:
    """M-3 / U-8：高周期 K 线拉取失败数小时后，旧 K 线不许再用来算 ATR / MA。"""
    hour = NOW_MS - NOW_MS % HOUR_MS
    # 最新一根已收盘的 1h 条开盘于 hour − 1h；库里停在 5 小时前
    repo.upsert_bars_htf([_htf("1h", hour - (6 + i) * HOUR_MS) for i in range(20)])
    assert reader(repo, rules).market(None, None, ()).bars_1h == ()

    repo.upsert_bars_htf([_htf("1h", hour - (1 + i) * HOUR_MS) for i in range(5)])
    fresh = reader(repo, rules).market(None, None, ()).bars_1h
    assert [b.open_ms for b in fresh] == [hour - (1 + i) * HOUR_MS for i in reversed(range(25))]


def test_htf_bars_allow_a_grace_period_after_the_boundary(
    repo: MarketRepo, rules: MarketRules
) -> None:
    hour = NOW_MS - NOW_MS % HOUR_MS
    repo.upsert_bars_htf([_htf("1h", hour - (2 + i) * HOUR_MS) for i in range(3)])
    # 整点刚过、新一根还没拉到：在有效期（180 秒）内仍可用；过了就视为过期
    assert len(reader(repo, rules, hour + 180_000).market(None, None, ()).bars_1h) == 3
    assert reader(repo, rules, hour + 180_001).market(None, None, ()).bars_1h == ()


def test_htf_bars_keep_only_the_contiguous_tail(repo: MarketRepo, rules: MarketRules) -> None:
    hour = NOW_MS - NOW_MS % HOUR_MS
    opens = [hour - HOUR_MS, hour - 2 * HOUR_MS, hour - 3 * HOUR_MS, hour - 5 * HOUR_MS]
    repo.upsert_bars_htf([_htf("1h", open_ms) for open_ms in opens])
    tail = reader(repo, rules).market(None, None, ()).bars_1h
    assert [b.open_ms for b in tail] == [hour - 3 * HOUR_MS, hour - 2 * HOUR_MS, hour - HOUR_MS]


def test_basis_history_uses_mark_price_bars_not_trade_price_bars(
    repo: MarketRepo, rules: MarketRules
) -> None:
    """M-1 / U-1：历史基差的永续一侧取标记价 K 线，与当前值（标记价 ÷ 现货价）同口径。"""
    step_ms = rules.basis.series_step_min * MINUTE_MS
    t = (NOW_MS // step_ms) * step_ms - step_ms
    mark = Bar1m("binance", "mark", "BTC", t, 100_120.0, 100_130.0, 100_110.0, 100_120.0, 0.0)
    perp = Bar1m("binance", "perp", "BTC", t, 100_200.0, 100_210.0, 100_190.0, 100_200.0, 5.0)
    spot = Bar1m("binance", "spot", "BTC", t, 100_100.0, 100_110.0, 100_090.0, 100_100.0, 5.0)
    repo.upsert_bars_1m([mark, perp, spot])
    basis = reader(repo, rules).basis()
    assert [(p.ts_ms, p.price) for p in basis.perp_closes] == [(t, 100_120.0)]
    assert [(p.ts_ms, p.price) for p in basis.spot_closes] == [(t, 100_100.0)]
