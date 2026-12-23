"""内存版存储：幂等、左闭右开、升序、保留策略。真实现（`chain/storage/`）可以复用这些断言。"""

from __future__ import annotations

import dataclasses

import pytest

from chain import domain as d
from chain.rules import RETENTION_TABLES
from chain.testing import (
    NOW_MS,
    MemoryChainStore,
    make_address_row,
    make_fill,
    make_oi_points,
    make_position,
    make_position_cur,
    make_ratio_points,
    synthetic_address,
)
from contract.samples import build_chain_sentinel_events

T0, T1, T2 = NOW_MS, NOW_MS + 60_000, NOW_MS + 120_000
A, B = sorted((synthetic_address(1), synthetic_address(2)))


@pytest.fixture
def store() -> MemoryChainStore:
    return MemoryChainStore()


def test_addresses_and_positions(store: MemoryChainStore) -> None:
    row = make_address_row(1)
    assert store.upsert_addresses([make_address_row(2), row]) == 2
    store.upsert_addresses([dataclasses.replace(row, tier="cold")])
    assert [r.address for r in store.addresses()] == [A, B]
    assert next(r for r in store.addresses() if r.address == row.address).tier == "cold"
    store.upsert_positions([make_position_cur(1, make_position(1)), make_position_cur(1)])
    (current,) = store.positions("BTC")
    assert current.size_base == 0.0
    assert store.positions("ETH") == ()


def test_changes_samples_and_trades(store: MemoryChainStore) -> None:
    change = d.HlPositionChange(T0, A, "BTC", 0.0, 1.0, 97_000.0, None, 97_000.0, None, "poll")
    later = dataclasses.replace(change, ts_ms=T1, address=B)
    store.insert_position_changes([later, change])
    store.insert_position_changes([change])
    assert store.position_changes("BTC", T0, T2) == (change, later)
    assert store.position_changes("BTC", T0, T1) == (change,)
    sample = d.HlAggSample(T0, "BTC", 10.0, 8.0, 3, 80.0, 97_000.0, 30_000.0)
    store.insert_agg_sample(sample)
    assert store.agg_samples("BTC", T0, T1) == (sample,)
    first = d.HlTrackedTrade(9, B, "BTC", T0, "buy", "open", 1.0, 97_000.0, 0.0)
    second = dataclasses.replace(first, address=A, side="sell")
    store.insert_tracked_trades([first, second])
    assert store.tracked_trades("BTC", T0, T1) == (second, first)


def test_fills_profiles_cohorts_and_liquidations(store: MemoryChainStore) -> None:
    fills = [make_fill(1, tid, "buy", 1.0, 0.0, ts_ms=T0) for tid in (2, 1)]
    store.upsert_fills(fills)
    assert [f.tid for f in store.fills(synthetic_address(1), T0, T1)] == [1, 2]
    profile = d.HlProfile(A, 30, T0, 12, 66.0, 2e5, 1e7, 0, 20.0, 40, "smart", "v1", T0)
    week = dataclasses.replace(profile, window_days=7, tag=None)
    store.upsert_profiles([profile, week])
    assert store.profiles() == (week, profile)
    assert store.profiles(30) == (profile,)
    cohort = d.HlCohortRow(97_000.0, "long", A, T0, 5.0)
    closed = d.HlCohortRow(96_000.0, "long", B, T0, 5.0, closed_ms=T1)
    store.upsert_cohorts([cohort, closed])
    assert store.cohorts() == (closed, cohort), "含已关闭的"
    suspect = d.HlLiqEventRow(T0, A, "BTC", "long", 5.0, 9e4, 4.5e5, "suspected")
    store.upsert_hl_liq_events([suspect])
    confirmed = dataclasses.replace(suspect, status="confirmed")
    store.upsert_hl_liq_events([confirmed])
    assert store.hl_liq_events("BTC", T0, T1) == (confirmed,)
    assert store.prune({"hl_cohorts": T2, "hl_liq_events": T0}) == {
        "hl_cohorts": 1, "hl_liq_events": 0,
    }  # fmt: skip
    assert store.cohorts() == (cohort,), "没关闭的不删"
    with pytest.raises(ValueError, match="不支持"):
        store.prune({"cex_oi": T0})


def test_prune_covers_every_table(store: MemoryChainStore) -> None:
    assert store.prune(dict.fromkeys(RETENTION_TABLES, T2)) == dict.fromkeys(RETENTION_TABLES, 0)


