"""calc/divergence：1H CVD 背离的出现、tentative / pending、confirmed、expired 全路径（规格 3.5）。

手工序列把窗口缩小：回看 4 根、确认窗口 3 根、量能基线取前 1 天（至少 4 根）、改判后保留 5 小时。
每根缺省成交量 100、振幅 10（最高 / 最低 = 收盘 ± 5），所以量能倍数 = 成交量 ÷ 100。
"""

from __future__ import annotations

import random
from typing import Any

import pytest

from market.calc import divergence
from market.calc.state_codec import dump_state, load_state
from market.calc.states import NO_CURSOR, DivergenceState
from market.domain_p2 import BarAgg, Divergence, Timeframe

from .pdt_bars import RULES, H, mk, open_ms, with_rules

TF: Timeframe = "1h"
DIV = with_rules(
    "divergence", lookback=4, confirm_bars=3, vol_base_days=1, vol_min_bars=4, keep_h=5
)


def b(index: int, close: float, net: float | None = 0.0, **kwargs: Any) -> BarAgg:
    return mk(index, close, tf=TF, net=net, **kwargs)


def ms(index: int) -> int:
    return open_ms(index, TF)


# 第 1 根是窗口内的价格高点（最高 115，收盘时 CVD = 20）；第 4 根最高 117 创新高而 CVD 只有 15
BEARISH = [b(0, 100, 10), b(1, 110, 10), b(2, 105, -5), b(3, 100, -5), b(4, 112, 5)]
# 镜像：第 1 根最低 85（CVD = −20），第 4 根最低 83 创新低而 CVD = −15
BULLISH = [b(0, 100, -10), b(1, 90, -10), b(2, 95, 5), b(3, 100, 5), b(4, 88, -5)]
QUIET = [b(i, 105) for i in range(5, 14)]  # 之后横着走：不创新高新低、不放量


def run(bars: list[BarAgg]) -> tuple[DivergenceState, tuple[Divergence, ...]]:
    return divergence.rebuild(bars, DIV)


# ---------------------------------------------------------------- 起算
def test_init_state() -> None:
    state = divergence.init_state(RULES)
    assert state == DivergenceState("1h", NO_CURSOR, 0.0, (), ())
    assert divergence.step(state, [], RULES) == (state, ())


def test_cvd_accumulates_and_missing_flow_counts_as_zero() -> None:
    state, found = run([b(0, 100, 10), b(1, 100, None), b(2, 100, -4)])
    assert (state.cvd, state.cursor_ms, found) == (6.0, ms(2), ())


# ---------------------------------------------------------------- 出现
def test_bearish_divergence_appears_with_all_fields() -> None:
    state, (div,) = run(BEARISH)
    assert div == Divergence(
        key=f"bearish:{ms(4)}", kind="bearish", dir=-1,
        first_ms=ms(1), first_px=115.0, first_cvd=20.0,
        second_ms=ms(4), second_px=117.0, second_cvd=15.0,
        detected_ms=ms(5), vol_rel=1.0, verdict="pending", verdict_ms=ms(5),
        expires_ms=ms(5) + 3 * H,
    )  # fmt: skip
    assert (state.open, state.closed, state.cvd) == ((div,), (), 15.0)


def test_bullish_divergence_is_the_mirror() -> None:
    _, (div,) = run(BULLISH)
    assert (div.key, div.kind, div.dir) == (f"bullish:{ms(4)}", "bullish", 1)
    assert (div.first_ms, div.first_px, div.first_cvd) == (ms(1), 85.0, -20.0)
    assert (div.second_ms, div.second_px, div.second_cvd) == (ms(4), 83.0, -15.0)


@pytest.mark.parametrize(
    ("last", "why"),
    [
        (b(4, 112, 10), "CVD 与前高持平（20）不算背离"),
        (b(4, 112, 30), "CVD 也创了新高"),
        (b(4, 110, 5), "最高 115 只是持平，没有创新高"),
        (b(4, 112, None), "这根自己缺买卖量"),
    ],
)
def test_no_bearish_divergence_when(last: BarAgg, why: str) -> None:
    _, found = run([*BEARISH[:4], last])
    assert found == (), why


