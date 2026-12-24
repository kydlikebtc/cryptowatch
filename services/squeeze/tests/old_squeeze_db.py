"""第一版的雷达库（表结构与样例行），以及查看库文件的小工具。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

NOW = 1_800_000_000_000

# 第一版的表结构（从 sqlite_master 原样导出，user_version = 0）。这是历史事实，不随代码改。
OLD_SCHEMA = """
CREATE TABLE runs (
  id INTEGER NOT NULL, started_ms INTEGER NOT NULL, finished_ms INTEGER NOT NULL,
  rule_version VARCHAR NOT NULL, universe_binance INTEGER NOT NULL, universe_okx INTEGER NOT NULL,
  deep_binance INTEGER NOT NULL, deep_okx INTEGER NOT NULL, errors_json VARCHAR NOT NULL,
  PRIMARY KEY (id)
);
CREATE TABLE candidates (
  exchange VARCHAR NOT NULL, inst_id VARCHAR NOT NULL, run_id INTEGER NOT NULL,
  position INTEGER NOT NULL, sym VARCHAR NOT NULL, stage_code VARCHAR NOT NULL,
  squeeze_score INTEGER NOT NULL, snapshot_json VARCHAR NOT NULL,
  PRIMARY KEY (exchange, inst_id), FOREIGN KEY(run_id) REFERENCES runs (id)
);
CREATE TABLE signals (
  id INTEGER NOT NULL, run_id INTEGER NOT NULL, exchange VARCHAR NOT NULL, sym VARCHAR NOT NULL,
  inst_id VARCHAR NOT NULL, stage_code VARCHAR NOT NULL, score INTEGER NOT NULL,
  price DOUBLE NOT NULL, triggered_ms INTEGER NOT NULL, snapshot_json VARCHAR NOT NULL,
  PRIMARY KEY (id), FOREIGN KEY(run_id) REFERENCES runs (id)
);
CREATE TABLE signal_outcomes (
  id INTEGER NOT NULL, signal_id INTEGER NOT NULL, window_h INTEGER NOT NULL,
  ret_pct DOUBLE NOT NULL, mfe_pct DOUBLE NOT NULL, mae_pct DOUBLE NOT NULL,
  filled_ms INTEGER NOT NULL, PRIMARY KEY (id),
  CONSTRAINT uq_outcome_signal_window UNIQUE (signal_id, window_h),
  FOREIGN KEY(signal_id) REFERENCES signals (id)
);
CREATE TABLE signal_give_ups (
  id INTEGER NOT NULL, signal_id INTEGER NOT NULL, window_h INTEGER NOT NULL,
  at_ms INTEGER NOT NULL, PRIMARY KEY (id),
  CONSTRAINT uq_give_up_signal_window UNIQUE (signal_id, window_h),
  FOREIGN KEY(signal_id) REFERENCES signals (id)
);
CREATE INDEX ix_signals_key_time ON signals (exchange, inst_id, stage_code, triggered_ms);
CREATE INDEX ix_signals_triggered_ms ON signals (triggered_ms);
CREATE INDEX ix_signal_outcomes_signal_id ON signal_outcomes (signal_id);
CREATE INDEX ix_signal_give_ups_signal_id ON signal_give_ups (signal_id);
"""
_SIGNAL_A = (1, 1, "binance", "AAA", "AAAUSDT", "STEALTH", 61, 1.25, NOW - 9000, '{"sym":"AAA"}')
_SIGNAL_B = (4, 2, "okx", "BBB", "BBB-USDT-SWAP", "IGNITE", 80, 0.0031, NOW, '{"sym":"中文"}')
OLD_ROWS: dict[str, list[tuple[Any, ...]]] = {
    "runs": [
        (1, NOW - 9500, NOW - 9000, "v0.1", 515, 288, 150, 69, "[]"),
        (2, NOW - 500, NOW, "v0.1", 516, 288, 149, 70, '["okx: 超时"]'),
    ],
    "candidates": [("binance", "AAAUSDT", 2, 0, "AAA", "STEALTH", 61, '{"sym":"AAA"}')],
    "signals": [_SIGNAL_A, _SIGNAL_B],
    "signal_outcomes": [(1, 1, 4, 2.5, 3.0, -1.0, NOW - 100)],
    "signal_give_ups": [(1, 1, 24, NOW - 50)],
}


def url_of(path: Path) -> str:
    return f"sqlite:///{path}"


def run_script(path: Path, script: str) -> None:
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.executescript(script)


def pragma(path: Path, name: str) -> object:
    with closing(sqlite3.connect(path)) as raw:
        return raw.execute(f"PRAGMA {name}").fetchone()[0]


def rows_of(path: Path) -> dict[str, list[tuple[Any, ...]]]:
    """五张旧表里旧有的那些列。"""
    with closing(sqlite3.connect(path)) as raw:
        return {
            table: [row[: len(rows[0])] for row in raw.execute(f"SELECT * FROM {table} ORDER BY 1")]  # noqa: S608
            for table, rows in OLD_ROWS.items()
        }


def schema_of(path: Path) -> dict[str, object]:
    """库的完整结构：对象清单，每张表的列（顺序、类型、可空、默认值）、外键与索引。"""
    with closing(sqlite3.connect(path)) as raw:
        objects = raw.execute("SELECT type, name, tbl_name FROM sqlite_master").fetchall()
        found: dict[str, object] = {"objects": sorted(objects)}
        for kind, name, _table in objects:
            if kind != "table":
                continue
            indexes = [row[1:] for row in raw.execute(f"PRAGMA index_list({name})")]
            found[name] = (
                raw.execute(f"PRAGMA table_xinfo({name})").fetchall(),
                raw.execute(f"PRAGMA foreign_key_list({name})").fetchall(),
                {row: raw.execute(f"PRAGMA index_xinfo({row[0]})").fetchall() for row in indexes},
            )
        return found


def fill_old_database(path: Path) -> None:
    """建一份第一版的库，每张表都有行；日志模式是默认的回滚日志。"""
    run_script(path, OLD_SCHEMA)
    with closing(sqlite3.connect(path)) as raw, raw:
        for table, rows in OLD_ROWS.items():
            marks = ", ".join("?" * len(rows[0]))
            raw.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)  # noqa: S608


def assert_not_in_use(path: Path) -> None:
    """这个库此刻能被独占：没有留下没关的事务或连接。"""
    with closing(sqlite3.connect(path, timeout=0.1, isolation_level=None)) as raw:
        raw.execute("BEGIN EXCLUSIVE")
        raw.execute("ROLLBACK")
