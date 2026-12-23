"""覆盖情况的计算：每条序列的行数、首末时刻与缺口。

「应有多少格」按序列自己的取数间隔算；费率的结算间隔会变，由相邻结算时刻推断。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Any, Final

from sqlalchemy import ColumnElement, Connection, Engine, Table, and_, func, select

from quant.factors.metrics import metric_spec
from quant.series import DAY_MS, HOUR_MS, TF_MS, Tf
from research._settle import settlement_intervals_h
from research.storage._db import Db, table_of
from research.storage.models import BarRow, PointRow

__all__ = ["FUNDING_METRIC", "Gap", "coverage_rows", "expected_step_ms", "gaps_of"]

_B: Final = table_of(BarRow)
_P: Final = table_of(PointRow)
FUNDING_METRIC: Final = "funding_8h_pct"
_POINT_STEPS: Final[Mapping[str, int]] = {
    "oi_base": HOUR_MS,
    "ls.acct": HOUR_MS,
    "dvol": HOUR_MS,
    "qqq_px": HOUR_MS,
    "basis_pct": TF_MS["15m"],
    "stable_cap_usd": DAY_MS,
    "onchain.nrpl_usd": DAY_MS,
    "onchain.cdd": DAY_MS,
}
"""长历史点序列的取数间隔。没列的（如 `p2.*`：无箱体时本来就不写）说不清应有多少格。"""
_BARS: Final = "bars"
_FALLBACK_INTERVAL_H: Final = 8


@dataclass(frozen=True, slots=True)
class Gap:
    """一段缺口 `[from_ms, to_ms)`：第一个缺的格、缺口之后第一个有数据的格、缺的格数。"""

    from_ms: int
    to_ms: int
    missing: int


CoverageFields = tuple[str, int, int, int, int | None, int | None]
"""一条序列的统计，依次对应 `SeriesCoverage` 的字段。"""


@dataclass(frozen=True, slots=True)
class _Slice:
    """一条序列在表里的位置：哪张表、哪一列是时刻、筛选条件。"""

    table: Table
    ts: ColumnElement[int]
    where: ColumnElement[bool]


def _is_funding(key: str) -> bool:
    return key.startswith(f"points:{FUNDING_METRIC}:")


def expected_step_ms(key: str) -> int | None:
    """这条序列相邻两行应隔多久；费率（间隔会变）与说不清的为 None。"""
    kind, _, rest = key.partition(":")
    if kind == _BARS:
        tf: Tf = "15m" if rest.endswith(":15m") else "1h"
        return TF_MS[tf]
    return _POINT_STEPS.get(metric_spec(rest).name)


def _slice(symbol: str, key: str) -> _Slice:
    kind, _, rest = key.partition(":")
    if kind == _BARS:
        venue, market, tf = rest.split(":")
        where = and_(
            _B.c.venue == venue, _B.c.market == market, _B.c.symbol == symbol, _B.c.tf == tf
        )
        return _Slice(_B, _B.c.open_ms, where)
    return _Slice(_P, _P.c.ts_ms, and_(_P.c.metric == rest, _P.c.symbol == symbol))


def _fixed_gaps(conn: Connection, part: _Slice, step_ms: int) -> tuple[Gap, ...]:
    """相邻两行隔得比 `step_ms` 远的地方；用窗口函数在库里找，不把整条序列读出来。"""
    previous = func.lag(part.ts).over(order_by=part.ts).label("prev_ms")
    inner = select(previous, part.ts.label("ts_ms")).where(part.where).subquery()
    stmt = (
        select(inner.c.prev_ms, inner.c.ts_ms)
        .where(inner.c.ts_ms - inner.c.prev_ms > step_ms)
        .order_by(inner.c.ts_ms)
    )
    pairs = [(int(prev), int(ts)) for prev, ts in conn.execute(stmt)]
    return tuple(gap for gap in (_gap(prev, ts, step_ms) for prev, ts in pairs) if gap)


def _gap(prev_ms: int, ts_ms: int, step_ms: int) -> Gap | None:
    missing = round((ts_ms - prev_ms) / step_ms) - 1
    return Gap(prev_ms + step_ms, ts_ms, missing) if missing > 0 else None


def _funding_gaps(ts_ms: Sequence[int]) -> tuple[Gap, ...]:
    """结算缺口：每次结算与前一次的间隔，超过当时的结算间隔才算缺。"""
    found: list[Gap] = []
    step_h = _FALLBACK_INTERVAL_H
    intervals = settlement_intervals_h(ts_ms)
    for (before, after), interval_h in zip(pairwise(ts_ms), intervals[1:], strict=True):
        step_h = interval_h if interval_h is not None else step_h
        gap = _gap(before, after, step_h * HOUR_MS)
        if gap is not None:
            found.append(gap)
    return tuple(found)


def _gaps(conn: Connection, symbol: str, key: str) -> tuple[Gap, ...] | None:
    part = _slice(symbol, key)
    if _is_funding(key):
        stmt = select(part.ts).where(part.where).order_by(part.ts)
        return _funding_gaps([int(ts) for ts in conn.execute(stmt).scalars()])
    step_ms = expected_step_ms(key)
    return None if step_ms is None else _fixed_gaps(conn, part, step_ms)


def gaps_of(engine: Engine, symbol: str, key: str) -> tuple[Gap, ...]:
    """一条序列的全部缺口，按时刻升序；没有缺口或说不清间隔时为空。

    Raises:
        StorageError: 读库失败。
    """
    return Db(engine).read("gaps", lambda conn: _gaps(conn, symbol, key)) or ()


def _totals(conn: Connection, symbol: str) -> list[tuple[str, int, int, int]]:
    """该标的每条序列的（键，行数，首，末）。"""
    bar_parts = (_B.c.venue, _B.c.market, _B.c.tf)
    bar_stmt = (
        select(*bar_parts, func.count(), func.min(_B.c.open_ms), func.max(_B.c.open_ms))
        .where(_B.c.symbol == symbol)
        .group_by(*bar_parts)
    )
    point_stmt = (
        select(_P.c.metric, func.count(), func.min(_P.c.ts_ms), func.max(_P.c.ts_ms))
        .where(_P.c.symbol == symbol)
        .group_by(_P.c.metric)
    )
    bars: list[Any] = list(conn.execute(bar_stmt))
    points: list[Any] = list(conn.execute(point_stmt))
    return sorted(
        [(f"bars:{venue}:{market}:{tf}", n, lo, hi) for venue, market, tf, n, lo, hi in bars]
        + [(f"points:{metric}", n, lo, hi) for metric, n, lo, hi in points]
    )


def coverage_rows(conn: Connection, symbol: str) -> tuple[CoverageFields, ...]:
    """该标的全部序列的覆盖情况，按键升序。"""
    out: list[CoverageFields] = []
    for key, rows, first_ms, last_ms in _totals(conn, symbol):
        gaps = _gaps(conn, symbol, key)
        missing = None if gaps is None else sum(gap.missing for gap in gaps)
        largest = None if gaps is None else max((g.to_ms - g.from_ms for g in gaps), default=0)
        out.append((key, rows, first_ms, last_ms, missing, largest))
    return tuple(out)
