"""破位三规则：新箱体旁边仍在跟踪的旧破位照样报（口径开关 `breakout.track_with_new_box`）。

以及「破位那根 K 线不算到达目标」（`breakout.count_from_next_bar`）打开后的文案。
"""

from __future__ import annotations

import pytest

from contract import Breakout, RangeInfo
from market.calc.ended import EndedBreakout
from market.sentinel.rules.structure import box_breakout, breakout_failed, target_hit
from market.sentinel.types import EngineCfg, Snapshot

from .factories import HIGH, LOW, T0, H, box, breakout, broken, prior, range_block, snapshot

BOX_START = T0 - 40 * H
NEW_START = T0 + 4 * H


def _snap(four: RangeInfo, *, ts: int = T0, ended: tuple[EndedBreakout, ...] = ()) -> Snapshot:
    return snapshot(ts, price=98_650.0, range_block=range_block(four, None), ended_breakouts=ended)


def _beside(brk: Breakout) -> RangeInfo:
    """新箱体已成立，旧破位 `brk` 还在跟踪。"""
    return box(start_ms=NEW_START, high=98_900.0, low=98_100.0, prior_breakout=prior(brk))


def test_a_new_box_beside_the_old_break_is_not_a_new_break(cfg: EngineCfg) -> None:
    before = _snap(broken(breakout(1, age_h=27.0)))
    now = _snap(_beside(breakout(1, age_h=28.0)), ts=T0 + H)
    for rule, rule_id in (
        (box_breakout, "box_breakout"), (target_hit, "target_hit"),
        (breakout_failed, "breakout_failed"),
    ):  # fmt: skip
        assert rule(now, before, cfg.rule(rule_id)) == []


def test_hits_and_failures_of_the_old_break_are_still_reported(cfg: EngineCfg) -> None:
    before = _snap(_beside(breakout(1, age_h=28.0)))
    hit = _snap(_beside(breakout(1, age_h=29.0, ext_w=0.8, tp1_hit=True)), ts=T0 + H)
    (cand,) = target_hit(hit, before, cfg.rule("target_hit"))
    assert cand.dedup_key == f"target_hit:4h:{BOX_START}:tp1"  # 键仍指向被破的那个箱体
    assert ("触及时点", "破位确认之后") in cand.kv
    assert target_hit(hit, hit, cfg.rule("target_hit")) == []

    failed = _snap(
        _beside(breakout(1, age_h=30.0, ext_w=0.8, tp1_hit=True, failed=True)), ts=T0 + 2 * H
    )
    (cand,) = breakout_failed(failed, hit, cfg.rule("breakout_failed"))
    assert cand.dedup_key == f"breakout_failed:4h:{BOX_START}"
    assert ("箱体", "96,000 – 98,000") in cand.kv


def test_the_old_break_ending_beside_the_box_reports_its_last_facts(cfg: EngineCfg) -> None:
    before = _snap(_beside(breakout(1, age_h=47.0)))
    final = breakout(1, age_h=48.0, ext_w=0.8, tp1_hit=True)
    ended = EndedBreakout("4h", BOX_START, HIGH, LOW, final, T0 + H)
    now = _snap(box(start_ms=NEW_START), ts=T0 + H, ended=(ended,))
    (cand,) = target_hit(now, before, cfg.rule("target_hit"))
    assert cand.dedup_key == f"target_hit:4h:{BOX_START}:tp1"


def test_when_the_new_box_breaks_only_the_new_break_is_new(cfg: EngineCfg) -> None:
    old, now_ms = breakout(1, age_h=36.0), T0 + 36 * H
    before = _snap(_beside(breakout(1, age_h=35.0)), ts=now_ms - H)
    fresh = breakout(1, high=98_900.0, low=98_100.0, brk_ms=now_ms, age_h=0.0)
    now = _snap(
        broken(fresh, box_start_ms=NEW_START, high=98_900.0, low=98_100.0),
        ts=now_ms,
        ended=(EndedBreakout("4h", BOX_START, HIGH, LOW, old, now_ms),),
    )
    (cand,) = box_breakout(now, before, cfg.rule("box_breakout"))
    assert cand.dedup_key == f"box_breakout:4h:{NEW_START}:up"


# ---------------------------------------------------------------- 破位那根不算到达目标
def test_failure_text_does_not_deny_what_the_break_bar_did(cfg: EngineCfg) -> None:
    before = _snap(broken(breakout(1, tp1_on_break_bar=True, ext_w=0.8)))
    now = _snap(broken(breakout(1, tp1_on_break_bar=True, ext_w=0.8, failed=True)), ts=T0 + H)
    (cand,) = breakout_failed(now, before, cfg.rule("breakout_failed"))
    text = "失败前只在破位那根 K 线内越过 TP1"
    assert ("目标位", text) in cand.kv
    assert text in cand.lines[-1]


@pytest.mark.parametrize("on_break_bar", [None, False])
def test_failure_text_is_unchanged_when_no_target_was_touched(
    cfg: EngineCfg, on_break_bar: bool | None
) -> None:
    before = _snap(broken(breakout(1, tp1_on_break_bar=on_break_bar)))
    now = _snap(broken(breakout(1, tp1_on_break_bar=on_break_bar, failed=True)), ts=T0 + H)
    (cand,) = breakout_failed(now, before, cfg.rule("breakout_failed"))
    assert ("目标位", "失败前未触及任何目标位") in cand.kv


@pytest.mark.parametrize(
    ("on_break_bar", "when"),
    [
        (None, "破位那根 K 线内（早于收盘确认）"),
        (True, "破位那根 K 线内（早于收盘确认）"),
        (False, "破位确认之后"),
    ],
)
def test_a_first_seen_hit_says_when_it_happened(
    cfg: EngineCfg, on_break_bar: bool | None, when: str
) -> None:
    """一次补了几根、首次见到就已命中：是不是破位那根自己碰到的，以 `tp1_on_break_bar` 为准。"""
    before = _snap(box(start_ms=BOX_START), ts=T0 - H)
    now = _snap(broken(breakout(1, tp1_hit=True, tp1_on_break_bar=on_break_bar, ext_w=0.8)))
    (cand,) = target_hit(now, before, cfg.rule("target_hit"))
    assert ("触及时点", when) in cand.kv
