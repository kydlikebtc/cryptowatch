"""两条批次规则共用：上一轮的批次索引、「刚收盘」的判断、明细写法（纯函数）。"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from chain.sentinel.snapshot import ChainSnapshot
from chain.sentinel.texts import (
    MISSING,
    SIDE_LABELS,
    VENUE_LABELS,
    fmt_m,
    fmt_share,
    fmt_size,
    fmt_span,
    fmt_utc,
)
from contract import BatchConfidence, BatchItem, CexVenue, PositionSide

__all__ = [
    "CONFIDENCE_LABELS",
    "HOUR_MS",
    "batch_kv",
    "batch_side",
    "just_closed",
    "known_items",
]

HOUR_MS: Final = 3_600_000
"""批次只在 1H 收盘时推进，1 小时是它的周期，不是阈值。"""
CONFIDENCE_LABELS: Final[Mapping[BatchConfidence, str]] = MappingProxyType(
    {"high": "高", "mid": "中", "low": "低"}
)


def known_items(prev: ChainSnapshot | None, venue: CexVenue) -> Mapping[str, BatchItem] | None:
    """上一轮该所列出的批次（id → 批次）；没有上一轮、没有 CEX 数据、或该所当时不可用为 None。

    该所由「积累中」转为可用时，列出来的都是存量，所以同样按「不可比」处理。
    """
    if prev is None or prev.cex is None:
        return None
    for group in prev.cex.batches:
        if group.venue == venue and group.state == "ok":
            return {item.id: item for item in group.items}
    return None


def just_closed(close_ms: int, as_of_ms: int) -> bool:
    """`close_ms` 是不是 `as_of_ms` 时最近收盘的那根 1H 的收盘时刻。"""
    return close_ms <= as_of_ms < close_ms + HOUR_MS


def batch_side(item: BatchItem) -> PositionSide | None:
    """批次方向；方向不明为 None（两条规则都不报）。"""
    return None if item.side == "unknown" else item.side


def _yes_no(value: bool | None) -> str:
    return MISSING if value is None else "是" if value else "否"


def batch_kv(
    item: BatchItem, venue: CexVenue, side: PositionSide, symbol: str
) -> tuple[tuple[str, str], ...]:
    """两条规则共用的明细。规模是 OI 净增量，写「不少于」；美元额由该小时成交均价折算。"""
    return (
        ("场所", VENUE_LABELS[venue]),
        ("方向", SIDE_LABELS[side]),
        ("首小时", fmt_utc(item.first_ms)),
        ("规模", f"不少于 {fmt_size(item.size_btc, symbol)}（{fmt_m(item.size_usd_m)}）"),
        ("成本区", fmt_span(item.cost_lo, item.cost_hi)),
        ("留存", fmt_share(item.retained_pct)),
        ("相对成本", MISSING if item.pnl_pct is None else f"{item.pnl_pct:+.2f}%"),
        ("方向置信度", CONFIDENCE_LABELS[item.confidence]),
        ("跨所同向", _yes_no(item.cross_venue)),
        ("HL 成本带重叠", _yes_no(item.hl_resonance)),
        ("口径", "估算，由 OI 增量与主动量推算"),
    )
