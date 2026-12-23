"""calc/ended：本轮刚结束的破位跟踪（评审 L-03）。

跟踪结束那一根上记下的 TP 命中 / 破位失败，要随「刚结束的跟踪」一起交给哨兵；
否则它们只进了 `past`（梯度图看得到），事件流却永远不报。
"""

from __future__ import annotations

from market.calc import breakout as breakout_calc
from market.calc.ended import EndedBreakout, newly_ended
from market.calc.states import Box

from .box_helpers import ATR, BOX_HIGH, BOX_LOW, close_ms, mk, open_ms
from .breakout_helpers import RULES, UP_BREAKER, B, broken, feed, start


def test_nothing_ends_while_the_track_is_still_running() -> None:
    box = broken(1)
    state, _, seen = start(UP_BREAKER, box)
    after, _ = feed(state, seen, [mk(B + 1, 10_240.0, 10_300.0)], box)
    assert newly_ended(state, after, RULES) == ()
    assert newly_ended(breakout_calc.init_state("4h"), state, RULES) == ()


def test_hit_on_the_closing_bar_is_carried_by_the_ended_track() -> None:
    box = broken(1)
    state, _, seen = start(UP_BREAKER, box)
    new_box = Box(open_ms(B + 1), close_ms(B + 6), 10_500.0, 10_250.0, ATR)
    quiet = [mk(B + i, 10_240.0, 10_300.0) for i in range(1, 6)]
    mid, _ = feed(state, seen, quiet, box, active=new_box)
    last = mk(B + 6, 10_300.0, 10_340.0, high=10_360.0)  # 结束那根才摸到 TP1
    after, view = feed(mid, seen, [last], box, active=new_box)
    assert view is None  # 发布的块里这次破位已经不在了
    (ended,) = newly_ended(mid, after, RULES)
    assert isinstance(ended, EndedBreakout)
    assert (ended.timeframe, ended.box_start_ms) == ("4h", box.start_ms)
    assert (ended.high, ended.low) == (BOX_HIGH, BOX_LOW)
    assert ended.ended_ms == close_ms(B + 6)
    assert (ended.breakout.dir, ended.breakout.brk_ms) == (1, close_ms(B))
    assert (ended.breakout.tp1_hit, ended.breakout.tp2_hit, ended.breakout.failed) == (
        True,
        False,
        False,
    )
    assert ended.breakout.age_h == 24.0  # 按结束那一刻算
    # 再走一轮（没有新 K 线）：不重复给出
    assert newly_ended(after, after, RULES) == ()


def test_failure_on_the_last_bar_of_the_window_is_carried() -> None:
    box = broken(1)
    state, _, seen = start(UP_BREAKER, box)
    bars = [mk(B + i, 10_260.0, 10_300.0) for i in range(1, 12)]
    mid, _ = feed(state, seen, bars, box)
    back_inside = mk(B + 12, 10_050.0, 10_050.0)  # 第 48 小时那根收回箱内，同根跟踪期满
    after, view = feed(mid, seen, [back_inside], box)
    assert view is None
    (ended,) = newly_ended(mid, after, RULES)
    assert ended.breakout.failed is True
    assert ended.breakout.age_h == 48.0
