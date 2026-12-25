"""存储端口里与成交汇总有关的部分（P6 规格 4.4），并入 `chain.ports_store.ChainStore`。

约定同 `chain.ports_store`：同步、一次调用一个事务、失败抛 `chain.errors.StorageError`。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from chain.domain import FillHistory, HlFillHour

__all__ = ["HlFillHoursStore"]


class HlFillHoursStore(Protocol):
    """成交明细折成按小时的汇总，以及汇总与明细合起来的读法。"""

    def fill_history(self, address: str, start_ms: int, end_ms: int) -> FillHistory:
        """窗口内的汇总与明细，取自同一个只读快照：折叠与读取同时发生时不会漏算或重算。

        明细是 `ts_ms ∈ [start_ms, end_ms)`；汇总没法从小时中间切开，起点按最近的整点算，即
        `hour_ms ≥ start_ms − 半小时` 的行。
        """
        ...

    def oldest_fill_ms(self, address: str) -> int | None:
        """该地址最早一条明细的时刻；没有明细为 None。"""
        ...

    def fold_fills(
        self,
        address: str,
        hours: Sequence[HlFillHour],
        *,
        from_ms: int | None,
        to_ms: int,
        fills_n: int,
    ) -> bool:
        """写入新折出来的汇总、删掉早于 `to_ms` 的明细、把折叠点推到 `to_ms`，要么全成要么全不成。

        Args:
            from_ms: 计算这批汇总时看到的折叠点。
            fills_n: 计算时看到的、早于 `to_ms` 的明细条数。

        Returns:
            折了为 True；折叠点或明细条数与计算时看到的不同（期间有人写过，或这个地址没有明细）则
            什么都不做，返回 False。
        """
        ...
