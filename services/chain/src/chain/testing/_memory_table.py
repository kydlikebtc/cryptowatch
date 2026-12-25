"""内存表：主键 → 行，读取时按排序键输出。`MemoryChainStore` 的积木。"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Any

__all__ = ["MemoryTable"]


class MemoryTable[RowT]:
    """一张表；`key` 给出主键，`order` 给出读取顺序（缺省同主键）。"""

    def __init__(
        self, key: Callable[[RowT], Any], order: Callable[[RowT], Any] | None = None
    ) -> None:
        self._key = key
        self._order = order or key
        self._rows: dict[Any, RowT] = {}

    def upsert(self, rows: Iterable[RowT]) -> int:
        """写入，后写覆盖先写；返回写入的行数。"""
        count = 0
        for row in rows:
            self._rows[self._key(row)] = row
            count += 1
        return count

    def insert_new(self, rows: Sequence[RowT]) -> int:
        """只写新主键，已有的原样保留；返回新写入的行数。"""
        fresh = [row for row in rows if self._key(row) not in self._rows]
        self.upsert(fresh)
        return len({self._key(row) for row in fresh})

    def select(self, where: Callable[[RowT], bool] = lambda _: True) -> tuple[RowT, ...]:
        """满足条件的行，按 `order` 升序。"""
        # 先复制再筛：别的线程可能正在写，边遍历边改会报错
        rows = tuple(self._rows.values())
        return tuple(sorted((r for r in rows if where(r)), key=self._order))

    def get(self, key: Any) -> RowT | None:
        """按主键取一行。"""
        return self._rows.get(key)

    def delete(self, where: Callable[[RowT], bool]) -> int:
        """删除满足条件的行，返回删除的行数。"""
        doomed = [key for key, row in tuple(self._rows.items()) if where(row)]
        for key in doomed:
            del self._rows[key]
        return len(doomed)
