"""只读链上库的小时读数（P6 规格 3.1），供因子集第 2 版里的六个链上因子用。

链上服务是另一个进程、另一份库，随时可能停着、正在升级结构、或被占用。这里的读法是「读得到就用，
读不到就当没有」：任何问题都只让这几个因子这一格没有数，绝不抛异常、也不拖慢出块。

- **只依赖一张表的五列**（`COLUMNS`）。表里多了别的列无所谓，少了其中一列按读不到处理。
- **每次读都开一条短连接**，读完就关：WAL 库的常驻连接会挡住链上服务升级结构。`mode=ro` 加
  `query_only` 双重保证不写。等锁最多 `busy_s`，整次读取最多 `budget_s`，超时按读不到处理。
- **链上服务停着时**照样能读：它关库时留着旁边的 `-wal` / `-shm`（见 `common.sqlitewal`）。这两个
  文件不在时（例如刚从备份恢复），只读挂载里建不出来，打开会失败——按读不到处理，它起来之后自动恢复。
- **可得时刻 = 整点 + 1 小时**。写入方只写当前整点的行（过了这个小时就不再补），所以到下一个整点，
  上一个整点的行一定已经写下了。早于它就用等于偷看：当时未必写完，事后重算却看得到。
- **按规则版本分段**：一条序列只留与最新一行同一 `rule_version` 的，免得两种口径相减出一个假变化。
  批次读数没有 `+lots-at-hour` 后缀的旧行整体不用：它们记的是上一个整点的状态。
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote

from sqlalchemy.engine import make_url

from common.logging import get_logger
from quant.factors.metrics import METRICS
from quant.series import DAY_MS, HOUR_MS, Point

__all__ = ["AVAIL_LAG_MS", "CHAIN_SERIES", "COLUMNS", "TABLE", "ChainPoints", "open_chain_points"]

_log = get_logger(__name__)
TABLE: Final = "chain_metric_points"
COLUMNS: Final = ("metric", "symbol", "ts_ms", "value", "rule_version")
AVAIL_LAG_MS: Final = HOUR_MS
_LOOKBACK_MS: Final = 45 * DAY_MS
"""一次读多长：因子往回看 31 天（24 小时的变化，再加判断「过期」的 30 天），正式格最多晚 7 天。"""
_LOTS: Final = "cex.lots_"
_LOTS_BASIS: Final = "+lots-at-hour"
CHAIN_SERIES: Final[tuple[str, ...]] = tuple(
    name
    for spec in METRICS
    if spec.name.startswith(("hl.", _LOTS))
    for name in ([f"{spec.name}:{venue}" for venue in spec.venues] or [spec.name])
)
"""要读的完整序列名。"""
_SQL: Final = (
    f"SELECT ts_ms, value, rule_version FROM {TABLE} "  # noqa: S608 - 表名是本文件的常量
    "WHERE metric = ? AND symbol = ? AND ts_ms > ? AND ts_ms <= ? ORDER BY ts_ms"
)
_STEPS: Final = 2_000
"""每执行多少条虚拟机指令看一次有没有超时。"""
_RECOVERY_TRIES: Final = 5
_RECOVERY_WAIT_S: Final = 0.02
"""只读的一方撞上写方改写 WAL 索引头时重读几次、隔多久；写方改写它只要几微秒。"""

type Row = tuple[int, float | None, str]
type Series = Mapping[str, tuple[Point, ...]]


class _UnavailableError(Exception):
    """这次读不到；消息是给日志看的原因，不含路径。"""


def _segment(metric: str, rows: Sequence[Row]) -> tuple[Point, ...]:
    """只留与最新一行同一规则版本、且算出了数的行，换成点。"""
    if metric.startswith(_LOTS):
        rows = [row for row in rows if row[2].endswith(_LOTS_BASIS)]
    if not rows:
        return ()
    version = rows[-1][2]
    return tuple(
        Point(ts_ms, ts_ms + AVAIL_LAG_MS, float(value), None)
        for ts_ms, value, rule_version in rows
        if rule_version == version and value is not None
    )


def _is_recovery_race(exc: sqlite3.Error) -> bool:
    return getattr(exc, "sqlite_errorname", None) == "SQLITE_READONLY_RECOVERY"


class ChainPoints:
    """只在计算线程里用，不加锁。除了「上次读得到还是读不到」不留任何状态。"""

    def __init__(
        self,
        path: Path,
        *,
        busy_s: float = 0.3,
        budget_s: float = 1.0,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """
        Args:
            busy_s: 库被别的进程锁住时最多等多久。
            budget_s: 一次读取（含重试）最多花多久。
        """
        self._path = path
        self._busy_s = busy_s
        self._budget_s = budget_s
        self._monotonic = monotonic
        self._problem: str | None = None
        self._read_once = False

    def load(self, symbol: str, now_ms: int) -> Series:
        """读出 `now_ms` 之前全部要用的序列；读不到返回空映射，从不抛异常。"""
        started_s = self._monotonic()
        try:
            found = self._attempt(symbol, now_ms, started_s + self._budget_s)
        except _UnavailableError as exc:
            self._note_problem(str(exc), started_s)
            return {}
        except (sqlite3.Error, ValueError, TypeError, AttributeError, OSError) as exc:
            reason = getattr(exc, "sqlite_errorname", None) or type(exc).__name__
            self._note_problem(str(reason), started_s)
            return {}
        self._note_ok(found, now_ms, started_s)
        return found

    # ------------------------------------------------------------ 读
    def _attempt(self, symbol: str, now_ms: int, deadline_s: float) -> Series:
        for left in range(_RECOVERY_TRIES - 1, -1, -1):
            try:
                return self._read(symbol, now_ms, deadline_s)
            except sqlite3.Error as exc:
                if not left or not _is_recovery_race(exc) or self._monotonic() >= deadline_s:
                    raise
                time.sleep(_RECOVERY_WAIT_S)
        raise AssertionError("循环必然返回或抛出")  # pragma: no cover

    def _read(self, symbol: str, now_ms: int, deadline_s: float) -> Series:
        if not self._path.is_file():
            raise _UnavailableError("文件不存在")
        uri = f"file:{quote(str(self._path))}?mode=ro"
        with closing(
            sqlite3.connect(uri, uri=True, timeout=self._busy_s, isolation_level=None)
        ) as conn:
            conn.execute("PRAGMA query_only = ON").close()
            conn.set_progress_handler(lambda: self._monotonic() >= deadline_s, _STEPS)
            conn.execute("BEGIN").close()  # 十二条序列取自同一份快照
            self._check_columns(conn)
            span = (now_ms - _LOOKBACK_MS, now_ms)
            return {name: self._series(conn, name, symbol, span) for name in CHAIN_SERIES}

    @staticmethod
    def _check_columns(conn: sqlite3.Connection) -> None:
        rows = conn.execute("SELECT name FROM pragma_table_info(?)", (TABLE,)).fetchall()
        missing = [name for name in COLUMNS if name not in {row[0] for row in rows}]
        if missing:
            raise _UnavailableError(f"缺少约定的列: {TABLE}({', '.join(missing)})")

    @staticmethod
    def _series(
        conn: sqlite3.Connection, name: str, symbol: str, span: tuple[int, int]
    ) -> tuple[Point, ...]:
        rows: list[Any] = conn.execute(_SQL, (name, symbol, *span)).fetchall()
        return _segment(name, rows)

    # ------------------------------------------------------------ 日志
    def _took_ms(self, started_s: float) -> int:
        return round((self._monotonic() - started_s) * 1000)

    def _note_problem(self, reason: str, started_s: float) -> None:
        """只在变坏、或换了一种坏法时记一条，不刷屏。"""
        if reason != self._problem:
            _log.warning("chain_points_unavailable", reason=reason,
                         took_ms=self._took_ms(started_s))  # fmt: skip
        self._problem = reason

    def _note_ok(self, found: Series, now_ms: int, started_s: float) -> None:
        newest = max((points[-1].ts_ms for points in found.values() if points), default=None)
        fields = {
            "points": sum(map(len, found.values())),
            "empty": [name for name, points in found.items() if not points],
            "newest_ms": newest, "age_ms": None if newest is None else now_ms - newest,
            "took_ms": self._took_ms(started_s),
        }  # fmt: skip
        if self._problem is not None or not self._read_once:
            _log.info("chain_points_available", was=self._problem, **fields)
        else:
            _log.debug("chain_points_loaded", **fields)
        self._problem, self._read_once = None, True


def open_chain_points(db_url: str | None) -> ChainPoints | None:
    """`MARKET_CHAIN_DB_URL` → 读取器；没有配置返回 None（链上因子显示未接入）。

    地址的写法已经由 `Settings` 核对过；这里不碰文件，存不存在到读的时候再说。
    """
    if db_url is None:
        return None
    database = make_url(db_url).database
    return None if database is None else ChainPoints(Path(database).absolute())
