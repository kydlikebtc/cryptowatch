"""规则 `new_trap`：出现新的集中进场持仓（P2 规格 4.3，对应 3.6）。"""

from __future__ import annotations

from market.domain_p2 import Trap
from market.sentinel.rules._shared import fmt_qty, fmt_size, fmt_span
from market.sentinel.rules._traps import known_traps, trap_kv, trap_name, venue_lead
from market.sentinel.texts import TRAP_SIDE_LABELS, TRAP_STATUS_LABELS, fmt_mult
from market.sentinel.types import Candidate, RuleCfg, Snapshot

__all__ = ["new_trap"]

RULE_ID = "new_trap"


def _oi_line(trap: Trap, symbol: str) -> str:
    line = f"进场那根 4H 的 OI 增加 {fmt_qty(trap.oi_delta_base, symbol)}"
    if trap.oi_p90_base <= 0:
        return line
    ratio = trap.oi_delta_base / trap.oi_p90_base
    threshold = fmt_size(trap.oi_p90_base, symbol)
    return f"{line}，为该所增量分位阈值 {threshold} 的 {fmt_mult(ratio)}"


def _candidate(trap: Trap, snapshot: Snapshot, rule_cfg: RuleCfg) -> Candidate:
    side = TRAP_SIDE_LABELS[trap.side]
    return Candidate(
        rule_id=RULE_ID,
        dir=1 if trap.side == "long" else -1,
        severity=rule_cfg.severity,
        title=f"{venue_lead(trap)}出现集中进场的{side}",
        lines=(
            _oi_line(trap, snapshot.symbol),
            f"成本区 {fmt_span(trap.zone_lo, trap.zone_hi)}；"
            f"永续主动净量 {fmt_qty(trap.net_base, snapshot.symbol)}，据此判为{side}",
            f"当前状态：{TRAP_STATUS_LABELS[trap.status]}；观察后续 4H 收盘相对成本区的位置",
        ),
        kv=(("对象", trap_name(trap)), *trap_kv(trap, snapshot.symbol)),
        dedup_key=f"{RULE_ID}:{trap.key}",
        price=snapshot.price,
    )


def new_trap(
    snapshot: Snapshot, prev_snapshot: Snapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """新套单：`snapshot.traps` 里出现上一轮没有的 `Trap.key`。

    没有上一轮、或上一轮不具备套单数据时不出。首次见到时已离开成本区的照报（状态写在要点行，
    状态变化另由 `trap_state` 报）；已归档的不报。
    多单 dir = 1，空单 dir = -1。dedup_key：`new_trap:{trap.key}`。
    """
    known = known_traps(prev_snapshot)
    if known is None:
        return []
    return [
        _candidate(trap, snapshot, rule_cfg)
        for trap in snapshot.traps
        if trap.key not in known and trap.status != "archived"
    ]
