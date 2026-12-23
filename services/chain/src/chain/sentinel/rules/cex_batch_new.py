"""规则 `cex_batch_new`：出现新的显著批次（规格第 10 节，批次口径见 6.2）。"""

from __future__ import annotations

from chain.sentinel.rules._batches import (
    CONFIDENCE_LABELS,
    HOUR_MS,
    batch_kv,
    batch_side,
    just_closed,
    known_items,
)
from chain.sentinel.snapshot import ChainSnapshot
from chain.sentinel.texts import (
    SIDE_LABELS,
    fmt_m,
    fmt_price,
    fmt_size,
    fmt_span,
    side_dir,
    venue_lead,
)
from common.logging import get_logger
from contract import BatchItem, CexPositionsBlock, CexVenue, PositionSide
from sentinelkit import Candidate, RuleCfg

__all__ = ["cex_batch_new"]

_log = get_logger(__name__)

RULE_ID = "cex_batch_new"


def _candidate(
    item: BatchItem,
    venue: CexVenue,
    side: PositionSide,
    block: CexPositionsBlock,
    rule_cfg: RuleCfg,
) -> Candidate:
    size = fmt_size(item.size_btc, block.symbol)
    return Candidate(
        rule_id=RULE_ID,
        dir=side_dir(side),
        severity=rule_cfg.severity,
        title=f"{venue_lead(venue)}出现新的{SIDE_LABELS[side]}批次（估算）",
        lines=(
            f"规模不少于 {size}（{fmt_m(item.size_usd_m)}），取自该小时的 OI 净增，已达显著门槛",
            f"估算成本区 {fmt_span(item.cost_lo, item.cost_hi)}，中值 {fmt_price(item.cost_mid)}；"
            f"方向置信度{CONFIDENCE_LABELS[item.confidence]}",
            "方向指主动方，由 OI 增量与主动量推算，不是逐户持仓",
        ),
        kv=batch_kv(item, venue, side, block.symbol),
        dedup_key=f"{RULE_ID}:{item.id}",
        price=block.price,
    )


def cex_batch_new(
    snapshot: ChainSnapshot, prev_snapshot: ChainSnapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """该所列表里出现上一轮没有的批次，且它的首小时就是最近收盘的那根 1H；方向不明的不发。

    块里每所只列规模最大的几个：有批次退场时老批次会挤进列表，看首小时就能分清是不是真的新批次。
    没有上一轮、上一轮没有 CEX 数据、或该所当时不可用（积累中 / 已停用）时不出。

    dir：多头批次 1，空头批次 -1。dedup_key：`cex_batch_new:{批次 id}`。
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
            side = batch_side(item)
            if side is None or item.id in known:
                continue
            if not just_closed(item.first_ms + HOUR_MS, block.as_of_ms):
                _log.debug("cex_batch_new_old_skipped", batch_id=item.id, as_of_ms=block.as_of_ms)
                continue
            found.append(_candidate(item, group.venue, side, block, rule_cfg))
    return found
