"""calc/pivots：三级 ZigZag 已确认拐点（P2 规格 3.4）。

手工序列统一用「每根振幅 10、相邻收盘相差不超过 5」的条：真实波幅恒为 10，ATR 恒为 10，
确认阈值 = N × 10，便于心算。ATR 周期缩到 3（第 4 根起有 ATR）。
"""

from __future__ import annotations

import dataclasses
import random
from collections.abc import Sequence
from itertools import pairwise

import pytest

from contract import PIVOT_LEVELS, PivotLevel, PivotLevelName
from market.calc import pivots
from market.calc.state_codec import dump_state, load_state
from market.calc.states import NO_CURSOR, ZigzagState
from market.domain_p2 import TIMEFRAME_MS, BarAgg, Timeframe
from market.rules.structure_model import PivotLevelRules, StructureRules

from .pdt_bars import RULES, mk, open_ms, patched, series

FAST = patched(RULES, {"atr_period": 3})

# 第 6 根才定向（最低点落在序列第一根上，只定向不记拐点），第 11 根确认高点 130，第 16 根确认低点 95
HAND = [100, 100, 100, 100, 105, 110, 115, 120, 125, 120, 115, 110, 105, 100, 105, 110, 115]


def run(
    closes: Sequence[float], level: PivotLevelName = "small", rules: StructureRules = FAST
) -> tuple[ZigzagState, PivotLevel]:
    tf = rules.pivots.levels[level].timeframe
    return pivots.rebuild(level, series(closes, tf=tf), rules)


def with_n(level: PivotLevelName, n_atr: float, **pivot_changes: int) -> StructureRules:
    levels = dict(FAST.pivots.levels)
    levels[level] = PivotLevelRules(timeframe=levels[level].timeframe, n_atr=n_atr)
    part = FAST.pivots.model_copy(update={"levels": levels, **pivot_changes})
    return FAST.model_copy(update={"pivots": part})


# ---------------------------------------------------------------- 起算
@pytest.mark.parametrize(
    ("level", "timeframe", "n"), [("small", "4h", 2.0), ("mid", "1d", 2.0), ("large", "1w", 1.5)]
)
def test_init_state_follows_rules(level: PivotLevelName, timeframe: Timeframe, n: float) -> None:
    state = pivots.init_state(level, RULES)
    assert (state.level, state.timeframe, state.cursor_ms) == (level, timeframe, NO_CURSOR)
    assert (state.atr.period, state.atr.value, state.leg) == (RULES.atr_period, None, 0)
    assert (state.ext_px, state.ext_ms, state.last_close, state.confirmed) == (None, None, None, ())
    _, view = pivots.step(state, [], RULES)
    assert (view.level, view.timeframe, view.n) == (level, timeframe, n)
    assert (view.unit_usd, view.confirmed, view.pending) == (None, (), None)


def test_init_state_rejects_unknown_level() -> None:
    with pytest.raises(ValueError, match="未知的拐点级别"):
        pivots.init_state("huge", RULES)  # type: ignore[arg-type]


def test_no_unit_until_atr_is_ready() -> None:
    state, view = run(HAND[:3])
    assert (state.atr.value, view.unit_usd, view.pending) == (None, None, None)
    state, view = run(HAND[:4])
    assert view.unit_usd == pytest.approx(10.0)
    assert (state.leg, view.pending) == (0, None)  # 还没出现过 2 × ATR 的摆动


# ---------------------------------------------------------------- 手工序列
def test_extreme_on_the_first_bar_only_orients() -> None:
    state, view = run(HAND[:7])
    # 第 6 根收 115，距最低点 95（第 0 根）刚好 20 = 2 × ATR：定向为上行腿，但左侧没有数据，不记拐点
    assert (state.leg, state.ext_px, state.ext_ms) == (1, 120.0, open_ms(6))
    assert view.confirmed == ()
    assert view.pending is not None
    assert (view.pending.kind, view.pending.price, view.pending.ms) == ("high", 120.0, open_ms(6))


def test_same_direction_refreshes_pending_extreme() -> None:
    state, view = run(HAND[:9])
    assert (state.leg, state.ext_px, state.ext_ms) == (1, 130.0, open_ms(8))
    assert view.pending is not None
    assert (view.pending.price, view.pending.retrace_atr, view.pending.need_atr) == (
        130.0,
        0.5,
        2.0,
    )
    # 之后回落但未达阈值：极值不动，回撤倍数跟着收盘价走
    _, view = run(HAND[:11])
    assert view.pending is not None
    assert (view.pending.price, view.pending.ms) == (130.0, open_ms(8))
    assert view.pending.retrace_atr == pytest.approx(1.5)
    assert view.confirmed == ()


