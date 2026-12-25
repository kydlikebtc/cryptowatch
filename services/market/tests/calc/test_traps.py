"""calc/traps：套单识别的 P90 触发、方向、状态流转、强度分档与归档（P2 规格 3.6）。

手工序列把窗口缩小：OI 增量样本取前 2 天（12 根 4H，至少 10 根）、量能基线取前 2 天（至少 4 根）、
跟踪期 24 小时（6 根）。每根缺省成交量 100、振幅 10；OI 快照打在每根开盘前 30 秒。
前 12 根的 OI 增量是 1、2、…、9、10、10、12（P90 = 10），第 12 根是被检验的那根。
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import pytest

from market.calc import traps
from market.calc.state_codec import dump_state, load_state
from market.calc.states import NO_CURSOR, TrapState
from market.calc.types_p2 import TrapCtx
from market.domain import OiSnap, Venue
from market.domain_p2 import BarAgg, PartialFlow, Trap
from market.rules.structure_model import StructureRules

from .pdt_bars import RULES, H, mk, oi_at, open_ms, with_rules

TR = with_rules(
    "traps", oi_base_days=2, oi_min_samples=10, vol_base_days=2, vol_min_bars=4, track_h=24,
    history_max=2,
)  # fmt: skip
BASE = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 10.0, 12.0]  # P90 = 10
ENTRY = 12
BAR_MS = 4 * H


def ms(index: int) -> int:
    return open_ms(index, "4h")


def perp(index: int, close: float = 100.0, net: float | None = 0.0, **kwargs: Any) -> BarAgg:
    return mk(index, close, net=net, **kwargs)


def spot(index: int, net: float | None = 0.0, vol: float = 100.0) -> BarAgg:
    return mk(index, 100.0, net=net, vol=vol, market="spot")


def oi_snaps(deltas: Sequence[float], *, offset_ms: int = -30_000,
             venue: Venue = "binance") -> list[OiSnap]:  # fmt: skip
    """第 k 条快照在第 k 根开盘前 30 秒，所以第 k 根的 OI 增量就是 `deltas[k]`。"""
    level, out = 1_000.0, [oi_at(ms(0) + offset_ms, 1_000.0, venue)]
    for k, delta in enumerate(deltas, start=1):
        level += delta
        out.append(oi_at(ms(k) + offset_ms, level, venue))
    return out


def scene(
    entry_delta: float = 10.0,
    entry_net: float | None = 20.0,
    after: Sequence[BarAgg] = (),
    spot_bars: Sequence[BarAgg] = (),
    rules: StructureRules = TR,
) -> tuple[TrapState, tuple[Trap, ...]]:
    """12 根基线 + 第 12 根进场（成本区 [95, 105]）+ 之后的若干根。"""
    bars = [*(perp(i) for i in range(ENTRY)), perp(ENTRY, 100.0, entry_net), *after]
    deltas = [*BASE, entry_delta, *([0.0] * len(after))]
    return traps.rebuild("binance", bars, TrapCtx(oi_snaps(deltas), tuple(spot_bars)), rules)


# ---------------------------------------------------------------- 触发
def test_init_state() -> None:
    state = traps.init_state("bybit")
    assert state == TrapState("bybit", NO_CURSOR, (), ())
    assert traps.step(state, [], TrapCtx((), ()), RULES) == (state, ())


def test_long_trap_appears_with_all_fields() -> None:
    state, (trap,) = scene()
    assert trap == Trap(
        key=f"binance:long:{ms(ENTRY)}", venue="binance", side="long",
        entry_ms=ms(ENTRY), detected_ms=ms(ENTRY + 1), zone_lo=95.0, zone_hi=105.0,
        oi_delta_base=10.0, oi_p90_base=10.0, net_base=20.0, strength=None, strength_ratio=None,
        status="open", status_ms=ms(ENTRY + 1), prev_status=None, expires_ms=ms(ENTRY + 1) + 24 * H,
    )  # fmt: skip
    assert (state.open, state.archived, state.cursor_ms) == ((trap,), (), ms(ENTRY))


def test_negative_net_buy_means_short() -> None:
    _, (trap,) = scene(entry_net=-20.0)
    assert (trap.side, trap.key, trap.net_base) == ("short", f"binance:short:{ms(ENTRY)}", -20.0)


@pytest.mark.parametrize(
    ("kwargs", "why"),
    [
        ({"entry_delta": 9.5}, "OI 增量低于 P90"),
        ({"entry_net": 0.0}, "主动净买恰为 0，判不了方向"),
        ({"entry_net": None}, "缺买卖量，判不了方向"),
    ],
)
def test_no_trap_when(kwargs: dict[str, Any], why: str) -> None:
    _, found = scene(**kwargs)
    assert found == (), why


def partial(net: float, gap_vol: float, minutes: int = 238) -> tuple[TrapState, tuple[Trap, ...]]:
    """进场那根只有 `minutes` 分钟带买卖量：已知净量 `net`，其余分钟共成交 `gap_vol`。"""
    entry = replace(
        perp(ENTRY, 100.0, None), partial_flow=PartialFlow(net, gap_vol, minutes)
    )  # fmt: skip
    bars = [*(perp(i) for i in range(ENTRY)), entry]
    return traps.rebuild("binance", bars, TrapCtx(oi_snaps([*BASE, 10.0]), ()), TR)


@pytest.mark.parametrize(("net", "side"), [(20.0, "long"), (-20.0, "short")])
def test_a_small_flow_gap_that_cannot_flip_the_side_still_counts(net: float, side: str) -> None:
    _, (trap,) = partial(net, gap_vol=1.5)
    assert (trap.side, trap.net_base) == (side, net)
    assert trap.flow_coverage == pytest.approx(238 / 240)
    assert (trap.zone_lo, trap.zone_hi, trap.status) == (95.0, 105.0, "open")


@pytest.mark.parametrize(
    ("net", "gap_vol", "minutes", "why"),
    [
        (20.0, 20.0, 238, "缺口全是反方向的话刚好抵平，判不了"),
        (-12.0, 72.8, 239, "缺口比净量大，方向可能反过来"),
        (20.0, 1.5, 215, "覆盖不到九成"),
        (0.0, 0.0, 239, "已知净量恰为 0"),
    ],
)
def test_a_flow_gap_that_could_change_the_answer_is_skipped(
    net: float, gap_vol: float, minutes: int, why: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("INFO"):
        _, found = partial(net, gap_vol, minutes)
    assert found == (), why
    assert "trap_skipped_no_side" in caplog.text


def test_flow_coverage_exactly_at_the_floor_is_enough() -> None:
    _, (trap,) = partial(20.0, gap_vol=19.9, minutes=216)  # 216 / 240 = bars.min_coverage
    assert trap.flow_coverage == TR.bars.min_coverage


def test_a_bar_with_full_flow_carries_no_coverage_note() -> None:
    _, (trap,) = scene()
    assert trap.flow_coverage is None


def test_a_trap_judged_from_partial_flow_survives_a_restart() -> None:
    state, _ = partial(20.0, gap_vol=1.5)
    assert load_state(TrapState, dump_state(state)) == state


def test_needs_enough_oi_samples() -> None:
    # 第 9 根之前只有 9 个样本（要 10 个）：增量再大也不判；到第 10 根样本够了才判
    bars = [perp(i, 100.0, 20.0) for i in range(11)]
    deltas = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 500.0, 600.0]
    _, found = traps.rebuild("binance", bars[:10], TrapCtx(oi_snaps(deltas[:10]), ()), TR)
    assert found == ()
    _, (trap,) = traps.rebuild("binance", bars, TrapCtx(oi_snaps(deltas), ()), TR)
    assert trap.entry_ms == ms(10)


def test_bar_without_oi_neither_triggers_nor_counts_as_sample() -> None:
    snaps = oi_snaps([*BASE, 10.0])
    bars = [*(perp(i) for i in range(ENTRY)), perp(ENTRY, 100.0, 20.0)]
    # 去掉第 13 条快照（第 12 根收盘时刻的）：这根算不出增量
    _, found = traps.rebuild("binance", bars, TrapCtx(snaps[:-1], ()), TR)
    assert found == ()
    # 去掉第 3、4 条：第 2、3、4 根都缺开盘或收盘 OI，样本只剩 9 个 < 10
    holed = [s for k, s in enumerate(snaps) if k not in (3, 4)]
    _, found = traps.rebuild("binance", bars, TrapCtx(holed, ()), TR)
    assert found == ()


def test_samples_only_come_from_the_base_window_before_the_bar() -> None:
    # 窗口（前 12 根）之外有过极大的增量：不影响阈值
    bars = [perp(-1), *(perp(i) for i in range(ENTRY)), perp(ENTRY, 100.0, 20.0)]
    level, snaps = 1_000.0, [oi_at(ms(-1) - 30_000, 1_000.0)]
    for k, delta in enumerate([9_999.0, *BASE, 10.0]):
        level += delta
        snaps.append(oi_at(ms(k) - 30_000, level))
    _, (trap,) = traps.rebuild("binance", bars, TrapCtx(snaps, ()), TR)
    assert (trap.entry_ms, trap.oi_p90_base) == (ms(ENTRY), 10.0)


def test_shrinking_oi_never_triggers() -> None:
    bars = [*(perp(i) for i in range(ENTRY)), perp(ENTRY, 100.0, 20.0)]
    deltas = [*([-5.0] * ENTRY), -1.0]  # 增量 −1 高于 P90（−5），但 OI 在减少，不是进场
    _, found = traps.rebuild("binance", bars, TrapCtx(oi_snaps(deltas), ()), TR)
    assert found == ()


def test_venue_without_flow_history_is_skipped_honestly() -> None:
    bars = [mk(i, 100.0, net=None, venue="bybit") for i in range(ENTRY + 1)]
    ctx = TrapCtx(oi_snaps([*BASE, 50.0], venue="bybit"), ())
    state, found = traps.rebuild("bybit", bars, ctx, TR)
    assert (found, state.cursor_ms) == ((), ms(ENTRY))


def test_detection_does_not_depend_on_the_oi_basis() -> None:
    """触发只跟该所自己的历史分位比：OI 整体减半（双边改单边）识别结果不变，只有数量减半。"""
    bars = [*(perp(i) for i in range(ENTRY)), perp(ENTRY, 100.0, 20.0)]
    both = oi_snaps([*BASE, 10.0])
    single = [replace(snap, oi_base=snap.oi_base / 2) for snap in both]
    _, (before,) = traps.rebuild("binance", bars, TrapCtx(both, ()), TR)
    _, (after,) = traps.rebuild("binance", bars, TrapCtx(single, ()), TR)
    assert (after.oi_delta_base, after.oi_p90_base) == (5.0, 5.0)
    assert replace(after, oi_delta_base=10.0, oi_p90_base=10.0) == before


# ---------------------------------------------------------------- 状态流转
def statuses(after: Sequence[BarAgg], **kwargs: Any) -> list[tuple[str, str | None, int]]:
    """逐根喂 `after`，记下每根之后的 `(status, prev_status, status_ms)`。"""
    out: list[tuple[str, str | None, int]] = []
    for count in range(1, len(after) + 1):
        _, (trap,) = scene(after=after[:count], **kwargs)
        out.append((trap.status, trap.prev_status, trap.status_ms))
    return out


def test_adverse_close_with_volume_is_trapped() -> None:
    assert statuses([perp(13, 94.0)]) == [("trapped", "open", ms(14))]


def test_low_volume_exit_is_tentative_until_another_adverse_close() -> None:
    got = statuses([perp(13, 94.0, vol=99.0), perp(14, 100.0), perp(15, 94.9)])
    assert got == [
        ("tentative", "open", ms(14)),
        ("tentative", "open", ms(14)),  # 回到区内不改状态
        ("trapped", "tentative", ms(16)),
    ]


def test_exit_without_volume_baseline_is_tentative() -> None:
    rules = with_rules(
        "traps", oi_base_days=2, oi_min_samples=10, vol_base_days=2, vol_min_bars=13, track_h=24
    )
    assert statuses([perp(13, 94.0, vol=500.0)], rules=rules) == [("tentative", "open", ms(14))]


def test_favorable_exit_is_in_profit_and_can_flip_back() -> None:
    got = statuses([perp(13, 105.1), perp(14, 100.0), perp(15, 94.0), perp(16, 106.0)])
    assert got == [
        ("in_profit", "open", ms(14)),
        ("in_profit", "open", ms(14)),
        ("trapped", "in_profit", ms(16)),
        ("in_profit", "trapped", ms(17)),
    ]


def test_zone_edges_count_as_inside() -> None:
    got = statuses([perp(13, 95.0), perp(14, 105.0)])
    assert got == [("open", None, ms(13)), ("open", None, ms(13))]


def test_short_trap_mirrors_the_directions() -> None:
    got = statuses([perp(13, 106.0), perp(14, 94.0)], entry_net=-20.0)
    assert got == [("trapped", "open", ms(14)), ("in_profit", "trapped", ms(15))]


# ---------------------------------------------------------------- 强度
def spot_scene(nets: Sequence[float | None], *, base_bars: int = 12) -> Trap:
    """进场后三根现货的主动净量为 `nets`；现货基线每根成交量 100（单根均量 = 100）。"""
    after = [perp(13 + i) for i in range(len(nets))]
    spot_bars = [
        *(spot(i) for i in range(ENTRY + 1 - base_bars, ENTRY + 1)),
        *(spot(13 + i, net) for i, net in enumerate(nets)),
    ]
    _, (trap,) = scene(after=after, spot_bars=spot_bars)
    return trap


@pytest.mark.parametrize(
    ("nets", "ratio", "strength"),
    [
        ((30.0, 30.0, 20.0), 0.8, "strong"),  # 边界：恰为 0.8
        ((30.0, 30.0, 19.0), 0.79, "mid"),
        ((15.0, 10.0, 10.0), 0.35, "mid"),  # 边界：恰为 0.35
        ((15.0, 10.0, 9.0), 0.34, "weak"),
        ((-30.0, -30.0, -20.0), 0.8, "strong"),  # 取绝对值，不分方向
        ((90.0, -90.0, 0.0), 0.0, "weak"),  # 三根相抵
        ((90.0, 90.0, 90.0), 2.7, "strong"),  # 分母是单根均量，比值可以大于 1
    ],
)
def test_strength_tiers(nets: tuple[float, ...], ratio: float, strength: str) -> None:
    trap = spot_scene(nets)
    assert trap.strength_ratio == ratio  # 净量与均量都是整数，比值精确
    assert trap.strength == strength


def test_strength_waits_for_all_bars_and_needs_flow_and_baseline() -> None:
    assert spot_scene((30.0, 30.0)).strength is None  # 根数未满
    partial = spot_scene((30.0, None, 30.0))
    assert (partial.strength, partial.strength_ratio) == (None, None)  # 缺现货买卖量
    assert spot_scene((30.0, 30.0, 30.0), base_bars=3).strength is None  # 基线不足 4 根
    # 现货条根本没传（该所没有现货数据）
    _, (trap,) = scene(after=[perp(13), perp(14), perp(15)])
    assert (trap.strength, trap.strength_ratio) == (None, None)


def test_strength_ignores_spot_bars_that_have_not_closed_yet() -> None:
    spot_bars = [*(spot(i) for i in range(1, 13)), spot(13, 30.0), spot(14, 30.0), spot(15, 30.0)]
    # 永续只处理到第 14 根：第 15 根现货虽然在入参里，但那时还没收盘
    _, (trap,) = scene(after=[perp(13), perp(14)], spot_bars=spot_bars)
    assert trap.strength is None
    _, (trap,) = scene(after=[perp(13), perp(14), perp(15)], spot_bars=spot_bars)
    assert trap.strength == "strong"


# ---------------------------------------------------------------- 归档
def test_archived_when_tracking_period_ends() -> None:
    after = [perp(13, 94.0), *(perp(i) for i in range(14, 19))]
    state, (trap,) = scene(after=after[:5])  # 第 17 根收盘：进场后 20 小时
    assert (trap.status, state.archived) == ("trapped", ())
    state, found = scene(after=after)  # 第 18 根收盘 = detected_ms + 24 小时
    assert (found, state.open) == ((), ())
    (gone,) = state.archived
    assert (gone.status, gone.prev_status, gone.status_ms) == ("archived", "trapped", ms(19))
    assert gone.status_ms == gone.expires_ms


def test_archiving_bar_does_not_change_status_first() -> None:
    after = [*(perp(i) for i in range(13, 18)), perp(18, 80.0)]  # 最后一根大跌，但只做归档
    state, _ = scene(after=after)
    assert state.archived[0].prev_status == "open"


def test_archive_keeps_only_the_latest_history_max() -> None:
    count = ENTRY + 3 + 8
    bars = [perp(i, 100.0, 20.0) for i in range(count)]
    deltas = [*BASE, 50.0, 60.0, 70.0, *([0.0] * 8)]  # 第 12、13、14 根连续三次进场
    state, found = traps.rebuild("binance", bars, TrapCtx(oi_snaps(deltas), ()), TR)
    assert found == ()
    assert [t.entry_ms for t in state.archived] == [ms(13), ms(14)]  # history_max = 2


# ---------------------------------------------------------------- 增量 / 重建 / 无未来函数
WALK = with_rules(
    "traps", oi_base_days=5, oi_min_samples=12, vol_base_days=3, vol_min_bars=6, track_h=40,
    oi_pctl=80,
)  # fmt: skip


def random_scene(count: int, seed: int) -> tuple[list[BarAgg], TrapCtx]:
    rng = random.Random(seed)  # noqa: S311 - 测试造数，不是安全用途
    close, level = 50_000.0, 80_000.0
    bars, spots, snaps = [], [], []
    for i in range(count):
        close = max(1_000.0, close + rng.gauss(0, 500))
        vol = rng.choice([60.0, 100.0, 140.0])
        net = None if rng.random() < 0.03 else round(rng.uniform(-0.4, 0.4) * vol, 1)
        wick = abs(rng.gauss(0, 150))
        bars.append(mk(i, close, net=net, vol=vol, high=close + wick, low=close - wick))
        spot_vol = rng.choice([50.0, 100.0])
        spots.append(spot(i, round(rng.uniform(-0.9, 0.9) * spot_vol, 1), spot_vol))
        for minute in (0, 60, 120, 180, 232):  # 每根 5 条快照，时刻带抖动
            level += rng.gauss(0, 120)
            if minute == 232 and rng.random() < 0.04:
                continue  # 偶尔缺掉收盘前那条：这根与下一根都取不到 OI
            # 第 0 分钟那条因抖动落在开盘之后，取开盘时刻的 OI 时不能用它
            snaps.append(oi_at(ms(i) + minute * 60_000 + rng.randrange(0, 50_000), level))
    return bars, TrapCtx(tuple(snaps), tuple(spots))


def visible(ctx: TrapCtx, now_ms: int) -> TrapCtx:
    """截到 `now_ms` 时刻真正看得到的输入。"""
    return TrapCtx(
        tuple(s for s in ctx.oi if s.ts_ms <= now_ms),
        tuple(b for b in ctx.spot_bars if b.close_ms <= now_ms),
    )


def test_incremental_equals_rebuild_and_covers_every_status() -> None:
    bars, ctx = random_scene(260, seed=13)
    state = traps.init_state("binance")
    seen: set[str] = set()
    strengths: set[str | None] = set()
    for count in range(1, len(bars) + 1):
        now = bars[count - 1].close_ms
        state, found = traps.step(state, bars[:count], visible(ctx, now), WALK)
        seen.update(t.status for t in found)
        strengths.update(t.strength for t in found)
        assert all(t.detected_ms <= t.status_ms <= now < t.expires_ms for t in found)
        assert [t.entry_ms for t in found] == sorted(t.entry_ms for t in found)
    # 一口气重建时入参里带着全部「未来」的快照与现货条：结果必须与逐根只看当下的一致
    fresh, fresh_found = traps.rebuild("binance", bars, ctx, WALK)
    assert dump_state(state) == dump_state(fresh)
    assert found == fresh_found
    assert seen == {"open", "tentative", "trapped", "in_profit"}
    assert strengths == {None, "weak", "mid", "strong"}
    assert len(fresh.archived) >= 5
    assert all(t.status == "archived" and t.prev_status for t in fresh.archived)


def test_chunked_and_restored_state_match_one_shot() -> None:
    bars, ctx = random_scene(200, seed=2)
    one_shot, found = traps.rebuild("binance", bars, ctx, WALK)
    state = traps.init_state("binance")
    for end in (1, 40, 41, 150, 200):
        state, chunk_found = traps.step(state, bars[:end], ctx, WALK)
        state = load_state(TrapState, dump_state(state))
    assert (state, chunk_found) == (one_shot, found)


def test_step_is_idempotent_and_does_not_mutate() -> None:
    bars, ctx = random_scene(80, seed=6)
    before = traps.init_state("binance")
    snapshot = dump_state(before)
    state, found = traps.step(before, bars, ctx, WALK)
    assert dump_state(before) == snapshot
    assert traps.step(state, bars, ctx, WALK) == (state, found)


# ---------------------------------------------------------------- 入参校验
def test_step_rejects_bad_input() -> None:
    state = traps.init_state("binance")
    empty = TrapCtx((), ())
    with pytest.raises(ValueError, match="周期"):
        traps.step(state, [mk(0, 100.0, tf="1h")], empty, TR)
    with pytest.raises(ValueError, match="场所"):
        traps.step(state, [mk(0, 100.0, venue="okx")], empty, TR)
    with pytest.raises(ValueError, match="市场"):
        traps.step(state, [mk(0, 100.0, market="spot")], empty, TR)
    with pytest.raises(ValueError, match="升序"):
        traps.step(state, [perp(1), perp(0)], empty, TR)
    with pytest.raises(ValueError, match="市场"):
        traps.step(state, [perp(0)], TrapCtx((), (perp(0),)), TR)
    with pytest.raises(ValueError, match="场所"):
        traps.step(state, [perp(0)], TrapCtx((oi_at(ms(0), 1.0, "okx"),), ()), TR)
