"""`MarketRepo`：`market.ports.Store` 的 SQLAlchemy + SQLite 实现。

同步、每个方法一个短事务。方法分四组放在 `bars.py`（K 线）、`snaps.py`（快照）、`p2.py`（P2 新增）、
`p6.py`（P6 新增），这里只加上保留期清理与关闭。
"""

from __future__ import annotations

from typing import Final

from sqlalchemy import Connection, Engine, delete

from common.logging import get_logger
from market.storage.bars import BarsRepo
from market.storage.db import Db
from market.storage.engine import create_db_engine
from market.storage.models import (
    Bar1mRow,
    BarHtfRow,
    BookRow,
    DvolRow,
    FundingSnapRow,
    OiSnapRow,
    PriceSnapRow,
    StablecoinCapRow,
    TradeBucketRow,
    table_of,
)
from market.storage.models_p2 import ExpiryStatRow, LiqBucketRow
from market.storage.models_p6 import TakerHourRow, TradeFillRow
from market.storage.p2 import P2Repo
from market.storage.p6 import P6Repo
from market.storage.snaps import SnapsRepo

__all__ = [
    "DEFAULT_BOOK_KEEP",
    "DVOL_EXTRA_KEEP_MS",
    "HTF_EXTRA_KEEP_MS",
    "MarketRepo",
    "open_repo",
]

_log = get_logger(__name__)

DEFAULT_BOOK_KEEP: Final = 20
"""每个订单簿序列保留的快照份数（一份 ±3% 的簿有上千档，按保留期存会把库撑爆）。"""

_DAY_MS: Final = 86_400_000
DVOL_EXTRA_KEEP_MS: Final = 200 * _DAY_MS
"""DVOL 点比其余行多留的时长：P2 的助推因子 `O_dvol_pct` 要近一年的历史，而通用保留期
只有约 220 天——按同一条线清理的话，回补来的一年历史第二轮就被删掉了。"""
HTF_EXTRA_KEEP_MS: Final = 1300 * _DAY_MS
"""高周期 K 线多留的时长：P2 的中 / 大级拐点跑在日线 / 周线上，要几年的历史（行数很少）。"""

# (表, 时间列, 比通用保留期多留的毫秒数)：保留期清理的范围。`option_chains` 只存最近一次快照，
# 不按时间清理；哨兵事件与投递记录有自己的保留期（`prune_sentinel_events`），计算器状态不清理。
_PRUNABLE: Final = (
    (table_of(Bar1mRow), "open_ms", 0),
    (table_of(TradeBucketRow), "open_ms", 0),
    (table_of(BarHtfRow), "open_ms", HTF_EXTRA_KEEP_MS),
    (table_of(OiSnapRow), "ts_ms", 0),
    (table_of(FundingSnapRow), "ts_ms", 0),
    (table_of(PriceSnapRow), "ts_ms", 0),
    (table_of(BookRow), "ts_ms", 0),
    (table_of(DvolRow), "ts_ms", DVOL_EXTRA_KEEP_MS),
    (table_of(StablecoinCapRow), "ts_ms", 0),
    (table_of(LiqBucketRow), "open_ms", 0),
    (table_of(ExpiryStatRow), "ts_ms", 0),
    (table_of(TakerHourRow), "open_ms", 0),
    (table_of(TradeFillRow), "end_ms", 0),
)


class MarketRepo(BarsRepo, SnapsRepo, P2Repo, P6Repo):
    """行情仓储。"""

    def __init__(self, engine: Engine, *, book_keep: int = DEFAULT_BOOK_KEEP) -> None:
        if book_keep < 2:
            raise ValueError(f"book_keep 至少为 2: {book_keep}")
        # 挂单墙的 stable / new 至少要比较相邻两份
        self._db = Db(engine)
        self._book_keep = book_keep

    def prune_before(self, cutoff_ms: int) -> int:
        """删除早于 `cutoff_ms` 的各类行（同一事务），返回删除的总行数。

        DVOL 点与高周期 K 线各自多留一段（见 `DVOL_EXTRA_KEEP_MS` / `HTF_EXTRA_KEEP_MS`）。
        """

        def run(conn: Connection) -> dict[str, int]:
            return {
                table.name: int(
                    conn.execute(delete(table).where(table.c[column] < cutoff_ms - extra)).rowcount
                )
                for table, column, extra in _PRUNABLE
            }

        deleted = self._db.write("prune_before", run)
        total = sum(deleted.values())
        _log.info(
            "pruned",
            cutoff_ms=cutoff_ms,
            total=total,
            tables={name: count for name, count in deleted.items() if count},
        )
        return total

    def close(self) -> None:
        """释放连接池（进程退出或测试结束时调用，可重复调用）。"""
        self._db.dispose()


def open_repo(
    url: str, *, book_keep: int = DEFAULT_BOOK_KEEP, require_write: bool = True
) -> MarketRepo:
    """按 `MARKET_DB_URL` 打开仓储（建表、开 WAL、把旧库升到当前版本）。

    Args:
        require_write: 库文件写不进就当场失败；只读不写的命令传 False。

    Raises:
        StorageError: URL 非法、数据库打不开或写不进，或拒绝升级 / 降级
            （见 `market.storage.migrate`）。
    """
    return MarketRepo(create_db_engine(url, require_write=require_write), book_keep=book_keep)
