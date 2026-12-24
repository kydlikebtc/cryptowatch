"""回放样本自己的基准：汇总可相加、存取不走样、只算自己的时段、近 30 日不拿几年的平均冒充。"""

from __future__ import annotations

import pytest

from market.p4.outcomes_replay import (
    ReplayBaseline,
    WindowSums,
    baseline_key,
    load_replay_baseline,
    measure,
    replay_stats,
    save_replay_baseline,
)
from market.p4.storage import P4Store
from quant.labels import Label
from quant.outcomes import BaselineStat, Outcome, OutcomeEvent, load_outcome_rules
from quant.series import DAY_MS, HOUR_MS, TF_MS, Bar

from ..helpers import T0

RULES = load_outcome_rules()
NOW = T0 + 100 * DAY_MS
RECENT = NOW - RULES.recent_days * DAY_MS
STEP = TF_MS["15m"]


def event(ts_ms: int) -> OutcomeEvent:
    return OutcomeEvent(f"e{ts_ms}", "r", "v1", "market", 1, "warn", ts_ms, 1.0, "replay")


def label(ts_ms: int, ret: float) -> Label:
    return Label(ts_ms, 1, 1.0, ret, 0.0, 0.0, 4, 4)


def outcome(key: str, ret: float = 1.0, window_h: int = 1) -> Outcome:
    return Outcome(key, window_h, ret, 2.0, -2.0, 1.0, 4, 4, NOW)


SAMPLES = (outcome("a"), outcome("b", 0.1 + 0.2))


def baseline(from_ms: int, to_ms: int, sums: WindowSums | None = None) -> ReplayBaseline:
    cells = sums or WindowSums.of([1.0, -3.0])
    return ReplayBaseline(RULES.rule_version, "h", from_ms, to_ms,
                          dict.fromkeys(RULES.windows_h, cells))  # fmt: skip


def cell(stats: tuple[BaselineStat, ...], period: str, window_h: int = 1) -> BaselineStat:
    (found,) = [s for s in stats if (s.period, s.window_h) == (period, window_h)]
    return found


# ---------------------------------------------------------------- 汇总
def test_sums_add_up_to_the_statistics_of_the_joined_sample() -> None:
    parts = WindowSums.of([1.0, -2.0]) + WindowSums.of([3.0, 0.0])
    stat = parts.stat("all", 4)
    assert stat == BaselineStat("all", 4, 4, 50.0, 0.5, 1.5)  # 0 不算涨


def test_no_sample_is_unknown_not_zero() -> None:
    assert WindowSums.of([]).stat("30d", 1) == BaselineStat("30d", 1, 0, None, None, None)


# ---------------------------------------------------------------- 存取
def test_the_stored_text_round_trips(store: P4Store) -> None:
    saved = baseline(T0, T0 + DAY_MS)
    save_replay_baseline(store, SAMPLES, saved, NOW)
    assert load_replay_baseline(store, reversed(SAMPLES), RULES) == saved


@pytest.mark.parametrize(
    "changed", [SAMPLES[:1], (*SAMPLES, outcome("c")), (outcome("a", 1.5), SAMPLES[1]),
                (outcome("a", window_h=4), SAMPLES[1]), ()],
)  # fmt: skip
def test_another_batch_of_samples_never_gets_this_baseline(
    changed: tuple[Outcome, ...], store: P4Store
) -> None:
    save_replay_baseline(store, SAMPLES, baseline(T0, NOW), NOW)
    assert load_replay_baseline(store, changed, RULES) is None


@pytest.mark.parametrize(
    "raw", ["{", "[]", "{}", '{"windows": {"1": [1]}}', '{"windows": 3, "rule_version": "x"}']
)
def test_unreadable_text_means_no_baseline(raw: str, store: P4Store) -> None:
    store.kv_set(baseline_key(SAMPLES), raw, NOW)
    assert load_replay_baseline(store, SAMPLES, RULES) is None


