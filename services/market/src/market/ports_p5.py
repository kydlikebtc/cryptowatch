"""P5 新增的端口：未平仓量历史。`market.ports` 再导出这里的名字，约定同 `market.ports`。"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, Literal, Protocol, runtime_checkable

from market.domain import OiSnap

__all__ = ["OI_PERIOD_MS", "OiHistorySource", "OiPeriod"]

OiPeriod = Literal["5m", "1h"]
"""未平仓量历史的粒度（各所历史接口都有的两档）。"""
_MIN_MS: Final = 60_000
OI_PERIOD_MS: Final[Mapping[OiPeriod, int]] = MappingProxyType(
    {"5m": 5 * _MIN_MS, "1h": 60 * _MIN_MS}
)


@runtime_checkable
class OiHistorySource(Protocol):
    """能提供永续未平仓量的历史（停机期间的缺口、刚装好时的变化率用）。"""

    async def fetch_oi_history(
        self, symbol: str, start_ms: int, end_ms: int, period: OiPeriod
    ) -> list[OiSnap]:
        """**快照时刻** `ts_ms ∈ [start_ms, end_ms)` 的未平仓量，升序、无重复；分页由实现方处理。

        口径与 `OiSource.fetch_oi` 相同（单边）；`ts_ms` 都在 `period` 的整数倍上。交易所保留期
        之外的、还没定稿的时刻直接缺失，不报错也不补。
        """
        ...
