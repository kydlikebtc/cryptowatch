"""`P4Store`：P4 各表的仓储（规格 1.4）。与行情库共用一个引擎，自己建表、自己管版本。

方法按用途放在 `store_metrics.py`（点序列、键值）、`store_panel.py`（因子、评分）、
`store_pivots.py`（疑似拐点）、`store_outcomes.py`（哨兵事后表现），这里合成一个类并负责打开。
全部方法幂等；失败抛 `market.storage.StorageError`。
方法清单由 `tests/p4/test_p4_signatures.py` 锁定。
"""

from __future__ import annotations

from sqlalchemy import Connection, select

from common.logging import get_logger
from market.p4.models import P4_SCHEMA_VERSION, KvRow, P4Base, p4_table
from market.p4.store_metrics import SCHEMA_VERSION_KEY, MetricsRepo
from market.p4.store_outcomes import Giveup, OutcomesRepo
from market.p4.store_panel import PanelRepo, ScoreRecord, ScoreRole, ScoreSource
from market.p4.store_pivots import PivotsRepo
from market.storage import StorageError
from market.storage.db import Db, upsert
from market.storage.repo import MarketRepo

__all__ = ["Giveup", "P4Store", "ScoreRecord", "ScoreRole", "ScoreSource", "open_p4_store"]

_log = get_logger(__name__)


class P4Store(MetricsRepo, PanelRepo, PivotsRepo, OutcomesRepo):
    """P4 的仓储，绑定一个标的。满足 `quant.factors.panel.BaselineSource`。"""

    def __init__(self, db: Db, symbol: str) -> None:
        self._db = db
        self.symbol = symbol


def _create(conn: Connection, now_ms: int) -> tuple[int | None, tuple[str, ...]]:
    """缺的表补建；返回（库里原来的版本, 本次新建的表名）。版本比代码新时什么都不动。"""
    kv = p4_table(KvRow)
    inspector_rows = conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type = 'table'")
    present = {str(row[0]) for row in inspector_rows}
    found: int | None = None
    if kv.name in present:
        stmt = select(kv.c.value).where(kv.c.key == SCHEMA_VERSION_KEY)
        raw = conn.execute(stmt).scalar_one_or_none()
        found = None if raw is None else int(raw)
    if found is not None and found > P4_SCHEMA_VERSION:
        return found, ()
    P4Base.metadata.create_all(conn)
    row = {"key": SCHEMA_VERSION_KEY, "value": str(P4_SCHEMA_VERSION), "updated_ms": now_ms}
    if found != P4_SCHEMA_VERSION:
        upsert(conn, kv, [row])
    return found, tuple(name for name in P4Base.metadata.tables if name not in present)


def open_p4_store(repo: MarketRepo, symbol: str, now_ms: int) -> P4Store:
    """在行情库里建好（补齐）P4 的表并返回仓储。不碰既有表与 `PRAGMA user_version`。

    与 `repo` 共用同一个 `Db`（同一把锁、同一个连接池）：内存库只有一条连接，文件库也不必多开。

    Raises:
        StorageError: 建表失败，或库里的 P4 表版本比代码新（不降级、不改动）。
    """
    db = repo._db
    found, created = db.write("p4_create_tables", lambda conn: _create(conn, now_ms))
    if found is not None and found > P4_SCHEMA_VERSION:
        _log.error("p4_schema_newer_than_code", found=found, supported=P4_SCHEMA_VERSION)
        raise StorageError(f"P4 表的版本 {found} 比代码支持的 {P4_SCHEMA_VERSION} 新")
    _log.info("p4_store_ready", symbol=symbol, schema_version=P4_SCHEMA_VERSION, was=found,
              created=list(created))  # fmt: skip
    return P4Store(db, symbol)