def test_window_must_be_full_contiguous_and_have_flow() -> None:
    # 只有 3 根历史：回看窗口不足
    _, found = run([b(0, 110, 10), b(1, 105, -5), b(2, 100, -5), b(3, 112, 5)])
    assert found == ()
    # 窗口里缺一根（第 2 根）：跨缺口的 CVD 不可比（哪怕往前还有更早的条可以凑数）
    _, found = run([bar for i, bar in enumerate(BEARISH) if i != 2])
    assert found == ()
    _, found = run([b(-1, 100, 0), *(bar for i, bar in enumerate(BEARISH) if i != 2)])
    assert found == ()
    # 窗口里有一根没有买卖量
    _, found = run([BEARISH[0], BEARISH[1], b(2, 105, None), BEARISH[3], BEARISH[4]])
    assert found == ()


def test_comparison_recovers_once_the_flowless_bar_leaves_the_window() -> None:
    bars = [
        b(0, 100, None),  # 缺买卖量
        b(1, 110, 10), b(2, 105, -5), b(3, 100, -5), b(4, 100, 0),
        b(5, 112, 5),  # 窗口 = 第 1–4 根，全部有买卖量
    ]  # fmt: skip
    _, (div,) = run(bars)
    assert (div.first_ms, div.second_ms, div.first_cvd, div.second_cvd) == (ms(1), ms(5), 10.0, 5.0)


def test_latest_bar_wins_among_equal_price_highs() -> None:
    bars = [b(0, 100, 10), b(1, 110, 10), b(2, 105, -15), b(3, 110, 2), b(4, 112, 1)]
    # 第 1、3 根最高都是 115：取更近的第 3 根（CVD = 7），现在 CVD = 8 更高 → 不背离
    _, found = run(bars)
    assert found == ()
    _, (div,) = run([*bars[:4], b(4, 112, -1)])
    assert (div.first_ms, div.first_cvd, div.second_cvd) == (ms(3), 7.0, 6.0)


def test_outside_bar_can_diverge_both_ways() -> None:
    bars = [
        b(0, 100, 0), b(1, 110, 10), b(2, 90, -30), b(3, 100, 5),
        b(4, 100, 10, high=120.0, low=80.0),  # CVD = −5：低于前高处的 10，高于前低处的 −20
    ]  # fmt: skip
    _, found = run(bars)
    assert [d.key for d in found] == [f"bearish:{ms(4)}", f"bullish:{ms(4)}"]
    assert [(d.first_ms, d.first_cvd) for d in found] == [(ms(1), 10.0), (ms(2), -20.0)]


# ---------------------------------------------------------------- 两个极值之间的最小根数
@pytest.mark.parametrize(
    ("gap", "found_count"), [(1, 1), (2, 1), (3, 1), (4, 0)]
)  # BEARISH / BULLISH 的两个极值是第 1、4 根：相隔 3 根
def test_extremes_closer_than_the_minimum_gap_are_ignored(gap: int, found_count: int) -> None:
    rules = with_rules(
        "divergence", lookback=4, confirm_bars=3, vol_base_days=1, vol_min_bars=4, min_gap_bars=gap
    )
    for bars in (BEARISH, BULLISH):
        _, found = divergence.rebuild(bars, rules)
        assert len(found) == found_count, gap  # 刚好等于门槛算通过


def test_too_close_an_extreme_is_dropped_not_replaced_by_an_older_one() -> None:
    """最近的前高太近就不判，不会退回去找更早、更低的高点凑一个背离。"""
    bars = [b(0, 108, 10), b(1, 100, 10), b(2, 100, -5), b(3, 110, -5), b(4, 112, -5)]
    _, (div,) = run(bars)
    assert (div.first_ms, div.second_ms) == (ms(3), ms(4))
    rules = with_rules(
        "divergence", lookback=4, confirm_bars=3, vol_base_days=1, vol_min_bars=4, min_gap_bars=2
    )
    assert divergence.rebuild(bars, rules)[1] == ()


# ---------------------------------------------------------------- tentative / pending
@pytest.mark.parametrize(("vol", "verdict"), [(100.0, "pending"), (99.0, "tentative")])
def test_low_volume_second_extreme_is_tentative(vol: float, verdict: str) -> None:
    _, (div,) = run([*BEARISH[:4], b(4, 112, 5, vol=vol)])
    assert (div.vol_rel, div.verdict) == (vol / 100, verdict)


def test_missing_baseline_means_tentative() -> None:
    rules = with_rules("divergence", lookback=4, confirm_bars=3, vol_base_days=1, vol_min_bars=5)
    _, (div,) = divergence.rebuild(BEARISH, rules)  # 之前只有 4 根，基线要 5 根
    assert (div.vol_rel, div.verdict) == (None, "tentative")


# ---------------------------------------------------------------- 改判
def confirming(index: int, vol: float = 180.0, *, down: bool = True) -> BarAgg:
    """一根放量的阴线（或阳线），不创新高新低。"""
    return b(index, 104 if down else 106, vol=vol, open_=106 if down else 104, high=110, low=100)