def test_cex_tables(store: MemoryChainStore) -> None:
    oi = make_oi_points("binance", T0, [1.0, 2.0])
    assert store.upsert_oi(oi) == 2
    assert store.oi_points("binance", "BTC", "5m", T0, T0 + 300_000) == oi[:1]
    assert store.oi_points("binance", "BTC", "1h", T0, T2) == ()
    ratios = make_ratio_points("okx", "top_position", T0, [0.6], period="1h")
    store.upsert_ratios(ratios)
    assert store.ratio_points("okx", "BTC", "top_position", "1h", T0, T1) == ratios
    taker = d.TakerPoint("okx", "BTC", T0, "1h", 6.0, 4.0)
    store.upsert_taker([taker])
    assert store.taker_points("okx", "BTC", "1h", T0, T1) == (taker,)
    order = d.LiqOrder("okx", "BTC", T0, "long", 1.0, 9e4, "bankruptcy")
    assert store.insert_liq_orders([order, order]) == 1
    assert store.insert_liq_orders([order]) == 0
    assert store.liq_orders("BTC", T0, T1) == (order,)
    cells = [
        d.BigTradeCell("okx", "BTC", ms, 97_000.0, 1, 2.0, 0.0, 1) for ms in (T1, T0)
    ]  # fmt: skip
    assert store.first_big_trade_ms("BTC") is None
    store.upsert_big_trades(cells)
    assert store.first_big_trade_ms("BTC") == T0
    assert store.big_trades("BTC", T0, T1) == (cells[1],)
    assert store.prune_cex(T1) == 5


def test_mmr_tiers_are_replaced_as_a_whole(store: MemoryChainStore) -> None:
    old = [d.MmrTier("okx", "BTC", n, 1e6 * n, 0.004, 100.0, T0, "api") for n in (1, 2)]
    store.replace_mmr_tiers("okx", "BTC", old)
    assert store.replace_mmr_tiers("okx", "BTC", old[:1]) == 1
    assert store.mmr_tiers("BTC") == (old[0],)
    for bad in ([], [dataclasses.replace(old[0], venue="bybit")]):
        with pytest.raises(ValueError, match="档位表"):
            store.replace_mmr_tiers("okx", "BTC", bad)


def test_metric_points_are_never_overwritten(store: MemoryChainStore) -> None:
    point = d.MetricPoint("hl.coverage_pct", "BTC", T0, None, "v1")
    assert store.insert_metric_points([point]) == 1
    assert store.insert_metric_points([dataclasses.replace(point, value=80.0)]) == 0
    assert store.metric_points("hl.coverage_pct", "BTC", T0, T1) == (point,)


def test_states_meta_and_budget_minutes(store: MemoryChainStore) -> None:
    for key in ("cex.batches:okx", "cex.batches:bybit", "liq_est"):
        store.save_calc_state(d.CalcStateRecord(key, "v1", T0, "{}", T0))
    assert store.load_calc_state("nope") is None
    assert store.load_calc_state("liq_est") is not None
    assert store.delete_calc_states("cex.") == 2
    assert store.delete_calc_states() == 1
    assert store.get_meta("leaderboard.validator") is None
    store.set_meta("leaderboard.validator", "v2")
    assert store.get_meta("leaderboard.validator") == "v2"
    minute = d.BudgetMinute(T0, 800, 990, {"hot": 300}, 0, 2)
    store.upsert_budget_minutes([minute])
    assert store.budget_minutes(T0, T1) == (minute,)


def test_sentinel_events_and_deliveries(store: MemoryChainStore) -> None:
    events = build_chain_sentinel_events()
    assert store.insert_sentinel_events(events) == len(events)
    assert store.insert_sentinel_events(events) == 0
    times = [e.ts_ms for e in store.sentinel_events(0, 2**62)]
    assert times == sorted(times)
    latest = store.latest_sentinel_events(2)
    assert latest[0].ts_ms == max(times)
    assert store.sentinel_events_by_key(latest[0].dedup_key, latest[0].ts_ms) == (latest[0],)
    delivery = d.Delivery(latest[0].id, "telegram", "sent", 1, T0)
    store.record_delivery(delivery)
    assert store.deliveries_for([latest[0].id]) == (delivery,)
    assert store.prune_sentinel_events(2**62) == len(events)
    assert store.deliveries_for([latest[0].id]) == ()
    store.close()
    assert store.closed == 1
