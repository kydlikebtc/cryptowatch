"""领域类型 ↔ 表行。字段与列同名的类型用 `RowCodec`，其余写成单独的函数。"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import fields
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import ColumnElement, Connection, Select, Table, select

from chain.domain import BudgetMinute, HlPosition, HlPositionCur
from chain.errors import StorageError
from chain.storage.models import Base, table_of
from common.logging import get_logger

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

__all__ = [
    "RowCodec",
    "budget_from_row",
    "budget_to_row",
    "position_from_row",
    "position_to_row",
]

_log = get_logger(__name__)

_POSITION_FIELDS: Final = (
    "entry_price",
    "position_usd",
    "unrealized_usd",
    "liq_price",
    "margin_mode",
    "leverage",
    "margin_used_usd",
    "funding_since_open_usd",
)


class RowCodec[T: DataclassInstance]:
    """字段与列一一同名的领域类型与它的表。构造时就核对名字，对不上在导入阶段即报错。"""

    def __init__(self, cls: type[T], model: type[Base]) -> None:
        self.table: Table = table_of(model)
        self._make: Callable[..., T] = cls
        self._names = tuple(f.name for f in fields(cls))
        missing = [name for name in self._names if name not in self.table.c]
        if missing:
            raise TypeError(f"{self.table.name} 缺少 {cls.__name__} 的字段: {missing}")
        self._columns = tuple(self.table.c[name] for name in self._names)

    def rows(self, items: Sequence[T]) -> list[dict[str, Any]]:
        """领域对象 → 待写入的行。"""
        return [{name: getattr(item, name) for name in self._names} for item in items]

    def select(self, *where: ColumnElement[bool]) -> Select[Any]:
        """按领域类型的字段顺序选出全部列。"""
        return select(*self._columns).where(*where)

    def load(self, conn: Connection, stmt: Select[Any]) -> tuple[T, ...]:
        """执行 `select` 得到的语句并还原成领域对象。"""
        return tuple(self._make(*row) for row in conn.execute(stmt))


def position_to_row(cur: HlPositionCur) -> dict[str, Any]:
    """最新仓位 → 表行；没有仓位时 `size_base = 0`，其余仓位列为 NULL。

    仓位自己的时刻不单独存：它按定义等于 `cur.ts_ms`。

    Raises:
        ValueError: 仓位与账户不是同一个地址或标的（写进去会张冠李戴）。
    """
    position = cur.position
    if position is not None and (position.address, position.symbol) != (cur.address, cur.symbol):
        raise ValueError(f"仓位与账户不是同一个地址或标的: {cur.address} {cur.symbol}")
    held = {name: getattr(position, name, None) for name in _POSITION_FIELDS}
    return {
        "address": cur.address,
        "symbol": cur.symbol,
        "ts_ms": cur.ts_ms,
        "size_base": cur.size_base,
        **held,
        "account_value_usd": cur.account_value_usd,
        "total_ntl_usd": cur.total_ntl_usd,
        "maint_margin_usd": cur.maint_margin_usd,
        "withdrawable_usd": cur.withdrawable_usd,
        "n_positions": cur.n_positions,
    }


def position_from_row(row: Any) -> HlPositionCur:
    """`hl_positions_cur` 的一行 → 领域对象；`size_base = 0` 即没有仓位。"""
    position = None
    if row.size_base != 0:
        held = {name: getattr(row, name) for name in _POSITION_FIELDS}
        position = HlPosition(
            address=row.address,
            symbol=row.symbol,
            ts_ms=row.ts_ms,
            size_base=row.size_base,
            **held,
        )
    return HlPositionCur(
        address=row.address,
        symbol=row.symbol,
        ts_ms=row.ts_ms,
        position=position,
        account_value_usd=row.account_value_usd,
        total_ntl_usd=row.total_ntl_usd,
        maint_margin_usd=row.maint_margin_usd,
        withdrawable_usd=row.withdrawable_usd,
        n_positions=row.n_positions,
    )


def budget_to_row(minute: BudgetMinute) -> dict[str, Any]:
    """一分钟的权重占用 → 表行；各类别的权重存成 JSON 文本。"""
    return {
        "ts_ms": minute.ts_ms,
        "used": minute.used,
        "peak_60s": minute.peak_60s,
        "by_category_json": json.dumps(dict(minute.by_category), sort_keys=True),
        "n_429": minute.n_429,
        "dropped": minute.dropped,
    }


def budget_from_row(row: Any) -> BudgetMinute:
    """表行 → 一分钟的权重占用。

    Raises:
        StorageError: 库里的 JSON 损坏。
    """
    try:
        raw: dict[str, Any] = json.loads(row.by_category_json)
        by_category = {str(name): int(weight) for name, weight in raw.items()}
    except (ValueError, TypeError, AttributeError) as exc:
        _log.exception("budget_minute_corrupt", ts_ms=row.ts_ms, error=type(exc).__name__)
        raise StorageError(f"库里的权重占用无法解析（ts_ms={row.ts_ms}）") from exc
    return BudgetMinute(
        ts_ms=row.ts_ms,
        used=row.used,
        peak_60s=row.peak_60s,
        by_category=by_category,
        n_429=row.n_429,
        dropped=row.dropped,
    )
