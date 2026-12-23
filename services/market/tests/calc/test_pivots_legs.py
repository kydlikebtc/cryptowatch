"""calc/pivots：换腿时新腿候选极值的取法（评审 L-01 / L-02）。

新腿的候选极值只能取**严格晚于已确认极值那根**的价格：
- 极值根与触发根之间（含触发根）各根的影线都算，取其中最极端的一根（L-01）；
- 触发根就是极值根时，K 线内高低的先后无从得知，只有收盘价一定发生在极值之后，
  所以新腿从这根的收盘价起算，不用它的反向影线（L-02）。
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from itertools import pairwise

import pytest

from contract import PIVOT_LEVELS, PivotLevelName
from market.calc import pivots
from market.calc.states import Pivot
from market.domain_p2 import TIMEFRAME_MS, BarAgg, Timeframe
from market.rules.structure_model import PivotLevelRules, StructureRules

from .pdt_bars import RULES, mk, open_ms, patched, series

FAST = patched(RULES, {"atr_period": 3})
# 第 8 根见高点 130（与 test_pivots.HAND 同形），之后回落
RISE = [100, 100, 100, 100, 105, 110, 115, 120, 125]


def wicked_fall() -> list[BarAgg]:
    """高点 130 之后回落：第 10 根留一根探到 100 的下影线，第 12 根收盘才回撤够、确认高点。"""
    return [
        *series(RISE),
        mk(9, 120.0),
        mk(10, 118.0, high=123.0, low=100.0),  # 两枚拐点之间真正的最低点
        mk(11, 112.0),
        mk(12, 104.0, half=3.0),  # 触发根：自身最低 101，高于第 10 根的 100
    ]


def test_new_leg_starts_from_the_extreme_since_the_pivot_not_the_trigger_bar() -> None:
    state, view = pivots.rebuild("small", wicked_fall(), FAST)
    (high,) = view.confirmed
    assert (high.kind, high.price, high.extreme_ms) == ("high", 130.0, open_ms(8))
    assert high.confirmed_ms == open_ms(13)
    # 新的下行腿：候选低点是高点之后出现过的最低价（第 10 根的影线），不是触发根自己的最低
    assert (state.leg, state.ext_px, state.ext_ms) == (-1, 100.0, open_ms(10))
    assert view.pending is not None
    assert (view.pending.kind, view.pending.price, view.pending.ms) == ("low", 100.0, open_ms(10))


def test_next_pivot_is_the_true_swing_extreme() -> None:
    rebound = [mk(13 + i, close) for i, close in enumerate((112.0, 120.0, 128.0, 136.0))]
    _, view = pivots.rebuild("small", [*wicked_fall(), *rebound], FAST)
    high, low = view.confirmed
    assert (low.kind, low.price, low.extreme_ms) == ("low", 100.0, open_ms(10))
    assert low.swing_pct == pytest.approx((100.0 - 130.0) / 130.0 * 100)
    assert high.extreme_ms < low.extreme_ms < low.confirmed_ms


def test_mirrored_fall_then_rise_keeps_the_highest_wick() -> None:
    bars = [mk(i, 230.0 - b.close, high=230.0 - b.low, low=230.0 - b.high)
            for i, b in enumerate(wicked_fall())]  # fmt: skip
    state, view = pivots.rebuild("small", bars, FAST)
    (low,) = view.confirmed
    assert (low.kind, low.price) == ("low", 100.0)
    assert (state.leg, state.ext_px, state.ext_ms) == (1, 130.0, open_ms(10))


def test_first_leg_after_orienting_also_looks_back_to_the_extreme() -> None:
    # 尚未定向：最低点在第 5 根，之后第 6 根留了一根上影线，第 8 根才走出阈值
    bars = [
        *series([100, 100, 100, 100, 95, 90]),
        mk(6, 95.0, high=118.0),
        mk(7, 100.0),
        mk(8, 116.5, half=1.0),  # 收盘距最低点 31.5 ≥ 2 × ATR，自身最高 117.5 低于第 6 根的 118
    ]
    state, view = pivots.rebuild("small", bars, FAST)
    (low,) = view.confirmed
    assert (low.kind, low.price, low.extreme_ms) == ("low", 85.0, open_ms(5))
    assert (state.leg, state.ext_px, state.ext_ms) == (1, 118.0, open_ms(6))


# ---------------------------------------------------------------- 触发根就是极值根（L-02）
def one_atr() -> StructureRules:
    """小级的确认倍数调到 1 × ATR，一根大振幅 K 线就够同时创新低并回撤到位。"""
    levels = dict(FAST.pivots.levels)
    levels["small"] = PivotLevelRules(timeframe=levels["small"].timeframe, n_atr=1.0)
    return FAST.model_copy(update={"pivots": FAST.pivots.model_copy(update={"levels": levels})})


def outside_bar_series() -> list[BarAgg]:
    """下行腿里来一根大振幅 K 线：开 94 → 高 104 → 低 84 → 收 98，本根既创新低又回撤够。"""
    fall = [100, 100, 100, 100, 105, 110, 115, 120, 125, 120, 115, 110, 105, 100, 96]
    return [*series(fall), mk(15, 98.0, high=104.0, low=84.0, open_=94.0)]


def test_same_bar_extreme_and_trigger_restarts_from_the_close() -> None:
    state, view = pivots.rebuild("small", outside_bar_series(), one_atr())
    assert [(p.kind, p.price) for p in view.confirmed] == [("high", 130.0), ("low", 84.0)]
    low = view.confirmed[-1]
    assert (low.extreme_ms, low.confirmed_ms) == (open_ms(15), open_ms(16))
    # 这根的最高 104 可能出现在最低 84 之前：新腿只认收盘价 98
    assert (state.leg, state.ext_px, state.ext_ms) == (1, 98.0, open_ms(15))
    assert view.pending is not None
    assert (view.pending.kind, view.pending.price) == ("high", 98.0)
    assert view.pending.retrace_atr == 0.0


def test_no_time_reversed_pivot_after_an_outside_bar() -> None:
    bars = [*outside_bar_series(), mk(16, 91.0, high=96.5, low=90.0)]
    state, view = pivots.rebuild("small", bars, one_atr())
    # 旧实现会在这里确认一枚「高点 104」（回撤 13 ≥ ATR），极值时刻与前一枚低点是同一根；
    # 低点之后真正出现过的最高只有 98（那根的收盘），回撤 7 不够
    assert [(p.kind, p.price) for p in view.confirmed] == [("high", 130.0), ("low", 84.0)]
    assert (state.leg, state.ext_px, state.ext_ms) == (1, 98.0, open_ms(15))


def test_close_of_the_outside_bar_can_become_the_next_pivot() -> None:
    bars = [*outside_bar_series(), mk(16, 91.0, high=96.5, low=90.0), mk(17, 85.0)]
    _, view = pivots.rebuild("small", bars, one_atr())
    low, high = view.confirmed[-2:]
    # 之后一路回落：低点之后的最高价就是那根的收盘，时刻与低点同根、但价位是收盘价而不是影线
    assert (high.kind, high.price, high.extreme_ms) == ("high", 98.0, open_ms(15))
    assert high.extreme_ms == low.extreme_ms
    assert high.confirmed_ms == open_ms(18)


# ---------------------------------------------------------------- 性质：拐点是真实的摆动极值
def random_walk(count: int, tf: Timeframe, seed: int) -> list[BarAgg]:
    rng = random.Random(seed)  # noqa: S311 - 测试造数，不是安全用途
    close, bars = 50_000.0, []
    for i in range(count):
        close = max(1_000.0, close + rng.gauss(0, 400))
        bars.append(
            mk(i, close, tf=tf, high=close + abs(rng.gauss(0, 600)),
               low=close - abs(rng.gauss(0, 600)))
        )  # fmt: skip
    return bars


def _between(bars: Sequence[BarAgg], after_ms: int, until_ms: int) -> list[BarAgg]:
    return [bar for bar in bars if after_ms < bar.open_ms <= until_ms]


def _assert_true_extreme(prev: Pivot, pivot: Pivot, bars: Sequence[BarAgg], tf_ms: int) -> None:
    """`pivot` 是「上一枚拐点的极值根之后、到它自己被确认那根为止」最极端的价位。"""
    window = _between(bars, prev.extreme_ms, pivot.confirmed_ms - tf_ms)
    assert window, "确认根一定晚于上一枚拐点的极值根"
    best = min(b.low for b in window) if pivot.kind == "low" else max(b.high for b in window)
    if pivot.extreme_ms == prev.extreme_ms:
        # 上一枚拐点的极值根同时是它的触发根：这一腿从那根的收盘价起算，之后没有更极端的价位
        origin = next(b for b in bars if b.open_ms == pivot.extreme_ms)
        assert pivot.price == origin.close
        assert pivot.price <= best if pivot.kind == "low" else pivot.price >= best
        return
    assert pivot.price == best
    first = next(b for b in window if (b.low if pivot.kind == "low" else b.high) == best)
    assert pivot.extreme_ms == first.open_ms  # 持平取更早那根


@pytest.mark.parametrize("level", PIVOT_LEVELS)
@pytest.mark.parametrize("seed", [1, 7, 23, 42])
def test_every_pivot_is_the_extreme_between_its_neighbours(
    level: PivotLevelName, seed: int
) -> None:
    tf = RULES.pivots.levels[level].timeframe
    bars = random_walk(400, tf, seed)
    rules = RULES.model_copy(
        update={"pivots": RULES.pivots.model_copy(update={"history_max": 400})}
    )
    state, _ = pivots.rebuild(level, bars, rules)
    assert len(state.confirmed) >= 6  # 造数里确实有足够的拐点
    for prev, pivot in pairwise(state.confirmed):
        assert prev.kind != pivot.kind
        assert prev.extreme_ms <= pivot.extreme_ms < pivot.confirmed_ms
        _assert_true_extreme(prev, pivot, bars, TIMEFRAME_MS[tf])
