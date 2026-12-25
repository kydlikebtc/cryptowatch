"""`P4Store` 里与点序列、键值有关的方法。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final

from sqlalchemy import Connection, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from common.logging import get_logger
from market.p4.models import KvRow, MetricPointRow, p4_table
from market.storage.db import Db, upsert
from quant.factors.metrics import metric_spec
from quant.series import Point

__all__ = ["RESERVED_KV_KEYS", "SCHEMA_VERSION_KEY", "MetricsRepo"]

_log = get_logger(__name__)
_M: Final = p4_table(MetricPointRow)
_K: Final = p4_table(KvRow)
SCHEMA_VERSION_KEY: Final = "schema_version"
RESERVED_KV_KEYS: Final = frozenset({SCHEMA_VERSION_KEY})


def _check(metric: str, points: Sequence[Point]) -> None:
    """序列必须登记过，且数值序列只带 `value`、类别序列只带 `text`。"""
    kind = metric_spec(metric).kind
    for point in points:
        if (point.value if kind == "number" else point.text) is None:
            raise ValueError(f"{metric} 是 {kind} 序列，点里没有对应的取值: ts_ms={point.ts_ms}")


class MetricsRepo:
    """点序列与键值。"""

    _db: Db
    symbol: str

    def insert_points(self, points: Mapping[str, Sequence[Point]]) -> int:
        """写入若干条序列的点（一个事务），返回**新写入**的点数。

        同一 `(metric, ts_ms)` 已有点时保留原来的：事后修订的值不许顶替当时看到的值，否则历史格
        重算会用上当时还不存在的数据。

        Raises:
            KeyError: 序列名没有登记在 `quant.factors.metrics.METRICS`。
            ValueError: 点的取值类型与序列不符。
        """
        for metric, items in points.items():
            _check(metric, items)
        rows = [
            {"metric": metric, "symbol": self.symbol, "ts_ms": p.ts_ms, "avail_ms": p.avail_ms,
             "value": p.value, "text": p.text}
            for metric, items in points.items()
            for p in items
        ]  # fmt: skip
        if not rows:
            return 0
        stmt = sqlite_insert(_M).on_conflict_do_nothing()

        def run(conn: Connection) -> int:
            return sum(int(conn.execute(stmt, row).rowcount) for row in rows)

        inserted = self._db.write("p4_insert_points", run)
        _log.debug("p4_points_stored", offered=len(rows), inserted=inserted,
                   metrics=sorted(points))  # fmt: skip
        return inserted

    def points(self, metric: str, start_ms: int, end_ms: int) -> tuple[Point, ...]:
        """`avail_ms ∈ (start_ms, end_ms]` 的点，按 `(avail_ms, ts_ms)` 升序（与读取协议一致）。"""
        stmt = (
            select(_M.c.ts_ms, _M.c.avail_ms, _M.c.value, _M.c.text)
            .where(
                _M.c.metric == metric, _M.c.symbol == self.symbol,
                _M.c.avail_ms > start_ms, _M.c.avail_ms <= end_ms,
            )
            .order_by(_M.c.avail_ms, _M.c.ts_ms)
        )  # fmt: skip
        rows = self._db.read("p4_points", lambda conn: list(conn.execute(stmt)))
        return tuple(Point(r.ts_ms, r.avail_ms, r.value, r.text) for r in rows)

    def latest_ts(self, metric: str) -> int | None:
        """该序列最新一个点的 `ts_ms`；还没有点为 None。"""
        stmt = select(func.max(_M.c.ts_ms)).where(_M.c.metric == metric, _M.c.symbol == self.symbol)
        found = self._db.read("p4_latest_ts", lambda conn: conn.execute(stmt).scalar_one())
        return None if found is None else int(found)

    def first_ts(self, metric: str) -> int | None:
        """该序列最早一个点的 `ts_ms`；还没有点为 None。"""
        stmt = select(func.min(_M.c.ts_ms)).where(_M.c.metric == metric, _M.c.symbol == self.symbol)
        found = self._db.read("p4_first_ts", lambda conn: conn.execute(stmt).scalar_one())
        return None if found is None else int(found)

    def kv_get(self, key: str) -> str | None:
        """取一个键的值；没有为 None。"""
        stmt = select(_K.c.value).where(_K.c.key == key)
        value = self._db.read("p4_kv_get", lambda conn: conn.execute(stmt).scalar_one_or_none())
        return None if value is None else str(value)

    def kv_set(self, key: str, value: str, now_ms: int) -> None:
        """写一个键（覆盖）。键名用 `<任务名>.<用途>`，免得互相覆盖。

        Raises:
            ValueError: 保留键（`schema_version`）。
        """
        if key in RESERVED_KV_KEYS:
            raise ValueError(f"保留键不许改写: {key}")
        row = {"key": key, "value": value, "updated_ms": now_ms}
        self._db.write("p4_kv_set", lambda conn: upsert(conn, _K, [row]))
