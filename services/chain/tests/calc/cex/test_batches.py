"""估算批次：基线、定向、登记、合并、留存、重复投喂与前缀性质。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from chain.calc.cex import initial_batch_state, step_batches
from chain.calc.cex._ledger import baseline_threshold
from chain.calc.cex._status import closing_side, confidence, opening_side
from chain.calc.cex.types import HourDelta
from chain.calc.mathx import percentile, wilder_atr
from chain.calc.state_codec import dump_state, load_state

from .helpers import (
    HOUR,
    OI,
    RULES,
    START_MS,
    WARMUP,
    hour,
    only,
    opened,
    random_hours,
    run,
    warm_hours,
    warm_state,
)


def test_atr_matches_shared_implementation() -> None:
    hours = random_hours(60, seed=1)
    states = run(initial_batch_state("binance", RULES), hours)
    expected = wilder_atr([(h.high, h.low, h.close) for h in hours], RULES.hours.atr_period)
    assert [s.atr for s in states] == pytest.approx(list(expected))


def test_baseline_is_p90_of_positive_hours_with_an_oi_floor() -> None:
    def deltas(values: list[float], oi: float) -> list[HourDelta]:
        return [HourDelta(START_MS + i * HOUR, v, oi) for i, v in enumerate(values)]

    values = [float(i) if i % 2 else -float(i) for i in range(400)]
    positives = [v for v in values if v > 0]
    assert baseline_threshold(deltas(values, 1_000.0), RULES) == percentile(positives, 90)
    assert baseline_threshold(deltas(values, 1e6), RULES) == pytest.approx(5_000.0)
    assert baseline_threshold(deltas(values[:359], 1e6), RULES) is None
    assert baseline_threshold(deltas([-1.0] * 400, 0.0), RULES) is None


def test_baseline_excludes_the_hour_itself_and_drops_old_hours() -> None:
    state = warm_state()
    # 该小时恰好等于由之前窗口算出的门槛：算进自己的话 P90 会变，这里只看之前的。
    threshold = baseline_threshold(state.deltas, RULES)
    assert threshold is not None
    at = step_batches(state, (hour(WARMUP, threshold, move=100, cvd=200),), RULES)
    below = step_batches(state, (hour(WARMUP, threshold - 0.01, move=100, cvd=200),), RULES)
    assert (len(at.batches), len(below.batches)) == (1, 0)
    later = run(state, [hour(WARMUP + i, 1.0) for i in range(720)])[-1]
    assert len(later.deltas) == 720
    assert later.deltas[0].open_ms == START_MS + WARMUP * HOUR


@pytest.mark.parametrize(
    ("move", "cvd", "expected"),
    [
        (100.0, 5.0, "long"),
        (-39.0, 5.0, "long"),  # |收 − 开| < 0.1 × ATR(400) 视为平
        (-40.0, 5.0, "unknown"),
        (-100.0, -5.0, "short"),
        (39.0, -5.0, "short"),
        (100.0, -5.0, "unknown"),
        (100.0, 0.0, "unknown"),
        (100.0, None, "unknown"),
    ],
)
def test_opening_direction(move: float, cvd: float | None, expected: str) -> None:
    assert opening_side(hour(0, 10, move=move, cvd=cvd), 400.0, RULES) == expected


def test_opening_direction_before_atr_is_ready() -> None:
    assert opening_side(hour(0, 10, move=0, cvd=-5), None, RULES) == "short"
    assert opening_side(hour(0, 10, move=-1, cvd=5), None, RULES) == "unknown"


@pytest.mark.parametrize(
    # 前九行照抄主终端 OI 归因的判定用例（价格方向、OI 方向、CVD 方向 → 类别），这里只取减仓的两类。
    ("d_oi", "move", "cvd", "expected"),
    [
        (7.0, 1, 1, None),
        (-7.0, -1, -1, "long"),
        (7.0, -1, -1, None),
        (-7.0, 1, 1, "short"),
        (-7.0, 1, -1, None),
        (-7.0, -1, 1, None),
        (-7.0, 0, 1, None),
        (-7.0, 0, -1, None),
        (0.0, 1, 1, None),
        (-7.0, -1, 0, None),  # 规格 6.2 要求 CVD < 0，恰为 0 不冲减
        (-7.0, -1, None, None),
        (None, -1, -1, None),
    ],
)
def test_closing_direction(
    d_oi: float | None, move: float, cvd: float | None, expected: str | None
) -> None:
    assert closing_side(hour(0, d_oi, move=move, cvd=cvd)) == expected


@pytest.mark.parametrize(
    ("cvd", "vol", "expected"),
    [(100, 1_000, "high"), (-99, 1_000, "mid"), (50, 1_000, "mid"), (49, 1_000, "low"),
     (None, 1_000, "low"), (10, 0, "low")],
)  # fmt: skip
def test_confidence(cvd: float | None, vol: float, expected: str) -> None:
    assert confidence(cvd, vol, RULES) == expected


def test_new_batch_records_size_cost_and_range() -> None:
    batch = only(opened())
    assert (batch.side, batch.hours, batch.size_base, batch.remaining_base) == (
        "long", 1, 1_000.0, 1_000.0,
    )  # fmt: skip
    assert batch.size_usd == pytest.approx(97_000_000.0)
    assert (batch.cost.lo, batch.cost.mid, batch.cost.hi) == (96_900.0, 97_000.0, 97_100.0)
    assert (batch.range_lo, batch.range_hi) == (96_800.0, 97_200.0)
    assert (batch.confidence, batch.retained_method) == ("high", "lots")
    assert batch.status_since_ms == batch.first_ms + HOUR


def test_insignificant_hours_still_record_lots() -> None:
    state = step_batches(warm_state(), (hour(WARMUP, 50, move=-100, cvd=-50),), RULES)
    assert state.batches == ()
    assert [(lot.side, lot.size_base) for lot in state.lots] == [("short", 50)]


def test_reduction_is_shared_by_remaining_size_across_all_lots() -> None:
    state = step_batches(opened(), (hour(WARMUP + 1, 250, move=100, cvd=100),), RULES)
    assert [lot.size_base for lot in state.lots] == [1_000.0, 250.0]
    state = step_batches(state, (hour(WARMUP + 2, -500, move=-100, cvd=-100),), RULES)
    assert [lot.remaining_base for lot in state.lots] == pytest.approx([600.0, 150.0])
    batch = only(state)
    assert batch.remaining_base == pytest.approx(600.0)
    assert batch.reductions[0].amount_base == pytest.approx(400.0)


def test_only_same_side_lots_are_reduced() -> None:
    state = step_batches(opened(), (hour(WARMUP + 1, 300, move=-100, cvd=-100),), RULES)
    closing_short = hour(WARMUP + 2, -900, move=100, cvd=100)
    unclear = hour(WARMUP + 3, -900, move=100, cvd=-100)
    state = step_batches(state, (closing_short, unclear), RULES)
    assert only(state).remaining_base == 1_000.0
    assert [lot.side for lot in state.lots] == ["long"]  # 空头 lot 被冲减到 0 后移除


def test_closing_hours_without_cvd_shrink_both_sides_and_are_marked() -> None:
    """缺买卖量时判不出平的是哪一侧：按剩余量分摊给两侧，不许让批次一直显示 100% 还在扛。"""
    drops = [
        hour(WARMUP + 1 + i, -400, close=95_000.0, cvd=None, oi_start=OI + 1_000 - 400 * i)
        for i in range(3)
    ]
    states = run(opened(), drops)
    assert only(states[0]).remaining_base == pytest.approx(600.0)
    assert only(states[0]).retained_method == "net_oi"
    assert states[0].lots[0].remaining_base == pytest.approx(600.0)
    assert only(states[1]).remaining_base == pytest.approx(200.0)
    assert only(states[2]).status == "cleared"

    both = step_batches(opened(), (hour(WARMUP + 1, 1_000, move=-100, cvd=-200),), RULES)
    both = step_batches(both, (hour(WARMUP + 2, -500, cvd=None),), RULES)
    assert [lot.remaining_base for lot in both.lots] == pytest.approx([750.0, 750.0])
    assert [batch.remaining_base for batch in both.batches] == pytest.approx([750.0, 750.0])


def test_closing_hours_with_unclear_direction_still_shrink_nothing() -> None:
    """有买卖量、只是方向不一致：照规格不冲减，也不改留存口径。"""
    batch = only(step_batches(opened(), (hour(WARMUP + 1, -900, move=100, cvd=-100),), RULES))
    assert (batch.remaining_base, batch.retained_method) == (1_000.0, "lots")


def test_unknown_batches_keep_their_losses_when_merging() -> None:
    """方向不明的批次流失 600 之后又并入一个小时：已经流失的不许一笔勾销。"""
    state = opened("unknown")
    drop = hour(WARMUP + 1, -600, cvd=None, oi_start=OI + 1_000)
    again = hour(WARMUP + 2, 1_000, cvd=None, oi_start=OI + 400)
    steps = run(state, [drop, again])
    assert only(steps[0]).remaining_base == pytest.approx(400.0)
    merged = only(steps[1])
    assert (merged.size_base, merged.hours) == (2_000.0, 2)
    assert merged.remaining_base == pytest.approx(1_400.0)
    # 之后接着按 OI 净变化走，起点是 1400 而不是 2000
    later = step_batches(steps[1], (hour(WARMUP + 3, -400, cvd=None, oi_start=OI + 1_400),), RULES)
    assert only(later).remaining_base == pytest.approx(1_000.0)


def test_adjacent_overlapping_hours_merge_and_keep_the_id() -> None:
    second = hour(WARMUP + 1, 3_000, close=97_100.0, move=100, cvd=30, oi_start=OI + 1_000)
    batch = only(step_batches(opened(), (second,), RULES))
    assert (batch.first_ms, batch.last_ms, batch.hours) == (
        START_MS + WARMUP * HOUR, START_MS + (WARMUP + 1) * HOUR, 2,
    )  # fmt: skip
    assert (batch.size_base, batch.remaining_base) == (4_000.0, 4_000.0)
    assert batch.cost.mid == pytest.approx(97_075.0)  # 按规模 1 : 3 加权
    assert batch.cost.lo == pytest.approx(96_975.0)
    assert (batch.range_lo, batch.range_hi) == (96_800.0, 97_300.0)
    assert (batch.cvd_base, batch.vol_base, batch.confidence) == (230.0, 2_000.0, "high")


@pytest.mark.parametrize(
    ("offset", "close", "move", "merged"),
    [
        (2, 97_000.0, 100.0, True),  # 中间隔 1 个小时
        (3, 97_000.0, 100.0, False),  # 隔了 2 个小时
        (1, 97_199.0, 100.0, True),  # 成本区仍重叠
        (1, 97_201.0, 100.0, False),  # 不重叠，中值差 201 > 0.5 × ATR
        (1, 97_000.0, -100.0, False),  # 方向相反
    ],
)
def test_merge_conditions(offset: int, close: float, move: float, merged: bool) -> None:
    later = hour(WARMUP + offset, 1_000, close=close, move=move, cvd=200 if move > 0 else -200)
    state = step_batches(opened(), (later,), RULES)
    assert len(state.batches) == (1 if merged else 2)


def test_close_mids_merge_even_without_overlap() -> None:
    narrow = replace(only(opened()), cost=replace(only(opened()).cost, lo=96_999.0, hi=97_001.0))
    state = replace(opened(), batches=(narrow,))
    later = hour(WARMUP + 1, 1_000, close=97_150.0, move=100, cvd=200)
    assert len(step_batches(state, (later,), RULES).batches) == 1


def test_unknown_direction_uses_net_oi_after_the_hour() -> None:
    state = opened("unknown")
    batch = only(state)
    assert (batch.side, batch.retained_method, batch.confidence) == ("unknown", "net_oi", "low")
    assert state.lots == ()
    assert state.signals == ()
    drop = hour(WARMUP + 1, -400, move=-100, cvd=-100, oi_start=OI + 1_000)
    rise = hour(WARMUP + 2, 5_000, move=100, cvd=-1, oi_start=OI + 600)
    remaining = [only(replace(s, batches=s.batches[:1])).remaining_base for s in run(state, [drop])]
    assert remaining == [600.0]
    # 之后 OI 又涨回来：留存不会超过初始规模。
    after = step_batches(state, (drop, replace(rise, cvd_base=None)), RULES)
    assert after.batches[0].remaining_base <= after.batches[0].size_base


def test_missing_oi_hour_only_restates() -> None:
    state = opened()
    after = step_batches(state, (hour(WARMUP + 1, None, close=98_000.0, move=900),), RULES)
    assert after.deltas == state.deltas
    assert after.lots == state.lots
    assert only(after).status == "in_profit_holding"
    unknown = opened("unknown")
    after = step_batches(unknown, (hour(WARMUP + 1, None),), RULES)
    assert only(after).remaining_base == 1_000.0


def test_old_lots_and_signals_expire() -> None:
    state = opened()
    states = run(state, [hour(WARMUP + 1 + i, 0.0) for i in range(100)])
    ages = [s.cursor_ms - (START_MS + WARMUP * HOUR) for s in states if s.lots]
    assert max(ages) == 72 * HOUR
    signal_ages = [s.cursor_ms - (START_MS + WARMUP * HOUR) for s in states if s.signals]
    assert max(signal_ages) == (72 + 24) * HOUR


def test_feeding_the_same_hours_again_changes_nothing() -> None:
    hours = random_hours(420, seed=3)
    state = step_batches(initial_batch_state("binance", RULES), hours, RULES)
    assert step_batches(state, hours, RULES) == state
    assert step_batches(state, (), RULES) is state


def test_incremental_steps_equal_one_shot_replay() -> None:
    hours = random_hours(500, seed=4)
    one_shot = step_batches(initial_batch_state("binance", RULES), hours, RULES)
    assert run(initial_batch_state("binance", RULES), hours)[-1] == one_shot
    assert one_shot.batches


def test_state_survives_serialization_mid_replay() -> None:
    hours = random_hours(500, seed=5)
    half = step_batches(initial_batch_state("binance", RULES), hours[:450], RULES)
    restored = load_state(type(half), dump_state(half))
    assert restored == half
    assert step_batches(restored, hours[450:], RULES) == step_batches(half, hours[450:], RULES)


def test_truncated_history_gives_a_prefix_of_the_full_replay() -> None:
    hours = random_hours(520, seed=6)
    full = run(initial_batch_state("binance", RULES), hours)
    for cut in range(380, len(hours), 17):
        truncated = step_batches(initial_batch_state("binance", RULES), hours[:cut], RULES)
        assert truncated == full[cut - 1]


def test_retained_never_exceeds_size_and_lots_never_negative() -> None:
    for state in run(initial_batch_state("binance", RULES), random_hours(700, seed=7)):
        for batch in state.batches:
            assert 0 <= batch.remaining_base <= batch.size_base * (1 + 1e-12)
        assert all(0 < lot.remaining_base <= lot.size_base for lot in state.lots)


def test_invalid_input_is_rejected() -> None:
    state = initial_batch_state("binance", RULES)
    with pytest.raises(ValueError, match="场所"):
        step_batches(state, (hour(0, venue="okx"),), RULES)
    with pytest.raises(ValueError, match="升序"):
        step_batches(state, (hour(1), hour(1)), RULES)


def test_warmup_never_creates_batches() -> None:
    hours = [replace(h, cvd_base=100.0) for h in warm_hours(359)]
    big = hour(359, 50_000, move=100, cvd=200)
    state = step_batches(initial_batch_state("binance", RULES), (*hours, big), RULES)
    assert state.batches == ()
    assert len(state.deltas) == 360
