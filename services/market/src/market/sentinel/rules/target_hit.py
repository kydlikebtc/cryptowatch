"""规则 `target_hit`：破位后 TP1 / TP2 命中（P2 规格 4.3）。"""

from __future__ import annotations

from typing import Literal

from market.sentinel.rules._breakouts import BrokenBox, box_kv, paired_breakouts
from market.sentinel.rules._shared import fmt_elapsed
from market.sentinel.texts import dir_word, fmt_mult, fmt_usd
from market.sentinel.types import Candidate, RuleCfg, Snapshot

__all__ = ["target_hit"]

RULE_ID = "target_hit"
Target = Literal["tp1", "tp2"]


def _newly_hit(item: BrokenBox, before: BrokenBox | None) -> tuple[Target, ...]:
    """本轮新命中的目标位（上一轮没有这次破位视为都还没命中）。"""
    had_tp1 = before is not None and before.brk.tp1_hit
    had_tp2 = before is not None and before.brk.tp2_hit
    hits: list[Target] = []
    if item.brk.tp1_hit and not had_tp1:
        hits.append("tp1")
    if item.brk.tp2_hit and not had_tp2:
        hits.append("tp2")
    return tuple(hits)


_WITHIN_BAR = "破位那根 K 线内（早于收盘确认）"
_AFTER = "破位确认之后"
_AFTER_FAILURE = "破位失败之后"


def _moment(item: BrokenBox, before: BrokenBox | None) -> str:
    """目标位是在哪个阶段碰到的（明细里的「触及时点」）。

    - 这次破位上一轮还不存在、首次出现就已命中：触及发生在破位那根 K 线的影线里，早于它收盘确认
      破位的时刻（评审 L-11）；`tp1_on_break_bar` 明确为 false 的除外。
    - 上一轮已经判了破位失败：收回箱内之后又走出去才碰到的。失败与命中同一轮出现的不算——影线先
      碰到、收盘才回到箱内。
    """
    if before is None:
        return _AFTER if item.brk.tp1_on_break_bar is False else _WITHIN_BAR
    return _AFTER_FAILURE if before.brk.failed else _AFTER


def _candidate(
    item: BrokenBox, target: Target, snapshot: Snapshot, rule_cfg: RuleCfg, moment: str
) -> Candidate:
    brk = item.brk
    name = target.upper()
    where = "价格在破位那根 K 线内已触及" if moment == _WITHIN_BAR else "价格触及"
    if target == "tp1":
        reached = f"{where} TP1 {fmt_usd(brk.tp1)}，下一个目标位 TP2 在 {fmt_usd(brk.tp2)}"
    else:
        reached = f"{where} TP2 {fmt_usd(brk.tp2)}，两个目标位均已到达"
    # 失败的时刻契约里没有，这里只说先后
    late = ("此前已判破位失败，价格是失败之后才到的",) if moment == _AFTER_FAILURE else ()
    return Candidate(
        rule_id=RULE_ID,
        dir=brk.dir,
        severity=rule_cfg.severity,
        title=f"{item.frame} {dir_word(brk.dir)}破位到达 {name}",
        lines=(
            reached,
            *late,
            f"距破位确认 {fmt_elapsed(brk.age_h)}，最大延伸 {fmt_mult(brk.ext_w)}箱宽",
        ),
        kv=(
            *box_kv(item),
            ("目标位", name),
            ("目标价", fmt_usd(brk.tp1 if target == "tp1" else brk.tp2)),
            ("触及时点", moment),
            ("破位已过", fmt_elapsed(brk.age_h)),
            ("最大延伸", f"{fmt_mult(brk.ext_w)}箱宽"),
        ),
        dedup_key=f"{RULE_ID}:{item.timeframe}:{item.start_ms}:{target}",
        price=snapshot.price,
    )


def target_hit(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """TP1 / TP2 命中：`breakout.tp1_hit` / `tp2_hit` 由 false 变 true（同一轮两个都命中出两条）。

    上一轮还没有这次破位也算由 false 变 true：破位那根 K 线自己的影线参与命中判定，所以首次
    出现就已命中的，触及发生在那根 K 线之内、早于收盘确认——文案与明细的「触及时点」照实写明。
    例外是 `tp1_on_break_bar` 明确为 false：那根 K 线没碰到 TP1，命中来自它之后的 K 线。
    判了破位失败之后照常跟踪目标位；失败之后才到的，要点与「触及时点」都写明。
    方向取破位方向。
    dedup_key：`target_hit:{4h|1h}:{被破位箱体 start_ms}:{tp1|tp2}`。
    """
    return [
        _candidate(item, target, snapshot, rule_cfg, _moment(item, before))
        for item, before in paired_breakouts(snapshot, prev_snapshot)
        for target in _newly_hit(item, before)
    ]
