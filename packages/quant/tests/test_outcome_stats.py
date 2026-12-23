"""聚合：顺向口径、样本分级、有效样本、基准差、来源与版本隔离、截断重算。"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import asdict, replace
from typing import Any, Literal

import pytest

from contract import sentinel_stats as block
from quant.labels import Label
from quant.outcomes import (
    BaselineStat,
    Outcome,
    OutcomeEvent,
    StatsRow,
    WindowStats,
    aggregate,
    baseline_stats,
    load_outcome_rules,
)
from quant.series import DAY_MS, HOUR_MS, OFFICIAL_STEP_MS
from quant.stats.wilson import wilson_interval

from .label_bars import T

RULES = load_outcome_rules()
NOW = T + 100 * DAY_MS
RECENT = NOW - 30 * DAY_MS
Dir = Literal[1, -1, 0]


def _event(i: int, ts_ms: int, dir_: Dir = 1, **changes: Any) -> OutcomeEvent:
    base = OutcomeEvent(
        event_id=f"{i:016x}", rule_id="box_breakout", rule_version="v1", cat="structure",
        dir=dir_, severity="warn", ts_ms=ts_ms, price=100.0, source="live",
    )  # fmt: skip
    return replace(base, **changes)


def _outcome(event: OutcomeEvent, window_h: int, ret: float, **changes: Any) -> Outcome:
    base = Outcome(
        event_id=event.event_id, window_h=window_h, ret_pct=ret, mfe_pct=ret + 1.0,
        mae_pct=ret - 2.0, entry_px=100.0, used=1, expected=1,
        filled_ms=event.ts_ms + (window_h + 1) * HOUR_MS,
    )  # fmt: skip
    return replace(base, **changes)


def _events(count: int, dir_: Dir = 1, *, gap_h: int = 5, first_id: int = 0, **changes: Any
) -> list[OutcomeEvent]:  # fmt: skip
    start = NOW - 20 * DAY_MS
    return [
        _event(first_id + i, start + i * gap_h * HOUR_MS, dir_, **changes) for i in range(count)
    ]


def _aggregate(
    events: Sequence[OutcomeEvent], outcomes: Sequence[Outcome],
    baseline: Sequence[BaselineStat] = (), now_ms: int = NOW,
) -> tuple[StatsRow, ...]:  # fmt: skip
    return aggregate(events, outcomes, baseline, now_ms, RULES)


def _row(rows: Sequence[StatsRow], period: str = "all", **keys: Any) -> StatsRow:
    found = [
        r for r in rows if r.period == period and all(getattr(r, k) == v for k, v in keys.items())
    ]
    assert len(found) == 1
    return found[0]


def _cell(row: StatsRow, window_h: int) -> WindowStats:
    return next(w for w in row.by_window if w.window_h == window_h)


def _base(avg: float, window_h: int = 4) -> tuple[BaselineStat, ...]:
    return (
        BaselineStat("30d", window_h, 180, 52.0, avg / 2, 1.0),
        BaselineStat("all", window_h, 600, 52.0, avg, 1.0),
    )


# ---------------------------------------------------------------- 顺向口径

RETS = [float(i % 5) - 1.5 for i in range(40)]
"""−1.5、−0.5、0.5、1.5、2.5 循环 8 次：上涨占比 60%，均值 0.5，中位数 0.5，平均 |ret| 1.3。"""


def test_long_events_hand_computed() -> None:
    events = _events(40)
    outcomes = [_outcome(e, 4, r) for e, r in zip(events, RETS, strict=True)]
    cell = _cell(_row(_aggregate(events, outcomes, _base(0.2))), 4)
    assert (cell.filled, cell.n_eff, cell.sample_tag) == (40, 40, "low_confidence")
    assert cell.win_rate_pct == pytest.approx(60)
    assert cell.avg_ret_pct == pytest.approx(0.5)
    assert cell.med_ret_pct == pytest.approx(0.5)
    assert cell.avg_mfe_pct == pytest.approx(1.5)
    assert cell.avg_mae_pct == pytest.approx(-1.5)
    assert cell.avg_abs_ret_pct == pytest.approx(1.3)
    assert cell.edge_pct == pytest.approx(0.3)
    assert cell.cluster_share_pct == 0
    # Wilson(24, 40)，独立手算：z² = 3.841459，中心 0.591238，半宽 0.145279。
    assert (cell.ci_low_pct, cell.ci_high_pct) == pytest.approx((44.59589, 73.65167), abs=1e-4)


def test_short_events_win_when_price_falls() -> None:
    events = _events(40, -1)
    outcomes = [_outcome(e, 4, r) for e, r in zip(events, RETS, strict=True)]
    cell = _cell(_row(_aggregate(events, outcomes, _base(0.2))), 4)
    assert cell.win_rate_pct == pytest.approx(40)
    assert cell.avg_ret_pct == pytest.approx(-0.5)
    assert cell.med_ret_pct == pytest.approx(-0.5)
    assert cell.avg_mfe_pct == pytest.approx(1.5), "做空的最大有利 = −(做多的最大不利)"
    assert cell.avg_mae_pct == pytest.approx(-1.5)
    assert cell.avg_abs_ret_pct == pytest.approx(1.3)
    # 顺向均值 − dir × 基准 = −0.5 − (−1) × 0.2：大盘本来就在涨，做空要扣掉这部分逆风。
    assert cell.edge_pct == pytest.approx(-0.3)


def test_zero_return_is_not_a_win_in_either_direction() -> None:
    directions: tuple[Dir, Dir] = (1, -1)
    for direction in directions:
        events = _events(30, direction)
        cell = _cell(_row(_aggregate(events, [_outcome(e, 1, 0.0) for e in events])), 1)
        assert (cell.win_rate_pct, cell.ci_low_pct) == (0, 0)


def test_undirected_events_have_no_win_rate() -> None:
    events = _events(40, 0)
    outcomes = [_outcome(e, 4, r) for e, r in zip(events, RETS, strict=True)]
    cell = _cell(_row(_aggregate(events, outcomes, _base(0.2))), 4)
    assert (cell.win_rate_pct, cell.ci_low_pct, cell.ci_high_pct) == (None, None, None)
    assert (cell.avg_ret_pct, cell.med_ret_pct, cell.edge_pct) == (None, None, None)
    assert cell.avg_abs_ret_pct == pytest.approx(1.3)
    assert (cell.avg_mfe_pct, cell.avg_mae_pct) == pytest.approx((1.5, -1.5))
    assert (cell.n_eff, cell.cluster_share_pct) == (40, 0)


def test_edge_needs_a_baseline() -> None:
    events = _events(30)
    outcomes = [_outcome(e, 4, 1.0) for e in events]
    empty = (BaselineStat("30d", 4, 0, None, None, None), BaselineStat("all", 4, 0, None, None,
             None))  # fmt: skip
    baselines: tuple[tuple[BaselineStat, ...], ...] = ((), _base(0.2, window_h=24), empty)
    for baseline in baselines:
        cell = _cell(_row(_aggregate(events, outcomes, baseline)), 4)
        assert (cell.avg_ret_pct, cell.edge_pct) == (1.0, None)


# ---------------------------------------------------------------- 样本分级与有效样本


@pytest.mark.parametrize(
    ("filled", "tag"),
    [(29, "insufficient"), (30, "low_confidence"), (99, "low_confidence"), (100, "ok")],
)
def test_sample_tag_boundaries(filled: int, tag: str) -> None:
    events = _events(120, gap_h=1)
    outcomes = [_outcome(e, 1, 1.0) for e in events[:filled]]
    row = _row(_aggregate(events, outcomes))
    cell = _cell(row, 1)
    assert (row.n, cell.filled, cell.sample_tag) == (120, filled, tag)
    stats = {k: v for k, v in asdict(cell).items() if k not in ("window_h", "filled", "sample_tag")}
    if tag == "insufficient":
        assert set(stats.values()) == {None}, "样本不足时一个统计值都不许给"
    else:
        assert stats["win_rate_pct"] == 100


def test_unfilled_events_count_in_n_only() -> None:
    row = _row(_aggregate(_events(3), []))
    assert row.n == 3
    assert [(w.window_h, w.filled) for w in row.by_window] == [(1, 0), (4, 0), (24, 0), (72, 0)]


def test_clustered_events_shrink_the_effective_sample_and_widen_the_interval() -> None:
    """每 5 小时一次、24 小时窗口：要隔 25 小时才能再选一次，40 次里只有 8 次互不重叠。"""
    events = _events(40, gap_h=5)
    outcomes = [_outcome(e, 24, r) for e, r in zip(events, RETS, strict=True)]
    cell = _cell(_row(_aggregate(events, outcomes)), 24)
    assert (cell.filled, cell.n_eff, cell.cluster_share_pct) == (40, 8, 100)
    interval = wilson_interval(0.6 * 8, 8)
    assert interval is not None
    assert (cell.ci_low_pct, cell.ci_high_pct) == pytest.approx(
        (interval[0] * 100, interval[1] * 100)
    )
    assert cell.win_rate_pct == pytest.approx(60), "胜率本身仍用全部已回填样本"


def test_effective_sample_only_counts_filled_events() -> None:
    events = _events(60, gap_h=5)
    cell = _cell(_row(_aggregate(events, [_outcome(e, 4, 1.0) for e in events[::2]])), 4)
    assert (cell.filled, cell.n_eff) == (30, 30)


# ---------------------------------------------------------------- 聚合键与周期


def test_versions_sources_directions_and_severities_never_mix() -> None:
    variants: list[dict[str, Any]] = [
        {}, {"rule_version": "v2"}, {"source": "replay"}, {"dir": -1}, {"severity": "alert"},
        {"rule_id": "price_spike"},
    ]  # fmt: skip
    events = [
        event
        for k, changes in enumerate(variants)
        for event in _events(30 + k, first_id=1000 * k, **changes)
    ]
    outcomes = [_outcome(e, 1, 1.0) for e in events]
    rows = [r for r in _aggregate(events, outcomes) if r.period == "all"]
    assert sorted(r.n for r in rows) == [30, 31, 32, 33, 34, 35]
    assert all(_cell(r, 1).filled == r.n for r in rows)
    short = next(r for r in rows if r.dir == -1)
    assert _cell(short, 1).win_rate_pct == 0


def test_recent_period_is_a_strict_thirty_day_window() -> None:
    events = [_event(1, RECENT), _event(2, RECENT + 1), _event(3, NOW), _event(4, T)]
    rows = _aggregate(events, [])
    assert (_row(rows, "30d").n, _row(rows, "all").n) == (2, 4)


def test_groups_without_events_in_a_period_have_no_row() -> None:
    rows = _aggregate([_event(1, T)], [])
    assert [(r.period, r.n) for r in rows] == [("all", 1)]
    assert _aggregate([], []) == ()


def test_rows_are_sorted_by_n_then_key() -> None:
    events = [
        *_events(2, first_id=0, rule_id="b"),
        *_events(2, first_id=10, rule_id="a"),
        *_events(5, first_id=20, rule_id="c"),
    ]
    rows = _aggregate(events, [])
    assert [(r.rule_id, r.period, r.n) for r in rows] == [
        ("c", "30d", 5), ("c", "all", 5), ("a", "30d", 2), ("a", "all", 2), ("b", "30d", 2),
        ("b", "all", 2),
    ]  # fmt: skip
    assert _aggregate(list(reversed(events)), []) == rows, "结果与输入顺序无关"


def test_system_events_and_unknown_outcomes_are_ignored() -> None:
    events = _events(3)
    system = _event(99, NOW - HOUR_MS, cat="system")
    stranger = _outcome(_event(500, NOW - DAY_MS), 1, 1.0)
    assert _aggregate([*events, system], [stranger]) == _aggregate(events, [])


def test_colliding_ids_are_refused_instead_of_mixed_up() -> None:
    """事件 id 可重算：回放撞上线上同一时刻的事件会得到相同 id，混在一起就分不清是谁的结果。"""
    live = _event(1, NOW - DAY_MS)
    with pytest.raises(ValueError, match="event_id"):
        _aggregate([live, replace(live, source="replay")], [])
    twice = [_outcome(live, 1, 1.0), _outcome(live, 1, -1.0)]
    with pytest.raises(ValueError, match="重复"):
        _aggregate([live], twice)


def test_statistics_at_an_earlier_moment_only_use_what_was_known_then() -> None:
    """截断重算：把当时还不存在的事件与结果删掉，同一时刻的统计逐值相同。"""
    events = _events(80, gap_h=3)
    outcomes = [_outcome(e, w, float(i % 7) - 3) for i, e in enumerate(events) for w in (1, 24)]
    then = events[50].ts_ms + 30 * 60_000
    known_events = [e for e in events if e.ts_ms <= then]
    known_outcomes = [o for o in outcomes if o.filled_ms <= then]
    full = _aggregate(events, outcomes, now_ms=then)
    assert full == _aggregate(known_events, known_outcomes, now_ms=then)
    row = _row(full)
    assert (row.n, _cell(row, 1).filled, _cell(row, 24).filled) == (51, 50, 42)


# ---------------------------------------------------------------- 无条件基准


def _labels(rets: Sequence[float], *, last_ms: int, window_h: int) -> list[Label]:
    n = len(rets)
    return [
        Label(last_ms - (n - 1 - i) * OFFICIAL_STEP_MS, window_h, 100.0, r, r, r, 1, 1)
        for i, r in enumerate(rets)
    ]


def test_baseline_hand_computed() -> None:
    last = NOW // OFFICIAL_STEP_MS * OFFICIAL_STEP_MS - 4 * HOUR_MS
    rets = [2.0, -1.0, 0.0, 3.0] * 100  # 400 格，约 66 天
    labels = _labels(rets, last_ms=last, window_h=4)
    stats = baseline_stats({4: labels}, NOW, RULES)
    assert [(b.period, b.window_h) for b in stats] == [
        (period, w) for period in ("30d", "all") for w in (1, 4, 24, 72)
    ]
    by_key = {(b.period, b.window_h): b for b in stats}
    whole = by_key["all", 4]
    assert (whole.n, whole.up_share_pct, whole.avg_ret_pct, whole.avg_abs_ret_pct) == (
        400, 50, 1.0, 1.5,
    )  # fmt: skip
    recent = [x.ret_pct for x in labels if x.t_ms > RECENT]
    assert 0 < len(recent) < 400
    assert by_key["30d", 4].n == len(recent)
    assert by_key["30d", 4].avg_ret_pct == pytest.approx(statistics.fmean(recent))
    assert by_key["all", 24] == BaselineStat("all", 24, 0, None, None, None)


def test_baseline_ignores_unfinished_windows_and_hour_previews() -> None:
    """窗口还没走完的格在当时不可能有标签；小时预览格不进任何统计。"""
    grid = NOW // OFFICIAL_STEP_MS * OFFICIAL_STEP_MS
    done = Label(grid - 24 * HOUR_MS, 24, 100.0, 1.0, 1.0, 1.0, 1, 1)
    unfinished = replace(done, t_ms=grid - 20 * HOUR_MS, ret_pct=1e9)
    preview = replace(done, t_ms=grid - 25 * HOUR_MS, ret_pct=-1e9)
    stats = baseline_stats({24: [preview, done, unfinished]}, grid, RULES)
    cell = next(b for b in stats if (b.period, b.window_h) == ("all", 24))
    assert (cell.n, cell.avg_ret_pct) == (1, 1.0)


# ---------------------------------------------------------------- 与块契约对齐


def test_rows_fit_the_block_contract() -> None:
    """聚合结果逐字段搬进 `sentinel_stats` 块，三种分级、三种方向都能通过契约自己的校验。"""
    groups: list[tuple[int, Dir]] = [(12, 1), (45, -1), (130, 0), (130, 1)]
    events = [
        event
        for k, (count, direction) in enumerate(groups)
        for event in _events(count, direction, gap_h=3, first_id=1000 * k, rule_id=f"rule_{k}")
    ]
    outcomes = [_outcome(e, w, float(i % 9) - 4) for i, e in enumerate(events) for w in (1, 4, 24)]
    grid = [NOW - i * OFFICIAL_STEP_MS for i in range(600, 30, -1)]
    labels = {w: [Label(t, w, 100.0, 0.1, 1.0, -1.0, 1, 1) for t in grid] for w in RULES.windows_h}
    baseline = baseline_stats(labels, NOW, RULES)
    rows = _aggregate(events, outcomes, baseline)
    built = block.SentinelStatsBlock.model_validate(
        {
            "rule_version": RULES.rule_version,
            "windows_h": RULES.windows_h,
            "baseline": [asdict(b) for b in baseline],
            "rows": [asdict(r) for r in rows],
        }
    )
    assert {w.sample_tag for r in built.rows for w in r.by_window} == {
        "insufficient", "low_confidence", "ok",
    }  # fmt: skip
