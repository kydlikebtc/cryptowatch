"""场所的中文名，与「行情断更」一条说明的统一写法。"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from contract import CexVenue, UnavailableItem

__all__ = ["BATCHES_STALE", "MIX_STALE", "VENUE_NAMES", "stale_item"]

VENUE_NAMES: Final[Mapping[CexVenue, str]] = MappingProxyType(
    {"binance": "币安", "bybit": "Bybit", "okx": "OKX"}
)

BATCHES_STALE: Final = "行情或持仓量超过一小时没有更新，批次停在断更之前；补齐后自动重算"
MIX_STALE: Final = (
    "行情落后其他场所一小时以上，旧仓位没有经过断更期间的触价移除，先不参与合成；补齐后自动重算"
)


def stale_item(venue: CexVenue, reason: str) -> UnavailableItem:
    """一条 `venue_stale:<venue>`：该所还启用着，但数据断更、暂时不能参与。"""
    return UnavailableItem(
        id=f"venue_stale:{venue}", title=f"{VENUE_NAMES[venue]} 数据断更", reason=reason
    )
