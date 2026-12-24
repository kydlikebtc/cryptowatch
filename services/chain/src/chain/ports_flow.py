"""存储端口里与群体净变化有关的部分（P6 规格 4.2），并入 `chain.ports_store.ChainStore`。

约定同 `chain.ports_store`：同步、只读、失败抛 `chain.errors.StorageError`。
"""

from __future__ import annotations

from typing import Protocol

from chain.domain import PositionEdge

__all__ = ["HlFlowStore"]


class HlFlowStore(Protocol):
    """仓位变动表的汇总查询。"""

    def position_edges(self, symbol: str, start_ms: int, end_ms: int) -> tuple[PositionEdge, ...]:
        """`ts_ms ∈ [start_ms, end_ms)` 内变过仓位的地址各一行，按 address 升序。

        在库里按地址汇总，不把逐笔变化读出来：24 小时约 7 万行，每分钟都要问一次。
        """
        ...
