"""OI / 费率 / 价格快照、订单簿、期权链、DVOL、稳定币市值的读写。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from sqlalchemy import Connection, Row, Table, delete, select

from market.domain import (
    BookSnap,
    DvolPoint,
    FundingSnap,
    MarketKind,
    OiSnap,
    OptionChain,
    PriceSnap,
    StablecoinCap,
    Venue,
)
from market.storage.codec import (
    book_from_row,
    book_to_row,
    chain_from_row,
    chain_to_row,
    plain_rows,
)
from market.storage.db import Db, upsert
from market.storage.models import (
    BookRow,
    DvolRow,
    FundingSnapRow,
    OiSnapRow,
    OptionChainRow,
    PriceSnapRow,
    StablecoinCapRow,
    table_of,
)

__all__ = ["SnapsRepo"]

_OI: Final = table_of(OiSnapRow)
_FUNDING: Final = table_of(FundingSnapRow)
_PRICE: Final = table_of(PriceSnapRow)
_BOOK: Final = table_of(BookRow)
_CHAIN: Final = table_of(OptionChainRow)
_DVOL: Final = table_of(DvolRow)
_CAPS: Final = table_of(StablecoinCapRow)


class SnapsRepo:
    """`Store` 里与快照有关的方法。"""

    _db: Db
    _book_keep: int

    def _window(
        self, op: str, table: Table, venue: Venue, symbol: str, start_ms: int, end_ms: int
    ) -> list[Row[tuple[object, ...]]]:
        stmt = (
            select(table)
            .where(
                table.c.venue == venue,
                table.c.symbol == symbol,
                table.c.ts_ms >= start_ms,
                table.c.ts_ms < end_ms,
            )
            .order_by(table.c.ts_ms)
        )
        return self._db.read(op, lambda conn: list(conn.execute(stmt)))

    # ------------------------------------------------------------ OI / 费率 / 价格
    def insert_oi(self, snaps: Sequence[OiSnap]) -> int:
        rows = plain_rows(snaps)
        return self._db.write("insert_oi", lambda conn: upsert(conn, _OI, rows))

    def oi_snaps(self, venue: Venue, symbol: str, start_ms: int, end_ms: int) -> tuple[OiSnap, ...]:
        rows = self._window("oi_snaps", _OI, venue, symbol, start_ms, end_ms)
        return tuple(OiSnap(venue, symbol, r.ts_ms, r.oi_base, r.oi_usd) for r in rows)

    def insert_funding(self, snaps: Sequence[FundingSnap]) -> int:
        rows = plain_rows(snaps)
        return self._db.write("insert_funding", lambda conn: upsert(conn, _FUNDING, rows))

    def funding_snaps(
        self, venue: Venue, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[FundingSnap, ...]:
        rows = self._window("funding_snaps", _FUNDING, venue, symbol, start_ms, end_ms)
        return tuple(
            FundingSnap(venue, symbol, r.ts_ms, r.rate_pct, r.interval_h, r.next_funding_ms)
            for r in rows
        )

    def insert_prices(self, snaps: Sequence[PriceSnap]) -> int:
        rows = plain_rows(snaps)
        return self._db.write("insert_prices", lambda conn: upsert(conn, _PRICE, rows))

    def price_snaps(
        self, venue: Venue, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[PriceSnap, ...]:
        rows = self._window("price_snaps", _PRICE, venue, symbol, start_ms, end_ms)
        return tuple(
            PriceSnap(
                venue, symbol, r.ts_ms, r.mark_price, r.index_price, r.last_price, r.spot_price
            )
            for r in rows
        )

    # ------------------------------------------------------------ 订单簿
    def insert_book(self, snap: BookSnap) -> None:
        """写入一份订单簿，并把该序列裁剪到最近 `book_keep` 份（挂单墙只比较相邻两轮）。"""
        series = (
            _BOOK.c.venue == snap.venue,
            _BOOK.c.market == snap.market,
            _BOOK.c.symbol == snap.symbol,
        )
        oldest_kept = (
            select(_BOOK.c.ts_ms)
            .where(*series)
            .order_by(_BOOK.c.ts_ms.desc())
            .limit(1)
            .offset(self._book_keep - 1)
        )

        def run(conn: Connection) -> None:
            upsert(conn, _BOOK, [book_to_row(snap)])
            cutoff = conn.execute(oldest_kept).scalar_one_or_none()
            if cutoff is not None:
                conn.execute(delete(_BOOK).where(*series, _BOOK.c.ts_ms < cutoff))

        self._db.write("insert_book", run)

    def latest_books(
        self, venue: Venue, market: MarketKind, symbol: str, limit: int
    ) -> tuple[BookSnap, ...]:
        if limit <= 0:
            return ()
        stmt = (
            select(_BOOK)
            .where(_BOOK.c.venue == venue, _BOOK.c.market == market, _BOOK.c.symbol == symbol)
            .order_by(_BOOK.c.ts_ms.desc())
            .limit(limit)
        )
        rows = self._db.read("latest_books", lambda conn: list(conn.execute(stmt)))
        return tuple(book_from_row(row) for row in rows)

    # ------------------------------------------------------------ 期权与宏观
    def save_option_chain(self, chain: OptionChain) -> None:
        """只保留每个（场所，标的）最近一次快照：较旧的快照不会覆盖较新的。"""
        current = select(_CHAIN.c.ts_ms).where(
            _CHAIN.c.venue == chain.venue, _CHAIN.c.symbol == chain.symbol
        )

        def run(conn: Connection) -> None:
            stored = conn.execute(current).scalar_one_or_none()
            if stored is None or stored <= chain.ts_ms:
                upsert(conn, _CHAIN, [chain_to_row(chain)])

        self._db.write("save_option_chain", run)

    def latest_option_chain(self, symbol: str) -> OptionChain | None:
        stmt = (
            select(_CHAIN).where(_CHAIN.c.symbol == symbol).order_by(_CHAIN.c.ts_ms.desc()).limit(1)
        )
        row = self._db.read("latest_option_chain", lambda conn: conn.execute(stmt).first())
        return None if row is None else chain_from_row(row)

    def insert_dvol(self, point: DvolPoint) -> None:
        row = {"symbol": point.symbol, "ts_ms": point.ts_ms, "value": point.value}
        self._db.write("insert_dvol", lambda conn: upsert(conn, _DVOL, [row]))

    def latest_dvol(self, symbol: str) -> DvolPoint | None:
        stmt = select(_DVOL).where(_DVOL.c.symbol == symbol).order_by(_DVOL.c.ts_ms.desc()).limit(1)
        row = self._db.read("latest_dvol", lambda conn: conn.execute(stmt).first())
        return None if row is None else DvolPoint(row.symbol, row.ts_ms, row.value)

    def upsert_stablecoin_caps(self, caps: Sequence[StablecoinCap]) -> int:
        rows = plain_rows(caps)
        return self._db.write("upsert_stablecoin_caps", lambda conn: upsert(conn, _CAPS, rows))

    def stablecoin_caps(self, start_ms: int, end_ms: int) -> tuple[StablecoinCap, ...]:
        stmt = (
            select(_CAPS.c.ts_ms, _CAPS.c.total_usd)
            .where(_CAPS.c.ts_ms >= start_ms, _CAPS.c.ts_ms < end_ms)
            .order_by(_CAPS.c.ts_ms)
        )

        def run(conn: Connection) -> tuple[StablecoinCap, ...]:
            return tuple(StablecoinCap(ts_ms, total) for ts_ms, total in conn.execute(stmt))

        return self._db.read("stablecoin_caps", run)
