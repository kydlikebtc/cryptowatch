"""规则 `trap_state`：集中进场持仓的状态变化（P2 规格 4.3，对应 3.6）。"""

from __future__ import annotations

from typing import Final

from contract import Dir3
from market.domain_p2 import Trap, TrapStatus
from market.sentinel.rules._shared import fmt_span
from market.sentinel.rules._traps import known_traps, trap_kv, trap_name
from market.sentinel.texts import (
    TRAP_SIDE_LABELS,
    TRAP_STATUS_LABELS,
    TRAP_STRENGTH_LABELS,
    fmt_usd,
)
from market.sentinel.types import Candidate, RuleCfg, Snapshot

__all__ = ["trap_state"]

RULE_ID = "trap_state"
_REPORTED: Final[frozenset[TrapStatus]] = frozenset({"tentative", "trapped", "in_profit"})
"""值得报的目标状态：离开成本区的三种。回到 open 与归档不出事件。"""
_INITIAL: Final[TrapStatus] = "open"
"""上一轮还没有这笔套单时，按刚出现的状态（成本区内）比较。"""


def _dir(trap: Trap) -> Dir3:
    """浮盈的多单、被套的空单偏多（1）；被套的多单、浮盈的空单偏空（-1）。"""
    return 1 if (trap.side == "long") == (trap.status == "in_profit") else -1


def _reading(trap: Trap) -> str:
    """这次状态变化意味着什么（一句）。"""
    is_long = trap.side == "long"
    where = "下方" if is_long == (trap.status != "in_profit") else "上方"
    if trap.status == "tentative":
        return f"4H 收盘已到成本区{where}，但那根量能不足，先按待定对待，观察下一根收盘"
    if trap.status == "trapped":
        pressure = "卖压" if is_long else "买盘"
        return f"4H 收盘在成本区{where}，关注价格回到成本区时的解套{pressure}"
    side, watch = TRAP_SIDE_LABELS[trap.side], "下方" if is_long else "上方"
    return f"4H 收盘在成本区{where}，这批{side}转为浮盈，成本区成为{watch}的观察位"


def _strength(trap: Trap) -> str | None:
    if trap.strength is None or trap.strength_ratio is None:
        return None
    return f"{TRAP_STRENGTH_LABELS[trap.strength]}（现货 CVD ÷ 均量 {trap.strength_ratio:.2f}）"


def _candidate(trap: Trap, was: TrapStatus, snapshot: Snapshot, rule_cfg: RuleCfg) -> Candidate:
    now_label, was_label = TRAP_STATUS_LABELS[trap.status], TRAP_STATUS_LABELS[was]
    change = (
        f"状态由「{was_label}」变为「{now_label}」；成本区 {fmt_span(trap.zone_lo, trap.zone_hi)}"
    )
    if snapshot.price is not None:
        change = f"{change}，现价 {fmt_usd(snapshot.price)}"
    strength = _strength(trap)
    follow = () if strength is None else (f"进场后现货跟随强度：{strength}",)
    return Candidate(
        rule_id=RULE_ID,
        dir=_dir(trap),
        severity=rule_cfg.severity,
        title=f"{trap_name(trap)}转为{now_label}",
        lines=(change, _reading(trap), *follow),
        kv=(
            *trap_kv(trap, snapshot.symbol),
            ("上一状态", was_label),
            *(() if strength is None else (("现货跟随强度", strength),)),
        ),
        dedup_key=f"{RULE_ID}:{trap.key}:{trap.status}",
        price=snapshot.price,
    )


def trap_state(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """套单状态变化：同一 `Trap.key` 的 `status` 与上一轮不同（open → tentative / trapped /
    in_profit，tentative → trapped …；回到 open 与归档不出事件）。

    没有上一轮、或上一轮不具备套单数据时不出。上一轮还没有这笔套单的，按 open 比较——首次见到
    就已离开成本区的，与 `new_trap` 同一轮各出一条。
    被套 / 疑似被套：多单 dir = -1、空单 dir = 1；浮盈相反。
    dedup_key：`trap_state:{trap.key}:{status}`（同一状态在去重期内只报一次，往返抖动不重复）。
    """
    known = known_traps(prev_snapshot)
    if known is None:
        return []
    found: list[Candidate] = []
    for trap in snapshot.traps:
        before = known.get(trap.key)
        was = _INITIAL if before is None else before.status
        if trap.status in _REPORTED and trap.status != was:
            found.append(_candidate(trap, was, snapshot, rule_cfg))
    return found
