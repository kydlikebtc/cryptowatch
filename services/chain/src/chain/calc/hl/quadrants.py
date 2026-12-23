"""盈亏四象限、整体浮盈亏、各群体持仓（规格 5.5）。浮盈亏一律按当前标记价重算。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Final

from chain.calc.hl._units import notional, pct_of, positive, total_size, upnl, usd_m
from chain.calc.mathx import floor_bin
from chain.domain import HlPosition, PositionSide, TrackedPosition
from contract import HL_GROUPS, QUADRANT_IDS, HlGroup, PnlQuadrant, QuadrantId, TagGroup

__all__ = ["build_quadrants", "build_tag_groups", "net_upnl_pct"]

_NET_DIGITS: Final = 4


def _quadrant_of(position: HlPosition, price: float) -> QuadrantId:
    if position.side == "long":
        return "long_underwater" if position.entry_price > price else "long_profit"
    return "short_underwater" if position.entry_price < price else "short_profit"


def _top_band_lo(positions: Sequence[HlPosition], band_width_usd: float) -> float | None:
    by_band: dict[float, list[HlPosition]] = {}
    for position in positions:
        by_band.setdefault(floor_bin(position.entry_price, band_width_usd), []).append(position)
    if not by_band:
        return None
    return positive(min(by_band, key=lambda lo: (-total_size(by_band[lo]), lo)))


def build_quadrants(
    fresh: Sequence[TrackedPosition], price: float, band_width_usd: float
) -> tuple[PnlQuadrant, ...]:
    """固定 4 行，顺序同 `contract.QUADRANT_IDS`。

    多头均价高于现价为 long_underwater，否则 long_profit；空头均价低于现价为 short_underwater，
    否则 short_profit（恰好等于现价算 profit）。`top_band_lo` 是该象限名义额最大的成本带下沿
    （带宽 `band_width_usd`），并列取价格低的；空象限的 `n`、金额为 0、`top_band_lo` 为 null。
    """
    positions = [r.position for r in fresh]
    total = total_size(positions)

    def row(quadrant_id: QuadrantId) -> PnlQuadrant:
        members = [p for p in positions if _quadrant_of(p, price) == quadrant_id]
        size = total_size(members)
        return PnlQuadrant(
            id=quadrant_id,
            n=len(members),
            ntl_usd_m=usd_m(size * price),
            upnl_usd_m=usd_m(math.fsum(upnl(p, price) for p in members)),
            share_pct=pct_of(size, total),
            top_band_lo=_top_band_lo(members, band_width_usd),
        )

    return tuple(row(quadrant_id) for quadrant_id in QUADRANT_IDS)


def net_upnl_pct(fresh: Sequence[TrackedPosition], price: float) -> float | None:
    """`Σ 浮盈亏 ÷ Σ 名义额 × 100`，保留 4 位小数；没有仓位为 None。"""
    positions = [r.position for r in fresh]
    pnl = math.fsum(upnl(p, price) for p in positions)
    return pct_of(pnl, total_size(positions) * price, _NET_DIGITS)


def build_tag_groups(fresh: Sequence[TrackedPosition], price: float | None) -> tuple[TagGroup, ...]:
    """固定 5 行，顺序同 `contract.HL_GROUPS`；画像中（tag 为 None）的地址只可能进 whale 行。

    Args:
        price: 为 None 时用仓位自带的 `position_usd`。
    """

    def side_usd_m(members: Sequence[HlPosition], side: PositionSide) -> float:
        return usd_m(
            math.fsum(
                p.position_usd if price is None else notional(p, price)
                for p in members
                if p.side == side
            )
        )

    def row(group: HlGroup) -> TagGroup:
        members = [
            r.position for r in fresh if (r.is_whale if group == "whale" else r.tag == group)
        ]
        return TagGroup(
            tag=group,
            n=len(members),
            long_usd_m=side_usd_m(members, "long"),
            short_usd_m=side_usd_m(members, "short"),
        )

    return tuple(row(group) for group in HL_GROUPS)
