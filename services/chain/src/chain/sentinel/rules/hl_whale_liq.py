"""规则 `hl_whale_liq`：被追踪大户的强平（规格第 10 节，两步确认见 5.7）。"""

from __future__ import annotations

from typing import Final

from chain.sentinel.snapshot import ChainSnapshot
from chain.sentinel.texts import (
    MEASURED,
    MISSING,
    SIDE_LABELS,
    fmt_m,
    fmt_pnl,
    fmt_price,
    fmt_share,
    fmt_size,
    fmt_utc,
)
from contract import HlLiqEvent, HlPositionsBlock
from sentinelkit import Candidate, RuleCfg

__all__ = ["hl_whale_liq"]

RULE_ID = "hl_whale_liq"
_USD_PER_M: Final = 1_000_000.0


def _loss_line(event: HlLiqEvent) -> str:
    if event.closed_pnl_usd is None:
        return "已实现盈亏暂缺"
    loss = f"已实现盈亏 {fmt_pnl(event.closed_pnl_usd)}"
    if event.damage_pct is None:
        return f"{loss}；强平前的账户价值暂缺"
    return f"{loss}，相当于强平前账户价值的 {fmt_share(event.damage_pct)}"


def _candidate(event: HlLiqEvent, block: HlPositionsBlock, rule_cfg: RuleCfg) -> Candidate:
    side, amount = SIDE_LABELS[event.side], fmt_m(event.ntl_usd_m)
    size, pnl = fmt_size(event.size_btc, block.symbol), event.closed_pnl_usd
    is_huge = event.ntl_usd_m >= rule_cfg.param("alert_usd") / _USD_PER_M
    return Candidate(
        rule_id=RULE_ID,
        dir=-1 if event.side == "long" else 1,
        severity="alert" if is_huge else rule_cfg.severity,
        title=f"HL 大户{side}被强平 {amount}",
        lines=(
            f"{event.addr_short} 的 {size} {side}仓位在 {fmt_price(event.price)} 被强平，"
            f"名义额 {amount}",
            _loss_line(event),
        ),
        kv=(
            ("地址", event.addr_short),
            ("方向", side),
            ("数量", size),
            ("强平均价", fmt_price(event.price)),
            ("名义额", amount),
            ("已实现盈亏", MISSING if pnl is None else fmt_pnl(pnl)),
            ("伤害比例", fmt_share(event.damage_pct)),
            ("强平方式", event.method or MISSING),
            ("发生时刻", fmt_utc(event.ts_ms)),
            ("口径", MEASURED),
        ),
        dedup_key=f"{RULE_ID}:{event.id}",
        price=block.price,
    )


def hl_whale_liq(
    snapshot: ChainSnapshot, prev_snapshot: ChainSnapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """块里新出现的已确认强平，名义额 ≥ `min_usd`；≥ `alert_usd` 时严重度升为 alert。

    确认要等成交明细查回来，可能比强平晚几分钟，所以只看「上一轮的块里有没有它」，不看发生时刻。
    没有上一轮、或上一轮没有 HL 数据时不出。

    dir：多头被强平为 -1，空头为 1。dedup_key：`hl_whale_liq:{事件 id}`。
    """
    if snapshot.hl is None or prev_snapshot is None or prev_snapshot.hl is None:
        return []
    known = {event.id for event in prev_snapshot.hl.liq_events}
    min_usd_m = rule_cfg.param("min_usd") / _USD_PER_M
    return [
        _candidate(event, snapshot.hl, rule_cfg)
        for event in snapshot.hl.liq_events
        if event.id not in known and event.ntl_usd_m >= min_usd_m
    ]