def test_equal_high_keeps_the_earlier_extreme_bar() -> None:
    state, _ = run([*HAND[:9], 125])  # 第 9 根最高也是 130
    assert (state.ext_px, state.ext_ms) == (130.0, open_ms(8))


def test_high_confirms_when_close_retraces_n_atr() -> None:
    state, view = run(HAND[:12])
    (pivot,) = view.confirmed
    assert (pivot.kind, pivot.price) == ("high", 130.0)
    assert pivot.extreme_ms == open_ms(8)
    # 确认时刻 = 触发那根（第 11 根）的收盘时刻
    assert pivot.confirmed_ms == open_ms(11) + TIMEFRAME_MS["4h"] == open_ms(12)
    assert (pivot.swing_pct, pivot.swing_atr) == (None, None)
    # 反方向的新腿从触发那根开始
    assert (state.leg, state.ext_px, state.ext_ms) == (-1, 105.0, open_ms(11))
    assert view.pending is not None
    assert (view.pending.kind, view.pending.price) == ("low", 105.0)
    assert view.pending.retrace_atr == pytest.approx(0.5)


def test_threshold_is_inclusive_and_measured_on_close() -> None:
    almost = [*HAND[:11], 110.01]  # 回撤 19.99 < 20
    _, view = run(almost)
    assert view.confirmed == ()
    # 影线刺到阈值以下但收盘没到：不确认
    wick = [*series(HAND[:11]), mk(11, 111.0, low=90.0)]
    _, view = pivots.rebuild("small", wick, FAST)
    assert view.confirmed == ()


def test_reversal_confirms_alternating_low_with_swing() -> None:
    state, view = run(HAND)
    high, low = view.confirmed
    assert (high.kind, low.kind) == ("high", "low")
    assert (low.price, low.extreme_ms, low.confirmed_ms) == (95.0, open_ms(13), open_ms(17))
    assert low.swing_pct == pytest.approx((95.0 - 130.0) / 130.0 * 100)
    assert low.swing_atr == pytest.approx(3.5)
    assert (state.leg, state.ext_px, state.ext_ms) == (1, 120.0, open_ms(16))
    assert view.pending is not None
    assert view.pending.kind == "high"


def test_first_pivot_is_recorded_when_extreme_is_not_the_first_bar() -> None:
    closes = [100, 100, 100, 100, 95, 90, 95, 100, 105]
    state, view = run(closes)
    (pivot,) = view.confirmed
    assert (pivot.kind, pivot.price, pivot.extreme_ms) == ("low", 85.0, open_ms(5))
    assert pivot.confirmed_ms == open_ms(9)
    assert (pivot.swing_pct, pivot.swing_atr) == (None, None)
    assert (state.leg, state.ext_px) == (1, 110.0)


def test_unoriented_picks_the_more_recent_extreme_when_both_qualify() -> None:
    rules = with_n("small", 0.5)
    bars = [
        mk(0, 195.0), mk(1, 145.0), mk(2, 105.0),  # 高 200（第 0 根）→ 低 100（第 2 根）
        mk(3, 155.0),  # ATR = (55 + 45 + 55) / 3，距高点 45、距低点 55 都 ≥ 0.5 × ATR
    ]  # fmt: skip
    state, view = pivots.rebuild("small", bars, rules)
    (pivot,) = view.confirmed
    assert (pivot.kind, pivot.price, pivot.extreme_ms) == ("low", 100.0, open_ms(2))
    assert (state.leg, state.ext_px) == (1, 160.0)
    mirrored = [mk(i, 300.0 - b.close) for i, b in enumerate(bars)]
    state, view = pivots.rebuild("small", mirrored, rules)
    (pivot,) = view.confirmed
    assert (pivot.kind, pivot.price, pivot.extreme_ms) == ("high", 200.0, open_ms(2))
    assert state.leg == -1


