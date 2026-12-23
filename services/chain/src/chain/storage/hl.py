"""`HlStore` 的实现：地址登记、仓位、成交、画像、原班地址、强平识别。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from sqlalchemy import ColumnElement, select

from chain.domain import (
    HlAddress,
    HlAggSample,
    HlCohortRow,
    HlFill,
    HlLiqEventRow,
    HlPositionChange,
    HlPositionCur,
    HlProfile,
    HlTrackedTrade,
)
from chain.storage.codec import RowCodec, position_from_row, position_to_row
from chain.storage.db import Db, upsert
from chain.storage.models import (
    HlAddressRow,
    HlAggSampleRow,
    HlCohortDbRow,
    HlFillRow,
    HlLiqEventDbRow,
    HlPositionChangeRow,
    HlPositionCurRow,
    HlProfileRow,
    HlTrackedTradeRow,
    table_of,
)
from common.logging import get_logger

__all__ = ["HlRepo"]

_log = get_logger(__name__)
_ADDRESSES: Final = RowCodec(HlAddress, HlAddressRow)
_CHANGES: Final = RowCodec(HlPositionChange, HlPositionChangeRow)
_AGG: Final = RowCodec(HlAggSample, HlAggSampleRow)
_TRADES: Final = RowCodec(HlTrackedTrade, HlTrackedTradeRow)
_FILLS: Final = RowCodec(HlFill, HlFillRow)
_PROFILES: Final = RowCodec(HlProfile, HlProfileRow)
_COHORTS: Final = RowCodec(HlCohortRow, HlCohortDbRow)
_LIQS: Final = RowCodec(HlLiqEventRow, HlLiqEventDbRow)
_CUR: Final = table_of(HlPositionCurRow)


def _window(codec: RowCodec[Any], symbol: str, start_ms: int, end_ms: int) -> ColumnElement[bool]:
    c = codec.table.c
    return (c.symbol == symbol) & (c.ts_ms >= start_ms) & (c.ts_ms < end_ms)


class HlRepo:
    """Hyperliquid 逐户持仓层的表。方法语义见 `chain.ports_store.HlStore`。"""

    _db: Db

    def _upsert[T: Any](self, op: str, codec: RowCodec[T], items: Sequence[T]) -> int:
        rows = codec.rows(items)
        return self._db.write(op, lambda conn: upsert(conn, codec.table, rows)) if rows else 0

    # ------------------------------------------------------------ 地址登记
    def upsert_addresses(self, rows: Sequence[HlAddress]) -> int:
        return self._upsert("upsert_addresses", _ADDRESSES, rows)

    def addresses(self) -> tuple[HlAddress, ...]:
        stmt = _ADDRESSES.select().order_by(_ADDRESSES.table.c.address)
        return self._db.read("addresses", lambda conn: _ADDRESSES.load(conn, stmt))

    # ------------------------------------------------------------ 仓位
    def upsert_positions(self, rows: Sequence[HlPositionCur]) -> int:
        encoded = [position_to_row(row) for row in rows]
        if not encoded:
            return 0
        return self._db.write("upsert_positions", lambda conn: upsert(conn, _CUR, encoded))

    def positions(self, symbol: str) -> tuple[HlPositionCur, ...]:
        stmt = select(_CUR).where(_CUR.c.symbol == symbol).order_by(_CUR.c.address)
        return self._db.read(
            "positions", lambda conn: tuple(position_from_row(row) for row in conn.execute(stmt))
        )

    def insert_position_changes(self, rows: Sequence[HlPositionChange]) -> int:
        """只存变化量：前后数量相同的行不是变化，丢弃并告警（说明调用方漏了判断）。"""
        changed = [row for row in rows if row.prev_size != row.new_size]
        if len(changed) != len(rows):
            _log.warning(
                "position_change_noop_skipped", offered=len(rows), skipped=len(rows) - len(changed)
            )
        return self._upsert("insert_position_changes", _CHANGES, changed)

    def position_changes(
        self, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[HlPositionChange, ...]:
        c = _CHANGES.table.c
        stmt = _CHANGES.select(_window(_CHANGES, symbol, start_ms, end_ms))
        ordered = stmt.order_by(c.ts_ms, c.address)
        return self._db.read("position_changes", lambda conn: _CHANGES.load(conn, ordered))

    def insert_agg_sample(self, sample: HlAggSample) -> None:
        self._upsert("insert_agg_sample", _AGG, [sample])

    def agg_samples(self, symbol: str, start_ms: int, end_ms: int) -> tuple[HlAggSample, ...]:
        stmt = _AGG.select(_window(_AGG, symbol, start_ms, end_ms)).order_by(_AGG.table.c.ts_ms)
        return self._db.read("agg_samples", lambda conn: _AGG.load(conn, stmt))

    # ------------------------------------------------------------ 成交与画像
    def insert_tracked_trades(self, rows: Sequence[HlTrackedTrade]) -> int:
        return self._upsert("insert_tracked_trades", _TRADES, rows)

    def tracked_trades(self, symbol: str, start_ms: int, end_ms: int) -> tuple[HlTrackedTrade, ...]:
        c = _TRADES.table.c
        stmt = _TRADES.select(_window(_TRADES, symbol, start_ms, end_ms))
        ordered = stmt.order_by(c.ts_ms, c.tid, c.address)
        return self._db.read("tracked_trades", lambda conn: _TRADES.load(conn, ordered))

    def upsert_fills(self, rows: Sequence[HlFill]) -> int:
        return self._upsert("upsert_fills", _FILLS, rows)

    def fills(self, address: str, start_ms: int, end_ms: int) -> tuple[HlFill, ...]:
        c = _FILLS.table.c
        stmt = _FILLS.select(c.address == address, c.ts_ms >= start_ms, c.ts_ms < end_ms)
        ordered = stmt.order_by(c.ts_ms, c.tid)
        return self._db.read("fills", lambda conn: _FILLS.load(conn, ordered))

    def upsert_profiles(self, rows: Sequence[HlProfile]) -> int:
        return self._upsert("upsert_profiles", _PROFILES, rows)

    def profiles(self, window_days: int | None = None) -> tuple[HlProfile, ...]:
        c = _PROFILES.table.c
        where = [] if window_days is None else [c.window_days == window_days]
        stmt = _PROFILES.select(*where).order_by(c.address, c.window_days)
        return self._db.read("profiles", lambda conn: _PROFILES.load(conn, stmt))

    # ------------------------------------------------------------ 原班地址与强平识别
    def upsert_cohorts(self, rows: Sequence[HlCohortRow]) -> int:
        return self._upsert("upsert_cohorts", _COHORTS, rows)

    def cohorts(self) -> tuple[HlCohortRow, ...]:
        c = _COHORTS.table.c
        stmt = _COHORTS.select().order_by(c.band_lo, c.side, c.address)
        return self._db.read("cohorts", lambda conn: _COHORTS.load(conn, stmt))

    def upsert_hl_liq_events(self, rows: Sequence[HlLiqEventRow]) -> int:
        return self._upsert("upsert_hl_liq_events", _LIQS, rows)

    def hl_liq_events(self, symbol: str, start_ms: int, end_ms: int) -> tuple[HlLiqEventRow, ...]:
        c = _LIQS.table.c
        stmt = _LIQS.select(_window(_LIQS, symbol, start_ms, end_ms)).order_by(c.ts_ms, c.address)
        return self._db.read("hl_liq_events", lambda conn: _LIQS.load(conn, stmt))
