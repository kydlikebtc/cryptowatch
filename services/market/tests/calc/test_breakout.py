"""calc/breakout：破位确认位与目标位（已验证系数）、量能分档、延伸 / 命中 / 失败。"""

from __future__ import annotations

import pytest

from contract import Breakout
from market.calc import breakout as breakout_calc
from market.calc.states import (
    NO_CURSOR,
    BreakoutState,
    BreakoutTrack,
)
from market.calc.types_p2 import BreakoutCtx

from .box_helpers import (
    BOX_HIGH,
    BOX_LOW,
    close_ms,
    mk,
)
from .breakout_helpers import (
    BASE,
    DN_BREAKER,
    RULES,
    UP_BREAKER,
    B,
    broken,
    feed,
    range_state,
    start,
)


# ---------------------------------------------------------------- 初始 / 无事发生
def test_init_state_is_empty() -> None:
    assert breakout_calc.init_state("1h") == BreakoutState("1h", NO_CURSOR)


def test_nothing_happens_without_a_break() -> None:
    ctx = BreakoutCtx(BASE[-1].close_ms, range_state(B - 1))
    state, view = breakout_calc.step(breakout_calc.init_state("4h"), BASE, ctx, RULES)
    assert state == BreakoutState("4h", BASE[-1].open_ms)
    assert view is None


# ---------------------------------------------------------------- 位置：已验证系数
def test_verified_coefficients_on_the_reference_box() -> None:
    """规格之外的原始例子：箱体 46,182.9–48,576.8。"""
    high, low = 48_576.8, 46_182.9
    up, view, _ = start(mk(B, 48_900.0, 49_300.0, high=49_400.0), broken(1, high=high, low=low))
    track = up.active
    assert track is not None
    assert track.brk_px == pytest.approx(49_175.3, abs=0.05)
    assert track.tp1 == pytest.approx(50_372.2, abs=0.05)
    assert track.tp2 == pytest.approx(51_329.8, abs=0.05)
    assert view is not None
    assert (view.brk_px, view.tp1, view.tp2) == (track.brk_px, track.tp1, track.tp2)
    down, _, _ = start(mk(B, 45_400.0, 45_450.0), broken(-1, high=high, low=low))
    assert down.active is not None
    assert down.active.brk_px == pytest.approx(45_584.4, abs=0.05)
    assert down.active.tp1 == pytest.approx(low - 0.75 * (high - low))
    assert down.active.tp2 == pytest.approx(low - 1.15 * (high - low))


def test_track_starts_on_the_break_bar() -> None:
    box = broken(1, vol=180.0)
    state, view, _ = start(UP_BREAKER, box)
    assert state.cursor_ms == UP_BREAKER.open_ms
    assert state.past == ()
    assert state.active == BreakoutTrack(
        timeframe="4h", box_start_ms=box.start_ms, high=BOX_HIGH, low=BOX_LOW, dir=1,
        brk_px=10_250.0, tp1=10_350.0, tp2=10_430.0, brk_ms=UP_BREAKER.close_ms,
        break_close=box.break_close, vol_rel=1.8, vol_tag="warm", extreme_px=10_300.0,
    )  # fmt: skip
    assert view == Breakout(
        dir=1, brk_px=10_250.0, brk_ms=UP_BREAKER.close_ms, tp1=10_350.0, tp2=10_430.0,
        vol_rel=1.8, vol_tag="warm", age_h=0.0, in_golden_window=False, ext_w=0.5,
        tp1_hit=False, tp2_hit=False, failed=False, tp1_on_break_bar=False,
    )  # fmt: skip


def test_downward_track_mirrors_from_the_low_edge() -> None:
    state, view, _ = start(DN_BREAKER, broken(-1))
    track = state.active
    assert track is not None
    assert (track.dir, track.brk_px, track.tp1, track.tp2) == (-1, 9_950.0, 9_850.0, 9_770.0)
    assert track.extreme_px == 9_900.0
    assert view is not None
    assert view.ext_w == 0.5


# ---------------------------------------------------------------- 量能
@pytest.mark.parametrize(
    ("vol", "vol_rel", "tag"),
    [(149.0, 1.49, "thin"), (150.0, 1.5, "warm"), (250.0, 2.5, "warm"), (251.0, 2.51, "hot")],
)
def test_volume_tiers(vol: float, vol_rel: float, tag: str) -> None:
    state, _, _ = start(mk(B, 10_200.0, 10_300.0, vol=vol), broken(1, vol=vol))
    assert state.active is not None
    assert state.active.vol_rel == pytest.approx(vol_rel)
    assert state.active.vol_tag == tag


def test_volume_baseline_is_the_30_days_before_the_break_bar() -> None:
    # 30 天 = 180 根 4H：下标 B − 180 之前的天量不算；破位那根自己和之后的也不算
    ancient = [mk(i, 9_000.0, 9_050.0, vol=99_999.0) for i in range(B - 200, B - 180)]
    recent = [mk(i, 9_000.0, 9_050.0, vol=200.0) for i in range(B - 180, B)]
    breaker = mk(B, 10_200.0, 10_300.0, vol=500.0)
    state, _, seen = start(breaker, broken(1, vol=500.0), bars=[*ancient, *recent])
    assert state.active is not None
    assert state.active.vol_rel == 2.5
    later = mk(B + 1, 10_250.0, 10_300.0, vol=99_999.0)
    after, _ = feed(state, seen, [later], broken(1, vol=500.0))
    assert after.active is not None
    assert after.active.vol_rel == 2.5


