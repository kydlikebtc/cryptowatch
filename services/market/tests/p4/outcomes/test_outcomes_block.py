"""`sentinel_stats` 块：方向口径、样本分级、30 天清理、来源分开、出块周期、截断重算。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from contract import BaselineRow, SentinelStatsBlock, StatsRow
from market.config import Settings
from market.p4.api import NOTHING
from market.p4.outcomes_replay import ReplayBaseline, WindowSums, save_replay_baseline
from market.p4.storage import P4Store
from market.storage import StorageError
from market.storage.repo import MarketRepo
from quant.outcomes import Outcome, OutcomeEvent

from ..helpers import DAY, HOUR, MIN, T0, bars
from .rig import BLOCK, VERSION, Rig, flat, many, sentinel, with_rules


def only(rows: tuple[StatsRow, ...], **want: object) -> StatsRow:
    (row,) = [r for r in rows if all(getattr(r, k) == v for k, v in want.items())]
    return row


# ---------------------------------------------------------------- 统计口径
def test_short_events_are_scored_in_their_own_direction(rig: Rig) -> None:
    rig.repo.upsert_bars_1m(bars(T0, 5 * 24 * 60, 100_000.0))  # 每分钟 +1：做空全输
    shorts = many(30, dir=-1, price=None)
    longs = [sentinel(e.ts_ms, f"l{i}", rule_id="box_breakout", price=None)
             for i, e in enumerate(shorts)]  # fmt: skip
    rig.repo.insert_sentinel_events([*shorts, *longs])
    rows = rig.fresh_block(T0 + 5 * DAY).rows
    short = only(rows, rule_id="price_spike", period="all").by_window[0]
    long = only(rows, rule_id="box_breakout", period="all").by_window[0]
    assert (short.filled, short.sample_tag) == (30, "low_confidence")
    assert (short.win_rate_pct, long.win_rate_pct) == (0, 100)
    assert short.avg_ret_pct is not None
    assert short.avg_ret_pct < 0
    assert long.avg_ret_pct == pytest.approx(-short.avg_ret_pct)
    assert short.edge_pct == pytest.approx(-(long.edge_pct or 0), abs=1e-3)
    assert short.avg_mfe_pct == pytest.approx(-(long.avg_mae_pct or 0))


def test_directionless_events_have_no_win_rate(rig: Rig) -> None:
    rig.repo.upsert_bars_1m(bars(T0, 4 * 24 * 60))
    rig.repo.insert_sentinel_events(many(30, dir=0))
    window = only(rig.fresh_block(T0 + 4 * DAY).rows, period="all").by_window[0]
    assert window.filled == 30
    assert (window.win_rate_pct, window.ci_low_pct, window.ci_high_pct) == (None, None, None)
    assert (window.avg_ret_pct, window.edge_pct) == (None, None)
    assert window.avg_abs_ret_pct is not None


def test_too_few_samples_only_show_the_count(rig: Rig) -> None:
    rig.repo.upsert_bars_1m(bars(T0, 4 * 24 * 60))
    rig.repo.insert_sentinel_events(many(29))
    window = only(rig.fresh_block(T0 + 4 * DAY).rows, period="all").by_window[0]
    assert (window.filled, window.sample_tag) == (29, "insufficient")
    stats = window.model_dump(exclude={"window_h", "filled", "sample_tag"})
    assert set(stats.values()) == {None}


def test_all_period_survives_the_30_day_cleanup_of_the_p2_event_table(rig: Rig) -> None:
    """规格第 16 节：P2 的事件表清掉 30 天前的事件之后，「全部」周期的统计不减少。"""
    now = T0 + 60 * DAY
    rig.repo.upsert_bars_1m(flat(T0, T0 + 8 * DAY))
    old = [*many(40), sentinel(T0 + DAY, "one", rule_id="wave_phase", dir=0, severity="info")]
    recent = sentinel(now - 2 * DAY, "recent", rule_id="cvd_divergence")
    rig.repo.insert_sentinel_events([*old, recent])
    before = rig.fresh_block(now)
    assert rig.repo.prune_sentinel_events(now - 30 * DAY) == len(old)
    after = rig.fresh_block(now)
    assert [row for row in after.rows if row.period == "all"] == [
        row for row in before.rows if row.period == "all"
    ]
    assert only(after.rows, rule_id="price_spike", period="all").n == 40
    assert after == before


def test_old_events_only_count_towards_the_all_period(rig: Rig) -> None:
    now = T0 + 60 * DAY
    rig.repo.insert_sentinel_events([sentinel(T0, "a"), sentinel(now - DAY, "b")])
    rows = rig.fresh_block(now).rows
    assert {(r.period, r.n) for r in rows} == {("all", 2), ("30d", 1)}


def test_only_the_current_rule_version_is_published_and_never_mixed(rig: Rig) -> None:
    rig.repo.insert_sentinel_events(
        [sentinel(T0, "old", rule_version="sentinel-rules-v0"), sentinel(T0 + HOUR, "new")]
    )
    rows = rig.fresh_block(T0 + 2 * HOUR).rows
    assert {(r.rule_version, r.n) for r in rows} == {(VERSION, 1)}
    assert len(rig.registered()) == 2  # 旧版本照样登记，只是不下发


def test_macro_rules_are_current_under_their_own_rule_version(rig: Rig) -> None:
    """宏观哨兵有自己的规则文件：两个现行版本都下发，各记各的；它的旧版本同样不下发。"""
    macro, retired = "macro-sentinel-rules-v2", "macro-sentinel-rules-v1"
    rig.repo.insert_sentinel_events([
        sentinel(T0, "spike"),
        sentinel(T0 + HOUR, "soon", rule_id="macro_upcoming", rule_version=macro),
        sentinel(T0 + 2 * HOUR, "done", rule_id="macro_reaction", rule_version=macro),
        sentinel(T0 + HOUR, "old", rule_id="macro_upcoming", rule_version=retired),
    ])  # fmt: skip
    rows = rig.fresh_block(T0 + 3 * HOUR).rows
    assert {(r.rule_id, r.rule_version, r.n) for r in rows} == {
        ("price_spike", VERSION, 1), ("macro_upcoming", macro, 1), ("macro_reaction", macro, 1),
    }  # fmt: skip
    assert len(rig.registered()) == 4


# ---------------------------------------------------------------- 线上与回放分开
def test_events_rebuilt_from_history_are_replay_samples_not_live_ones(rig: Rig) -> None:
    """重启重建出来的历史事件不是线上真实触发的，不许算进线上那一栏。"""
    rebuilt, real = sentinel(T0, "rebuilt"), sentinel(T0 + HOUR, "real")
    rig.repo.insert_sentinel_events([rebuilt, real])
    rig.repo.mark_events_backfilled([rebuilt.id])
    now = T0 + 31 * DAY
    rows = rig.fresh_block(now).rows
    assert {(r.source, r.period, r.n) for r in rows} == {("live", "all", 1), ("replay", "all", 1)}
    # 标记随 P2 的事件表一起被清掉之后，仍然记得它是重建出来的
    rig.repo.prune_sentinel_events(now)
    assert rig.fresh_block(now).rows == rows


def replay_pair(ts_ms: int, key: str, ret: float = 1.0) -> tuple[OutcomeEvent, Outcome]:
    eid = sentinel(ts_ms, key).id
    event = OutcomeEvent(eid, "price_spike", VERSION, "market", 1, "warn", ts_ms, 1.0, "replay")
    return event, Outcome(eid, 24, ret, 2.0, -2.0, 1.0, 96, 96, ts_ms + 30 * HOUR)


def test_imported_long_replay_samples_stay_in_their_own_rows(rig: Rig) -> None:
    rig.store.upsert_replay_outcomes([replay_pair(T0 - 90 * DAY + i * DAY, f"r{i}")
                                      for i in range(40)])  # fmt: skip
    rig.repo.insert_sentinel_events([sentinel(T0, "live")])
    rows = rig.fresh_block(T0 + HOUR).rows
    replay = only(rows, source="replay", period="all")
    assert (replay.n, replay.by_window[2].filled, replay.by_window[2].win_rate_pct) == (40, 40, 100)
    assert replay.by_window[2].edge_pct is None  # 回放时段没有同期基准，不拿线上的凑数
    assert only(rows, source="live", period="all").n == 1


def cells(block: SentinelStatsBlock, source: str) -> dict[tuple[str, int], BaselineRow]:
    return {(b.period, b.window_h): b for b in block.baseline if b.source == source}


def test_imported_samples_are_compared_with_their_own_stretch_of_history(rig: Rig) -> None:
    """回放那段历史平均涨 0.4%，线上这段每格都不动：回放只减自己那段的。"""
    first = T0 - 90 * DAY
    pairs = [replay_pair(first + i * DAY, f"r{i}") for i in range(40)]
    sums = {h: WindowSums(100, 60, 40.0, 90.0) for h in (1, 4, 24, 72)}
    kept = ReplayBaseline("outcomes-v1", "h", first, first + 45 * DAY, sums)
    save_replay_baseline(rig.store, [outcome for _, outcome in pairs], kept, T0)
    rig.store.replace_replay_outcomes(pairs)
    rig.repo.upsert_bars_1m(flat(T0, T0 + 3 * DAY))
    rig.repo.insert_sentinel_events([sentinel(T0, "live")])
    block = rig.fresh_block(T0 + 3 * DAY)
    replay, live = cells(block, "replay"), cells(block, "live")
    assert {key[0] for key in replay} == {"all"}  # 近 30 日没有回放样本，不给那几格
    assert (replay["all", 24].n, replay["all", 24].up_share_pct) == (100, 60)
    assert replay["all", 24].avg_ret_pct == pytest.approx(0.4)
    assert live["all", 24].avg_ret_pct == 0
    assert live["all", 24].n > 0
    row = only(block.rows, source="replay", period="all")
    assert row.by_window[2].edge_pct == pytest.approx(1.0 - 0.4)


def test_rebuilt_events_are_compared_with_the_slots_between_them(rig: Rig) -> None:
    rig.repo.upsert_bars_1m(bars(T0, 5 * 24 * 60, 100_000.0))  # 每分钟 +1
    rebuilt = many(30, price=None)
    rig.repo.insert_sentinel_events(rebuilt)
    rig.repo.mark_events_backfilled([event.id for event in rebuilt])
    block = rig.fresh_block(T0 + 5 * DAY)
    assert all(b.n == 0 for b in cells(block, "live").values())  # 没有线上事件，线上就没有基准
    slots = [ts for ts in range(T0, T0 + 5 * DAY, 4 * HOUR)
             if rebuilt[0].ts_ms <= ts <= rebuilt[-1].ts_ms]  # fmt: skip
    assert cells(block, "replay")["all", 1].n == len(slots)
    window = only(block.rows, source="replay", period="all").by_window[0]
    assert window.avg_ret_pct is not None
    assert window.edge_pct == pytest.approx(
        window.avg_ret_pct - (cells(block, "replay")["all", 1].avg_ret_pct or 0), abs=1e-3
    )


def test_no_replay_sample_publishes_no_replay_baseline(rig: Rig) -> None:
    rig.repo.upsert_bars_1m(flat(T0, T0 + 3 * DAY))
    rig.repo.insert_sentinel_events([sentinel(T0, "live")])
    block = rig.fresh_block(T0 + 3 * DAY)
    assert cells(block, "replay") == {}
    assert len(cells(block, "live")) == 8


def test_an_import_without_a_baseline_shows_no_edge_instead_of_a_partial_one(rig: Rig) -> None:
    """早先导入的样本没有带基准：重建那部分的基准只盖得住一小段，也不能拿来充数。"""
    now = T0 + 5 * DAY
    rig.repo.upsert_bars_1m(flat(T0, now))
    rebuilt = sentinel(T0 + DAY, "rebuilt")
    rig.repo.insert_sentinel_events([rebuilt])
    rig.repo.mark_events_backfilled([rebuilt.id])
    rig.store.replace_replay_outcomes([replay_pair(T0 - 90 * DAY + i * DAY, f"r{i}")
                                       for i in range(40)])  # fmt: skip
    block = rig.fresh_block(now)
    assert cells(block, "replay") == {}
    row = only(block.rows, source="replay", period="all")
    assert (row.n, row.by_window[2].edge_pct) == (41, None)


def test_long_replay_replaces_rebuilt_events_of_the_same_period(rig: Rig) -> None:
    """同一段历史重放了两遍不算两份样本。"""
    inside, outside = sentinel(T0 + HOUR, "in"), sentinel(T0 + 9 * DAY, "out")
    rig.repo.insert_sentinel_events([inside, outside])
    rig.repo.mark_events_backfilled([inside.id, outside.id])
    same = replay_pair(T0 + HOUR, "in")
    rig.store.upsert_replay_outcomes([replay_pair(T0, "a"), same, replay_pair(T0 + DAY, "b")])
    row = only(rig.fresh_block(T0 + 40 * DAY).rows, source="replay", period="all")
    assert row.n == 4  # a、in（只算一次）、b、out


def test_older_long_replay_sharing_ids_with_rebuilt_events_does_not_break_the_block(
    rig: Rig,
) -> None:
    """升哨兵规则版本之后，旧版长回放与重建事件可能是同一条（id 相同）：旧样本整份不看。"""
    rig.repo.upsert_bars_1m(flat(T0, T0 + 3 * DAY))
    same = sentinel(T0 + HOUR, "same")
    rig.repo.insert_sentinel_events([same])
    rig.repo.mark_events_backfilled([same.id])
    event, outcome = replay_pair(T0 + HOUR, "same", ret=9.0)
    rig.store.upsert_replay_outcomes([(replace(event, rule_version="v0"), outcome)])
    row = only(rig.fresh_block(T0 + 3 * DAY).rows, source="replay", period="all")
    assert (row.rule_version, row.n, row.by_window[2].filled) == (VERSION, 1, 1)


def test_long_replay_of_an_older_rule_version_does_not_hide_rebuilt_events(rig: Rig) -> None:
    rebuilt = sentinel(T0 + HOUR, "in")
    rig.repo.insert_sentinel_events([rebuilt])
    rig.repo.mark_events_backfilled([rebuilt.id])
    stale = [replay_pair(T0, "a"), replay_pair(T0 + DAY, "b")]
    rig.store.upsert_replay_outcomes(
        [(replace(event, rule_version="sentinel-rules-v0"), found) for event, found in stale]
    )
    rows = rig.fresh_block(T0 + 40 * DAY).rows
    assert [(r.source, r.rule_version, r.n) for r in rows] == [("replay", VERSION, 1)]


# ---------------------------------------------------------------- 出块
def test_block_goes_out_every_900_seconds_and_right_after_a_restart(rig: Rig) -> None:
    result = rig.run(T0)
    assert dict(result.cadences) == {BLOCK: 900}
    assert result.patched == {}
    for minute in range(1, 14):
        assert rig.run(T0 + minute * MIN) == NOTHING
    rig.block(T0 + 15 * MIN)
    assert rig.run(T0 + 16 * MIN) == NOTHING
    rig.fresh_block(T0 + 17 * MIN)


def test_an_empty_history_still_publishes_a_valid_block_without_zeros(rig: Rig) -> None:
    block = rig.block(T0)
    assert block.rows == ()
    assert block.rule_version == "outcomes-v1"
    assert block.windows_h == (1, 4, 24, 72)
    assert len(block.baseline) == 8
    assert {(b.n, b.up_share_pct, b.avg_ret_pct, b.avg_abs_ret_pct) for b in block.baseline} == {
        (0, None, None, None)
    }


def test_a_storage_failure_loses_nothing_and_is_retried_next_cycle(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> Any:
        raise StorageError("磁盘满了")

    event = sentinel(T0)
    with monkeypatch.context() as patch:
        patch.setattr(rig.store, "outcomes", broken, raising=False)
        with pytest.raises(StorageError):
            rig.run(T0, [event])
    assert rig.registered() == {event.id}
    assert rig.block(T0 + MIN).rows[0].n == 1


def test_the_same_moment_gives_the_same_block_whatever_came_later(
    repo: MarketRepo, store: P4Store, settings: Settings
) -> None:
    """截断重算：T 之后的事件、K 线、结果都不影响 T 时刻的块。"""
    at = T0 + 3 * DAY
    rig = Rig(repo, store, settings)
    repo.upsert_bars_1m(bars(T0, 3 * 24 * 60))
    repo.insert_sentinel_events(many(34))
    first = rig.fresh_block(at)
    repo.upsert_bars_1m(flat(at, at + 4 * DAY, 1.0))
    repo.insert_sentinel_events([sentinel(at + HOUR, "later")])
    rig.fresh_block(at + 4 * DAY)
    assert rig.fresh_block(at) == first


def test_rows_beyond_the_cap_drop_the_smallest_samples(
    repo: MarketRepo, store: P4Store, settings: Settings, tmp_path: Path
) -> None:
    rig = Rig(repo, store, with_rules(settings, tmp_path, max_rows=2))
    events = [sentinel(T0 + i * MIN, f"{rule}{i}", rule_id=rule)
              for n, rule in enumerate(("a", "b", "c"), start=1) for i in range(n)]  # fmt: skip
    repo.insert_sentinel_events(events)
    rows = rig.fresh_block(T0 + HOUR).rows
    assert [(r.rule_id, r.n) for r in rows] == [("c", 3), ("c", 3)]
