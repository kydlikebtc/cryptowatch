"""结构类规则之一：箱体破位、破位失败、目标位命中（4H / 1H）。"""

from __future__ import annotations

import pytest

from contract import RangeInfo
from market.sentinel.rules.structure import box_breakout, breakout_failed, target_hit
from market.sentinel.types import Candidate, EngineCfg, Snapshot

from .factories import (
    T0,
    H,
    box,
    breakout,
    broken,
    range_block,
    snapshot,
    with_rule,
)

BOX_START = T0 - 40 * H


def _snap(four: RangeInfo | None = None, one: RangeInfo | None = None, ts: int = T0) -> Snapshot:
    return snapshot(ts, price=98_650.0, range_block=range_block(four, one))


def _text(cand: Candidate) -> str:
    return " ".join((cand.title, *cand.lines, *(f"{k}={v}" for k, v in cand.kv)))


# ---------------------------------------------------------------- box_breakout
def test_breakout_appearing_fires_once_with_levels_and_volume(cfg: EngineCfg) -> None:
    prev = _snap(box())
    brk = breakout(1, vol_rel=1.82, vol_tag="warm")
    now = _snap(broken(brk), ts=T0 + 60_000)
    (cand,) = box_breakout(now, prev, cfg.rule("box_breakout"))
    assert cand.rule_id == "box_breakout"
    assert cand.dedup_key == f"box_breakout:4h:{BOX_START}:up"
    assert (cand.dir, cand.severity, cand.price) == (1, "warn", 98_650.0)
    assert "4H" in cand.title
    assert "向上" in cand.title
    text = _text(cand)
    for number in ("98,500", "99,500", "100,300", "1.82", "96,000", "98,000"):
        assert number in text, number  # 确认位、TP1、TP2、量能倍数、箱体上下沿
    assert "温和放量" in text
    assert all("\n" not in part for part in (cand.title, *cand.lines))


def test_downward_breakout_on_1h(cfg: EngineCfg) -> None:
    prev = _snap(one=box(start_ms=T0 - 20 * H))
    brk = breakout(-1, vol_rel=2.0, vol_tag="warm")
    now = _snap(one=broken(brk, box_start_ms=T0 - 20 * H))
    (cand,) = box_breakout(now, prev, cfg.rule("box_breakout"))
    assert cand.dedup_key == f"box_breakout:1h:{T0 - 20 * H}:down"
    assert cand.dir == -1
    assert "1H" in cand.title
    assert "向下" in cand.title
    text = _text(cand)
    for number in ("95,500", "94,500", "93,700"):
        assert number in text, number


def test_both_frames_breaking_in_one_round_give_two_candidates(cfg: EngineCfg) -> None:
    prev = _snap(box(), box(start_ms=T0 - 20 * H))
    now = _snap(broken(breakout(1)), broken(breakout(1), box_start_ms=T0 - 20 * H))
    keys = [c.dedup_key for c in box_breakout(now, prev, cfg.rule("box_breakout"))]
    assert keys == [f"box_breakout:4h:{BOX_START}:up", f"box_breakout:1h:{T0 - 20 * H}:up"]


def test_ongoing_breakout_does_not_fire_again(cfg: EngineCfg) -> None:
    prev = _snap(broken(breakout(1, age_h=1.0)))
    now = _snap(broken(breakout(1, age_h=1.02, ext_w=0.5)), ts=T0 + 60_000)
    assert box_breakout(now, prev, cfg.rule("box_breakout")) == []


def test_breakout_of_a_different_box_fires(cfg: EngineCfg) -> None:
    prev = _snap(broken(breakout(1), box_start_ms=T0 - 100 * H))
    now = _snap(broken(breakout(1), box_start_ms=BOX_START))
    (cand,) = box_breakout(now, prev, cfg.rule("box_breakout"))
    assert cand.dedup_key == f"box_breakout:4h:{BOX_START}:up"


def test_no_previous_snapshot_or_structure_means_no_breakout_event(cfg: EngineCfg) -> None:
    now = _snap(broken(breakout(1)))
    rule = cfg.rule("box_breakout")
    assert box_breakout(now, None, rule) == []  # 进程刚启动：存量破位不算新事件
    assert box_breakout(now, snapshot(range_block=None), rule) == []
    assert box_breakout(snapshot(range_block=None), _snap(box()), rule) == []


