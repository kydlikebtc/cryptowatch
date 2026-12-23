"""K 线、标量序列与回补游标的仓储。

所有写操作按主键幂等：同一批重复写入结果不变，已有行以新值覆盖（交易所会修订历史数据）。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any, Final, Literal

from sqlalchemy import Connection, Engine, select

from quant.factors.metrics import is_registered
from quant.series import TF_MS, Bar, Point
from research.storage._coverage import coverage_rows
from research.storage._db import Db, table_of, upsert
from research.storage.models import BackfillCursorRow, BarRow, PointRow

__all__ = ["STORED_TFS", "Cursor", "SeriesCoverage", "SeriesRepo", "StoredTf"]

StoredTf = Literal["15m", "1h"]
"""`r_bars` 里实际存的周期。"""
STORED_TFS: Final[tuple[StoredTf, ...]] = ("15m", "1h")

_B: Final = table_of(BarRow)
_P: Final = table_of(PointRow)
_C: Final = table_of(BackfillCursorRow)
_FULL_COVERAGE: Final = 1.0


@dataclass(frozen=True, slots=True)
class Cursor:
    """一条序列的回补进度：`cursor_ms` 之前（含）已落库。"""

    source: str
    series: str
    cursor_ms: int
    updated_ms: int


@dataclass(frozen=True, slots=True)
class SeriesCoverage:
    """一条序列在库里的覆盖情况（`status` 命令的一行）。

    Attributes:
        key: K 线为 "bars:<venue>:<market>:<tf>"，点序列为 "points:<metric>"。
        rows: 行数。
        first_ms / last_ms: 首末的 `open_ms` / `ts_ms`；空序列为 None。
        missing: 按周期（点序列按清单里的取数间隔）应有而没有的格数；说不清间隔的为 None。
        largest_gap_ms: 最长一段缺口；没有缺口为 0，说不清间隔的为 None。
    """

    key: str
    rows: int
    first_ms: int | None
    last_ms: int | None
    missing: int | None
    largest_gap_ms: int | None


def _bar_row(venue: str, market: str, symbol: str, tf: StoredTf, bar: Bar) -> dict[str, Any]:
    if bar.close_ms - bar.open_ms != TF_MS[tf]:
        raise ValueError(f"K 线长度与周期 {tf} 不符: open_ms={bar.open_ms}")
    if bar.open_ms % TF_MS[tf]:
        raise ValueError(f"open_ms 没有按 {tf} 对齐: {bar.open_ms}")
    return {
        "venue": venue, "market": market, "symbol": symbol, "tf": tf, "open_ms": bar.open_ms,
        "open": bar.open, "high": bar.high, "low": bar.low, "close": bar.close,
        "vol_base": bar.vol_base, "buy_base": bar.buy_base, "sell_base": bar.sell_base,
    }  # fmt: skip


class SeriesRepo:
    """`r_bars` / `r_points` / `r_backfill_cursor`。"""

    def __init__(self, engine: Engine) -> None:
        self._db = Db(engine)

    def upsert_bars(
        self, venue: str, market: str, symbol: str, tf: StoredTf, bars: Sequence[Bar]
    ) -> int:
        """批量写入已收盘 K 线，返回写入行数。`coverage` 不落库（长历史视为 1.0）。

        Raises:
            StorageError: 写库失败。
            ValueError: `open_ms` 没有按 `tf` 对齐。
        """
        rows = [_bar_row(venue, market, symbol, tf, bar) for bar in bars]
        return self._db.write("upsert_bars", lambda conn: upsert(conn, _B, rows))

    def read_bars(
        self, venue: str, market: str, symbol: str, tf: StoredTf, start_ms: int, end_ms: int
    ) -> tuple[Bar, ...]:
        """`close_ms ∈ (start_ms, end_ms]` 的 K 线，按 `open_ms` 升序，`coverage` 恒为 1.0。

        Raises:
            StorageError: 读库失败。
        """
        length = TF_MS[tf]
        stmt = (
            select(
                _B.c.open_ms, _B.c.open, _B.c.high, _B.c.low, _B.c.close, _B.c.vol_base,
                _B.c.buy_base, _B.c.sell_base,
            )
            .where(
                _B.c.venue == venue,
                _B.c.market == market,
                _B.c.symbol == symbol,
                _B.c.tf == tf,
                _B.c.open_ms > start_ms - length,
                _B.c.open_ms <= end_ms - length,
            )
            .order_by(_B.c.open_ms)
        )  # fmt: skip

        def run(conn: Connection) -> tuple[Bar, ...]:
            return tuple(
                Bar(open_ms, open_ms + length, o, h, low, c, vol, buy, sell, _FULL_COVERAGE)
                for open_ms, o, h, low, c, vol, buy, sell in conn.execute(stmt)
            )

        return self._db.read("read_bars", run)

    def upsert_points(self, metric: str, symbol: str, points: Sequence[Point]) -> int:
        """批量写入点序列，返回写入行数；序列名必须在 `quant.factors.metrics` 里登记过。

        Raises:
            StorageError: 写库失败。
            ValueError: 序列名没有登记。
        """
        if not is_registered(metric):
            raise ValueError(f"序列未登记: {metric!r}")
        rows = [{"metric": metric, "symbol": symbol, **asdict(point)} for point in points]
        return self._db.write("upsert_points", lambda conn: upsert(conn, _P, rows))

    def read_points(
        self, metric: str, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[Point, ...]:
        """`avail_ms ∈ (start_ms, end_ms]` 的点，按 `(avail_ms, ts_ms)` 升序。

        Raises:
            StorageError: 读库失败。
        """
        stmt = (
            select(_P.c.ts_ms, _P.c.avail_ms, _P.c.value, _P.c.text)
            .where(
                _P.c.metric == metric,
                _P.c.symbol == symbol,
                _P.c.avail_ms > start_ms,
                _P.c.avail_ms <= end_ms,
            )
            .order_by(_P.c.avail_ms, _P.c.ts_ms)
        )

        def run(conn: Connection) -> tuple[Point, ...]:
            return tuple(Point(*row) for row in conn.execute(stmt))

        return self._db.read("read_points", run)

    def coverage(self, symbol: str) -> tuple[SeriesCoverage, ...]:
        """该标的全部序列的覆盖情况，按 `key` 升序。

        Raises:
            StorageError: 读库失败。
        """
        rows = self._db.read("coverage", lambda conn: coverage_rows(conn, symbol))
        return tuple(SeriesCoverage(*row) for row in rows)

    def cursor(self, source: str, series: str) -> Cursor | None:
        """回补进度；从未回补过为 None。"""
        stmt = select(_C).where(_C.c.source == source, _C.c.series == series)

        def run(conn: Connection) -> Cursor | None:
            row: Any = conn.execute(stmt).mappings().one_or_none()
            return None if row is None else Cursor(**row)

        return self._db.read("cursor", run)

    def save_cursor(self, cursor: Cursor) -> None:
        """写入进度。与对应的数据写入分两步：先写数据再推进游标，中断后最多重复一页。"""
        self._db.write("save_cursor", lambda conn: upsert(conn, _C, [asdict(cursor)]))
