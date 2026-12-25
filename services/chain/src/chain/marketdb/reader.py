"""`MarketReader` 的实现：每次查询开一条只读连接，取完立即关闭；读不到就降级。

**不留常驻连接**：WAL 库的连接从第一次读到关闭一直持有共享锁，哪怕空闲也算「开着这个库」；而
行情服务升级表结构前要独占整个库，发现还有别的进程开着就拒绝启动。开一条连接连同核对结构约
0.4 毫秒，相比常驻连接的代价可以忽略，还顺带解决了文件被替换、结构升级后旧连接失效的问题。
读完即放手，也不会占着旧快照拖住行情服务的 checkpoint。
"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Final

from chain.domain import SRC_MARKET_DB, LiqMinute, MktBar1m, SourceHealth
from chain.errors import MarketDbError
from chain.marketdb.connection import (
    UnavailableError,
    describe,
    is_recovery_race,
    open_readonly,
)
from chain.marketdb.context import ContextNote, parse_context
from chain.marketdb.schema import (
    BARS_SQL,
    CONTEXT_KEY,
    CONTEXT_SQL,
    LATEST_BAR_SQL,
    LATEST_PRIMARY_BAR_SQL,
    LIQ_SQL,
)
from common.clock import Clock
from common.logging import get_logger
from contract import CEX_VENUES

__all__ = ["DisabledMarketReader", "SqliteMarketReader"]

_log = get_logger(__name__)
_BUSY_TIMEOUT_S: Final = 5.0
_STALE_AFTER_MS: Final = 180_000
"""规格 2.5 定的健康口径：最新一根币安永续 1 分钟条的开盘时刻早于这么久即为不正常。
条要收盘后才入库，正常情况下这个差值在 86–146 秒之间（2026-12-23 对运行中的行情库实测）。"""
_CLOSED: Final = "读取器已关闭"
_MALFORMED: Final = "上下文句的内容不合约定"
_RECOVERY_TRIES: Final = 5
_RECOVERY_WAIT_S: Final = 0.02
"""撞上写方改写 WAL 索引头时重读几次、隔多久；写方改写它只要几微秒。"""


class DisabledMarketReader:
    """没有配置或地址无效时用的读取器：读方法恒为空，健康恒为不可用并说明原因。"""

    def __init__(self, reason: str) -> None:
        self._reason = reason

    def bars_1m(
        self, venue: str, market: str, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[MktBar1m, ...]:
        return ()

    def liq_minutes(self, symbol: str, start_ms: int, end_ms: int) -> tuple[LiqMinute, ...]:
        return ()

    def latest_bar_ms(self, venue: str, market: str, symbol: str) -> int | None:
        return None

    def sentinel_context(self) -> ContextNote | None:
        """没有行情库就没有上下文句。"""
        return None

    def health(self) -> SourceHealth:
        return SourceHealth(SRC_MARKET_DB, ok=False, error=self._reason)

    def close(self) -> None:
        """没有连接可关。"""


class SqliteMarketReader:
    """只读行情库。方法语义见 `chain.ports.MarketReader`；各次查询互不共用连接，可多线程调用。"""

    def __init__(
        self, path: Path, clock: Clock, *, busy_timeout_s: float = _BUSY_TIMEOUT_S
    ) -> None:
        self._path = path
        self._clock = clock
        self._busy_timeout_s = busy_timeout_s
        self._state_lock = threading.Lock()
        self._version: int | None = None  # 最近一次读到的表结构版本；不可用或还没读过为 None
        self._problem: str | None = None
        self._last_ok_ms: int | None = None
        self._context_problem: str | None = None  # 上下文句读不到的原因，只在变化时写日志
        self._closed = False

    # ------------------------------------------------------------ 读方法
    def bars_1m(
        self, venue: str, market: str, symbol: str, start_ms: int, end_ms: int
    ) -> tuple[MktBar1m, ...]:
        rows = self._query("bars_1m", BARS_SQL, (venue, market, symbol, start_ms, end_ms))
        return tuple(MktBar1m(*row) for row in rows or ())

    def liq_minutes(self, symbol: str, start_ms: int, end_ms: int) -> tuple[LiqMinute, ...]:
        rows = self._query("liq_minutes", LIQ_SQL, (symbol, start_ms, end_ms, *CEX_VENUES))
        return tuple(
            LiqMinute(venue, sym, open_ms, long_usd, short_usd, bool(complete), bool(lower_bound))
            for venue, sym, open_ms, long_usd, short_usd, complete, lower_bound in rows or ()
        )

    def latest_bar_ms(self, venue: str, market: str, symbol: str) -> int | None:
        rows = self._query("latest_bar_ms", LATEST_BAR_SQL, (venue, market, symbol))
        return rows[0][0] if rows else None

    def sentinel_context(self) -> ContextNote | None:
        """行情侧最近一轮的上下文句；表、键不存在或读不到都是 None，从不抛异常。

        不走 `_query`：旧版行情库没有这张表是正常情况，不该记成查询失败，也不该影响健康条目。
        """
        if self._closed:
            return None
        try:
            rows, _ = self._read(CONTEXT_SQL, (CONTEXT_KEY,))
        except (UnavailableError, sqlite3.Error) as exc:
            self._note_context(str(exc))
            return None
        value = str(rows[0][0]) if rows else None
        note = None if value is None else parse_context(value)
        malformed = value is not None and note is None
        self._note_context(_MALFORMED if malformed else None, head=(value or "")[:80])
        return note

    def health(self) -> SourceHealth:
        """查一次最新一根币安永续条（毫秒级），从不抛异常。

        `last_ok_ms` 是最近一次判为正常的时刻；数据过期时它停在最后一次正常的时候。
        """
        started_ms = self._clock.now_ms()
        try:
            rows = self._query("health", LATEST_PRIMARY_BAR_SQL, ())
        except MarketDbError as exc:
            return self._unhealthy(str(exc))
        if rows is None:
            return self._unhealthy(self._problem or _CLOSED)
        now_ms = self._clock.now_ms()
        problem = _freshness_problem(rows[0][0], now_ms)
        if problem is not None:
            return self._unhealthy(problem)
        self._last_ok_ms = now_ms
        return SourceHealth(
            SRC_MARKET_DB, ok=True, last_ok_ms=now_ms, latency_ms=max(0, now_ms - started_ms)
        )

    def close(self) -> None:
        """停用读取器，可重复调用；此后读方法返回空。没有常驻连接，不需要等谁。"""
        self._closed, self._problem = True, _CLOSED

    # ------------------------------------------------------------ 内部
    def _unhealthy(self, reason: str) -> SourceHealth:
        return SourceHealth(SRC_MARKET_DB, ok=False, last_ok_ms=self._last_ok_ms, error=reason)

    def _query(self, op: str, sql: str, params: tuple[object, ...]) -> list[tuple[Any, ...]] | None:
        """开连接、核对结构、执行一条查询并取完、关连接；库现在不可用返回 None。

        Raises:
            MarketDbError: 库没有问题，但这次没读成（等锁超时、数据页损坏等）。
        """
        if self._closed:
            return None
        try:
            rows, version = self._read(sql, params)
        except UnavailableError as exc:
            self._note_unavailable(str(exc))
            return None
        except sqlite3.Error as exc:
            reason = describe(exc)
            _log.exception("market_db_query_failed", op=op, path=str(self._path), error=reason)
            raise MarketDbError(f"读行情库失败（{op}）: {reason}") from exc
        self._note_available(version)
        return rows

    def _read(self, sql: str, params: tuple[object, ...]) -> tuple[list[tuple[Any, ...]], int]:
        """开连接、执行、关连接，返回（行, 库版本）；撞上写方改写 WAL 索引头时重来几次。"""
        tries = 1
        while True:
            try:
                conn, version = open_readonly(self._path, self._busy_timeout_s)
                with closing(conn):
                    return conn.execute(sql, params).fetchall(), version
            except (UnavailableError, sqlite3.Error) as exc:
                if tries >= _RECOVERY_TRIES or not is_recovery_race(exc):
                    raise
                _log.debug("market_db_recovery_race", tries=tries)
            tries += 1
            time.sleep(_RECOVERY_WAIT_S)

    # 每轮都会读好几次：可用状态只在变化时写日志，不能刷屏
    def _note_available(self, version: int) -> None:
        with self._state_lock:
            changed = self._version != version
            self._version, self._problem = version, None
        if changed:
            _log.info("market_db_available", path=str(self._path), user_version=version)

    def _note_unavailable(self, reason: str) -> None:
        with self._state_lock:
            changed = self._problem != reason
            self._version, self._problem = None, reason
        if changed:
            _log.warning("market_db_unavailable", path=str(self._path), reason=reason)

    def _note_context(self, problem: str | None, *, head: str = "") -> None:
        with self._state_lock:
            changed = self._context_problem != problem
            self._context_problem = problem
        if not changed or problem is None:
            return
        if problem == _MALFORMED:
            _log.warning("market_context_malformed", head=head)
        else:
            _log.info("market_context_unreadable", reason=problem)


def _freshness_problem(latest_open_ms: int | None, now_ms: int) -> str | None:
    if latest_open_ms is None:
        return "行情库里还没有币安永续的 1 分钟条"
    age_ms = now_ms - latest_open_ms
    if age_ms <= _STALE_AFTER_MS:
        return None
    return (
        f"最新一根币安永续 1 分钟条已是 {age_ms // 1000} 秒前"
        f"（超过 {_STALE_AFTER_MS // 1000} 秒），行情服务可能停了"
    )
