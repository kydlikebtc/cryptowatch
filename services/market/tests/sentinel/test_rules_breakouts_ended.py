"""破位三规则：跟踪结束那一轮的新事实照样报（评审 L-03）。"""

from __future__ import annotations

from contract import RangeInfo
from market.calc.ended import EndedBreakout
from market.sentinel.rules.structure import box_breakout, breakout_failed, target_hit
from market.sentinel.types import EngineCfg, Snapshot

from .factories import HIGH, LOW, T0, H, box, breakout, broken, range_block, snapshot

BOX_START = T0 - 40 * H


def _snap(
    four: RangeInfo | None = None, *, ts: int = T0, ended: tuple[EndedBreakout, ...] = ()
) -> Snapshot:
    return snapshot(ts, price=98_650.0, range_block=range_block(four, None), ended_breakouts=ended)


def _ended(*, tp1_hit: bool = False, tp2_hit: bool = False, failed: bool = False) -> EndedBreakout:
    brk = breakout(1, age_h=24.0, ext_w=0.8, tp1_hit=tp1_hit, tp2_hit=tp2_hit, failed=failed)
    return EndedBreakout("4h", BOX_START, HIGH, LOW, brk, T0 + 60_000)


def test_tp_hit_on_the_bar_that_ends_the_track_still_fires(cfg: EngineCfg) -> None:
    prev = _snap(broken(breakout(1, age_h=23.9)))
    # 本轮新箱体成立，发布的块里这次破位已经不在；它在结束那根上摸到了 TP1
    now = _snap(box(start_ms=T0 - 20 * H), ts=T0 + 60_000, ended=(_ended(tp1_hit=True),))
    (cand,) = target_hit(now, prev, cfg.rule("target_hit"))
    assert cand.dedup_key == f"target_hit:4h:{BOX_START}:tp1"
    assert cand.dir == 1
    assert "TP1" in cand.title


def test_failure_on_the_bar_that_ends_the_track_still_fires(cfg: EngineCfg) -> None:
    prev = _snap(broken(breakout(1, age_h=23.9)))
    now = _snap(box(start_ms=T0 - 20 * H), ts=T0 + 60_000, ended=(_ended(failed=True),))
    (cand,) = breakout_failed(now, prev, cfg.rule("breakout_failed"))
    assert cand.dedup_key == f"breakout_failed:4h:{BOX_START}"
    assert cand.dir == -1


def test_ended_track_without_new_facts_is_silent(cfg: EngineCfg) -> None:
    prev = _snap(broken(breakout(1, age_h=23.9, tp1_hit=True)))
    now = _snap(box(start_ms=T0 - 20 * H), ts=T0 + 60_000, ended=(_ended(tp1_hit=True),))
    assert target_hit(now, prev, cfg.rule("target_hit")) == []
    assert breakout_failed(now, prev, cfg.rule("breakout_failed")) == []
    # 结束不是「新破位」
    assert box_breakout(now, prev, cfg.rule("box_breakout")) == []


def test_ended_track_is_not_reported_again_next_round(cfg: EngineCfg) -> None:
    after = _snap(box(start_ms=T0 - 20 * H), ts=T0 + 60_000, ended=(_ended(tp1_hit=True),))
    later = _snap(box(start_ms=T0 - 20 * H), ts=T0 + 120_000)
    assert target_hit(later, after, cfg.rule("target_hit")) == []
