"""套单两条规则（`new_trap` / `trap_state`）共用的取数与写法（纯函数）。"""

from __future__ import annotations

from collections.abc import Mapping

from market.domain_p2 import Trap
from market.sentinel.rules._shared import fmt_qty, fmt_size, fmt_span
from market.sentinel.texts import (
    FLOW_COVERAGE,
    TRAP_SIDE_LABELS,
    TRAP_STATUS_LABELS,
    VENUE_LABELS,
)
from market.sentinel.types import Snapshot

__all__ = ["known_traps", "trap_kv", "trap_name", "venue_lead"]


def known_traps(prev_snapshot: Snapshot | None) -> Mapping[str, Trap] | None:
    """上一轮的套单，按 `Trap.key`。

    没有上一轮、或上一轮不具备套单数据返回 None——无从比较，调用方不出候选（否则重启或
    数据断了一轮之后，存量会全部被当成新事件）。
    """
    if prev_snapshot is None or "traps" not in prev_snapshot.available:
        return None
    return {trap.key: trap for trap in prev_snapshot.traps}


def venue_lead(trap: Trap) -> str:
    """场所名作句首：西文名后面空一格，中文名直接接后文。例：「币安」「Bybit 」。"""
    label = VENUE_LABELS[trap.venue]
    return f"{label} " if label.isascii() else label


def trap_name(trap: Trap) -> str:
    """标题里的称呼。例：币安多单、Bybit 空单。"""
    return f"{venue_lead(trap)}{TRAP_SIDE_LABELS[trap.side]}"


def trap_kv(trap: Trap, symbol: str) -> tuple[tuple[str, str], ...]:
    """一笔套单的基本明细；进场那根缺了几分钟买卖量的，净量后面写明覆盖率。"""
    coverage = trap.flow_coverage
    return (
        ("场所", VENUE_LABELS[trap.venue]),
        ("方向", TRAP_SIDE_LABELS[trap.side]),
        ("成本区", fmt_span(trap.zone_lo, trap.zone_hi)),
        ("OI 增量", fmt_qty(trap.oi_delta_base, symbol)),
        ("OI 增量分位阈值", fmt_size(trap.oi_p90_base, symbol)),
        ("永续主动净量", fmt_qty(trap.net_base, symbol)),
        *(() if coverage is None else ((FLOW_COVERAGE, f"{coverage:.1%}"),)),
        ("当前状态", TRAP_STATUS_LABELS[trap.status]),
    )