def test_at_most_one_confirmation_per_bar() -> None:
    rules = with_n("small", 1.0)
    giant = mk(11, 112.0, half=30.0)  # 振幅 60：ATR 变成 80 / 3，离自身高低点各 30，两头都过阈值
    bars = [*series(HAND[:11]), giant]
    state, view = pivots.rebuild("small", bars, rules)
    assert [(p.kind, p.price) for p in view.confirmed] == [("high", 130.0), ("low", 82.0)]
    low = view.confirmed[-1]
    assert (low.extreme_ms, low.confirmed_ms) == (giant.open_ms, giant.close_ms)
    # 这根既是低点的极值根又是触发根：K 线内高低先后未知，新的上行腿只认收盘价 112，
    # 不把它自身的最高 142 当成「低点之后」的高点（评审 L-02）
    assert (state.leg, state.ext_px, state.ext_ms) == (1, 112.0, giant.open_ms)
    assert view.pending is not None
    assert view.pending.retrace_atr == 0.0
    follow = mk(12, 112.0)
    state, view = pivots.step(state, [*bars, follow], rules)
    assert [(p.kind, p.price) for p in view.confirmed] == [("high", 130.0), ("low", 82.0)]
    assert (state.ext_px, state.ext_ms) == (117.0, follow.open_ms)


def test_flat_market_never_confirms() -> None:
    flat = [mk(i, 100.0, half=0.0) for i in range(12)]
    state, view = pivots.rebuild("small", flat, FAST)
    assert state.atr.value == 0.0
    assert (view.unit_usd, view.pending, view.confirmed, state.leg) == (None, None, (), 0)


# ---------------------------------------------------------------- 三级
def test_three_levels_use_their_own_unit_and_n() -> None:
    # 同一形态放大 1 / 2 / 4 倍分别喂给三级：ATR 分别 10 / 20 / 40；回撤 1.5 × ATR 只够大级别确认
    shape = [100, 100, 100, 100, 105, 110, 115, 120, 125, 120, 115]
    views: dict[PivotLevelName, PivotLevel] = {}
    for level, scale in zip(PIVOT_LEVELS, (1.0, 2.0, 4.0), strict=True):
        tf = FAST.pivots.levels[level].timeframe
        bars = [mk(i, c * scale, tf=tf, half=5.0 * scale) for i, c in enumerate(shape)]
        _, views[level] = pivots.rebuild(level, bars, FAST)
    assert [views[lv].unit_usd for lv in PIVOT_LEVELS] == pytest.approx([10.0, 20.0, 40.0])
    assert [views[lv].n for lv in PIVOT_LEVELS] == [2.0, 2.0, 1.5]
    assert [len(views[lv].confirmed) for lv in PIVOT_LEVELS] == [0, 0, 1]
    large = views["large"].confirmed[0]
    assert (large.kind, large.price) == ("high", 520.0)
    assert large.confirmed_ms == open_ms(10, "1w") + TIMEFRAME_MS["1w"]
    for level in ("small", "mid"):
        pending = views[level].pending
        assert pending is not None
        assert pending.retrace_atr == pytest.approx(1.5)
        assert pending.need_atr == 2.0


def test_mid_level_confirms_at_daily_close() -> None:
    _, view = run(HAND[:12], "mid")
    (pivot,) = view.confirmed
    assert pivot.confirmed_ms == open_ms(11, "1d") + TIMEFRAME_MS["1d"]
    assert view.timeframe == "1d"


# ---------------------------------------------------------------- 历史长度
def zigzag_closes(swings: int) -> list[float]:
    closes: list[float] = [100, 100, 100, 100]
    for i in range(swings):
        step = 5 if i % 2 == 0 else -5
        closes.extend(closes[-1] + step * k for k in range(1, 7))
    return closes


def test_view_shows_latest_pivots_and_state_caps_history() -> None:
    rules = with_n("small", 2.0, show=3, history_max=4)
    state, view = run(zigzag_closes(9), rules=rules)
    assert len(state.confirmed) == 4
    assert len(view.confirmed) == 3
    assert [p.confirmed_ms for p in view.confirmed] == [
        p.confirmed_ms for p in state.confirmed[-3:]
    ]
    kinds = [p.kind for p in state.confirmed]
    assert all(a != b for a, b in pairwise(kinds))
    assert all(p.swing_pct is not None for p in state.confirmed)


# ---------------------------------------------------------------- 增量 / 重建 / 无未来函数
def random_walk(count: int, tf: Timeframe, seed: int) -> list[BarAgg]:
    rng = random.Random(seed)  # noqa: S311 - 测试造数，不是安全用途
    close, bars = 50_000.0, []
    for i in range(count):
        close = max(1_000.0, close + rng.gauss(0, 400))
        wick = abs(rng.gauss(0, 250))
        bars.append(mk(i, close, tf=tf, high=close + wick, low=close - abs(rng.gauss(0, 250))))
    return bars


