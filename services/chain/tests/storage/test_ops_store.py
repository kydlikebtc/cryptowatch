"""小时读数、计算器状态、哨兵事件与投递、权重占用、键值、按表清理。"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from chain import domain as d
from chain.ports import ChainStore
from chain.rules import RETENTION_TABLES
from chain.storage.repo import ChainRepo
from chain.testing import NOW_MS, make_fill, synthetic_address
from contract import SentinelEvent, sentinel_event_id
from contract.samples import build_chain_sentinel_events
from sentinelkit import DeliveryStore

T0, T1, T2 = NOW_MS, NOW_MS + 60_000, NOW_MS + 120_000
A, B = sorted((synthetic_address(1), synthetic_address(2)))


def _event(key: str, ts_ms: int) -> SentinelEvent:
    base = build_chain_sentinel_events()[0]
    fields = {"dedup_key": key, "ts_ms": ts_ms, "id": sentinel_event_id(key, ts_ms)}
    return SentinelEvent.model_validate({**base.model_dump(), **fields})


# ---------------------------------------------------------------- 小时读数（规格 5.8）
def test_metric_points_keep_nulls_and_never_overwrite(store: ChainStore) -> None:
    missing = d.MetricPoint("hl.coverage_pct", "BTC", T0, None, "v1")
    value = d.MetricPoint("hl.coverage_pct", "BTC", T1, 81.5, "v1")
    assert store.insert_metric_points([value, missing]) == 2
    rewrite = dataclasses.replace(missing, value=80.0, rule_version="v2")
    other = d.MetricPoint("cex.tilt_z:okx", "BTC", T0, -1.2, "v1")
    assert store.insert_metric_points([rewrite, other]) == 1, "已有的行不覆盖"
    assert store.insert_metric_points([]) == 0
    assert store.metric_points("hl.coverage_pct", "BTC", T0, T2) == (missing, value)
    assert store.metric_points("hl.coverage_pct", "BTC", T0, T1) == (missing,)
    assert store.metric_points("cex.tilt_z:okx", "BTC", T0, T1) == (other,)


# ---------------------------------------------------------------- 计算器状态与键值
def test_calc_states_overwrite_and_delete_by_literal_prefix(store: ChainStore) -> None:
    for key in ("cex.batches:okx", "cex.batches:bybit", "cex_batches", "liq_est"):
        store.save_calc_state(d.CalcStateRecord(key, "v1", T0, "{}", T0))
    newer = d.CalcStateRecord("liq_est", "v2", T1, '{"a":1}', T1)
    store.save_calc_state(newer)
    assert store.load_calc_state("liq_est") == newer
    assert store.load_calc_state("nope") is None
    assert store.delete_calc_states("cex_") == 1, "下划线与百分号按字面匹配，不是通配符"
    assert store.delete_calc_states("%") == 0
    assert store.delete_calc_states("CEX.") == 0, "区分大小写"
    assert store.delete_calc_states("cex.") == 2
    assert store.delete_calc_states() == 1


def test_meta(store: ChainStore) -> None:
    assert store.get_meta("leaderboard.validator") is None
    store.set_meta("leaderboard.validator", 'W/"abc"')
    store.set_meta("leaderboard.validator", 'W/"def"')
    assert store.get_meta("leaderboard.validator") == 'W/"def"'


def test_budget_minutes(store: ChainStore) -> None:
    first = d.BudgetMinute(T0, 800, 990, {"hot": 300, "cold": 500}, 0, 2)
    idle = d.BudgetMinute(T1, 0, 990, {}, 1, 0)
    assert store.upsert_budget_minutes([idle, first]) == 2
    final = dataclasses.replace(idle, used=5, by_category={"cold": 5})
    store.upsert_budget_minutes([final])
    assert store.budget_minutes(T0, T2) == (first, final)
    assert store.budget_minutes(T0, T1) == (first,)


# ---------------------------------------------------------------- 哨兵事件与投递
def test_sentinel_events_round_trip_and_dedupe(store: ChainStore) -> None:
    events = build_chain_sentinel_events()
    assert store.insert_sentinel_events(events) == len(events)
    assert store.insert_sentinel_events(events) == 0
    assert store.insert_sentinel_events([]) == 0
    assert sorted(store.sentinel_events(0, 2**62), key=lambda e: e.id) == sorted(
        events, key=lambda e: e.id
    )


def test_sentinel_event_queries(store: ChainStore) -> None:
    old, mid, new = (_event("hl_whale_liq:a", ts) for ts in (T0, T1, T2))
    twin = _event("hl_whale_liq:b", T2)
    store.insert_sentinel_events([twin, new, mid, old])
    assert store.sentinel_events(T0, T2) == (old, mid)
    tied = tuple(sorted((new, twin), key=lambda e: e.id))
    assert store.latest_sentinel_events(3) == (*tied, mid)
    assert store.latest_sentinel_events(0) == ()
    assert store.sentinel_events_by_key("hl_whale_liq:a", T1) == (mid, new)
    assert store.sentinel_events_by_key("hl_whale_liq", 0) == ()


def test_deliveries_follow_their_events(store: ChainStore) -> None:
    old, new = _event("k:1", T0), _event("k:2", T1)
    store.insert_sentinel_events([old, new])
    failed = d.Delivery(old.id, "telegram", "failed", 1, T0, "超时")
    store.record_delivery(failed)
    sent = dataclasses.replace(failed, status="sent", attempts=2, error=None)
    store.record_delivery(sent)
    feishu = d.Delivery(old.id, "feishu", "sent", 1, T0)
    kept = d.Delivery(new.id, "telegram", "sent", 1, T1)
    store.record_delivery(feishu)
    store.record_delivery(kept)
    assert store.deliveries_for([]) == ()
    assert store.deliveries_for([old.id, old.id]) == (feishu, sent)
    assert store.prune_sentinel_events(T1) == 1
    assert store.deliveries_for([old.id, new.id]) == (kept,), "过期事件的投递记录一并删除"
    assert store.sentinel_events(0, 2**62) == (new,)


def test_deliveries_for_many_ids(store: ChainStore) -> None:
    """一次问很多事件也不撞 SQLite 的参数个数上限。"""
    ids = [f"{n:016x}" for n in range(1200)]
    for event_id in (ids[0], ids[-1]):
        store.record_delivery(d.Delivery(event_id, "telegram", "sent", 1, T0))
    assert [r.event_id for r in store.deliveries_for(ids)] == [ids[0], ids[-1]]


def test_store_satisfies_the_dispatcher_port(repo: ChainRepo) -> None:
    port: DeliveryStore = repo
    store: ChainStore = repo
    assert isinstance(store, ChainStore)
    assert port.deliveries_for(["0" * 16]) == ()


# ---------------------------------------------------------------- 清理
def _seed_every_prunable_table(store: ChainStore, ts_ms: int, tid: int) -> None:
    store.insert_position_changes(
        [d.HlPositionChange(ts_ms, A, "BTC", 0.0, 1.0, 9.7e4, None, 9.7e4, None, "poll")]
    )
    store.insert_agg_sample(d.HlAggSample(ts_ms, "BTC", 1.0, 1.0, 1, None, None, None))
    store.insert_tracked_trades(
        [d.HlTrackedTrade(tid, A, "BTC", ts_ms, "buy", "open", 1.0, 9.7e4, 0.0)]
    )
    store.upsert_fills([make_fill(1, tid, "buy", 1.0, 0.0, ts_ms=ts_ms)])
    store.upsert_cohorts([d.HlCohortRow(1000.0 * tid, "long", A, T0, 1.0, closed_ms=ts_ms)])
    store.upsert_hl_liq_events([d.HlLiqEventRow(ts_ms, A, "BTC", "long", 1, 9e4, 9e4, "rejected")])
    store.upsert_budget_minutes([d.BudgetMinute(ts_ms, 1, 1, {}, 0, 0)])


def test_prune_each_table_by_its_own_cutoff(store: ChainStore) -> None:
    _seed_every_prunable_table(store, T0, 1)
    _seed_every_prunable_table(store, T1, 2)
    open_cohort = d.HlCohortRow(99_000.0, "short", B, T0, 1.0)
    store.upsert_cohorts([open_cohort])
    assert store.prune({}) == {}
    assert store.prune({"hl_fills": T2}) == {"hl_fills": 2}
    cutoffs = dict.fromkeys(RETENTION_TABLES, T1)
    assert store.prune(cutoffs) == {**dict.fromkeys(RETENTION_TABLES, 1), "hl_fills": 0}
    assert [r.closed_ms for r in store.cohorts()] == [T1, None], "没关闭的不按时间删"
    assert len(store.position_changes("BTC", 0, 2**62)) == 1


def test_prune_deletes_in_short_transactions(
    repo: ChainRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一次删几十万行会长时间占着写锁：按时间切成小段，每段一个事务。"""
    hour_ms = 3_600_000
    ages = (0, 1, 2, 3, 400, 401, 402)  # 中间空了十几天：跳过去，不逐小时空转
    trade = d.HlTrackedTrade(0, A, "BTC", T0, "buy", "open", 1.0, 9.7e4, 0.0)
    repo.insert_tracked_trades(
        [dataclasses.replace(trade, tid=i, ts_ms=T0 + i * hour_ms) for i in ages]
    )
    sizes: list[int] = []
    write = repo._db.write

    def spy(op: str, fn: Any) -> Any:
        sizes.append(write(op, fn))
        return sizes[-1]

    monkeypatch.setattr(repo._db, "write", spy)
    pruned = repo.prune({"hl_tracked_trades": T0 + 402 * hour_ms})
    assert pruned == {"hl_tracked_trades": 6}
    assert max(sizes) == 1
    assert len(sizes) <= 8


def test_prune_rejects_unknown_tables_before_deleting(store: ChainStore) -> None:
    _seed_every_prunable_table(store, T0, 1)
    with pytest.raises(ValueError, match="不支持"):
        store.prune({"hl_fills": T2, "chain_metric_points": T2})
    assert len(store.fills(synthetic_address(1), 0, 2**62)) == 1
