"""梯度图 1.1 的 P2 条目：箱体价位（未发生）与破位 / 拐点 / 背离 / 套单（已发生）。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from contract import (
    LadderBlock,
    LadderItem,
    PivotsBlock,
    PrevRange,
    RangeBlock,
    TrackedBreakout,
)
from contract.samples import build_ladder_block as build_sample_ladder
from contract.samples import build_pivots_block, build_range_block
from market.calc.ladder import build_ladder_block
from market.calc.ladder_p2 import P2Items, p2_items
from market.calc.states import BreakoutTrack
from market.calc.types_p2 import LadderExtras
from market.domain_p2 import Divergence, Trap
from market.rules import load_rules
from market.rules.p2 import load_structure_rules

RULES = load_structure_rules()
P2 = RULES.ladder
HOUR_MS = 3_600_000
NOW_MS = 1_797_674_400_000
PRICE = 97_000.0
RANGE: RangeBlock = build_range_block()
PIVOTS: PivotsBlock = build_pivots_block()


def _extras(
    *,
    range_block: RangeBlock | None = None,
    pivots: PivotsBlock | None = None,
    breakouts: tuple[BreakoutTrack, ...] = (),
    divergences: tuple[Divergence, ...] = (),
    traps: tuple[Trap, ...] = (),
    now_ms: int = NOW_MS,
) -> LadderExtras:
    return LadderExtras(
        now_ms,
        range_block,
        pivots,
        breakouts,
        divergences,
        traps,
        P2,
        RULES.breakout,
        RULES.rule_version,
    )


def _track(
    timeframe: str = "4h", direction: int = 1, *, brk_h: float = 30.0, **changes: object
) -> BreakoutTrack:
    high, low = 98_000.0, 96_000.0
    edge = high if direction == 1 else low
    width = high - low
    base = BreakoutTrack(
        timeframe=timeframe,  # type: ignore[arg-type]
        box_start_ms=NOW_MS - 200 * HOUR_MS,
        high=high,
        low=low,
        dir=direction,  # type: ignore[arg-type]
        brk_px=edge + direction * 0.25 * width,
        tp1=edge + direction * 0.75 * width,
        tp2=edge + direction * 1.15 * width,
        brk_ms=NOW_MS - round(brk_h * HOUR_MS),
        break_close=edge + direction * 0.3 * width,
        vol_rel=1.82,
        vol_tag="warm",
        extreme_px=edge + direction * 0.4 * width,
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def _divergence(verdict: str = "pending", *, hours_ago: float = 10.0) -> Divergence:
    detected = NOW_MS - round(hours_ago * HOUR_MS)
    return Divergence(
        key=f"bearish:{detected - HOUR_MS}",
        kind="bearish",
        dir=-1,
        first_ms=detected - 9 * HOUR_MS,
        first_px=98_200.0,
        first_cvd=1_200.0,
        second_ms=detected - HOUR_MS,
        second_px=98_560.0,
        second_cvd=900.0,
        detected_ms=detected,
        vol_rel=0.8,
        verdict=verdict,  # type: ignore[arg-type]
        verdict_ms=detected,
        expires_ms=detected + 6 * HOUR_MS,
    )


def _trap(side: str = "long", status: str = "trapped", *, hours_ago: float = 20.0) -> Trap:
    detected = NOW_MS - round(hours_ago * HOUR_MS)
    return Trap(
        key=f"binance:{side}:{detected - 4 * HOUR_MS}",
        venue="binance",
        side=side,  # type: ignore[arg-type]
        entry_ms=detected - 4 * HOUR_MS,
        detected_ms=detected,
        zone_lo=98_050.0,
        zone_hi=98_600.0,
        oi_delta_base=2_400.0,
        oi_p90_base=1_800.0,
        net_base=350.0 if side == "long" else -350.0,
        strength="mid",
        strength_ratio=0.5,
        status=status,  # type: ignore[arg-type]
        status_ms=detected + 4 * HOUR_MS,
        prev_status="open",
        expires_ms=detected + 72 * HOUR_MS,
    )


def _by_label(items: tuple[LadderItem, ...]) -> dict[str, LadderItem]:
    out = {item.label: item for item in items}
    assert len(out) == len(items), "同一侧不应出现重名条目"
    return out


# ---------------------------------------------------------------- 类别与空输入
def test_categories_follow_the_rule_file_even_without_any_input() -> None:
    items = p2_items(PRICE, _extras())
    assert [(c.id, c.name, c.side) for c in items.categories] == [
        (cat_id, cat.name, cat.side) for cat_id, cat in P2.categories.items()
    ]
    assert items.upcoming == ()
    assert items.past == ()


# ---------------------------------------------------------------- 未发生：箱体价位
def test_range_items_match_the_contract_sample() -> None:
    """样例 range 块（4H 箱内、1H 破位后）推出的条目，价位与优先级同契约样例里的 range 类别。"""
    ours = p2_items(build_sample_ladder().price, _extras(range_block=RANGE))
    sample = [i for i in build_sample_ladder().upcoming if i.cat == "range"]
    assert sorted((round(i.price, 6), i.priority, i.side) for i in ours.upcoming) == sorted(
        (round(i.price, 6), i.priority, i.side) for i in sample
    )
    assert {i.cat for i in ours.upcoming} == {"range"}
    assert all(i.time_ms is None and i.dir is None for i in ours.upcoming)


def test_box_in_range_lists_edges_profile_confirm_and_targets() -> None:
    box = RANGE.range_4h
    assert box.high is not None
    assert box.low is not None
    width = box.high - box.low
    rows = _by_label(
        tuple(
            i
            for i in p2_items(PRICE, _extras(range_block=RANGE)).upcoming
            if i.label.startswith("4H")
        )
    )
    prio = P2.range_priority
    assert (rows["4H 上沿"].price, rows["4H 上沿"].priority) == (box.high, prio["edge"])
    assert (rows["4H 下沿"].price, rows["4H 下沿"].priority) == (box.low, prio["edge"])
    assert (rows["4H 箱内 POC"].price, rows["4H 箱内 POC"].priority) == (box.poc, prio["poc"])
    assert (rows["4H 箱内 VAH"].price, rows["4H 箱内 VAH"].priority) == (box.vah, prio["va"])
    assert (rows["4H 箱内 VAL"].price, rows["4H 箱内 VAL"].priority) == (box.val, prio["va"])
    assert rows["4H 向上破位确认位"].price == pytest.approx(box.high + 0.25 * width)
    assert rows["4H 向下破位确认位"].price == pytest.approx(box.low - 0.25 * width)
    assert rows["4H 向上破位确认位"].priority == prio["brk"]
    assert rows["4H 上破 TP1"].price == pytest.approx(box.high + 0.75 * width)
    assert rows["4H 上破 TP2"].price == pytest.approx(box.high + 1.15 * width)
    assert rows["4H 下破 TP1"].price == pytest.approx(box.low - 0.75 * width)
    assert rows["4H 下破 TP2"].price == pytest.approx(box.low - 1.15 * width)
    assert (rows["4H 上破 TP1"].priority, rows["4H 上破 TP2"].priority) == (
        prio["tp1"],
        prio["tp2"],
    )
    assert len(rows) == 11
    assert rows["4H 上沿"].side == "resistance"
    assert rows["4H 下沿"].side == "support"
    assert rows["4H 上沿"].strength == "high"
    assert rows["4H 上破 TP2"].strength == "med"
    assert ("周期", "4H") in rows["4H 上沿"].kv


def test_box_without_profile_skips_the_three_profile_rows() -> None:
    bare = RANGE.range_4h.model_copy(
        update={"poc": None, "vah": None, "val": None, "dev_state": None}
    )
    block = RANGE.model_copy(update={"range_4h": bare})
    labels = {i.label for i in p2_items(PRICE, _extras(range_block=block)).upcoming}
    assert "4H 上沿" in labels
    assert not {label for label in labels if "箱内" in label}


def test_breakout_phase_lists_only_targets_not_hit_yet_with_1h_penalty() -> None:
    brk = RANGE.range_1h.breakout
    assert brk is not None
    assert not brk.tp1_hit
    rows = _by_label(
        tuple(
            i
            for i in p2_items(PRICE, _extras(range_block=RANGE)).upcoming
            if i.label.startswith("1H")
        )
    )
    assert set(rows) == {"1H 上破 TP1", "1H 上破 TP2"}
    penalty = P2.range_1h_penalty
    assert rows["1H 上破 TP1"].price == brk.tp1
    assert rows["1H 上破 TP1"].priority == P2.range_priority["tp1"] - penalty
    assert rows["1H 上破 TP2"].priority == P2.range_priority["tp2"] - penalty

    hit = RANGE.model_copy(
        update={
            "range_1h": RANGE.range_1h.model_copy(
                update={"breakout": brk.model_copy(update={"tp1_hit": True})}
            )
        }
    )
    labels = {
        i.label
        for i in p2_items(PRICE, _extras(range_block=hit)).upcoming
        if i.label.startswith("1H")
    }
    assert labels == {"1H 上破 TP2"}


def test_failed_breakout_has_no_pending_targets() -> None:
    brk = RANGE.range_1h.breakout
    assert brk is not None
    failed = RANGE.model_copy(
        update={
            "range_1h": RANGE.range_1h.model_copy(
                update={"breakout": brk.model_copy(update={"failed": True})}
            )
        }
    )
    assert not [
        i for i in p2_items(PRICE, _extras(range_block=failed)).upcoming if i.label.startswith("1H")
    ]


def _with_prior(**changes: object) -> RangeBlock:
    """4H 在箱内，旁边还有一次仍在跟踪的旧破位（上破 90,000 – 92,000）。"""
    brk = RANGE.range_1h.breakout
    assert brk is not None
    old = brk.model_copy(
        update={
            "dir": 1, "brk_px": 92_500.0, "tp1": 93_500.0, "tp2": 94_300.0,
            "tp1_hit": False, "tp2_hit": False, "failed": False, **changes,
        }
    )  # fmt: skip
    box = PrevRange(
        start_ms=old.brk_ms - 40 * HOUR_MS, end_ms=old.brk_ms, high=92_000.0, low=90_000.0,
        mid=91_000.0, width_usd=2_000.0, duration_h=40.0, exit_dir=1,
    )  # fmt: skip
    tracked = TrackedBreakout(range=box, breakout=old)
    four = RANGE.range_4h.model_copy(update={"prior_breakout": tracked})
    return RANGE.model_copy(update={"range_4h": four})


def test_targets_of_a_break_still_tracked_beside_the_new_box_are_listed_apart() -> None:
    plain = p2_items(PRICE, _extras(range_block=RANGE)).upcoming
    ours = _by_label(p2_items(PRICE, _extras(range_block=_with_prior())).upcoming)
    assert set(ours) - {i.label for i in plain} == {"4H 前次上破 TP1", "4H 前次上破 TP2"}
    tp1 = ours["4H 前次上破 TP1"]
    assert (tp1.price, tp1.priority) == (93_500.0, P2.range_priority["tp1"])
    assert ("箱体", "90,000 – 92,000") in tp1.kv  # 与当前箱体自己的目标位分得开
    assert ours["4H 上破 TP1"].price != tp1.price


@pytest.mark.parametrize(
    ("changes", "labels"),
    [({"tp1_hit": True}, {"4H 前次上破 TP2"}), ({"failed": True}, set())],
)
def test_prior_targets_already_hit_or_failed_are_left_out(
    changes: dict[str, object], labels: set[str]
) -> None:
    items = p2_items(PRICE, _extras(range_block=_with_prior(**changes))).upcoming
    assert {i.label for i in items if "前次" in i.label} == labels


def test_side_is_neutral_without_price_or_at_the_same_level() -> None:
    box = RANGE.range_4h
    assert {i.side for i in p2_items(None, _extras(range_block=RANGE)).upcoming} == {"neutral"}
    at_edge = _by_label(p2_items(box.high, _extras(range_block=RANGE)).upcoming)
    assert at_edge["4H 上沿"].side == "neutral"


# ---------------------------------------------------------------- 已发生：破位与目标
def test_breakout_tracks_become_past_items_with_hit_targets() -> None:
    hit_ms = NOW_MS - 20 * HOUR_MS
    track = _track("4h", 1, brk_h=30.0, tp1_hit_ms=hit_ms)
    past = _by_label(p2_items(PRICE, _extras(breakouts=(track,))).past)
    assert set(past) == {"4H 向上破位位", "4H 上破 TP1 命中"}
    brk, tp1 = past["4H 向上破位位"], past["4H 上破 TP1 命中"]
    assert (brk.price, brk.time_ms, brk.dir, brk.cat) == (track.brk_px, track.brk_ms, 1, "breakout")
    assert brk.priority == P2.breakout_priority
    assert (tp1.price, tp1.time_ms, tp1.dir, tp1.cat) == (track.tp1, hit_ms, 1, "breakout")
    assert tp1.priority == P2.target_hit_priority
    assert ("状态", "跟踪中") in brk.kv
    assert brk.side == "resistance"


@pytest.mark.parametrize(
    ("failed_h", "status"),
    [(8.0, "已失败（失败后才到达）"), (5.0, "已失败"), (3.0, "已失败"), (None, "跟踪中")],
)
def test_a_target_reached_after_the_failure_is_marked(failed_h: float | None, status: str) -> None:
    """命中在 5 小时前：失败更早的才算「失败后才到达」，同一根上失败的不算。"""
    failed_ms = None if failed_h is None else NOW_MS - round(failed_h * HOUR_MS)
    track = _track("4h", 1, brk_h=12.0, tp1_hit_ms=NOW_MS - 5 * HOUR_MS, failed_ms=failed_ms)
    past = _by_label(p2_items(PRICE, _extras(breakouts=(track,))).past)
    assert ("状态", status) in past["4H 上破 TP1 命中"].kv
    plain = "跟踪中" if failed_h is None else "已失败"
    assert ("状态", plain) in past["4H 向上破位位"].kv  # 破位那一条只说现状


def test_breakout_status_text_and_1h_penalty() -> None:
    failed = _track(
        "1h", -1, brk_h=12.0, failed_ms=NOW_MS - 8 * HOUR_MS, ended_ms=NOW_MS - 2 * HOUR_MS
    )
    ended = _track("4h", 1, brk_h=80.0, ended_ms=NOW_MS - 30 * HOUR_MS, vol_rel=None, vol_tag=None)
    past = _by_label(p2_items(PRICE, _extras(breakouts=(ended, failed))).past)
    down = past["1H 向下破位位"]
    assert down.dir == -1
    assert down.priority == P2.breakout_priority - P2.range_1h_penalty
    assert ("状态", "已失败") in down.kv
    assert ("状态", "已结束") in past["4H 向上破位位"].kv
    assert ("量能", "积累中") in past["4H 向上破位位"].kv


# ---------------------------------------------------------------- 已发生：拐点
def _pivot_extras() -> LadderExtras:
    """拐点测试把「现在」放在样例里最新一个拐点确认之后一小时：全部落在保留期内的才会出。"""
    return _extras(pivots=PIVOTS)


def test_pivots_keep_the_largest_level_when_prices_coincide() -> None:
    order = {"small": 0, "mid": 1, "large": 2}
    cutoff = NOW_MS - round(P2.past_max_age_h * HOUR_MS)
    best: dict[float, tuple[str, int, str]] = {}
    for lv in PIVOTS.levels:
        for p in lv.confirmed:
            if p.price not in best or order[lv.level] > order[best[p.price][0]]:
                best[p.price] = (lv.level, p.confirmed_ms, p.kind)
    expected = {price: row for price, row in best.items() if row[1] >= cutoff}
    assert len(expected) < len(best), "样例里应有超出保留期的拐点，否则这条测试没测到裁剪"
    past = {i.price: i for i in p2_items(PRICE, _pivot_extras()).past}
    assert set(past) == set(expected)
    for price, (level, confirmed_ms, kind) in expected.items():
        item = past[price]
        assert item.cat == "pivot"
        assert item.priority == P2.pivot_priority[level]  # type: ignore[index]
        assert item.time_ms == confirmed_ms
        assert item.dir == (-1 if kind == "high" else 1)
        assert item.label.endswith("高点" if kind == "high" else "低点")


def test_same_price_on_two_levels_is_listed_once_at_the_larger_level() -> None:
    small, mid, large = PIVOTS.levels
    shared = small.confirmed[-1]
    twin = mid.confirmed[-1].model_copy(update={"price": shared.price, "kind": shared.kind})
    mid_twin = mid.model_copy(update={"confirmed": (*mid.confirmed[:-1], twin)})
    pivots = PIVOTS.model_copy(update={"levels": (small, mid_twin, large)})
    items = [i for i in p2_items(PRICE, _extras(pivots=pivots)).past if i.price == shared.price]
    assert len(items) == 1
    assert items[0].priority == P2.pivot_priority["mid"]
    assert items[0].time_ms == twin.confirmed_ms


# ---------------------------------------------------------------- 已发生：背离与套单
def test_divergence_item_sits_at_the_second_extreme() -> None:
    div = _divergence("pending")
    (item,) = p2_items(PRICE, _extras(divergences=(div,))).past
    assert (item.cat, item.price, item.time_ms, item.dir) == (
        "div_trap",
        div.second_px,
        div.detected_ms,
        -1,
    )
    assert item.priority == P2.divergence_priority
    assert item.label == "看跌背离"
    assert ("判定", "待确认") in item.kv


def test_expired_divergences_are_left_out() -> None:
    assert p2_items(PRICE, _extras(divergences=(_divergence("expired"),))).past == ()
    kept = p2_items(
        PRICE,
        _extras(divergences=(_divergence("confirmed"), _divergence("tentative", hours_ago=4))),
    )
    assert len(kept.past) == 2


@pytest.mark.parametrize(
    ("side", "status", "direction"),
    [
        ("long", "trapped", -1),
        ("long", "tentative", -1),
        ("long", "in_profit", 1),
        ("short", "trapped", 1),
        ("short", "in_profit", -1),
        ("long", "open", 0),
        ("short", "open", 0),
    ],
)
def test_trap_item_is_the_zone_midpoint_and_dir_follows_the_exit(
    side: str, status: str, direction: int
) -> None:
    trap = _trap(side, status)
    (item,) = p2_items(PRICE, _extras(traps=(trap,))).past
    assert item.cat == "div_trap"
    assert item.price == (trap.zone_lo + trap.zone_hi) / 2
    assert item.time_ms == trap.detected_ms
    assert item.dir == direction
    assert item.priority == P2.trap_priority
    assert ("成本区", "98,050 – 98,600") in item.kv
    assert ("场所", "币安") in item.kv


def test_trap_without_strength_says_so() -> None:
    trap = replace(_trap(), strength=None, strength_ratio=None)
    (item,) = p2_items(PRICE, _extras(traps=(trap,))).past
    assert ("强度", "积累中") in item.kv


def test_trap_judged_from_partial_flow_states_its_coverage() -> None:
    (item,) = p2_items(PRICE, _extras(traps=(replace(_trap(), flow_coverage=238 / 240),))).past
    assert ("买卖量覆盖率", "99.2%") in item.kv
    (plain,) = p2_items(PRICE, _extras(traps=(_trap(),))).past
    assert "买卖量覆盖率" not in dict(plain.kv)


# ---------------------------------------------------------------- 已发生：裁剪与排序
def test_past_drops_items_older_than_the_rule_and_sorts_newest_first() -> None:
    limit_h = P2.past_max_age_h
    old = _track("4h", 1, brk_h=limit_h + 1)
    edge = _track("1h", -1, brk_h=limit_h)
    fresh = _track("4h", -1, brk_h=5.0, tp1_hit_ms=NOW_MS - 5 * HOUR_MS)
    past = p2_items(
        PRICE, _extras(breakouts=(old, edge, fresh), traps=(_trap(hours_ago=5.0),))
    ).past
    times = [i.time_ms or 0 for i in past]
    assert times == sorted(times, reverse=True)
    assert old.brk_ms not in times
    assert edge.brk_ms in times
    same_time = [i for i in past if i.time_ms == NOW_MS - 5 * HOUR_MS]
    assert [i.priority for i in same_time] == sorted((i.priority for i in same_time), reverse=True)
    assert len(same_time) == 3


def test_an_old_breakout_still_shows_a_recent_target_hit() -> None:
    limit_h = P2.past_max_age_h
    track = _track(
        "4h",
        1,
        brk_h=limit_h + 10,
        tp2_hit_ms=NOW_MS - HOUR_MS,
        tp1_hit_ms=NOW_MS - round((limit_h + 5) * HOUR_MS),
    )
    past = _by_label(p2_items(PRICE, _extras(breakouts=(track,))).past)
    assert set(past) == {"4H 上破 TP2 命中"}


def test_result_is_deterministic_and_does_not_depend_on_input_order() -> None:
    tracks = (_track("4h", 1, brk_h=30.0), _track("1h", -1, brk_h=12.0), _track("1h", 1, brk_h=3.0))
    one = p2_items(PRICE, _extras(range_block=RANGE, pivots=PIVOTS, breakouts=tracks))
    two = p2_items(PRICE, _extras(range_block=RANGE, pivots=PIVOTS, breakouts=tracks[::-1]))
    assert one.past == two.past
    assert isinstance(one, P2Items)


# ---------------------------------------------------------------- 接进 ladder 块
def test_block_built_with_real_p2_items_passes_the_contract() -> None:
    extras = _extras(
        range_block=RANGE,
        pivots=PIVOTS,
        breakouts=(
            _track("4h", 1, brk_h=30.0, tp1_hit_ms=NOW_MS - 20 * HOUR_MS),
            _track("1h", -1, brk_h=6.0),
        ),
        divergences=(_divergence("confirmed"),),
        traps=(_trap(),),
    )
    block = build_ladder_block(PRICE, None, None, None, load_rules().ladder, "m", extras)
    again = LadderBlock.model_validate(block.model_dump(mode="json"))
    assert again == block
    assert {i.cat for i in block.past} == {"div_trap", "pivot", "breakout"}
    assert {i.cat for i in block.upcoming} == {"range"}
    assert block.view_pct == P2.view_pct
    keys = [(-i.price, -(i.time_ms or 0)) for i in block.past]
    assert keys == sorted(keys), "past 按契约：价格降序、同价按时间降序"
    prices = [i.price for i in block.upcoming]
    assert prices == sorted(prices, reverse=True)