@pytest.mark.parametrize("level", PIVOT_LEVELS)
def test_incremental_equals_rebuild_at_every_bar(level: PivotLevelName) -> None:
    tf = RULES.pivots.levels[level].timeframe
    bars = random_walk(160, tf, seed=11)
    state = pivots.init_state(level, RULES)
    for count in range(1, len(bars) + 1):
        state, view = pivots.step(state, bars[:count], RULES)
        fresh, fresh_view = pivots.rebuild(level, bars[:count], RULES)
        assert dump_state(state) == dump_state(fresh)
        assert view == fresh_view
    assert len(state.confirmed) >= 4  # 造数里确实有拐点，否则上面什么都没比


def test_chunked_and_restored_state_match_one_shot() -> None:
    bars = random_walk(200, "4h", seed=5)
    one_shot, _ = pivots.rebuild("small", bars, RULES)
    state = pivots.init_state("small", RULES)
    for end in (1, 17, 18, 90, 200):
        state, _ = pivots.step(state, bars[:end], RULES)
        state = load_state(ZigzagState, dump_state(state))  # 中途落库再恢复
    assert state == one_shot


def test_step_is_idempotent_and_does_not_mutate() -> None:
    bars = series(HAND)
    before = pivots.init_state("small", FAST)
    snapshot = dump_state(before)
    state, view = pivots.step(before, bars, FAST)
    assert dump_state(before) == snapshot
    again, view2 = pivots.step(state, bars, FAST)
    assert (again, view2) == (state, view)


def test_no_lookahead_confirmed_pivots_are_never_rewritten() -> None:
    bars = random_walk(220, "4h", seed=3)
    full, _ = pivots.rebuild("small", bars, RULES)
    assert 4 <= len(full.confirmed) < RULES.pivots.history_max  # 没被截断，才能按前缀比
    for cut in range(1, len(bars)):
        part, _ = pivots.rebuild("small", bars[:cut], RULES)
        last_close_ms = bars[cut - 1].close_ms
        # 截到任意时刻得到的拐点 = 全量结果里那一刻之前已确认的拐点，一个不多、一个不改
        assert part.confirmed == tuple(p for p in full.confirmed if p.confirmed_ms <= last_close_ms)
        assert all(p.extreme_ms < p.confirmed_ms for p in part.confirmed)


def test_gap_in_bars_is_processed_in_order() -> None:
    bars = series(HAND)
    holed = [b for i, b in enumerate(bars) if i != 9]
    state, view = pivots.rebuild("small", holed, FAST)
    assert state.cursor_ms == bars[-1].open_ms
    assert view.confirmed[0].kind == "high"


# ---------------------------------------------------------------- 入参校验
def test_step_rejects_wrong_timeframe_and_disorder() -> None:
    state = pivots.init_state("small", FAST)
    with pytest.raises(ValueError, match="周期"):
        pivots.step(state, series(HAND, tf="1h"), FAST)
    bars = series(HAND[:6])
    with pytest.raises(ValueError, match="升序"):
        pivots.step(state, [bars[0], bars[2], bars[1]], FAST)


def test_step_rejects_state_that_disagrees_with_rules() -> None:
    state = pivots.init_state("small", FAST)
    with pytest.raises(ValueError, match="从零重建"):
        pivots.step(state, series(HAND), RULES)  # ATR 周期不同


def test_oriented_state_without_extreme_is_rejected() -> None:
    # 坏状态（已定向却没有候选极值）：不带病往下算，报错让调用方从零重建
    good, _ = run(HAND[:9])
    broken = dataclasses.replace(good, ext_px=None, ext_ms=None)
    with pytest.raises(ValueError, match="从零重建"):
        pivots.step(broken, series(HAND), FAST)
    assert pivots.step(broken, series(HAND[:9]), FAST)[1].pending is None  # 没有新 K 线时只出视图


# ---------------------------------------------------------------- 组块
def test_build_pivots_block_orders_levels_and_marks_suspected() -> None:
    order: tuple[PivotLevelName, ...] = ("large", "small", "mid")
    views = [run(HAND, level)[1] for level in order]
    block = pivots.build_pivots_block(views, FAST)
    assert tuple(level.level for level in block.levels) == PIVOT_LEVELS
    assert (block.suspected.available, block.suspected.reason) == (False, "第 5 期")
    assert block.rule_version == FAST.rule_version


@pytest.mark.parametrize("picked", [("small", "mid"), ("small", "small", "mid"), ()])
def test_build_pivots_block_needs_exactly_three_levels(picked: tuple[PivotLevelName, ...]) -> None:
    views = [run(HAND, level)[1] for level in picked]
    with pytest.raises(ValueError, match="三级"):
        pivots.build_pivots_block(views, FAST)
