"""回放与线上的逐条对照：每一种差异都给得出有依据的原因，没有依据的如实写「没能归因」。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from chain.rules.chain_sentinels import CHAIN_RULE_CATS
from chain.runtime.sentinel_compare import Diff, Online, compare_lanes, compare_online
from chain.runtime.sentinel_replay import Lane, ReplayLog, RoundMark
from chain.runtime.tuning import HOUR_MS, MINUTE_MS, S_MS
from chain.testing import NOW_MS
from contract import SentinelEvent, sentinel_event_id
from sentinelkit import EngineCfg

from .replay_rig import CFG

ALL = frozenset({"hl", "cex", "liq_est", "big_trades", "health"})
T = NOW_MS + 6 * HOUR_MS
OLD = "chain-sentinel-rules-v0"


def event(rule_id: str, ts_ms: int, key: str = "k", **changes: Any) -> SentinelEvent:
    dedup_key = f"{rule_id}:{key}"
    fields: dict[str, Any] = {
        "id": sentinel_event_id(dedup_key, ts_ms), "ts_ms": ts_ms, "cat": CHAIN_RULE_CATS[rule_id],
        "rule_id": rule_id, "rule_version": CFG.rule_version, "dir": 0, "severity": "info",
        "price": None, "title": "标题", "lines": (), "context": None, "kv": (),
        "dedup_key": dedup_key,
    }  # fmt: skip
    return SentinelEvent(**{**fields, **changes})


def mark(ts_ms: int, **changes: Any) -> RoundMark:
    fields: dict[str, Any] = {
        "ts_ms": ts_ms, "tier": "full", "gap_ms": MINUTE_MS, "kinds": ALL, "baseline": False,
        "resumed": False,
    }  # fmt: skip
    return RoundMark(**{**fields, **changes})


def lane(
    events: Sequence[SentinelEvent] = (),
    marks: Sequence[RoundMark] = (),
    *,
    seeds: Sequence[SentinelEvent] = (),
    cfg: EngineCfg = CFG,
    proposed: Sequence[SentinelEvent] = (),
) -> Lane:
    """手工摆好的一遍回放；`proposed` 是当过候选却没报出来的。"""
    out = Lane(cfg, ReplayLog(seeds))
    out.log.add(events)
    out.events += events
    out.marks += marks or [mark(T)]
    for item in (*events, *proposed):
        out.proposed[item.dedup_key].append(item.ts_ms)
    return out


def online(*events: SentinelEvent, version: str = CFG.rule_version) -> Online:
    return Online(tuple(events), ((NOW_MS, version),), MINUTE_MS, 5 * MINUTE_MS)


def only(found: tuple[int, tuple[Diff, ...]]) -> Diff:
    same, [diff] = found
    assert same == 0
    return diff


def codes(diff: Diff) -> list[str]:
    return [reason.code for reason in diff.reasons]


def tuned(rule_id: str, **changes: Any) -> EngineCfg:
    """改一条规则的设置，版本号也换掉。"""
    rule = CFG.rules[rule_id].model_copy(update=changes)
    return CFG.model_copy(update={"rule_version": "trial", "rules": {**CFG.rules, rule_id: rule}})


# ---------------------------------------------------------------- 配对
def test_identical_events_are_counted_not_listed() -> None:
    item = event("hl_smart_move", T)
    assert compare_online(lane([item]), online(item)) == (1, ())
    assert compare_online(lane(), online()) == (0, ())


def test_context_is_not_compared() -> None:
    ours, theirs = event("hl_smart_move", T), event("hl_smart_move", T, context="箱体内")
    assert compare_online(lane([ours]), online(theirs)) == (1, ())


def test_the_same_key_beyond_the_dedup_window_is_another_event() -> None:
    dedup_ms = round(CFG.rules["hl_liq_magnet"].dedup_s * S_MS)
    late = event("hl_liq_magnet", T + dedup_ms)
    marks = [mark(T), mark(T + dedup_ms)]
    inside = event("hl_liq_magnet", T + dedup_ms - 1)
    assert only(compare_online(lane([event("hl_liq_magnet", T)]), online(inside))).kind == "shifted"
    _, diffs = compare_online(lane([event("hl_liq_magnet", T)], marks), online(late))
    assert [d.kind for d in diffs] == ["only_left", "only_right"]


def late_pair(ts_ms: int, key: str = "k", **changes: Any) -> tuple[SentinelEvent, SentinelEvent]:
    """同一条隔夜的强平：回放不知道成交时刻，（回放报的，线上报的）。"""
    note = "实际强平在 02:10–02:58 UTC，到 08:01 UTC 才确认；已过去太久，只作记录"
    ours = event("hl_whale_liq", ts_ms, key, **changes)
    return ours, event("hl_whale_liq", ts_ms, f"{key}:late", lines=(note,), **changes)


def test_a_late_event_is_paired_with_its_unmarked_twin() -> None:
    """带不带迟到标记是同一件事：配成一条差异，写明差在哪，而不是两边各少一条。"""
    ours, theirs = late_pair(T)
    diff = only(compare_online(lane([ours]), online(theirs)))
    assert (diff.kind, diff.fields, codes(diff)) == (
        "changed", ("lines", "dedup_key"), ["fill_time"]
    )  # fmt: skip


def test_the_same_late_event_on_both_sides_is_no_difference() -> None:
    """聪明钱动作的成交时刻写在块里，两边都带标记：是同一条，不能拆成两边各少一条。"""
    item = event("hl_smart_move", T, "k:late")
    assert compare_online(lane([item]), online(item)) == (1, ())


def test_a_missing_time_line_alone_is_explained_too() -> None:
    """没到迟到、只多写了实际时段的强平：键相同，差的还是那一行。"""
    noted = event("hl_whale_liq", T, lines=("实际强平在 02:10 UTC，到 02:20 UTC 才确认",))
    diff = only(compare_online(lane([event("hl_whale_liq", T)]), online(noted)))
    assert (diff.fields, codes(diff)) == (("lines",), ["fill_time"])


def test_a_changed_severity_lists_the_fields_and_the_version() -> None:
    diff = only(
        compare_online(
            lane([event("hl_smart_move", T, severity="warn")]),
            online(event("hl_smart_move", T, rule_version=OLD), version=OLD),
        )
    )
    assert (diff.kind, diff.fields, codes(diff)) == ("changed", ("severity",), ["rule_version"])


def test_the_restart_note_explains_a_wording_change() -> None:
    noted = event("hl_smart_move", T, lines=("重启后发现：与重启前那一轮对比得出",))
    diff = only(compare_online(lane([event("hl_smart_move", T)]), online(noted)))
    assert codes(diff) == ["resume_note"]


TIMED = "实际强平在 02:10 UTC，到 02:20 UTC 才确认"
RESUMED = "重启后发现：与重启前 12-23 00:02 UTC 那一轮对比得出，实际变化可能更早"


@pytest.mark.parametrize(
    ("ours", "theirs", "wanted"),
    [
        # 睡了十几分钟：线上进程没重启、记得成交时刻，回放把断档当重启。两行各有各的来历
        ((RESUMED,), (TIMED,), ["fill_time", "resume_note"]),
        # 线上也重启过：两边都有同一行说明，差的只是实际时段，不能再怪到重启头上
        ((RESUMED,), (TIMED, RESUMED), ["fill_time"]),
        ((RESUMED,), (RESUMED.replace("00:02", "00:01"),), ["resume_note"]),  # 比的不是同一轮
    ],
)
def test_every_extra_line_gets_its_own_reason(
    ours: tuple[str, ...], theirs: tuple[str, ...], wanted: list[str]
) -> None:
    left, right = (event("hl_whale_liq", T, lines=lines) for lines in (ours, theirs))
    assert codes(only(compare_online(lane([left]), online(right)))) == wanted
    old = right.model_copy(update={"rule_version": OLD})
    diff = only(compare_online(lane([left]), online(old, version=OLD)))
    assert codes(diff) == [*wanted, "rule_version"]


def test_a_note_on_both_sides_explains_nothing() -> None:
    """两边的说明一模一样，差的是严重度：说明不是原因。"""
    left = event("hl_smart_move", T, lines=(RESUMED,), severity="warn")
    right = event("hl_smart_move", T, lines=(RESUMED,))
    assert codes(only(compare_online(lane([left]), online(right)))) == ["unexplained"]


# ---------------------------------------------------------------- 只有线上有
@pytest.mark.parametrize(
    ("marks", "code"),
    [
        ([mark(T, baseline=True)], "baseline"),
        ([mark(T, kinds=ALL - {"hl"})], "no_data"),
        ([mark(T - 2 * MINUTE_MS)], "no_round"),
        ([mark(T - 2 * MINUTE_MS, tier="mid")], "thinned"),
        ([mark(T)], "unexplained"),
        ([mark(T - 1_500)], "unexplained"),  # 差不到 1.5 秒算同一轮
        ([mark(T - 1_501)], "no_round"),
    ],
)
def test_why_the_replay_did_not_report(marks: list[RoundMark], code: str) -> None:
    diff = only(compare_online(lane(marks=marks), online(event("hl_smart_move", T))))
    assert (diff.kind, codes(diff)) == ("only_right", [code])


@pytest.mark.parametrize("tier", ["mid", "coarse"])
def test_thinning_is_named_before_the_version(tier: str) -> None:
    """这一轮在、但前后几轮被抽掉了：比较的对象变了，不能只怪规则版本。"""
    marks = [mark(T, tier=tier)]
    theirs = online(event("hl_smart_move", T, rule_version=OLD), version=OLD)
    assert codes(only(compare_online(lane(marks=marks), theirs))) == ["thinned", "rule_version"]
    ours = lane([event("hl_smart_move", T)], marks)
    assert codes(only(compare_online(ours, online()))) == ["thinned"]


def test_a_rule_the_old_version_never_had_is_named_before_thinning() -> None:
    ours = lane([event("hl_smart_adjust", T)], [mark(T, tier="mid")])
    diff = only(compare_online(ours, online(version=OLD)))
    assert codes(diff) == ["rule_version", "thinned"]


def test_thinning_does_not_explain_a_trade_window() -> None:
    """大额成交取自链上库，与归档抽不抽稀无关。"""
    ours = lane([event("big_taker_trade", T)], [mark(T, tier="mid")])
    assert codes(only(compare_online(ours, online()))) == ["unexplained"]


def test_a_disabled_rule_explains_itself() -> None:
    cfg = tuned("hl_smart_move", enabled=False)
    diff = only(compare_online(lane(cfg=cfg), online(event("hl_smart_move", T))))
    assert codes(diff) == ["rule_off"]


def test_a_candidate_blocked_in_the_replay_names_the_block() -> None:
    """线上报了；回放里它也是候选，但被窗口之前的同键事件去重。"""
    item = event("hl_liq_magnet", T)
    before = event("hl_liq_magnet", T - HOUR_MS)
    diff = only(compare_online(lane(seeds=[before], proposed=[item]), online(item)))
    assert codes(diff) == ["dedup"]


def test_an_unknown_difference_blames_the_version_only_when_it_differs() -> None:
    item = event("hl_smart_move", T, rule_version=OLD)
    diff = only(compare_online(lane(), online(item, version=OLD)))
    assert codes(diff) == ["rule_version"]
    assert "一条都没报过" not in diff.reasons[0].text


@pytest.mark.parametrize(
    ("n", "ts_ms", "step_ms", "code"),
    [
        (CFG.engine.max_per_hour, T - 1, MINUTE_MS, "cap_hour"),
        (CFG.engine.max_per_round, T, 0, "cap_round"),  # 按线上那个键判，每轮上限不看按时的
    ],
)
def test_a_late_event_is_looked_up_under_the_key_the_replay_knows(
    n: int, ts_ms: int, step_ms: int, code: str
) -> None:
    """线上记成迟到；回放里它不带标记，和按时的一起抢名额，被挤掉了。"""
    ours, theirs = late_pair(T)
    full = crowd(n, ts_ms, step_ms)
    diff = only(compare_online(lane(seeds=full, proposed=[ours]), online(theirs)))
    assert (diff.kind, codes(diff)) == ("only_right", [code])


# ---------------------------------------------------------------- 只有回放有
def crowd(n: int, ts_ms: int, step_ms: int = 0, severity: str = "info") -> list[SentinelEvent]:
    return [
        event("big_taker_trade", ts_ms - i * step_ms, f"n{i}", severity=severity) for i in range(n)
    ]


def test_the_hourly_cap_is_counted_from_the_online_events() -> None:
    cap = CFG.engine.max_per_hour
    ours = lane([event("hl_smart_move", T)])
    full = crowd(cap, T - 1, MINUTE_MS)
    [diff] = [d for d in compare_online(ours, online(*full))[1] if d.kind == "only_left"]
    assert codes(diff) == ["cap_hour"]
    [diff] = [d for d in compare_online(ours, online(*full[1:]))[1] if d.kind == "only_left"]
    assert codes(diff) == ["unexplained"]


def test_lower_severities_do_not_use_up_the_cap_of_a_higher_one() -> None:
    ours = lane([event("hl_smart_move", T, severity="warn")])
    full = crowd(CFG.engine.max_per_hour, T - 1, MINUTE_MS)
    [diff] = [d for d in compare_online(ours, online(*full))[1] if d.kind == "only_left"]
    assert codes(diff) == ["unexplained"]


def test_the_round_cap() -> None:
    ours = lane([event("hl_smart_move", T)])
    full = crowd(CFG.engine.max_per_round, T)
    [diff] = [d for d in compare_online(ours, online(*full))[1] if d.kind == "only_left"]
    assert codes(diff) == ["cap_round"]


def test_a_cooldown_online() -> None:
    cooldown_ms = round(CFG.rules["hl_smart_adjust"].cooldown_s * S_MS)
    ours = lane([event("hl_smart_adjust", T, "b")])
    for apart_ms, code in ((cooldown_ms - 1, "cooldown"), (cooldown_ms, "unexplained")):
        before = event("hl_smart_adjust", T - apart_ms, "a")
        [diff] = [d for d in compare_online(ours, online(before))[1] if d.kind == "only_left"]
        assert codes(diff) == [code]


# ---------------------------------------------------------------- 迟到的不占按时的名额
def crowd_of_late(n: int, ts_ms: int, step_ms: int = 0) -> list[SentinelEvent]:
    return [event("hl_whale_liq", ts_ms - i * step_ms, f"n{i}:late") for i in range(n)]


def left_only(ours: Lane, theirs: Online) -> Diff:
    [diff] = [d for d in compare_online(ours, theirs)[1] if d.kind == "only_left"]
    return diff


@pytest.mark.parametrize(
    ("n", "ts_ms", "step_ms"),
    [(CFG.engine.max_per_hour, T - 1, MINUTE_MS), (CFG.engine.max_per_round, T, 0)],
)
def test_late_events_do_not_use_up_the_caps_of_a_new_one(n: int, ts_ms: int, step_ms: int) -> None:
    """引擎判按时的事件时不看迟到的，对照也不能把差异算到它们头上。"""
    full = crowd_of_late(n, ts_ms, step_ms)
    ours = lane([event("hl_smart_move", T)])
    assert codes(left_only(ours, online(*full))) == ["unexplained"]


def test_a_late_event_does_not_start_a_cooldown_for_a_new_one() -> None:
    ours = lane([event("hl_smart_adjust", T, "b")])
    before = online(event("hl_smart_adjust", T - MINUTE_MS, "a:late"))
    assert codes(left_only(ours, before)) == ["unexplained"]


def test_new_events_still_hold_back_a_late_one() -> None:
    """反过来，迟到的受全部限量与冷却约束，只有每轮上限是单独计的。"""
    cap_hour, cap_round = CFG.engine.max_per_hour, CFG.engine.max_per_round
    late = lane([event("hl_smart_adjust", T, "b:late")])
    before = event("hl_smart_adjust", T - MINUTE_MS, "a")
    assert codes(left_only(late, online(before))) == ["cooldown"]
    mixed = [*crowd(cap_hour - 1, T - 1, MINUTE_MS), *crowd_of_late(1, T - 1)]
    assert codes(left_only(late, online(*mixed))) == ["cap_hour"]
    assert codes(left_only(late, online(*crowd(cap_round, T)))) == ["unexplained"]
    assert codes(left_only(late, online(*crowd_of_late(cap_round, T)))) == ["cap_round"]


def test_the_other_key_counts_as_already_reported() -> None:
    """去重认得另一个键：窗口之前线上已经按迟到记过，回放里不带标记的那条不会再报。"""
    ours, theirs = late_pair(T)
    seed = theirs.model_copy(update={"ts_ms": T - HOUR_MS})
    diff = only(compare_online(lane(seeds=[seed], proposed=[ours]), online(ours)))
    assert codes(diff) == ["dedup"]


def test_a_liquidation_the_service_may_have_judged_late_says_so() -> None:
    """回放分不清这条强平迟没迟到；线上若当它迟到，挤掉它的正是别的迟到的。说法要留余地。"""
    full = crowd_of_late(CFG.engine.max_per_hour, T - 1, MINUTE_MS)
    diff = left_only(lane([event("hl_whale_liq", T, "new")]), online(*full))
    assert codes(diff) == ["cap_hour"]
    assert diff.reasons[0].text.startswith("线上若把它判成迟到")


@pytest.mark.parametrize(
    ("gap_ms", "after_ms", "code"),
    [
        (106 * S_MS, 0, "online_restart"),  # 间隔不是整数个周期：计时重新开始过
        (106 * S_MS, 10 * MINUTE_MS, "online_restart"),  # 慢块在重启后两个慢周期内才第一次到
        (106 * S_MS, 10 * MINUTE_MS + 1, "unexplained"),
        (2 * MINUTE_MS, 0, "unexplained"),  # 恰好隔两轮：只是跳过一轮
        (MINUTE_MS + 1_500, 0, "unexplained"),
        (MINUTE_MS + 1_501, 0, "online_restart"),
    ],
)
def test_a_restart_online_is_read_from_the_round_phase(
    gap_ms: int, after_ms: int, code: str
) -> None:
    marks = [mark(T - after_ms, gap_ms=gap_ms)] + ([mark(T)] if after_ms else [])
    diff = only(compare_online(lane([event("liq_est_sweep", T)], marks), online()))
    assert codes(diff) == [code]


def test_a_rule_the_old_version_never_reported_is_pointed_out() -> None:
    diff = only(compare_online(lane([event("hl_smart_adjust", T)]), online(version=OLD)))
    assert codes(diff) == ["rule_version"]
    assert "一条都没报过" in diff.reasons[0].text


def test_a_known_reason_is_named_before_an_old_version() -> None:
    """已有依据时它是主因，哪怕线上那个旧版本从没报过这条规则。"""
    ours = lane([event("liq_est_sweep", T)], [mark(T, gap_ms=106 * S_MS)])
    diff = only(compare_online(ours, online(version=OLD)))
    assert codes(diff) == ["online_restart", "rule_version"]


def test_a_slow_block_may_arrive_a_round_apart() -> None:
    ours, theirs = event("cex_tilt_consensus", T), event("cex_tilt_consensus", T + MINUTE_MS)
    marks = [mark(T), mark(T + MINUTE_MS)]
    diff = only(compare_online(lane([ours], marks), online(theirs)))
    assert (diff.kind, codes(diff)) == ("shifted", ["slow_block_timing"])


def test_versions_change_over_time() -> None:
    both = Online((), ((NOW_MS, OLD), (T, CFG.rule_version)), MINUTE_MS, 5 * MINUTE_MS)
    assert [both.version_at(ts) for ts in (NOW_MS - 1, T - 1, T)] == [OLD, OLD, CFG.rule_version]
    assert Online((), (), 1, 1).version_at(T) is None


# ---------------------------------------------------------------- 两份规则
def test_two_rule_files_explain_each_other() -> None:
    item = event("big_taker_trade", T)
    higher = tuned(
        "big_taker_trade", params={**CFG.rules["big_taker_trade"].params, "min_usd": 9e9}
    )
    diff = only(compare_lanes(lane([item]), lane(cfg=higher)))
    assert (diff.kind, codes(diff)) == ("only_left", ["rule_settings"])
    assert "min_usd" in diff.reasons[0].text

    louder = tuned("big_taker_trade", severity="warn")
    other = lane([event("big_taker_trade", T, severity="warn", rule_version="trial")], cfg=louder)
    diff = only(compare_lanes(lane([item]), other))
    assert (diff.kind, diff.fields, codes(diff)) == ("changed", ("severity",), ["rule_settings"])
    assert "severity info → warn" in diff.reasons[0].text


def test_a_candidate_held_back_by_the_other_file() -> None:
    longer = tuned("hl_liq_magnet", dedup_s=6 * 3600)
    first, second = event("hl_liq_magnet", T - 5 * HOUR_MS), event("hl_liq_magnet", T)
    other = lane([first], cfg=longer, proposed=[second])
    same, [diff] = compare_lanes(lane([first, second]), other)
    assert (same, diff.kind, codes(diff)) == (1, "only_left", ["dedup"])


def test_the_same_file_twice_has_no_differences() -> None:
    items = [event("hl_smart_move", T), event("cex_batch_new", T + MINUTE_MS)]
    assert compare_lanes(lane(items), lane(items)) == (2, ())
