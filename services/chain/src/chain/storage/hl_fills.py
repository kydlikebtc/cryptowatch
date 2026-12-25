"""`HlStore` 里成交明细的部分与 `HlFillHoursStore`：明细、按小时的汇总、两者合起来的窗口。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import fields
from functools import partial
from typing import Any, Final

from sqlalchemy import Connection, Delete, Row, delete, func, insert, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from chain.domain import FOLD_HOUR_MS, FillHistory, HlFill, HlFillHour
from chain.storage.codec import RowCodec
from chain.storage.db import Db, upsert
from chain.storage.models import table_of
from chain.storage.models_fills import HlFillAddressRow, HlFillHourRow, HlFillRow
from common.logging import get_logger
from contract import addr_id

__all__ = ["HlFillsRepo", "ensure_address"]

_log = get_logger(__name__)
_ADDRESSES: Final = table_of(HlFillAddressRow)
_FILLS: Final = table_of(HlFillRow)
_HOURS: Final = RowCodec(HlFillHour, HlFillHourRow)
_FIELDS: Final = tuple(f.name for f in fields(HlFill) if f.name != "address")
_COLUMNS: Final = tuple(_FILLS.c[name] for name in _FIELDS)
_PRUNE_SLICE_MS: Final = 86_400_000
"""清理时一个事务最多删一个地址多长时间的明细；最活跃的地址一天约 3 万行，几十毫秒。"""


class HlFillsRepo:
    """成交明细与汇总。方法语义见 `chain.ports_store.HlStore` 与 `chain.ports_fills`。"""

    _db: Db

    def upsert_fills(self, rows: Sequence[HlFill]) -> int:
        if not rows:
            return 0
        return self._db.write("upsert_fills", lambda conn: _store(conn, rows))

    def fills(self, address: str, start_ms: int, end_ms: int) -> tuple[HlFill, ...]:
        return self.fill_history(address, start_ms, end_ms).fills

    def fill_history(self, address: str, start_ms: int, end_ms: int) -> FillHistory:
        return self._db.read("fill_history", lambda conn: _history(conn, address, start_ms, end_ms))

    def oldest_fill_ms(self, address: str) -> int | None:
        stmt = (
            select(func.min(_FILLS.c.ts_ms))
            .join(_ADDRESSES, _FILLS.c.addr_id == _ADDRESSES.c.id)
            .where(_ADDRESSES.c.address == address)
        )
        found = self._db.read("oldest_fill_ms", lambda conn: conn.scalar(stmt))
        return None if found is None else int(found)

    def fold_fills(
        self,
        address: str,
        hours: Sequence[HlFillHour],
        *,
        from_ms: int | None,
        to_ms: int,
        fills_n: int,
    ) -> bool:
        if to_ms % FOLD_HOUR_MS or (from_ms is not None and to_ms <= from_ms):
            raise ValueError(f"折叠点必须是整点且向后推进: {from_ms} → {to_ms}")
        folded = self._db.write(
            "fold_fills", lambda conn: _fold(conn, address, hours, from_ms, to_ms, fills_n)
        )
        if not folded:
            _log.warning(
                "hl_fills_fold_skipped", addr=addr_id(address), from_ms=from_ms, to_ms=to_ms,
                expected_fills=fills_n, reason="计算期间这段成交被改过，下一轮重算",
            )  # fmt: skip
        return folded

    def _prune_fills(self, cutoff_ms: int) -> int:
        """删掉过期的明细与汇总，返回删掉的明细行数。

        主键以地址打头，没有按时刻的索引，所以逐个地址删；每段一个短事务，不长时间占着写锁。
        """
        ids = select(_ADDRESSES.c.id)
        keys = self._db.read("prune_addresses", lambda conn: tuple(conn.scalars(ids)))
        hours = delete(_HOURS.table).where(
            _HOURS.table.c.addr_id.in_(ids), _HOURS.table.c.hour_ms <= cutoff_ms - FOLD_HOUR_MS
        )
        hours_n = self._db.write("prune_hours", lambda conn: int(conn.execute(hours).rowcount))
        fills_n = sum(self._prune_address(key, cutoff_ms) for key in keys)
        _log.info("hl_fills_pruned", cutoff_ms=cutoff_ms, fills=fills_n, hours=hours_n)
        return fills_n

    def _prune_address(self, key: int, cutoff_ms: int) -> int:
        """从最早的一笔起逐段删到截止时刻。"""
        total = 0
        oldest = select(func.min(_FILLS.c.ts_ms)).where(_FILLS.c.addr_id == key)
        while True:
            oldest_ms = self._db.read("prune_oldest", lambda conn: conn.scalar(oldest))
            if oldest_ms is None or oldest_ms >= cutoff_ms:
                return total
            until_ms = min(cutoff_ms, int(oldest_ms) + _PRUNE_SLICE_MS)
            due = delete(_FILLS).where(_FILLS.c.addr_id == key, _FILLS.c.ts_ms < until_ms)
            total += self._db.write("prune", partial(_deleted, stmt=due))


def _deleted(conn: Connection, *, stmt: Delete) -> int:
    return int(conn.execute(stmt).rowcount)


def _find(conn: Connection, address: str) -> Row[Any] | None:
    return conn.execute(select(_ADDRESSES).where(_ADDRESSES.c.address == address)).first()


def ensure_address(conn: Connection, address: str) -> Row[Any]:
    """地址登记的那一行（`id` 与 `folded_to_ms`）；没见过的先登记。在写事务里调用。"""
    stmt = sqlite_insert(_ADDRESSES).on_conflict_do_nothing()
    conn.execute(stmt, {"address": address})
    return conn.execute(select(_ADDRESSES).where(_ADDRESSES.c.address == address)).one()


def _store(conn: Connection, rows: Sequence[HlFill]) -> int:
    refs = {address: ensure_address(conn, address) for address in {row.address for row in rows}}
    kept = [row for row in rows if row.ts_ms >= (refs[row.address].folded_to_ms or 0)]
    if len(kept) != len(rows):  # 这一段已经折进汇总，再收就重复计了
        _log.info(
            "hl_fills_already_folded", offered=len(rows), dropped=len(rows) - len(kept),
            addresses=sorted(addr_id(a) for a, ref in refs.items() if ref.folded_to_ms is not None),
        )  # fmt: skip
    encoded: list[dict[str, Any]] = [
        {"addr_id": refs[row.address].id, **{name: getattr(row, name) for name in _FIELDS}}
        for row in kept
    ]
    return upsert(conn, _FILLS, encoded)


def _history(conn: Connection, address: str, start_ms: int, end_ms: int) -> FillHistory:
    known = _find(conn, address)
    if known is None:
        return FillHistory()
    hours: tuple[HlFillHour, ...] = ()
    if known.folded_to_ms is not None:
        h = _HOURS.table.c
        first_ms = start_ms - FOLD_HOUR_MS // 2
        in_window = (h.addr_id == known.id, h.hour_ms >= first_ms, h.hour_ms < end_ms)
        hours = _HOURS.load(conn, _HOURS.select(*in_window).order_by(h.hour_ms, h.symbol))
    f = _FILLS.c
    stmt = (
        select(*_COLUMNS)
        .where(f.addr_id == known.id, f.ts_ms >= start_ms, f.ts_ms < end_ms)
        .order_by(f.ts_ms, f.tid)
    )
    fills = tuple(HlFill(address, *row) for row in conn.execute(stmt))
    return FillHistory(known.folded_to_ms, hours, fills)


def _fold(
    conn: Connection,
    address: str,
    hours: Sequence[HlFillHour],
    from_ms: int | None,
    to_ms: int,
    fills_n: int,
) -> bool:
    known = _find(conn, address)
    if known is None or known.folded_to_ms != from_ms:
        return False
    due = (_FILLS.c.addr_id == known.id, _FILLS.c.ts_ms < to_ms)
    if conn.scalar(select(func.count()).select_from(_FILLS).where(*due)) != fills_n:
        return False
    if hours:
        rows = [{"addr_id": known.id, **row} for row in _HOURS.rows(hours)]
        conn.execute(insert(_HOURS.table), rows)
    conn.execute(delete(_FILLS).where(*due))
    conn.execute(update(_ADDRESSES).where(_ADDRESSES.c.id == known.id).values(folded_to_ms=to_ms))
    return True
