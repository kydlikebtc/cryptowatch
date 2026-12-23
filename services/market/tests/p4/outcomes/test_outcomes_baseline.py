"""无条件基准：与线上事件同期、每格只算一次、1m 条清掉后仍在、缺数据不硬凑。"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from market.p4.outcomes_baseline import BaselineLabels, WindowBars, window_bars
from market.p4.reader import MarketReader
from market.p4.storage import P4Store
from market.storage.repo import MarketRepo
from quant.outcomes import baseline_stats, load_outcome_rules
from quant.series import Bar

from ..helpers import DAY, HOUR, MIN, SYMBOL, T0, bars
from .rig import PARAMS, SETTLE, flat

RULES = load_outcome_rules()


@dataclass
class Counting:
    """记下读过哪些窗口。"""

    repo: MarketRepo
    store: P4Store
    asked: list[tuple[int, int]] = field(default_factory=list)

    def at(self, now_ms: int) -> WindowBars:
        read = window_bars(MarketReader(self.repo, self.store, SYMBOL, now_ms, PARAMS), RULES)

        def spy(t_ms: int, window_h: int) -> tuple[Bar, ...]:
            self.asked.append((t_ms, window_h))
            return read(t_ms, window_h)

        return spy


@pytest.fixture
def source(repo: MarketRepo, store: P4Store) -> Counting:
    return Counting(repo, store)


def grid(labels: BaselineLabels, source: Counting, start_ms: int, now_ms: int, *,
         settled: bool = True) -> dict[int, list[int]]:  # fmt: skip
    got = labels.refresh(source.at(now_ms), start_ms, now_ms, settled=settled)
    return {window_h: [label.t_ms for label in found] for window_h, found in got.items()}


def test_covers_every_finished_official_slot_since_the_first_event(
    repo: MarketRepo, store: P4Store, source: Counting
) -> None:
    repo.upsert_bars_1m(bars(T0, 2 * 24 * 60))
    first_event, now = T0 + 5 * HOUR, T0 + DAY + SETTLE
    got = grid(BaselineLabels(store, RULES), source, first_event, now)
    assert got[4] == [T0 + h * HOUR for h in (8, 12, 16, 20)]
    assert got[24] == []
    assert got[1] == [T0 + h * HOUR for h in (8, 12, 16, 20)]


def test_a_slot_exactly_at_the_first_event_counts(
    repo: MarketRepo, store: P4Store, source: Counting
) -> None:
    repo.upsert_bars_1m(bars(T0, 60))
    got = grid(BaselineLabels(store, RULES), source, T0, T0 + HOUR + SETTLE)
    assert got[1] == [T0]
    early = grid(BaselineLabels(store, RULES), source, T0, T0 + HOUR + SETTLE - 1)
    assert early[1] == []


def test_entry_is_the_first_open_after_the_slot(
    repo: MarketRepo, store: P4Store, source: Counting
) -> None:
    repo.upsert_bars_1m(bars(T0, 60))
    now = T0 + HOUR + SETTLE
    labels = BaselineLabels(store, RULES).refresh(source.at(now), T0, now, settled=True)
    (label,) = labels[1]
    assert label.entry_px == 100_000
    assert label.ret_pct == pytest.approx((100_059 / 100_000 - 1) * 100)


def test_each_slot_is_computed_once_and_survives_a_restart_and_the_bar_cleanup(
    repo: MarketRepo, store: P4Store, source: Counting
) -> None:
    """1m 条只留 220 天，事件副本一直留着：基准若每次重算，会比事件少掉早期那一段。"""
    repo.upsert_bars_1m(bars(T0, 40 * 24 * 60, 50_000.0))
    now = T0 + 40 * DAY
    labels = BaselineLabels(store, RULES)
    want = labels.refresh(source.at(now), T0, now, settled=True)
    assert len(want[1]) == 40 * 6
    asked = len(source.asked)
    assert labels.refresh(source.at(now), T0, now, settled=True) == want
    assert len(source.asked) == asked
    repo.prune_before(now)
    again = BaselineLabels(store, RULES)
    assert again.refresh(source.at(now), T0, now, settled=True) == want
    assert len(source.asked) == asked
    assert baseline_stats(want, now, RULES)[0].n == 30 * 6 - 1  # 近 30 日左开：恰好 30 天前那格不算


def test_missing_data_is_retried_until_the_deadline_then_left_out(
    repo: MarketRepo, store: P4Store, source: Counting
) -> None:
    labels = BaselineLabels(store, RULES)
    due = T0 + HOUR + SETTLE
    assert grid(labels, source, T0, due)[1] == []
    repo.upsert_bars_1m(flat(T0, T0 + HOUR))
    assert grid(labels, source, T0, due + HOUR)[1] == [T0]
    late = T0 + 4 * HOUR + HOUR + SETTLE + 48 * HOUR + 1
    assert T0 + 4 * HOUR not in grid(labels, source, T0, late)[1]
    source.asked.clear()
    grid(labels, source, T0, late + MIN)
    assert (T0 + 4 * HOUR, 1) not in source.asked  # 过了期限的不再反复读库


def test_nothing_is_written_off_while_the_backfill_is_running(
    repo: MarketRepo, store: P4Store, source: Counting
) -> None:
    labels, now = BaselineLabels(store, RULES), T0 + 10 * DAY
    assert grid(labels, source, T0, now, settled=False)[1] == []
    repo.upsert_bars_1m(flat(T0, now))
    assert len(grid(labels, source, T0, now)[1]) == 60


def test_an_earlier_first_event_extends_the_baseline_backwards(
    repo: MarketRepo, store: P4Store, source: Counting
) -> None:
    repo.upsert_bars_1m(flat(T0 - 40 * DAY, T0))
    labels = BaselineLabels(store, RULES)
    assert len(grid(labels, source, T0 - DAY, T0)[1]) == 6
    assert len(grid(labels, source, T0 - 40 * DAY, T0)[1]) == 240
    assert len(grid(labels, source, T0 - DAY, T0)[1]) == 6  # 起点往后挪：早于起点的不参与


def test_unreadable_cache_is_recomputed_not_trusted(
    repo: MarketRepo, store: P4Store, source: Counting
) -> None:
    repo.upsert_bars_1m(flat(T0, T0 + HOUR))
    now = T0 + HOUR + SETTLE
    want = grid(BaselineLabels(store, RULES), source, T0, now)
    for rotten in ("不是 JSON", '{"a": 1}', "[[1, 2]]", '[["x", 1, 1, 1, 1, 1, 1]]'):
        store.kv_set("outcomes.baseline:outcomes-v1:1h:2026-12", rotten, now)
        assert grid(BaselineLabels(store, RULES), source, T0, now) == want


def test_labels_of_another_rule_version_are_not_reused(
    repo: MarketRepo, store: P4Store, source: Counting
) -> None:
    repo.upsert_bars_1m(flat(T0, T0 + HOUR))
    now = T0 + HOUR + SETTLE
    grid(BaselineLabels(store, RULES), source, T0, now)
    source.asked.clear()
    other = RULES.model_copy(update={"rule_version": "outcomes-v2"})
    grid(BaselineLabels(store, other), source, T0, now)
    assert (T0, 1) in source.asked
