"""规则 `cex_batch_state`：估算批次进入值得留意的状态（规格第 10 节，状态机见 6.3）。"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from chain.sentinel.rules._batches import batch_kv, batch_side, just_closed, known_items
from chain.sentinel.snapshot import ChainSnapshot
from chain.sentinel.texts import SIDE_LABELS, fmt_share, fmt_span, fmt_utc, venue_lead
from contract import (
    BatchItem,
    BatchStatus,
    CexPositionsBlock,
    CexVenue,
    ClearedReason,
    PositionSide,
)
from sentinelkit import Candidate, RuleCfg

__all__ = ["cex_batch_state"]

RULE_ID = "cex_batch_state"
_READINGS: Final[Mapping[BatchStatus, str]] = MappingProxyType(
    {
        "stopping_out": "1H 收盘在成本区不利一侧，最近几小时被明显冲减",
        "taking_profit": "1H 收盘在成本区有利一侧，最近几小时持续冲减",
        "back_to_cost": "此前处于浮亏，1H 收盘已回到成本区内",
        "cleared": "剩余已经很少",
    }
)
"""值得报的四种目标状态，以及各自的含义（规格第 10 节）。"""
_CLEARED: Final[Mapping[ClearedReason, str]] = MappingProxyType(
    {"stop": "止损", "profit": "止盈", "flat": "平出"}
)


def _entered(item: BatchItem, before: BatchItem | None, as_of_ms: int) -> bool:
    """本轮是不是刚进入当前状态。`before` 是它在上一轮列表里的样子，没有为 None。"""
    if item.status not in _READINGS:
        return False
    if before is None:
        return just_closed(item.status_since_ms, as_of_ms)
    return before.status != item.status


def _reading(item: BatchItem) -> str:
    text = _READINGS[item.status]
    if item.cleared_reason is None:
        return text
    return f"{text}，冲减以{_CLEARED[item.cleared_reason]}为主"


def _candidate(
    item: BatchItem,
    before: BatchItem | None,
    where: tuple[CexVenue, PositionSide],
    block: CexPositionsBlock,
    rule_cfg: RuleCfg,
) -> Candidate:
    venue, side = where
    label, since = item.status_label, fmt_utc(item.status_since_ms)
    change = "进入" if before is None else f"由「{before.status_label}」变为"
    return Candidate(
        rule_id=RULE_ID,
        dir=-1 if side == "long" else 1,
        severity=rule_cfg.severity,
        title=f"{venue_lead(venue)}{SIDE_LABELS[side]}批次：{label}（估算）",
        lines=(
            f"状态{change}「{label}」，自 {since} 起",
            _reading(item),
            f"留存 {fmt_share(item.retained_pct)}，估算成本区 "
            f"{fmt_span(item.cost_lo, item.cost_hi)}；不是逐户持仓",
        ),
        kv=(
            ("状态", label),
            *(() if before is None else (("上一状态", before.status_label),)),
            *batch_kv(item, venue, side, block.symbol),
        ),
        dedup_key=f"{RULE_ID}:{item.id}:{item.status}",
        price=block.price,
    )


def cex_batch_state(
    snapshot: ChainSnapshot, prev_snapshot: ChainSnapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """批次进入「疑似止损 / 获利止盈中 / 回本解套中 / 已出清」；其余状态与方向不明的批次不报。

    与上一轮列表里的同一批次比状态。上一轮列表里没有它（刚挤进前几名）时无从比较，只有状态是在
    最近收盘的那根 1H 里变的才报。没有上一轮、没有 CEX 数据、或该所当时不可用时不出。

    dir：批次离场对价格的方向——多头批次 -1，空头批次 1。
    dedup_key：`cex_batch_state:{批次 id}:{状态}`，去重期与批次寿命相当，状态往返抖动只报一次。
    """
    block = snapshot.cex
    if block is None:
        return []
    found: list[Candidate] = []
    for group in block.batches:
        known = known_items(prev_snapshot, group.venue)
        if known is None:
            continue
        for item in group.items:
            side, before = batch_side(item), known.get(item.id)
            if side is not None and _entered(item, before, block.as_of_ms):
                where = (group.venue, side)
                found.append(_candidate(item, before, where, block, rule_cfg))
    return found