def test_a_baseline_of_older_outcome_rules_is_not_used(store: P4Store) -> None:
    assert load_replay_baseline(store, SAMPLES, RULES) is None  # 从未导入过
    old = ReplayBaseline("outcomes-v0", "h", T0, NOW, {1: WindowSums.of([1.0])})
    save_replay_baseline(store, SAMPLES, old, NOW)
    assert load_replay_baseline(store, SAMPLES, RULES) is None


# ---------------------------------------------------------------- 逐格计算
def test_a_slot_counts_only_if_its_window_ends_inside_the_span() -> None:
    """时段右端是封条：窗口恰好走到右端的格算，再晚一格就不算。"""
    first = T0 - T0 % (4 * HOUR_MS)
    bars = [Bar(t, t + STEP, 1.0, 1.0, 1.0, 1.0, 1.0, None, None, 1.0)
            for t in range(first - DAY_MS, first + 3 * DAY_MS, STEP)]  # fmt: skip
    ends = {over: measure(bars, (first, first + 8 * HOUR_MS - over), RULES, "h") for over in (0, 1)}
    assert ends[0].windows[4].n == ends[1].windows[4].n + 1
    assert ends[0].windows[72].n == 0
    assert (ends[0].from_ms, ends[0].to_ms) == (first, first + 8 * HOUR_MS)


# ---------------------------------------------------------------- 两段合成一个
def test_no_replay_sample_gives_no_baseline_at_all() -> None:
    assert replay_stats([], {}, None, NOW, RULES) == ()


def test_rebuilt_events_use_the_slots_between_the_first_and_last_of_them() -> None:
    events = [event(RECENT + 2 * DAY_MS), event(RECENT + DAY_MS)]
    inside = [label(RECENT + DAY_MS, 1.0), label(RECENT + 2 * DAY_MS, 2.0)]
    outside = [label(RECENT + DAY_MS - 1, 50.0), label(RECENT + 2 * DAY_MS + 1, 50.0)]
    stats = replay_stats(events, {1: [*inside, *outside]}, None, NOW, RULES)
    assert len(stats) == 2 * len(RULES.windows_h)
    for period in ("30d", "all"):
        assert (cell(stats, period).n, cell(stats, period).avg_ret_pct) == (2, 1.5)
        assert cell(stats, period, 72) == BaselineStat(period, 72, 0, None, None, None)


def test_events_exactly_30_days_old_only_belong_to_the_whole_period() -> None:
    stats = replay_stats([event(RECENT)], {1: [label(RECENT, 1.0)]}, None, NOW, RULES)
    assert {s.period for s in stats} == {"all"}


def test_the_long_replay_and_the_rebuilt_part_are_added_without_overlap() -> None:
    long = baseline(T0, T0 + 10 * DAY_MS)  # n=2，和 -2
    events = [event(T0 - DAY_MS), event(RECENT + DAY_MS)]
    labels = [label(T0 + DAY_MS, 100.0), label(RECENT + DAY_MS, 5.0)]  # 第一格长回放已经算过
    stats = replay_stats(events, {1: labels}, long, NOW, RULES)
    assert (cell(stats, "all").n, cell(stats, "all").avg_ret_pct) == (3, 1.0)
    assert (cell(stats, "30d").n, cell(stats, "30d").avg_ret_pct) == (1, 5.0)


def test_a_long_replay_alone_has_no_recent_baseline() -> None:
    stats = replay_stats([], {}, baseline(T0, RECENT), NOW, RULES)
    assert {s.period for s in stats} == {"all"}
    assert cell(stats, "all").n == 2


@pytest.mark.parametrize(("to_ms", "given"), [(RECENT, True), (RECENT + 1, False)])
def test_a_long_replay_reaching_into_the_last_30_days_hides_the_recent_baseline(
    to_ms: int, given: bool
) -> None:
    events = [event(NOW - DAY_MS)]
    stats = replay_stats(events, {1: [label(NOW - DAY_MS, 1.0)]}, baseline(T0, to_ms), NOW, RULES)
    assert ("30d" in {s.period for s in stats}) is given
    assert "all" in {s.period for s in stats}