def test_breakout_without_the_broken_box_is_skipped(cfg: EngineCfg) -> None:
    now = _snap(broken(breakout(1), with_prev=False))
    assert box_breakout(now, _snap(box()), cfg.rule("box_breakout")) == []


def test_hot_volume_upgrades_to_alert_only_when_enabled(cfg: EngineCfg) -> None:
    prev, now = _snap(box()), _snap(broken(breakout(1, vol_rel=3.1, vol_tag="hot")))
    (hot,) = box_breakout(now, prev, cfg.rule("box_breakout"))
    assert hot.severity == "alert"
    assert "明显放量" in _text(hot)
    plain = with_rule(cfg, "box_breakout", params={"hot_severity_alert": 0})
    (kept,) = box_breakout(now, prev, plain.rule("box_breakout"))
    assert kept.severity == "warn"


def test_thin_volume_is_flagged_as_likely_false(cfg: EngineCfg) -> None:
    prev, now = _snap(box()), _snap(broken(breakout(1, vol_rel=0.8, vol_tag="thin")))
    (cand,) = box_breakout(now, prev, cfg.rule("box_breakout"))
    assert cand.severity == "warn"
    text = _text(cand)
    assert "缩量" in text
    assert "假突破" in text


def test_missing_volume_baseline_says_accumulating(cfg: EngineCfg) -> None:
    prev, now = _snap(box()), _snap(broken(breakout(1, vol_rel=None, vol_tag=None)))
    (cand,) = box_breakout(now, prev, cfg.rule("box_breakout"))
    assert "积累中" in _text(cand)


# ---------------------------------------------------------------- breakout_failed
def test_failed_flag_turning_true_fires(cfg: EngineCfg) -> None:
    prev = _snap(broken(breakout(1, age_h=5.0)))
    now = _snap(broken(breakout(1, age_h=5.02, failed=True, ext_w=0.42)))
    (cand,) = breakout_failed(now, prev, cfg.rule("breakout_failed"))
    assert cand.dedup_key == f"breakout_failed:4h:{BOX_START}"
    assert (cand.dir, cand.severity) == (-1, "warn")  # 向上破位失败：价格收回箱内
    assert "失败" in cand.title
    text = _text(cand)
    assert "96,000" in text
    assert "98,000" in text
    assert "0.42" in text


def test_failed_downward_breakout_points_up(cfg: EngineCfg) -> None:
    prev = _snap(one=broken(breakout(-1), box_start_ms=T0 - 20 * H))
    now = _snap(one=broken(breakout(-1, failed=True), box_start_ms=T0 - 20 * H))
    (cand,) = breakout_failed(now, prev, cfg.rule("breakout_failed"))
    assert cand.dedup_key == f"breakout_failed:1h:{T0 - 20 * H}"
    assert cand.dir == 1


def test_already_failed_breakout_stays_quiet(cfg: EngineCfg) -> None:
    prev = _snap(broken(breakout(1, failed=True)))
    now = _snap(broken(breakout(1, failed=True, age_h=2.0)))
    rule = cfg.rule("breakout_failed")
    assert breakout_failed(now, prev, rule) == []
    assert breakout_failed(_snap(broken(breakout(1))), prev, rule) == []  # 没失败不出
    assert breakout_failed(now, None, rule) == []


def test_breakout_first_seen_already_failed_reports_both_facts(cfg: EngineCfg) -> None:
    prev, now = _snap(box()), _snap(broken(breakout(1, failed=True)))
    assert len(box_breakout(now, prev, cfg.rule("box_breakout"))) == 1
    assert len(breakout_failed(now, prev, cfg.rule("breakout_failed"))) == 1


# ---------------------------------------------------------------- target_hit
def test_tp1_hit_fires_with_target_price(cfg: EngineCfg) -> None:
    prev = _snap(broken(breakout(1, age_h=9.0)))
    now = _snap(broken(breakout(1, age_h=9.02, tp1_hit=True, ext_w=0.8)))
    (cand,) = target_hit(now, prev, cfg.rule("target_hit"))
    assert cand.dedup_key == f"target_hit:4h:{BOX_START}:tp1"
    assert (cand.dir, cand.severity) == (1, "info")
    assert "TP1" in cand.title
    assert "99,500" in _text(cand)


