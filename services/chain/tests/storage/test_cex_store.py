"""CEX 六张表：主键幂等、窗口、整体替换档位、按截止时刻清理。"""

from __future__ import annotations

import dataclasses

import pytest

from chain import domain as d
from chain.ports import ChainStore
from chain.testing import NOW_MS, make_oi_points, make_ratio_points

T0, T1, T2 = NOW_MS, NOW_MS + 60_000, NOW_MS + 120_000
M5 = 300_000


def test_oi_points_are_keyed_by_venue_symbol_and_resolution(store: ChainStore) -> None:
    five = make_oi_points("okx", T0, [10.0, 11.0])
    hour = make_oi_points("okx", T0, [12.0], res="1h")
    other = make_oi_points("bybit", T0, [9.0])
    assert store.upsert_oi([*five, *hour, *other]) == 4
    revised = dataclasses.replace(five[0], oi_base=10.5)
    assert store.upsert_oi([revised]) == 1
    assert store.oi_points("okx", "BTC", "5m", T0, T0 + 2 * M5) == (revised, five[1])
    assert store.oi_points("okx", "BTC", "5m", T0, T0 + M5) == (revised,), "左闭右开"
    assert store.oi_points("okx", "BTC", "1h", T0, T2) == hour
    assert store.oi_points("okx", "ETH", "5m", T0, T2) == ()


def test_duplicates_inside_one_batch_keep_the_last(store: ChainStore) -> None:
    (first,) = make_oi_points("okx", T0, [1.0])
    store.upsert_oi([first, dataclasses.replace(first, oi_base=2.0)])
    assert [p.oi_base for p in store.oi_points("okx", "BTC", "5m", T0, T1)] == [2.0]


def test_ratio_points(store: ChainStore) -> None:
    top = make_ratio_points("binance", "top_position", T0, [0.6, 0.61])
    everyone = make_ratio_points("binance", "all_account", T0, [0.5])
    store.upsert_ratios([*top, *everyone])
    window = ("5m", T0, T0 + 2 * M5)
    assert store.ratio_points("binance", "BTC", "top_position", "5m", *window[1:]) == top
    assert store.ratio_points("binance", "BTC", "all_account", "5m", *window[1:]) == everyone
    assert store.ratio_points("binance", "BTC", "top_position", "1h", *window[1:]) == ()


def test_taker_points(store: ChainStore) -> None:
    points = [d.TakerPoint("okx", "BTC", ts, "1h", 6.0, 4.0) for ts in (T1, T0)]
    store.upsert_taker(points)
    store.upsert_taker(points)
    assert store.taker_points("okx", "BTC", "1h", T0, T2) == (points[1], points[0])


def test_liquidation_orders_are_insert_only(store: ChainStore) -> None:
    order = d.LiqOrder("okx", "BTC", T0, "long", 1.0, 9e4, "bankruptcy")
    cheaper = dataclasses.replace(order, price=8.9e4)
    short = dataclasses.replace(order, side="short")
    later = dataclasses.replace(order, ts_ms=T1)
    assert store.insert_liq_orders([later, order, order]) == 2, "同一批里重复的只算一条"
    assert store.insert_liq_orders([order, cheaper, short]) == 2, "只数新写入的"
    assert store.insert_liq_orders([]) == 0
    assert store.liq_orders("BTC", T0, T2) == (cheaper, order, short, later)


def test_mmr_tiers_are_replaced_as_a_whole(store: ChainStore) -> None:
    old = [d.MmrTier("okx", "BTC", n, 1e6 * n, 0.004, 100.0, T0, "api") for n in (2, 1)]
    bybit = d.MmrTier("bybit", "BTC", 1, 2e6, 0.0033, 100.0, T0, "manual")
    assert store.replace_mmr_tiers("okx", "BTC", old) == 2
    store.replace_mmr_tiers("bybit", "BTC", [bybit])
    fresh = dataclasses.replace(old[1], mmr=0.005, as_of_ms=T1)
    assert store.replace_mmr_tiers("okx", "BTC", [fresh]) == 1
    assert store.mmr_tiers("BTC") == (bybit, fresh), "旧的第 2 档没了，别的场所不受影响"
    for bad in ([], [bybit], [dataclasses.replace(fresh, symbol="ETH")]):
        with pytest.raises(ValueError, match="档位表"):
            store.replace_mmr_tiers("okx", "BTC", bad)
    assert store.mmr_tiers("BTC") == (bybit, fresh), "被拒绝时旧表原样保留"


def test_big_trades_overwrite_instead_of_accumulating(store: ChainStore) -> None:
    cell = d.BigTradeCell("okx", "BTC", T1, 97_000.0, 1, 2.0, 0.5, 3)
    early = dataclasses.replace(cell, open_ms=T0)
    low_bin = dataclasses.replace(cell, price_bin=96_750.0, tier=3)
    binance = dataclasses.replace(cell, venue="binance")
    assert store.first_big_trade_ms("BTC") is None
    store.upsert_big_trades([cell, early, low_bin, binance])
    store.upsert_big_trades([dataclasses.replace(cell, buy_base=2.5)])
    expected = (early, binance, low_bin, dataclasses.replace(cell, buy_base=2.5))
    assert store.big_trades("BTC", T0, T2) == expected
    assert store.first_big_trade_ms("BTC") == T0
    assert store.first_big_trade_ms("ETH") is None


def test_prune_cex_keeps_the_tier_table(store: ChainStore) -> None:
    store.upsert_oi(make_oi_points("okx", T0, [1.0, 2.0]))
    store.upsert_ratios(make_ratio_points("okx", "top_account", T0, [0.5]))
    store.upsert_taker([d.TakerPoint("okx", "BTC", T0, "5m", 1.0, 1.0)])
    store.insert_liq_orders([d.LiqOrder("okx", "BTC", T0, "short", 1.0, 9e4, "fill_avg")])
    store.upsert_big_trades([d.BigTradeCell("okx", "BTC", T0, 97_000.0, 2, 1.0, 0.0, 1)])
    tier = d.MmrTier("okx", "BTC", 1, 1e6, 0.004, 100.0, T0, "api")
    store.replace_mmr_tiers("okx", "BTC", [tier])
    assert store.prune_cex(T0) == 0, "截止时刻本身不删"
    assert store.prune_cex(T1) == 5
    assert len(store.oi_points("okx", "BTC", "5m", 0, 2**62)) == 1
    assert store.mmr_tiers("BTC") == (tier,)
