"""P6 新增的读写：官方小时主动买卖量、成交回补、残缺桶改标。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, replace
from typing import Final, cast

from sqlalchemy import (
    ColumnElement,
    Connection,
    Select,
    and_,
    bindparam,
    case,
    exists,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from common.logging import get_logger
from market.domain import MarketKind, TradeBucket, Venue
from market.domain_p6 import FillStatus, ShortBucket, TakerHour, TradeFillBatch
from market.storage.db import Db, upsert
from market.storage.models import Bar1mRow, TradeBucketRow, table_of
from market.storage.models_p6 import TakerHourRow, TradeFillRow

__all__ = ["P6Repo"]

_log = get_logger(__name__)
_HOURS: Final = table_of(TakerHourRow)
_FILLS: Final = table_of(TradeFillRow)
_BUCKETS: Final = table_of(TradeBucketRow)
_BARS: Final = table_of(Bar1mRow)
_MINUTE_KEY: Final = ("venue", "market", "symbol", "open_ms")
_MINUTE_MS: Final = 60_000

# 所在的回补批次里每一分钟都是逐笔补回来的：编号连续、一笔不少，比 K 线少是那根 K 线自己偏大。
# 改标了再补也还是这个数，只会每隔几小时白补一遍，中间那几小时还一直标着不完整。批次里夹着实时流
# 写的桶时分不清是哪一个，照常核对；现在一批只收首尾相接的缺口，正常不会夹着。
_REFILLED: Final = exists().where(
    *(_FILLS.c[name] == _BUCKETS.c[name] for name in ("venue", "market", "symbol")),
    _FILLS.c.status == "done",
    _FILLS.c.start_ms <= _BUCKETS.c.open_ms,
    _FILLS.c.end_ms > _BUCKETS.c.open_ms,
    _FILLS.c.written * _MINUTE_MS >= _FILLS.c.end_ms - _FILLS.c.start_ms,
)


def _insert_missing(conn: Connection, bucket: TradeBucket) -> int:
    """写入一个补好的桶，返回写了几行（0 或 1）。

    库里已有完整桶就什么都不做。判断放在这条语句自己的条件里，实时成交流恰好同时写进来也不会被
    盖掉。唯一的例外是一笔成交都没有的「完整」桶：那是空档被误报（见 `market.storage.bars`），
    里面没有任何数据可丢；真的没有成交时补出来的也是 0，覆盖了也一样。
    """
    stmt = sqlite_insert(_BUCKETS).values(asdict(bucket))
    keys = {column.name for column in _BUCKETS.primary_key}
    stmt = stmt.on_conflict_do_update(
        index_elements=sorted(keys),
        set_={c.name: stmt.excluded[c.name] for c in _BUCKETS.columns if c.name not in keys},
        where=or_(_BUCKETS.c.complete.is_(False), _BUCKETS.c.trades == 0),
    )
    return int(conn.execute(stmt).rowcount)


def _short_buckets(
    span: ColumnElement[bool], min_share: float, min_base: float
) -> Select[int, float]:
    """`span` 里标着完整、但比同分钟 1m K 线少得超过门槛的桶：（开盘时刻, 少多少），升序。"""
    short = (_BARS.c.vol_base - (_BUCKETS.c.buy_base + _BUCKETS.c.sell_base)).label("short")
    same_minute = and_(*(_BARS.c[name] == _BUCKETS.c[name] for name in _MINUTE_KEY))
    return (
        select(_BUCKETS.c.open_ms, short)
        .select_from(_BUCKETS.join(_BARS, same_minute))
        .where(
            span,
            _BUCKETS.c.complete.is_(True),
            _BUCKETS.c.trades > 0,
            _BARS.c.buy_base.is_(None),
            # 用 CASE 固定先后：几乎每一行都止于第一个条件，不必逐行去查批次
            case(
                (short <= func.max(min_share * _BARS.c.vol_base, min_base), False), else_=~_REFILLED
            ),
        )
        .order_by(_BUCKETS.c.open_ms)
    )


class P6Repo:
    """`market.ports_p6` 里几个存储协议的实现（缺口查询在 `BarsRepo`）。"""

    _db: Db

    # ------------------------------------------------------------ 小时主动买卖量
    def upsert_taker_hours(self, hours: Sequence[TakerHour]) -> int:
        rows = [asdict(hour) for hour in hours]
        return self._db.write("upsert_taker_hours", lambda conn: upsert(conn, _HOURS, rows))

    def taker_hours(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[TakerHour, ...]:
        stmt = (
            select(_HOURS.c.open_ms, _HOURS.c.buy_base, _HOURS.c.sell_base)
            .where(
                _HOURS.c.venue == venue,
                _HOURS.c.market == market,
                _HOURS.c.symbol == symbol,
                _HOURS.c.open_ms >= start_ms,
                _HOURS.c.open_ms < end_ms,
            )
            .order_by(_HOURS.c.open_ms)
        )

        def run(conn: Connection) -> tuple[TakerHour, ...]:
            return tuple(
                TakerHour(venue, market, symbol, int(open_ms), float(buy), float(sell))
                for open_ms, buy, sell in conn.execute(stmt)
            )

        return self._db.read("taker_hours", run)

    # ------------------------------------------------------------ 成交回补
    def fill_batches(
        self, venue: Venue, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[TradeFillBatch, ...]:
        stmt = (
            select(_FILLS)
            .where(
                _FILLS.c.venue == venue,
                _FILLS.c.market == market,
                _FILLS.c.symbol == symbol,
                _FILLS.c.start_ms < end_ms,
                _FILLS.c.end_ms > start_ms,
            )
            .order_by(_FILLS.c.start_ms)
        )

        def run(conn: Connection) -> tuple[TradeFillBatch, ...]:
            return tuple(
                TradeFillBatch(**{**row, "status": cast("FillStatus", row["status"])})
                for row in conn.execute(stmt).mappings()
            )

        return self._db.read("fill_batches", run)

    def commit_trade_fill(self, batch: TradeFillBatch, buckets: Sequence[TradeBucket]) -> int:
        def run(conn: Connection) -> int:
            written = sum(_insert_missing(conn, bucket) for bucket in buckets)
            upsert(conn, _FILLS, [asdict(replace(batch, written=written))])
            return written

        written = self._db.write("commit_trade_fill", run)
        if written < len(buckets):
            _log.info("trade_fill_kept_existing", offered=len(buckets), written=written)
        return written

    # ------------------------------------------------------------ 残缺桶
    def distrust_short_buckets(
        self,
        venue: Venue,
        market: MarketKind,
        symbol: str,
        start_ms: int,
        end_ms: int,
        *,
        min_share: float,
        min_base: float,
    ) -> tuple[ShortBucket, ...]:
        """见 `market.ports_p6.BucketAuditStore`。"""
        series = and_(
            _BUCKETS.c.venue == venue, _BUCKETS.c.market == market, _BUCKETS.c.symbol == symbol
        )
        span = and_(series, _BUCKETS.c.open_ms >= start_ms, _BUCKETS.c.open_ms < end_ms)
        stmt = _short_buckets(span, min_share, min_base)

        def find(conn: Connection) -> tuple[ShortBucket, ...]:
            return tuple(ShortBucket(int(ms), float(base)) for ms, base in conn.execute(stmt))

        def mark(conn: Connection) -> tuple[ShortBucket, ...]:
            found = find(conn)
            if found:
                conn.execute(
                    update(_BUCKETS)
                    .where(series, _BUCKETS.c.open_ms == bindparam("minute"))
                    .values(complete=False),
                    [{"minute": item.open_ms} for item in found],
                )
            return found

        # 平时一个都没有：先只读看一眼，不为空才占写锁（在写事务里重找一遍，以那时为准）
        if not self._db.read("short_buckets", find):
            return ()
        return self._db.write("distrust_short_buckets", mark)
