"""造一个第 2 版的 `chain.db`：成交明细还是旧结构（整条地址、带哈希、两个二级索引）。"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

from chain.domain import HlFill
from chain.storage import open_store

__all__ = ["columns", "make_v2", "tables", "url", "version"]

# 从 sqlite_master 原样导出。这是历史事实，不随代码改。
_OLD_FILLS = """
CREATE TABLE hl_fills (
	address VARCHAR NOT NULL,
	tid INTEGER NOT NULL,
	symbol VARCHAR NOT NULL,
	ts_ms INTEGER NOT NULL,
	price DOUBLE NOT NULL,
	size_base DOUBLE NOT NULL,
	side VARCHAR NOT NULL,
	dir VARCHAR NOT NULL,
	start_position_base DOUBLE NOT NULL,
	closed_pnl_usd DOUBLE NOT NULL,
	fee_usd DOUBLE,
	crossed BOOLEAN NOT NULL,
	oid INTEGER NOT NULL,
	hash VARCHAR NOT NULL,
	liq_user VARCHAR,
	liq_method VARCHAR,
	PRIMARY KEY (address, tid)
)
 WITHOUT ROWID;
CREATE INDEX ix_hl_fills_address_ts_ms ON hl_fills (address, ts_ms);
CREATE INDEX ix_hl_fills_ts_ms ON hl_fills (ts_ms);
PRAGMA user_version = 2;
"""
_OLD_INSERT = "INSERT INTO hl_fills VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
_NEW_TABLES = ("hl_fills", "hl_fill_addresses", "hl_fill_hours")


def url(path: Path) -> str:
    return f"sqlite:///{path}"


def make_v2(path: Path, fills: Sequence[HlFill]) -> None:
    """建好全部表，把成交明细换回第 2 版的结构并写入 `fills`。"""
    open_store(url(path)).close()
    rows = [
        (f.address, f.tid, f.symbol, f.ts_ms, f.price, f.size_base, f.side, f.dir,
         f.start_position_base, f.closed_pnl_usd, f.fee_usd, f.crossed, f.oid, f"0x{f.tid:064x}",
         f.liq_user, f.liq_method)
        for f in fills
    ]  # fmt: skip
    with closing(sqlite3.connect(path)) as raw, raw:
        for name in _NEW_TABLES:
            raw.execute(f"DROP TABLE {name}")
        raw.executescript(_OLD_FILLS)
        raw.executemany(_OLD_INSERT, rows)


def version(path: Path) -> int:
    with closing(sqlite3.connect(path)) as raw:
        return int(raw.execute("PRAGMA user_version").fetchone()[0])


def tables(path: Path) -> set[str]:
    with closing(sqlite3.connect(path)) as raw:
        rows = raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {row[0] for row in rows}


def columns(path: Path, table: str) -> set[str]:
    with closing(sqlite3.connect(path)) as raw:
        return {row[1] for row in raw.execute(f"PRAGMA table_info({table})")}