@pytest.mark.parametrize("second_vol", [100.0, 99.0], ids=["pending", "tentative"])
@pytest.mark.parametrize("at", [5, 7], ids=["next_bar", "last_allowed_bar"])
def test_confirmed_by_high_volume_bar_in_direction(second_vol: float, at: int) -> None:
    bars = [*BEARISH[:4], b(4, 112, 5, vol=second_vol), *QUIET[: at - 5], confirming(at)]
    state, (div,) = run(bars)
    assert (div.verdict, div.verdict_ms) == ("confirmed", ms(at + 1))
    assert div.detected_ms == ms(5)  # 出现时刻与 key 不随改判变化
    assert div.key == f"bearish:{ms(4)}"
    assert (state.open, state.closed) == ((), (div,))


@pytest.mark.parametrize(
    ("bar", "why"),
    [
        (confirming(5, 179.0), "量能 1.79 倍不到 1.8"),
        (confirming(5, 300.0, down=False), "放量但收阳，不是顺向"),
        (b(5, 105, vol=300.0), "放量十字星（收盘 = 开盘）不算收阴"),
    ],
)
def test_not_confirmed_when(bar: BarAgg, why: str) -> None:
    _, (div,) = run([*BEARISH, bar])
    assert div.verdict == "pending", why


def test_bullish_needs_an_up_bar() -> None:
    up = b(5, 96, vol=180.0, open_=94, high=100, low=90)
    _, (div,) = run([*BULLISH, up])
    assert (div.verdict, div.verdict_ms) == ("confirmed", ms(6))
    down = b(5, 94, vol=180.0, open_=96, high=100, low=90)
    _, (div,) = run([*BULLISH, down])
    assert div.verdict == "pending"


def test_expires_at_the_end_of_the_confirm_window() -> None:
    state, (div,) = run([*BEARISH, *QUIET[:2]])
    assert (div.verdict, state.open) == ("pending", (div,))  # 第 6 根收盘：还差一根
    state, (div,) = run([*BEARISH, *QUIET[:3]])
    assert (div.verdict, div.verdict_ms) == ("expired", div.expires_ms)
    assert div.verdict_ms == ms(8)
    assert (state.open, state.closed) == ((), (div,))


def test_bar_after_the_window_cannot_confirm() -> None:
    # 第 7 根缺失；第 8 根放量收阴，但它的收盘已过了到期时刻
    _, (div,) = run([*BEARISH, *QUIET[:2], confirming(8)])
    assert (div.verdict, div.verdict_ms) == ("expired", ms(9))
    assert div.verdict_ms > div.expires_ms


def test_verdict_is_final_once_judged() -> None:
    _, (div,) = run([*BEARISH, *QUIET[:3], confirming(8), confirming(9)])
    assert div.verdict == "expired"
    _, (div,) = run([*BEARISH, confirming(5), *QUIET[1:4]])
    assert (div.verdict, div.verdict_ms) == ("confirmed", ms(6))


def test_judged_divergence_is_kept_for_keep_h_then_dropped() -> None:
    bars = [*BEARISH, confirming(5), *QUIET[1:]]  # 第 5 根收盘（= ms(6)）改判，保留 5 小时
    state, found = run(bars[:11])  # 最后一根第 10 根，收盘 ms(11) = 改判后刚好 5 小时
    assert [d.verdict for d in found] == ["confirmed"]
    assert len(state.closed) == 1
    state, found = run(bars[:12])
    assert (found, state.open, state.closed) == ((), (), ())


def test_output_is_sorted_by_detection_time() -> None:
    # 第 5 根是新窗口里的价格高点（最高 113），之后三根净卖出，第 9 根最高 120 创新高
    again = [b(5, 108, 0), b(6, 100, -5), b(7, 100, -5), b(8, 100, -5), b(9, 115, 5)]
    state, found = run([*BEARISH, *again])
    # 第一个已到期（closed），第二个刚出现（open）：输出按出现时刻升序
    assert [d.second_ms for d in found] == [ms(4), ms(9)]
    assert [d.verdict for d in found] == ["expired", "pending"]
    assert (found[1].first_ms, found[1].first_cvd, found[1].second_cvd) == (ms(5), 15.0, 5.0)
    assert (len(state.closed), len(state.open)) == (1, 1)


# ---------------------------------------------------------------- 增量 / 重建 / 无未来函数
WALK = with_rules(
    "divergence", lookback=12, confirm_bars=4, vol_base_days=2, vol_min_bars=24, keep_h=30
)