def test_tp2_hit_after_tp1(cfg: EngineCfg) -> None:
    prev = _snap(broken(breakout(-1, tp1_hit=True)))
    now = _snap(broken(breakout(-1, tp1_hit=True, tp2_hit=True)))
    (cand,) = target_hit(now, prev, cfg.rule("target_hit"))
    assert cand.dedup_key == f"target_hit:4h:{BOX_START}:tp2"
    assert cand.dir == -1
    assert "TP2" in cand.title
    assert "93,700" in _text(cand)


def test_both_targets_in_one_round_give_two_candidates(cfg: EngineCfg) -> None:
    prev = _snap(broken(breakout(1)))
    now = _snap(broken(breakout(1, tp1_hit=True, tp2_hit=True)))
    keys = [c.dedup_key for c in target_hit(now, prev, cfg.rule("target_hit"))]
    assert keys == [f"target_hit:4h:{BOX_START}:tp1", f"target_hit:4h:{BOX_START}:tp2"]


def test_a_target_reached_after_the_break_failed_says_so(cfg: EngineCfg) -> None:
    prev = _snap(one=broken(breakout(-1, tp1_hit=True, failed=True)))
    now = _snap(one=broken(breakout(-1, tp1_hit=True, tp2_hit=True, failed=True)))
    (cand,) = target_hit(now, prev, cfg.rule("target_hit"))
    assert "此前已判破位失败，价格是失败之后才到的" in cand.lines
    assert dict(cand.kv)["触及时点"] == "破位失败之后"


def test_a_target_reached_on_the_bar_that_fails_came_first(cfg: EngineCfg) -> None:
    """同一根 K 线里影线先摸到目标、收盘才回到箱内：到达在前，不算失败之后。"""
    prev = _snap(broken(breakout(1, age_h=3.0)))
    now = _snap(broken(breakout(1, age_h=4.0, tp1_hit=True, failed=True)))
    (cand,) = target_hit(now, prev, cfg.rule("target_hit"))
    assert "失败" not in _text(cand)
    assert dict(cand.kv)["触及时点"] == "破位确认之后"


def test_targets_already_hit_or_not_hit_stay_quiet(cfg: EngineCfg) -> None:
    rule = cfg.rule("target_hit")
    hit = _snap(broken(breakout(1, tp1_hit=True)))
    assert target_hit(hit, hit, rule) == []
    assert target_hit(_snap(broken(breakout(1))), _snap(broken(breakout(1))), rule) == []
    assert target_hit(hit, None, rule) == []
    assert target_hit(_snap(box()), hit, rule) == []


@pytest.mark.parametrize("rule_id", ["box_breakout", "breakout_failed", "target_hit"])
def test_rules_are_deterministic_and_leave_inputs_alone(cfg: EngineCfg, rule_id: str) -> None:
    rule_fn = {
        "box_breakout": box_breakout,
        "breakout_failed": breakout_failed,
        "target_hit": target_hit,
    }[rule_id]
    prev = _snap(box())
    now = _snap(broken(breakout(1, failed=True, tp1_hit=True, tp2_hit=True)))
    frozen = (now.range_block, prev.range_block)
    first = rule_fn(now, prev, cfg.rule(rule_id))
    assert first
    assert first == rule_fn(now, prev, cfg.rule(rule_id))
    assert (now.range_block, prev.range_block) == frozen
    assert all(c.rule_id == rule_id and c.dedup_key.startswith(f"{rule_id}:") for c in first)


# ---------------------------------------------------------------- 评审 L-11：破位根内已触及
def test_hit_inside_the_breakout_bar_is_worded_as_such(cfg: EngineCfg) -> None:
    """破位那根 K 线的影线就摸到了 TP1：命中与破位确认同一轮出现，文案要写明触及早于确认。"""
    prev = _snap(box())
    now = _snap(broken(breakout(1, age_h=0.0, tp1_hit=True)), ts=T0 + 60_000)
    (cand,) = target_hit(now, prev, cfg.rule("target_hit"))
    text = _text(cand)
    assert "破位那根 K 线内" in text
    assert dict(cand.kv)["触及时点"] == "破位那根 K 线内（早于收盘确认）"


def test_hit_after_the_breakout_is_worded_normally(cfg: EngineCfg) -> None:
    prev = _snap(broken(breakout(1, age_h=3.0)))
    now = _snap(broken(breakout(1, age_h=3.02, tp1_hit=True)), ts=T0 + 60_000)
    (cand,) = target_hit(now, prev, cfg.rule("target_hit"))
    assert "破位那根 K 线内" not in _text(cand)
    assert dict(cand.kv)["触及时点"] == "破位确认之后"
