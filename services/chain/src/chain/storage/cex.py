"""`CexStore` 的实现：OI、多空统计、主动买卖量、强平单、保证金档位、大额成交。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from sqlalchemy import Connection, delete, select

from chain.domain import (
    BigTradeCell,
    CexVenue,
    DataRes,
    LiqOrder,
    MmrTier,
    OiPoint,
    RatioKind,
    RatioPoint,
    TakerPoint,
)
from chain.storage.codec import RowCodec
from chain.storage.db import Db, insert_new, upsert
from chain.storage.models_cex import (
    CexBigTradeRow,
    CexLiqOrderRow,
    CexMmrTierRow,
    CexOiRow,
    CexRatioRow,
    CexTakerRow,
)
from common.logging import get_logger

__all__ = ["CexRepo"]

_log = get_logger(__name__)
_OI: Final = RowCodec(OiPoint, CexOiRow)
_RATIOS: Final = RowCodec(RatioPoint, CexRatioRow)
_TAKER: Final = RowCodec(TakerPoint, CexTakerRow)
_ORDERS: Final = RowCodec(LiqOrder, CexLiqOrderRow)
_TIERS: Final = RowCodec(MmrTier, CexMmrTierRow)
_BIG: Final = RowCodec(BigTradeCell, CexBigTradeRow)

# `CHAIN_RETENTION_DAYS` 管的表与时间列；档位表只留最新一份，不按时间删。
_PRUNABLE: Final = (
    (_OI.table, "ts_ms"),
    (_RATIOS.table, "ts_ms"),
    (_TAKER.table, "ts_ms"),
    (_ORDERS.table, "ts_ms"),
    (_BIG.table, "open_ms"),
)


class CexRepo:
    """CEX 估算层的六张表。方法语义见 `chain.ports_store.CexStore`。"""

    _db: Db

    def _write_series[T: Any](self, op: str, codec: RowCodec[T], items: Sequence[T]) -> int:
        rows = codec.rows(items)
        return self._db.write(op, lambda conn: upsert(conn, codec.table, rows)) if rows else 0

    # ------------------------------------------------------------ OI 与统计
    def upsert_oi(self, points: Sequence[OiPoint]) -> int:
        return self._write_series("upsert_oi", _OI, points)

    def oi_points(
        self, venue: CexVenue, symbol: str, res: DataRes, start_ms: int, end_ms: int
    ) -> tuple[OiPoint, ...]:
        c = _OI.table.c
        series = (c.venue == venue, c.symbol == symbol, c.res == res)
        stmt = _OI.select(*series, c.ts_ms >= start_ms, c.ts_ms < end_ms).order_by(c.ts_ms)
        return self._db.read("oi_points", lambda conn: _OI.load(conn, stmt))

    def upsert_ratios(self, points: Sequence[RatioPoint]) -> int:
        return self._write_series("upsert_ratios", _RATIOS, points)

    def ratio_points(
        self,
        venue: CexVenue,
        symbol: str,
        kind: RatioKind,
        period: DataRes,
        start_ms: int,
        end_ms: int,
    ) -> tuple[RatioPoint, ...]:
        c = _RATIOS.table.c
        series = (c.venue == venue, c.symbol == symbol, c.kind == kind, c.period == period)
        stmt = _RATIOS.select(*series, c.ts_ms >= start_ms, c.ts_ms < end_ms).order_by(c.ts_ms)
        return self._db.read("ratio_points", lambda conn: _RATIOS.load(conn, stmt))

    def upsert_taker(self, points: Sequence[TakerPoint]) -> int:
        return self._write_series("upsert_taker", _TAKER, points)

    def taker_points(
        self, venue: CexVenue, symbol: str, res: DataRes, start_ms: int, end_ms: int
    ) -> tuple[TakerPoint, ...]:
        c = _TAKER.table.c
        series = (c.venue == venue, c.symbol == symbol, c.res == res)
        stmt = _TAKER.select(*series, c.ts_ms >= start_ms, c.ts_ms < end_ms).order_by(c.ts_ms)
        return self._db.read("taker_points", lambda conn: _TAKER.load(conn, stmt))

    # ------------------------------------------------------------ 强平单与档位
    def insert_liq_orders(self, orders: Sequence[LiqOrder]) -> int:
        rows = _ORDERS.rows(orders)
        if not rows:
            return 0
        return self._db.write(
            "insert_liq_orders", lambda conn: insert_new(conn, _ORDERS.table, rows)
        )

    def liq_orders(self, symbol: str, start_ms: int, end_ms: int) -> tuple[LiqOrder, ...]:
        c = _ORDERS.table.c
        stmt = _ORDERS.select(c.symbol == symbol, c.ts_ms >= start_ms, c.ts_ms < end_ms).order_by(
            c.ts_ms, c.venue, c.side, c.price, c.size_base
        )
        return self._db.read("liq_orders", lambda conn: _ORDERS.load(conn, stmt))

    def replace_mmr_tiers(self, venue: CexVenue, symbol: str, tiers: Sequence[MmrTier]) -> int:
        if not tiers or any((t.venue, t.symbol) != (venue, symbol) for t in tiers):
            raise ValueError("档位表不能为空，也不能混入别的场所或标的")
        rows, table = _TIERS.rows(tiers), _TIERS.table

        def run(conn: Connection) -> int:
            conn.execute(delete(table).where(table.c.venue == venue, table.c.symbol == symbol))
            return upsert(conn, table, rows)

        written = self._db.write("replace_mmr_tiers", run)
        _log.info("mmr_tiers_replaced", venue=venue, symbol=symbol, tiers=written)
        return written

    def mmr_tiers(self, symbol: str) -> tuple[MmrTier, ...]:
        c = _TIERS.table.c
        stmt = _TIERS.select(c.symbol == symbol).order_by(c.venue, c.tier)
        return self._db.read("mmr_tiers", lambda conn: _TIERS.load(conn, stmt))

    # ------------------------------------------------------------ 大额成交
    def upsert_big_trades(self, cells: Sequence[BigTradeCell]) -> int:
        return self._write_series("upsert_big_trades", _BIG, cells)

    def big_trades(self, symbol: str, start_ms: int, end_ms: int) -> tuple[BigTradeCell, ...]:
        c = _BIG.table.c
        stmt = _BIG.select(c.symbol == symbol, c.open_ms >= start_ms, c.open_ms < end_ms).order_by(
            c.open_ms, c.venue, c.price_bin, c.tier
        )
        return self._db.read("big_trades", lambda conn: _BIG.load(conn, stmt))

    def first_big_trade_ms(self, symbol: str) -> int | None:
        # 按主键顺序取第一行即可，不用 MIN()：后者要扫完整张表
        c = _BIG.table.c
        stmt = select(c.open_ms).where(c.symbol == symbol).order_by(c.open_ms).limit(1)
        return self._db.read("first_big_trade_ms", lambda conn: conn.scalars(stmt).first())

    # ------------------------------------------------------------ 清理
    def prune_cex(self, cutoff_ms: int) -> int:
        def run(conn: Connection) -> dict[str, int]:
            return {
                table.name: int(
                    conn.execute(delete(table).where(table.c[column] < cutoff_ms)).rowcount
                )
                for table, column in _PRUNABLE
            }

        deleted = self._db.write("prune_cex", run)
        _log.info("chain_cex_pruned", cutoff_ms=cutoff_ms, deleted=deleted)
        return sum(deleted.values())
