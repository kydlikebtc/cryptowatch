"""规则 `big_taker_trade`：任一所出现最高档的大额主动成交（规格第 10 节，分档见第 8 节）。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Final

from chain.domain import BigTradeCell, TakerSide
from chain.sentinel.snapshot import ChainSnapshot
from chain.sentinel.texts import VENUE_LABELS, fmt_m, fmt_price, fmt_size, fmt_utc
from contract import CEX_VENUES
from sentinelkit import Candidate, RuleCfg

__all__ = ["big_taker_trade"]

RULE_ID = "big_taker_trade"
_TOP_TIER: Final = 3
_USD_PER_M: Final = 1_000_000.0
_SIDES: Final[tuple[TakerSide, ...]] = ("buy", "sell")


def _amount(item: BigTradeCell, side: TakerSide) -> float:
    return item.buy_base if side == "buy" else item.sell_base


def _current_price(snapshot: ChainSnapshot, lead: BigTradeCell) -> float:
    """事件的现价：HL 标记价最新，其次 CEX 块的价格，都没有就用成交所在的价格桶。"""
    for block in (snapshot.hl, snapshot.cex):
        if block is not None and block.price is not None:
            return block.price
    return lead.price_bin


def _candidate(
    side: TakerSide, cells: Sequence[BigTradeCell], snapshot: ChainSnapshot, rule_cfg: RuleCfg
) -> Candidate:
    word = "买入" if side == "buy" else "卖出"
    present = {item.venue for item in cells}
    venues = "、".join(VENUE_LABELS[venue] for venue in CEX_VENUES if venue in present)
    lead = max(cells, key=lambda item: (_amount(item, side), item.open_ms, item.price_bin))
    total = fmt_size(math.fsum(_amount(item, side) for item in cells), lead.symbol)
    usd = math.fsum(_amount(item, side) * item.price_bin for item in cells)
    latest_ms, min_tier = max(item.open_ms for item in cells), int(rule_cfg.param("min_tier"))
    tier = "最高档" if min_tier >= _TOP_TIER else f"第 {min_tier} 档及以上"
    spot = f"{VENUE_LABELS[lead.venue]} {fmt_price(lead.price_bin)}"
    return Candidate(
        rule_id=RULE_ID,
        dir=1 if side == "buy" else -1,
        severity=rule_cfg.severity,
        title=f"大额主动{word}：{venues}",
        lines=(
            f"{tier}母单主动{word}合计 {total}（约 {fmt_m(usd / _USD_PER_M)}）",
            f"最集中的价位：{spot} 一带，{fmt_size(_amount(lead, side), lead.symbol)}",
            "拆单与冰山单识别不出来，做市对冲单会被计入",
        ),
        kv=(
            ("场所", venues),
            ("方向", f"主动{word}"),
            ("数量", total),
            ("约合", fmt_m(usd / _USD_PER_M)),
            ("最集中价位", spot),
            ("档位", tier),
            ("成交分钟", fmt_utc(latest_ms)),
            ("口径", "公开成交流，按母单分档"),
        ),
        dedup_key=f"{RULE_ID}:{side}:{latest_ms}",
        price=_current_price(snapshot, lead),
    )


def big_taker_trade(
    snapshot: ChainSnapshot, prev_snapshot: ChainSnapshot | None, rule_cfg: RuleCfg
) -> list[Candidate]:
    """本轮新到的单元里有档位 ≥ `min_tier` 的主动成交；同一方向各所、各分钟并成一条。

    合并是为了让规则冷却真正生效：引擎的冷却只约束「上一轮及以前」的事件，同一轮里三所各出一条
    就绕过了冷却。美元额按价格桶下沿折算，写「约」。水位型：快照只给新到的单元，不看上一轮。

    dir：主动买入 1，主动卖出 -1。dedup_key：`big_taker_trade:{buy|sell}:{最新的成交分钟}`。
    """
    min_tier = rule_cfg.param("min_tier")
    found: list[Candidate] = []
    for side in _SIDES:
        cells = [
            item
            for item in snapshot.new_big_trades
            if item.tier >= min_tier and _amount(item, side) > 0
        ]
        if cells:
            found.append(_candidate(side, cells, snapshot, rule_cfg))
    return found
