"""P2 存储：强平桶、哨兵事件、计算器状态、投递记录、DVOL 历史、交割日痛点历史。"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from contract import SentinelEvent
from contract.samples import build_sentinel_events
from market.domain import DvolPoint
from market.domain_p2 import CalcStateRecord, Delivery, ExpiryStat, LiqBucket
from market.storage import StorageError
from market.storage.repo import MarketRepo

T0 = 1_797_674_400_000
MIN = 60_000


def test_liq_buckets_upsert_and_half_open_window(repo: MarketRepo) -> None:
    buckets = [
        LiqBucket("binance", "BTC", T0 + i * MIN, 1e5 * i, 5e4, i, True, True) for i in (0, 1, 2)
    ]
    buckets.append(LiqBucket("bybit", "BTC", T0 + MIN, 3e5, 0.0, 4, False, False))
    assert repo.upsert_liq_buckets(buckets) == 4
    assert repo.upsert_liq_buckets([LiqBucket("binance", "BTC", T0, 9e5, 1.0, 7, True, True)]) == 1
    got = repo.liq_buckets("BTC", T0, T0 + 2 * MIN)
    assert [(b.venue, b.open_ms) for b in got] == [
        ("binance", T0), ("binance", T0 + MIN), ("bybit", T0 + MIN),
    ]  # fmt: skip
    assert got[0] == LiqBucket("binance", "BTC", T0, 9e5, 1.0, 7, True, True)
    assert got[2].complete is False
    assert got[2].lower_bound is False
    assert repo.liq_buckets("ETH", T0, T0 + 9 * MIN) == ()


def test_sentinel_events_insert_is_idempotent_and_ordered(repo: MarketRepo) -> None:
    events = build_sentinel_events()
    assert repo.insert_sentinel_events(events) == len(events)
    assert repo.insert_sentinel_events(events[:3]) == 0
    assert repo.insert_sentinel_events(()) == 0
    lo, hi = min(e.ts_ms for e in events), max(e.ts_ms for e in events)
    stored = repo.sentinel_events(lo, hi + 1)
    assert stored == tuple(sorted(events, key=lambda e: (e.ts_ms, e.id)))
    assert all(e.ts_ms < hi for e in repo.sentinel_events(lo, hi))  # 右端开区间


def test_existing_event_is_not_overwritten(repo: MarketRepo) -> None:
    first = build_sentinel_events()[0]
    repo.insert_sentinel_events([first])
    changed = first.model_copy(update={"title": "改过的标题"})
    assert repo.insert_sentinel_events([changed]) == 0
    assert repo.sentinel_events(first.ts_ms, first.ts_ms + 1) == (first,)


def test_latest_events_and_lookup_by_key(repo: MarketRepo) -> None:
    events = build_sentinel_events()
    repo.insert_sentinel_events(events)
    newest_first = sorted(events, key=lambda e: (-e.ts_ms, e.id))
    assert repo.latest_sentinel_events(4) == tuple(newest_first[:4])
    assert repo.latest_sentinel_events(0) == ()
    target = events[2]
    assert repo.sentinel_events_by_key(target.dedup_key, 0) == (target,)
    assert repo.sentinel_events_by_key(target.dedup_key, target.ts_ms + 1) == ()
    assert repo.sentinel_events_by_key("no-such-key", 0) == ()


def test_prune_events_also_drops_their_deliveries(repo: MarketRepo) -> None:
    events = sorted(build_sentinel_events(), key=lambda e: e.ts_ms)
    repo.insert_sentinel_events(events)
    old, new = events[0], events[-1]
    for event in (old, new):
        repo.record_delivery(Delivery(event.id, "telegram", "sent", 1, event.ts_ms))
    cutoff = old.ts_ms + 1
    expected = sum(1 for e in events if e.ts_ms < cutoff)
    assert repo.prune_sentinel_events(cutoff) == expected
    assert all(e.ts_ms >= cutoff for e in repo.latest_sentinel_events(100))
    assert [d.event_id for d in repo.deliveries_for([old.id, new.id])] == [new.id]


def test_corrupt_event_payload_raises_storage_error(repo: MarketRepo) -> None:
    event = build_sentinel_events()[0]
    repo.insert_sentinel_events([event])
    repo._db.write(  # 直接把载荷写坏，模拟库被手改
        "corrupt", lambda conn: conn.execute(text("UPDATE sentinel_events SET payload = '{}'"))
    )
    with pytest.raises(StorageError, match="无法解析"):
        repo.latest_sentinel_events(5)


def test_calc_state_save_load_overwrite_delete(repo: MarketRepo) -> None:
    assert repo.load_calc_state("range:4h") is None
    first = CalcStateRecord("range:4h", "structure-rules-v1", T0, '{"a":1}', T0 + 5)
    repo.save_calc_state(first)
    repo.save_calc_state(CalcStateRecord("wave", "structure-rules-v1", T0, "{}", T0 + 5))
    assert repo.load_calc_state("range:4h") == first
    newer = CalcStateRecord("range:4h", "structure-rules-v2", T0 + MIN, '{"a":2}', T0 + MIN)
    repo.save_calc_state(newer)
    assert repo.load_calc_state("range:4h") == newer
    assert repo.delete_calc_states() == 2
    assert repo.load_calc_state("wave") is None
    assert repo.delete_calc_states() == 0


def test_calc_states_are_replaced_all_or_nothing(repo: MarketRepo) -> None:
    """换上整套状态写到一半出错：库里还是原来那一套，不能新旧混着或缺几份。"""
    old = [CalcStateRecord(key, "v1", T0, "{}", T0) for key in ("range:4h", "wave", "traps:okx")]
    repo.save_calc_states(old)
    new = CalcStateRecord("range:4h", "v2", T0 + MIN, "{}", T0 + MIN)
    broken = CalcStateRecord("wave", "v2", T0 + MIN, None, T0 + MIN)  # type: ignore[arg-type]
    with pytest.raises(StorageError):
        repo.save_calc_states([new, broken], replace=True)
    assert [repo.load_calc_state(record.key) for record in old] == old
    repo.save_calc_states([new], replace=True)
    assert repo.load_calc_state("range:4h") == new
    assert repo.load_calc_state("wave") is None
    repo.save_calc_states([])
    assert repo.delete_calc_states() == 1


def test_deliveries_upsert_per_event_and_channel(repo: MarketRepo) -> None:
    repo.record_delivery(Delivery("e1", "telegram", "failed", 1, T0, "HTTP 429"))
    repo.record_delivery(Delivery("e1", "telegram", "sent", 2, T0 + 5))
    repo.record_delivery(Delivery("e1", "feishu", "skipped", 0, T0))
    repo.record_delivery(Delivery("e2", "wecom", "failed", 3, T0, "timeout"))
    assert repo.deliveries_for(["e1", "e1", "missing"]) == (
        Delivery("e1", "feishu", "skipped", 0, T0),
        Delivery("e1", "telegram", "sent", 2, T0 + 5),
    )
    assert repo.deliveries_for([]) == ()
    many = [f"x{i}" for i in range(1200)] + ["e2"]  # 超过一次 IN 的上限也要查得到
    assert repo.deliveries_for(many) == (Delivery("e2", "wecom", "failed", 3, T0, "timeout"),)


def test_dvol_history_upsert_and_window(repo: MarketRepo) -> None:
    day = 86_400_000
    points = [DvolPoint("BTC", T0 + i * day, 50.0 + i) for i in range(4)]
    assert repo.upsert_dvol(points) == 4
    assert repo.upsert_dvol([DvolPoint("BTC", T0, 61.5)]) == 1
    got = repo.dvol_points("BTC", T0, T0 + 3 * day)
    assert got == (DvolPoint("BTC", T0, 61.5), points[1], points[2])
    assert repo.dvol_points("ETH", T0, T0 + 9 * day) == ()


def test_expiry_stats_history_and_prune(repo: MarketRepo) -> None:
    hour = 3_600_000
    stats = [
        ExpiryStat("BTC", T0, "2026-12-25", 96_000.0, 12_500.0),
        ExpiryStat("BTC", T0, "2027-01-29", None, 800.0),
        ExpiryStat("BTC", T0 + 24 * hour, "2026-12-25", 99_000.0, 14_900.0),
    ]
    assert repo.insert_expiry_stats(stats) == 3
    assert repo.expiry_stats("BTC", T0, T0 + hour) == tuple(stats[:2])
    assert repo.expiry_stats("BTC", T0, T0 + 25 * hour) == tuple(stats)
    repo.upsert_liq_buckets([LiqBucket("binance", "BTC", T0, 1.0, 1.0, 1, True, True)])
    removed = repo.prune_before(T0 + hour)
    assert removed >= 3  # 两条旧的痛点记录 + 一个旧的强平桶
    assert repo.expiry_stats("BTC", 0, T0 + 99 * hour) == (stats[2],)
    assert repo.liq_buckets("BTC", 0, T0 + 99 * hour) == ()


def test_event_payload_keeps_every_field(repo: MarketRepo) -> None:
    for event in build_sentinel_events():
        repo.insert_sentinel_events([event])
        (stored,) = repo.sentinel_events_by_key(event.dedup_key, event.ts_ms)
        assert isinstance(stored, SentinelEvent)
        assert stored.model_dump() == event.model_dump()
