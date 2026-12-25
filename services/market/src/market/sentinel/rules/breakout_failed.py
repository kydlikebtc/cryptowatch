"""规则 `breakout_failed`：破位后收盘回到箱内（P2 规格 4.3）。"""

from __future__ import annotations

from contract import Breakout
from market.sentinel.rules._breakouts import BrokenBox, box_kv, paired_breakouts
from market.sentinel.rules._shared import fmt_elapsed, fmt_span
from market.sentinel.texts import dir_word, fmt_mult
from market.sentinel.types import Candidate, RuleCfg, Snapshot

__all__ = ["breakout_failed"]

RULE_ID = "breakout_failed"


def _reached(brk: Breakout) -> str:
    if brk.tp2_hit:
        return "失败前曾触及 TP2"
    if brk.tp1_hit:
        return "失败前曾触及 TP1"
    if brk.tp1_on_break_bar:
        # 只在「破位那根不算到达目标」的口径下会走到：不算命中，但也不能说从没碰过
        return "失败前只在破位那根 K 线内越过 TP1"
    return "失败前未触及任何目标位"


def _candidate(item: BrokenBox, snapshot: Snapshot, rule_cfg: RuleCfg) -> Candidate:
    brk = item.brk
    return Candidate(
        rule_id=RULE_ID,
        dir=-1 if brk.dir == 1 else 1,
        severity=rule_cfg.severity,
        title=f"{item.frame} {dir_word(brk.dir)}破位失败",
        lines=(
            f"破位后有 K 线收盘回到箱内（{fmt_span(item.low, item.high)}），这次破位按失败记录",
            f"距破位确认 {fmt_elapsed(brk.age_h)}，其间最大延伸 {fmt_mult(brk.ext_w)}箱宽",
            f"{_reached(brk)}；留意价格在箱内的去向",
        ),
        kv=(
            *box_kv(item),
            ("破位已过", fmt_elapsed(brk.age_h)),
            ("最大延伸", f"{fmt_mult(brk.ext_w)}箱宽"),
            ("目标位", _reached(brk)),
        ),
        dedup_key=f"{RULE_ID}:{item.timeframe}:{item.start_ms}",
        price=snapshot.price,
    )


def breakout_failed(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """破位后收盘回到箱内：`breakout.failed` 由 false 变 true。

    上一轮还没有这次破位（两轮之间既破位又收回）也算由 false 变 true。
    方向与破位方向相反（价格收回箱内的方向）。
    dedup_key：`breakout_failed:{4h|1h}:{被破位箱体 start_ms}`。
    """
    return [
        _candidate(item, snapshot, rule_cfg)
        for item, before in paired_breakouts(snapshot, prev_snapshot)
        if item.brk.failed and not (before is not None and before.brk.failed)
    ]
