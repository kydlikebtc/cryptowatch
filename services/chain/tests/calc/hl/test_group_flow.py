"""群体净变化：身份登记、窗口能不能算、加减仓与范围变化怎么拆（P6 规格 4.2），全部手算。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Final

import pytest

from chain.calc.hl import (
    EMPTY_LEDGER,
    GroupLedger,
    LedgerLimits,
    group_flow,
    step_ledger,
    watched_since,
    window_known,
)
from chain.calc.state_codec import dump_state, load_state
from chain.domain import PollGap, PositionEdge, TrackedPosition
from chain.testing import NOW_MS, synthetic_address
from contract import GroupFlow, HlGroup

from .support import HOUR_MS, logged, tracked

MIN: Final = 60_000
LIMITS: Final = LedgerLimits(
    max_gap_ms=3 * MIN, late_ms=45 * MIN, keep_ms=24 * HOUR_MS + 3 * MIN, max_stale_pct=20.0
)
T0: Final = NOW_MS
T1: Final = NOW_MS + HOUR_MS
A, B, C = (synthetic_address(i) for i in (1, 2, 3))


def _step(
    ledger: GroupLedger, now_ms: int, *rows: TrackedPosition,
    stale: Sequence[TrackedPosition] = (), gaps: Sequence[PollGap] = (),
) -> GroupLedger:  # fmt: skip
    return step_ledger(ledger, rows, stale, gaps, now_ms=now_ms, limits=LIMITS)


def _hour(
    before: Sequence[TrackedPosition], after: Sequence[TrackedPosition],
    *, gaps: Sequence[PollGap] = (), switch_ms: int = T1,
) -> GroupLedger:  # fmt: skip
    """T0 到 T1 每分钟一轮，`switch_ms` 起换成 `after`；另有一户不属于任何群体。"""
    ledger = EMPTY_LEDGER
    for now_ms in range(T0, T1 + 1, MIN):
        rows = after if now_ms >= switch_ms else before
        ledger = _step(
            ledger, now_ms, *rows, tracked(99, 1_000.0), gaps=gaps if now_ms == switch_ms else ()
        )
    return ledger


def _edge(
    address: str, prev: float, new: float, *, at_ms: int = T0 + 10 * MIN,
    first_new: float | None = None, n: int = 1,
) -> PositionEdge:  # fmt: skip
    return PositionEdge(address, at_ms, prev, new if first_new is None else first_new, new, n)


def _flow(
    ledger: GroupLedger, positions: Sequence[TrackedPosition], edges: Sequence[PositionEdge] = ()
) -> dict[HlGroup, GroupFlow]:
    flows = group_flow(ledger, positions, edges, since_ms=T0, now_ms=T1, limits=LIMITS)
    assert flows is not None
    return dict(flows)


def _parts(flow: GroupFlow) -> tuple[float, float, int]:
    return flow.traded_net_btc, flow.enrolled_net_btc, flow.traded_n


# ---------------------------------------------------------------- 手算样例


def test_trading_and_enrolment_are_split_by_hand() -> None:
    """常盈利：1 号 100 → 130（自己加 30）；2 号空 −40 → −25（减空 15）；3 号新纳入，带来 +200。

    净仓位 60 → 305，变化 245 = 加减仓 45 + 新纳入 200。
    """
    before = [tracked(1, 100.0, tag="smart"), tracked(2, -40.0, tag="smart")]
    after = [
        tracked(1, 130.0, tag="smart"), tracked(2, -25.0, tag="smart"),
        tracked(3, 200.0, tag="smart"),
    ]  # fmt: skip
    ledger = _hour(before, after, switch_ms=T0 + 10 * MIN)
    flows = _flow(ledger, after, [_edge(A, 100.0, 130.0, n=3), _edge(B, -40.0, -25.0)])
    assert _parts(flows["smart"]) == (45.0, 200.0, 2)
    assert set(flows) == {"smart", "weak", "mm", "neutral", "whale"}
    assert _parts(flows["weak"]) == (0.0, 0.0, 0)


def test_a_newly_tracked_holder_is_never_counted_as_buying() -> None:
    """验收项：窗口里才开始追踪的户，带来的仓位全部算范围变化；之后自己加的 5 才算加仓。"""
    held = [tracked(1, 500.0, tag="weak")]
    assert _parts(_flow(_hour([], held, switch_ms=T0 + 5 * MIN), held)["weak"]) == (0.0, 500.0, 0)
    grown = [tracked(1, 505.0, tag="weak")]
    ledger = _hour([], grown, switch_ms=T0 + 5 * MIN)
    assert _parts(_flow(ledger, grown, [_edge(A, 500.0, 505.0)])["weak"]) == (5.0, 500.0, 1)


def test_opening_from_flat_and_closing_out_are_trades() -> None:
    """空仓的标签地址不在快照里，开仓后才出现；平仓后又消失。两头都是它自己买卖的。"""
    opened = [tracked(1, 80.0, tag="smart")]
    ledger = _hour([], opened, switch_ms=T0 + 10 * MIN)
    assert _parts(_flow(ledger, opened, [_edge(A, 0.0, 80.0)])["smart"]) == (80.0, 0.0, 1)
    ledger = _hour(opened, [], switch_ms=T0 + 10 * MIN)
    assert _parts(_flow(ledger, [], [_edge(A, 80.0, 0.0)])["smart"]) == (-80.0, 0.0, 1)


def test_tag_change_moves_the_whole_position_between_groups() -> None:
    """没有买卖，只是重新画像：一边少 70，另一边多 70，谁都没有加减仓。"""
    before, after = [tracked(1, 70.0, tag="neutral")], [tracked(1, 70.0, tag="smart")]
    flows = _flow(_hour(before, after, switch_ms=T0 + 30 * MIN), after)
    assert _parts(flows["neutral"]) == (0.0, -70.0, 0)
    assert _parts(flows["smart"]) == (0.0, 70.0, 0)


def test_growing_into_a_whale_splits_own_buying_from_what_was_already_held() -> None:
    """90 枚时不是鲸，自己加到 120 才是：加仓 30，原有的 90 是跟着进来的。退出时方向相反。"""
    small, big = tracked(1, 90.0, tag="weak"), tracked(1, 120.0, tag="weak", is_whale=True)
    flows = _flow(_hour([small], [big], switch_ms=T0 + 10 * MIN), [big], [_edge(A, 90.0, 120.0)])
    assert _parts(flows["whale"]) == (30.0, 90.0, 1)
    assert _parts(flows["weak"]) == (30.0, 0.0, 1)
    flows = _flow(_hour([big], [small], switch_ms=T0 + 10 * MIN), [small], [_edge(A, 120.0, 90.0)])
    assert _parts(flows["whale"]) == (-30.0, -90.0, 1)


def test_a_round_trip_inside_the_window_counts_as_a_household_only() -> None:
    """窗口两头都空仓、中间开过又平掉：净变化是 0，但确实有一户动过。"""
    ledger = EMPTY_LEDGER
    for now_ms in range(T0, T1 + 1, MIN):
        inside = T0 + 10 * MIN <= now_ms < T0 + 20 * MIN
        ledger = _step(ledger, now_ms, *([tracked(1, 60.0, tag="smart")] if inside else []),
                       tracked(2, 1.0))  # fmt: skip
    edges = [_edge(A, 0.0, 0.0, first_new=60.0, n=2)]
    assert _parts(_flow(ledger, [tracked(2, 1.0)], edges)["smart"]) == (0.0, 0.0, 1)


def test_expired_and_dropped_positions_leave_the_scope_without_selling() -> None:
    """过期的仍在快照里、降到冷层的不在：两种都没有卖出，只是不再计入。"""
    before = [tracked(1, 50.0, tag="mm"), tracked(2, -9.0, tag="mm"), tracked(3, 900.0)]
    stale = tracked(1, 50.0, tag="mm")
    ledger = EMPTY_LEDGER
    for now_ms in range(T0, T1, MIN):
        ledger = _step(ledger, now_ms, *before)
    ledger = _step(ledger, T1, before[2], stale=[stale])
    flow = _flow(ledger, [before[2], stale])["mm"]
    assert _parts(flow) == (0.0, -41.0, 0)


def test_reducing_and_then_dropping_out_of_tracking_is_split() -> None:
    """100 减到 30 之后降到冷层、不在快照里：卖了 70 是自己的，剩下的 30 只是不再计入。"""
    before, other = [tracked(1, 100.0, tag="smart")], tracked(2, 1.0)
    ledger = _hour(before, [], switch_ms=T0 + 10 * MIN)
    flow = _flow(ledger, [other], [_edge(A, 100.0, 30.0)])["smart"]
    assert _parts(flow) == (-70.0, -30.0, 1)


@pytest.mark.parametrize("seed", range(20))
def test_the_two_parts_always_add_up_to_the_net_change(seed: int) -> None:
    """不变量：两部分之和 = 群体净仓位之差，不论身份与仓位怎么变。"""
    tags: tuple[Any, ...] = ("smart", "weak", "mm", "neutral", None)

    def book(shift: int) -> dict[int, tuple[float, Any, bool]]:
        return {
            i: (
                float((i * 37 + seed * shift * 11) % 41 - 20),
                tags[(i + seed * shift) % 5],
                (i + seed + shift) % 3 == 0,
            )
            for i in range(1, 30)
            if (i + seed * shift) % 4
        }

    old, new = book(1), book(2)
    rows = [
        [
            tracked(i, size, tag=tag, is_whale=whale)
            for i, (size, tag, whale) in side.items()
            if size
        ]
        for side in (old, new)
    ]
    edges = [
        _edge(synthetic_address(i), old[i][0], new[i][0])
        for i in sorted(old.keys() & new.keys())
        if old[i][0] != new[i][0]
    ]
    flows = _flow(_hour(rows[0], rows[1], switch_ms=T0 + 10 * MIN), rows[1], edges)

    def net(side: Sequence[TrackedPosition], group: str) -> float:
        return math.fsum(
            r.position.size_base
            for r in side
            if (r.is_whale if group == "whale" else r.tag == group)
        )

    for group, flow in flows.items():
        change = net(rows[1], group) - net(rows[0], group)
        assert flow.traded_net_btc + flow.enrolled_net_btc == pytest.approx(change, abs=1e-6)


# ---------------------------------------------------------------- 窗口算不算得出


def test_window_needs_history_back_to_its_start() -> None:
    row = tracked(1, 10.0, tag="smart")
    ledger = _step(EMPTY_LEDGER, T0, row)
    for now_ms in range(T0 + MIN, T1 + 1, MIN):
        ledger = _step(ledger, now_ms, row)
        expected = now_ms >= T1
        since = now_ms - HOUR_MS
        assert window_known(ledger, since, now_ms) is expected, now_ms
        flows = group_flow(ledger, [row], [], since_ms=since, now_ms=now_ms, limits=LIMITS)
        assert (flows is not None) is expected


def test_empty_ledger_and_a_skipped_round_are_unknown() -> None:
    assert not window_known(EMPTY_LEDGER, T0, T1)
    ledger = _step(EMPTY_LEDGER, T0, tracked(1, 1.0))
    assert window_known(ledger, T0, T0)
    assert not window_known(ledger, T0, T0 + 1)  # 本轮没有登记成功


def test_downtime_is_unknown_only_while_the_window_starts_inside_it() -> None:
    """停机 30 分钟：起点落在停机里算不出；整段停机都在窗口内时，首尾两头都看得见，照算。"""
    row = tracked(1, 10.0, tag="smart")
    down, up = T0 + 20 * MIN, T0 + 50 * MIN
    ledger = EMPTY_LEDGER
    for now_ms in (*range(T0, down + 1, MIN), *range(up, up + HOUR_MS + 1, MIN)):
        ledger = _step(ledger, now_ms, row)
    end = up + HOUR_MS
    known = {since: window_known(ledger, since, end)
             for since in (T0, down, down + 1, up - 1, up)}  # fmt: skip
    assert known == {T0: True, down: True, down + 1: False, up - 1: False, up: True}


def test_watched_since_is_the_start_of_the_unbroken_stretch() -> None:
    """净额只看两头，中间停过机也算得出；逐笔累加的量要的是「一直看着」，停机后从头数。"""
    row = tracked(1, 10.0, tag="smart")
    ledger = EMPTY_LEDGER
    assert watched_since(ledger, T0) is None
    for now_ms in range(T0, T0 + 20 * MIN + 1, MIN):
        ledger = _step(ledger, now_ms, row)
        assert watched_since(ledger, now_ms) == T0
    up = T0 + 50 * MIN
    ledger = _step(ledger, up, row)
    assert watched_since(ledger, up) == up
    assert window_known(ledger, T0, up)
    assert watched_since(ledger, up + 1) is None  # 本轮没有登记成功


@pytest.mark.parametrize(("gap_ms", "joined"), [(3 * MIN, True), (3 * MIN + 1, False)])
def test_the_gap_limit_is_inclusive(gap_ms: int, joined: bool) -> None:
    ledger = _step(_step(EMPTY_LEDGER, T0, tracked(1, 1.0)), T0 + gap_ms, tracked(1, 1.0))
    assert window_known(ledger, T0 + 1, T0 + gap_ms) is joined
    assert len(ledger.observed) == (1 if joined else 2)


@pytest.mark.parametrize(("stale_size", "trusted"), [(20.0, True), (20.01, False)])
def test_rounds_with_too_much_expired_are_not_trusted(stale_size: float, trusted: bool) -> None:
    """重启后几千个仓位都还没轮询到：那不是大家一起离场。占比恰好等于上限仍算数。"""
    first = _step(EMPTY_LEDGER, T0, tracked(1, 100.0, tag="smart"))
    later = _step(first, T0 + MIN, tracked(1, 80.0, tag="smart"), stale=[tracked(2, stale_size)])
    assert (later.cursor_ms == T0 + MIN) is trusted
    assert later.spans[0].to_ms is None
    assert window_known(later, T0, T0 + MIN) is trusted


def test_no_positions_at_all_is_not_an_observation() -> None:
    assert _step(EMPTY_LEDGER, T0) == EMPTY_LEDGER


# ---------------------------------------------------------------- 时刻说不清的变化


def test_a_change_last_checked_long_before_the_window_is_not_trading() -> None:
    """冷层 7 天查一次：10 小时前是 0、现在是 60，说不清何时买的——算范围变化；之后加的 4 照算。"""
    after = [tracked(1, 64.0, tag="smart")]
    seen = T0 + 10 * MIN
    gap = PollGap(A, T0 - 10 * HOUR_MS, seen)
    ledger = _hour([], after, gaps=[gap], switch_ms=seen)
    edge = _edge(A, 0.0, 64.0, at_ms=seen, first_new=60.0, n=2)
    assert _parts(_flow(ledger, after, [edge])["smart"]) == (4.0, 60.0, 1)
    only = _edge(A, 0.0, 60.0, at_ms=seen)
    flat = _flow(ledger, [tracked(1, 60.0, tag="smart")], [only])["smart"]
    assert _parts(flat) == (0.0, 60.0, 0)  # 没有一笔说得清是窗口内的，不计户数


@pytest.mark.parametrize(("early_ms", "traded"), [(45 * MIN, 60.0), (45 * MIN + 1, 0.0)])
def test_how_old_the_last_check_may_be_is_inclusive(early_ms: int, traded: float) -> None:
    after = [tracked(1, 60.0, tag="smart"), tracked(2, 1.0)]
    seen = T0 + 10 * MIN
    ledger = EMPTY_LEDGER
    for now_ms in range(T0 - 50 * MIN, T1 + 1, MIN):
        gaps = [PollGap(A, T0 - early_ms, seen)] if now_ms == seen else []
        ledger = _step(ledger, now_ms, *(after if now_ms >= seen else after[1:]), gaps=gaps)
    flow = _flow(ledger, after, [_edge(A, 0.0, 60.0, at_ms=seen)])["smart"]
    assert _parts(flow)[0] == traded
    assert flow.traded_net_btc + flow.enrolled_net_btc == 60.0


def test_a_change_straddling_a_restart_belongs_to_whoever_can_prove_it() -> None:
    """上一次查询在停机前、发现在恢复后：窗口从恢复后起算时说不清；窗口盖住整段停机时算加减仓。"""
    row, grown = tracked(1, 10.0, tag="smart"), tracked(1, 25.0, tag="smart")
    down, up = T0 - 30 * MIN, T0 - MIN
    seen = T0 + 2 * MIN
    ledger = EMPTY_LEDGER
    for now_ms in (*range(T0 - HOUR_MS, down + 1, MIN), *range(up, T1 + 1, MIN)):
        gaps = [PollGap(A, down, seen)] if now_ms == seen else []
        ledger = _step(ledger, now_ms, grown if now_ms >= seen else row, gaps=gaps)
    edge = _edge(A, 10.0, 25.0, at_ms=seen)
    assert _parts(_flow(ledger, [grown], [edge])["smart"]) == (0.0, 15.0, 0)
    wide = group_flow(ledger, [grown], [edge], since_ms=down - MIN, now_ms=T1, limits=LIMITS)
    assert wide is not None
    assert _parts(wide["smart"]) == (15.0, 0.0, 1)


# ---------------------------------------------------------------- 状态


def test_same_round_twice_changes_nothing() -> None:
    row = tracked(1, 10.0, tag="smart")
    once = _step(EMPTY_LEDGER, T0, row)
    assert _step(once, T0, row) == once


def test_clock_going_backwards_starts_over(caplog: pytest.LogCaptureFixture) -> None:
    row = tracked(1, 10.0, tag="smart")
    ahead = _step(EMPTY_LEDGER, T0 + 5 * HOUR_MS, row)
    back = _step(ahead, T0, row)
    assert (back.cursor_ms, back.observed) == (T0, ((T0, T0),))
    assert [span.from_ms for span in back.spans] == [T0]
    (entry,) = logged(caplog, "hl_group_ledger_reset")
    assert entry["cursor_ms"] == T0 + 5 * HOUR_MS


def test_only_group_members_are_kept_and_old_history_is_dropped() -> None:
    ledger = _step(EMPTY_LEDGER, T0, tracked(1, 10.0, tag="smart"), tracked(2, 5.0),
                   gaps=[PollGap(C, T0 - 9 * HOUR_MS, T0)])  # fmt: skip
    assert [span.address for span in ledger.spans] == [A]
    ledger = _step(ledger, T0 + MIN, tracked(2, 5.0))
    assert ledger.spans[0].to_ms == T0 + MIN
    late = _step(ledger, T0 + 30 * HOUR_MS, tracked(2, 5.0))
    assert (late.spans, late.gaps) == ((), ())
    assert late.observed == ((T0 + 30 * HOUR_MS, T0 + 30 * HOUR_MS),)


def test_ordinary_poll_gaps_are_not_kept() -> None:
    ledger = _step(EMPTY_LEDGER, T0, tracked(1, 1.0))
    ledger = _step(ledger, T0 + MIN, tracked(1, 2.0), gaps=[PollGap(A, T0 + 1, T0 + MIN)])
    assert ledger.gaps == ()


def test_ledger_survives_a_restart() -> None:
    ledger = _hour([tracked(1, 10.0, tag="smart")], [tracked(1, 10.0, tag="weak", is_whale=True)])
    assert load_state(GroupLedger, dump_state(ledger)) == ledger
