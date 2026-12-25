"""`ChainRepo`：`chain.ports.ChainStore` 的 SQLAlchemy + SQLite 实现。

同步、每个方法一个短事务。方法按主题放在 `hl.py`、`hl_fills.py`、`hl_flow.py`、`cex.py`、`ops.py`、
`events.py`、`outcomes.py`，这里只加上按表清理与关闭。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from sqlalchemy import Column, delete, func, select

from chain.storage.cex import CexRepo
from chain.storage.db import Db
from chain.storage.events import EventsRepo
from chain.storage.hl import HlRepo
from chain.storage.hl_fills import HlFillsRepo
from chain.storage.hl_flow import HlFlowRepo
from chain.storage.models import (
    Base,
    HlAggSampleRow,
    HlBudgetMinuteRow,
    HlCohortDbRow,
    HlLiqEventDbRow,
    HlPositionChangeRow,
    HlTrackedTradeRow,
    table_of,
)
from chain.storage.models_fills import HlFillRow
from chain.storage.ops import OpsRepo
from chain.storage.outcomes import OutcomesRepo
from common.logging import get_logger

__all__ = ["PRUNABLE", "ChainRepo"]

_log = get_logger(__name__)
_SLICE_MS: Final = 3_600_000
"""清理时一个事务最多删多长时间的行。"""
_BY_TS: Final[tuple[type[Base], ...]] = (
    HlPositionChangeRow,
    HlAggSampleRow,
    HlTrackedTradeRow,
    HlFillRow,
    HlLiqEventDbRow,
    HlBudgetMinuteRow,
)
_FILLS: Final = table_of(HlFillRow).name
"""这张表没有按时刻的索引，清理方式不同，见 `HlFillsRepo`。"""

PRUNABLE: Final[Mapping[str, Column[int]]] = {
    **{table_of(model).name: table_of(model).c.ts_ms for model in _BY_TS},
    # 原班地址按关闭时刻清理；没关闭的 closed_ms 为 NULL，比较恒不成立，不会被删
    table_of(HlCohortDbRow).name: table_of(HlCohortDbRow).c.closed_ms,
}
"""`prune` 支持的表名 → 用来判断过期的列；与规则文件的保留期清单一致（有测试核对）。"""


class ChainRepo(HlRepo, HlFillsRepo, HlFlowRepo, CexRepo, OpsRepo, EventsRepo, OutcomesRepo):
    """`chain.db` 的完整仓储。"""

    def __init__(self, db: Db) -> None:
        self._db = db

    def prune(self, cutoffs: Mapping[str, int]) -> Mapping[str, int]:
        """按表清理过期行，返回表名 → 删除行数；有不支持的表名时什么都不删。

        每段 `_SLICE_MS` 一个短事务：成交一类的表一次能过期几十万行，放进同一个事务会长时间占着
        写锁，挡住每分钟的落库。中途失败时已删的不回滚，下一次清理接着删。
        """
        unknown = sorted(set(cutoffs) - set(PRUNABLE))
        if unknown:
            raise ValueError(f"不支持清理的表: {unknown}")
        deleted = {
            name: self._prune_fills(cutoff) if name == _FILLS else self._prune_table(name, cutoff)
            for name, cutoff in cutoffs.items()
        }
        if deleted:
            _log.info("chain_db_pruned", cutoffs=dict(cutoffs), deleted=deleted)
        return deleted

    def _prune_table(self, name: str, cutoff_ms: int) -> int:
        """从最旧的一行开始逐段删到截止时刻。"""
        column, total = PRUNABLE[name], 0
        while True:
            oldest = self._db.read(
                "prune_oldest",
                lambda conn: conn.scalar(select(func.min(column)).where(column < cutoff_ms)),
            )
            if oldest is None:
                return total
            total += self._prune_slice(name, min(cutoff_ms, int(oldest) + _SLICE_MS))

    def _prune_slice(self, name: str, until_ms: int) -> int:
        stmt = delete(PRUNABLE[name].table).where(PRUNABLE[name] < until_ms)
        return self._db.write("prune", lambda conn: int(conn.execute(stmt).rowcount))

    def close(self) -> None:
        """释放连接池，可重复调用。"""
        self._db.dispose()