def random_bars(count: int, seed: int) -> list[BarAgg]:
    rng = random.Random(seed)  # noqa: S311 - 测试造数，不是安全用途
    close, bars = 50_000.0, []
    for i in range(count):
        open_ = close
        close = max(1_000.0, close + rng.gauss(0, 150))
        vol = rng.choice([40.0, 80.0, 100.0, 120.0, 400.0])
        net = None if rng.random() < 0.02 else round(rng.uniform(-0.3, 0.3) * vol, 1)
        bars.append(
            b(i, close, net, vol=vol, open_=open_,
              high=max(open_, close) + abs(rng.gauss(0, 60)),
              low=min(open_, close) - abs(rng.gauss(0, 60)))
        )  # fmt: skip
    return bars


def test_incremental_equals_rebuild_and_covers_every_verdict() -> None:
    bars = random_bars(420, seed=21)
    state = divergence.init_state(WALK)
    seen: set[str] = set()
    for count in range(1, len(bars) + 1):
        state, found = divergence.step(state, bars[:count], WALK)
        seen.update(d.verdict for d in found)
        now = bars[count - 1].close_ms
        assert all(d.detected_ms <= d.verdict_ms <= now for d in found)
        assert [d.detected_ms for d in found] == sorted(d.detected_ms for d in found)
        if count % 35 == 0 or count == len(bars):
            fresh, fresh_found = divergence.rebuild(bars[:count], WALK)
            assert dump_state(state) == dump_state(fresh)
            assert found == fresh_found
    assert seen == {"tentative", "pending", "confirmed", "expired"}


def test_a_minimum_gap_only_removes_divergences() -> None:
    bars = random_bars(420, seed=21)
    part = WALK.divergence.model_copy(update={"min_gap_bars": 5, "keep_h": 10_000.0})
    loose = part.model_copy(update={"min_gap_bars": 1})
    _, strict = divergence.rebuild(bars, WALK.model_copy(update={"divergence": part}))
    _, every = divergence.rebuild(bars, WALK.model_copy(update={"divergence": loose}))
    assert strict == tuple(d for d in every if d.second_ms - d.first_ms >= 5 * H)
    assert 0 < len(strict) < len(every)


def test_chunked_and_restored_state_match_one_shot() -> None:
    bars = random_bars(300, seed=8)
    one_shot, found = divergence.rebuild(bars, WALK)
    state = divergence.init_state(WALK)
    for end in (1, 13, 14, 150, 299, 300):
        state, chunk_found = divergence.step(state, bars[:end], WALK)
        state = load_state(DivergenceState, dump_state(state))
    assert (state, chunk_found) == (one_shot, found)


def test_step_is_idempotent_and_does_not_mutate() -> None:
    before = divergence.init_state(DIV)
    snapshot = dump_state(before)
    state, found = divergence.step(before, BEARISH, DIV)
    assert dump_state(before) == snapshot
    assert divergence.step(state, BEARISH, DIV) == (state, found)


def test_no_lookahead_future_bars_do_not_change_the_past() -> None:
    bars = random_bars(200, seed=4)
    future = [b(i, 10.0, 99.0, vol=9_999.0) for i in range(120, 200)]  # 完全不同的未来
    mixed = [*bars[:120], *future]
    past, _ = divergence.rebuild(bars[:120], WALK)  # 处理前 120 根时根本看不到未来
    one_shot, found = divergence.rebuild(mixed, WALK)  # 一口气处理，后面的条就在同一个列表里
    resumed, resumed_found = divergence.step(past, mixed, WALK)
    assert dump_state(resumed) == dump_state(one_shot)
    assert resumed_found == found
    # 同一段过去接上原本的未来：前 120 根时的状态仍然一样
    original, _ = divergence.rebuild(bars, WALK)
    continued, _ = divergence.step(past, bars, WALK)
    assert dump_state(continued) == dump_state(original)


# ---------------------------------------------------------------- 入参校验
def test_step_rejects_bad_input() -> None:
    state = divergence.init_state(DIV)
    with pytest.raises(ValueError, match="周期"):
        divergence.step(state, [mk(0, 100.0, tf="4h")], DIV)
    with pytest.raises(ValueError, match="升序"):
        divergence.step(state, [BEARISH[1], BEARISH[0]], DIV)
    stale = DivergenceState("4h", NO_CURSOR)
    with pytest.raises(ValueError, match="从零重建"):
        divergence.step(stale, BEARISH, DIV)
