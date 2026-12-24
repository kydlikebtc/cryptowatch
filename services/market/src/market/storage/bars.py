"""1m 条、成交流桶、高周期 K 线的读写。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from sqlalchemy import ColumnElement, Connection, and_, case, func, or_, select

from market.domain import (
    Bar1m,
    BarHtf,
    ClosePoint,
    FlowHour,
    HtfInterval,
    MarketKind,
    TradeBucket,
    Venue,
)
from market.storage.codec import plain_rows
from market.storage.db import Db, upsert
from market.storage.models import Bar1mRow, BarHtfRow, TradeBucketRow, table_of

__all__ = ["BarsRepo"]

_HOUR_MS: Final = 3_600_000
_B: Final = table_of(Bar1mRow)
_T: Final = table_of(TradeBucketRow)
_H: Final = table_of(BarHtfRow)

# 同分钟、complete 的成交流桶。一笔成交都没有、而交易所自己的 K 线有量的除外：那是主机休眠之类的
# 空档被误报成了「完整的 0」，当成没有数据，不当成买卖各 0。
_BUCKET_JOIN: Final = _B.outerjoin(
    _T,
    and_(
        _T.c.venue == _B.c.venue,
        _T.c.market == _B.c.market,
        _T.c.symbol == _B.c.symbol,
        _T.c.open_ms == _B.c.open_ms,
        _T.c.complete.is_(True),
        or_(_T.c.trades > 0, _B.c.vol_base == 0),
    ),
)
# 条自带买卖量就用自带的，否则用桶的（两列同取一个来源）
_BUY: Final = func.coalesce(_B.c.buy_base, _T.c.buy_base)
_SELL: Final = case((_B.c.buy_base.is_not(None), _B.c.sell_base), else_=_T.c.sell_base)


def _series(
    venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
) -> ColumnElement[bool]:
    return and_(
        _B.c.venue == venue,
        _B.c.market == market,
        _B.c.symbol == symbol,
        _B.c.open_ms >= start_ms,
        _B.c.open_ms < end_ms,
    )


class BarsRepo:
    """`Store` 里与 K 线有关的方法。"""

    _db: Db

    def upsert_bars_1m(self, bars: Sequence[Bar1m]) -> int:
        rows = plain_rows(bars)
        return self._db.write("upsert_bars_1m", lambda conn: upsert(conn, _B, rows))

    def upsert_trade_buckets(self, buckets: Sequence[TradeBucket]) -> int:
        rows = plain_rows(buckets)
        return self._db.write("upsert_trade_buckets", lambda conn: upsert(conn, _T, rows))

    def bars_1m(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[Bar1m, ...]:
        stmt = (
            select(
                _B.c.open_ms, _B.c.open, _B.c.high, _B.c.low, _B.c.close, _B.c.vol_base, _BUY, _SELL
            )
            .select_from(_BUCKET_JOIN)
            .where(_series(venue, market, symbol, start_ms, end_ms))
            .order_by(_B.c.open_ms)
        )

        def run(conn: Connection) -> tuple[Bar1m, ...]:
            return tuple(
                Bar1m(venue, market, symbol, open_ms, o, h, low, c, vol, buy, sell)
                for open_ms, o, h, low, c, vol, buy, sell in conn.execute(stmt)
            )

        return self._db.read("bars_1m", run)

    def bar_1m_bounds(
        self, venue: Venue, market: MarketKind, symbol: str
    ) -> tuple[int, int] | None:
        stmt = select(func.min(_B.c.open_ms), func.max(_B.c.open_ms)).where(
            _B.c.venue == venue, _B.c.market == market, _B.c.symbol == symbol
        )
        first, last = self._db.read("bar_1m_bounds", lambda conn: conn.execute(stmt).one())
        return None if first is None else (int(first), int(last))

    def count_bars_1m(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> int:
        stmt = select(func.count()).select_from(_B).where(
            _series(venue, market, symbol, start_ms, end_ms)
        )  # fmt: skip
        return int(self._db.read("count_bars_1m", lambda conn: conn.execute(stmt).scalar_one()))

    def flow_gap_minutes(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[int, ...]:
        """见 `market.ports_p6.TradeFillStore`。"""
        stmt = (
            select(_B.c.open_ms)
            .select_from(_BUCKET_JOIN)
            .where(_series(venue, market, symbol, start_ms, end_ms), _BUY.is_(None))
            .order_by(_B.c.open_ms)
        )
        return self._db.read(
            "flow_gap_minutes", lambda conn: tuple(int(ms) for ms in conn.execute(stmt).scalars())
        )

    def closes_sampled(
        self,
        venue: Venue,
        market: MarketKind,
        symbol: str,
        start_ms: int,
        end_ms: int,
        step_ms: int,
    ) -> tuple[ClosePoint, ...]:
        if step_ms <= 0:
            raise ValueError(f"step_ms 必须为正: {step_ms}")
        stmt = (
            select(_B.c.open_ms, _B.c.close)
            .where(_series(venue, market, symbol, start_ms, end_ms), _B.c.open_ms % step_ms == 0)
            .order_by(_B.c.open_ms)
        )

        def run(conn: Connection) -> tuple[ClosePoint, ...]:
            return tuple(ClosePoint(ts_ms, close) for ts_ms, close in conn.execute(stmt))

        return self._db.read("closes_sampled", run)

    def flow_hours(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[FlowHour, ...]:
        hour = (_B.c.open_ms - _B.c.open_ms % _HOUR_MS).label("hour_ms")
        stmt = (
            select(hour, func.sum(_BUY), func.sum(_SELL), func.count())
            .select_from(_BUCKET_JOIN)
            .where(_series(venue, market, symbol, start_ms, end_ms), _BUY.is_not(None))
            .group_by(hour)
            .order_by(hour)
        )

        def run(conn: Connection) -> tuple[FlowHour, ...]:
            return tuple(
                FlowHour(int(open_ms), float(buy), float(sell), int(minutes))
                for open_ms, buy, sell, minutes in conn.execute(stmt)
            )

        return self._db.read("flow_hours", run)

    def upsert_bars_htf(self, bars: Sequence[BarHtf]) -> int:
        rows = plain_rows(bars)
        return self._db.write("upsert_bars_htf", lambda conn: upsert(conn, _H, rows))

    def bars_htf(
        self, venue: Venue, market: MarketKind, symbol: str, interval: HtfInterval, limit: int
    ) -> tuple[BarHtf, ...]:
        if limit <= 0:
            return ()
        stmt = (
            select(_H.c.open_ms, _H.c.open, _H.c.high, _H.c.low, _H.c.close, _H.c.vol_base)
            .where(
                _H.c.venue == venue,
                _H.c.market == market,
                _H.c.symbol == symbol,
                _H.c.interval == interval,
            )
            .order_by(_H.c.open_ms.desc())
            .limit(limit)
        )

        def run(conn: Connection) -> tuple[BarHtf, ...]:
            rows: list[Any] = list(conn.execute(stmt))
            return tuple(
                BarHtf(venue, market, symbol, interval, open_ms, o, h, low, c, vol)
                for open_ms, o, h, low, c, vol in reversed(rows)
            )

        return self._db.read("bars_htf", run)