def test_thin_baseline_gives_null_volume() -> None:
    short = BASE[-89:]  # 规则要求基线窗口内至少 90 根
    state, view, _ = start(UP_BREAKER, broken(1), bars=short)
    assert state.active is not None
    assert (state.active.vol_rel, state.active.vol_tag) == (None, None)
    assert view is not None
    assert (view.vol_rel, view.vol_tag) == (None, None)
    enough, _, _ = start(UP_BREAKER, broken(1), bars=BASE[-90:])
    assert enough.active is not None
    assert enough.active.vol_rel == 1.0


def test_min_baseline_bars_follow_the_timeframe() -> None:
    bars = [mk(i, 9_000.0, 9_050.0, tf="1h") for i in range(B)]  # 120 根：1H 要求 360 根
    breaker = mk(B, 10_200.0, 10_300.0, tf="1h")
    ctx = BreakoutCtx(breaker.close_ms, range_state(B, broken(1, tf="1h"), tf="1h"))
    state, _ = breakout_calc.step(breakout_calc.init_state("1h"), [*bars, breaker], ctx, RULES)
    assert state.active is not None
    assert state.active.timeframe == "1h"
    assert state.active.vol_rel is None


# ---------------------------------------------------------------- 跟踪：延伸 / 命中 / 失败
def test_extension_and_target_hits_by_wick() -> None:
    box = broken(1)
    state, _, seen = start(UP_BREAKER, box)
    bars = [
        mk(B + 1, 10_260.0, 10_300.0, high=10_349.0),  # 差 1 美元没到 TP1
        mk(B + 2, 10_260.0, 10_300.0, high=10_350.0),  # 影线刚好触及 TP1
        mk(B + 3, 10_300.0, 10_320.0, high=10_430.0),  # 影线刚好触及 TP2
        mk(B + 4, 10_300.0, 10_400.0, high=10_600.0),  # 再创新高：命中时刻不变
    ]
    one, view = feed(state, seen, bars[:1], box)
    assert one.active is not None
    assert (one.active.extreme_px, one.active.tp1_hit_ms) == (10_349.0, None)
    assert view is not None
    assert (view.tp1_hit, view.tp2_hit) == (False, False)
    done, view = feed(one, seen, bars[1:], box)
    track = done.active
    assert track is not None
    assert track.extreme_px == 10_600.0
    assert track.tp1_hit_ms == close_ms(B + 2)
    assert track.tp2_hit_ms == close_ms(B + 3)
    assert track.failed_ms is None
    assert view is not None
    assert (view.tp1_hit, view.tp2_hit, view.failed) == (True, True, False)
    assert view.ext_w == 2.0
    assert view.age_h == 16.0
    assert view.in_golden_window is True


def test_break_bar_itself_can_hit_a_target() -> None:
    state, view, _ = start(mk(B, 10_200.0, 10_380.0, high=10_400.0), broken(1))
    assert state.active is not None
    assert state.active.tp1_hit_ms == close_ms(B)
    assert state.active.tp2_hit_ms is None
    assert view is not None
    assert view.tp1_hit is True


def test_downward_extension_and_hits() -> None:
    box = broken(-1)
    state, _, seen = start(DN_BREAKER, box)
    after, view = feed(state, seen, [mk(B + 1, 9_760.0, 9_800.0)], box)  # 最低 9,760 < TP2 9,770
    track = after.active
    assert track is not None
    assert track.extreme_px == 9_760.0
    assert (track.tp1_hit_ms, track.tp2_hit_ms) == (close_ms(B + 1), close_ms(B + 1))
    assert view is not None
    assert view.ext_w == pytest.approx(1.2)


@pytest.mark.parametrize(("close", "failed"), [(10_200.5, False), (10_200.0, True)])
def test_close_back_inside_the_box_is_a_failure(close: float, failed: bool) -> None:
    box = broken(1)
    state, _, seen = start(UP_BREAKER, box)
    after, view = feed(state, seen, [mk(B + 1, 10_150.0, close, high=10_300.0)], box)
    assert after.active is not None
    assert (after.active.failed_ms == close_ms(B + 1)) is failed
    assert view is not None
    assert view.failed is failed


def test_failure_time_is_recorded_once_and_tracking_goes_on() -> None:
    box = broken(1)
    state, _, seen = start(UP_BREAKER, box)
    bars = [
        mk(B + 1, 10_100.0, 10_150.0),  # 收回箱内
        mk(B + 2, 10_050.0, 10_120.0),  # 还在箱内
        mk(B + 3, 10_300.0, 10_360.0),  # 又冲上去摸到 TP1
    ]
    after, view = feed(state, seen, bars, box)
    track = after.active
    assert track is not None
    assert track.failed_ms == close_ms(B + 1)
    assert track.tp1_hit_ms == close_ms(B + 3)
    assert view is not None
    assert (view.failed, view.tp1_hit) == (True, True)


def test_downward_failure_and_close_through_the_whole_box() -> None:
    box = broken(-1)
    state, _, seen = start(DN_BREAKER, box)
    still, _ = feed(state, seen, [mk(B + 1, 9_900.0, 9_999.5)], box)
    assert still.active is not None
    assert still.active.failed_ms is None
    back, _ = feed(still, seen, [mk(B + 2, 9_950.0, 10_000.0)], box)  # 收在下沿上
    assert back.active is not None
    assert back.active.failed_ms == close_ms(B + 2)
    # 向上破位后一根大阴线直接收到箱体下方：同样判失败
    up_state, _, up_seen = start(UP_BREAKER, broken(1))
    through, _ = feed(up_state, up_seen, [mk(B + 1, 9_850.0, 9_900.0, high=10_300.0)], broken(1))
    assert through.active is not None
    assert through.active.failed_ms == close_ms(B + 1)
