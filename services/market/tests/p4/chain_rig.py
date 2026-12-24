"""造一份链上库：与链上服务的 `chain_metric_points` 同样的表结构（两个服务互不 import，照抄列）。"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from contextlib import closing
from pathlib import Path

from .helpers import SYMBOL

HL = "hl-rules-v1"
LOTS = "cex-rules-v1+lots-at-hour"
LAGGING = "cex-rules-v1"
"""没有后缀的旧批次读数：记的是上一个整点的状态。"""

type Row = tuple[str, int, float | None, str]
"""（序列名, 整点, 数值, 规则版本）。"""

_CREATE = (
    "CREATE TABLE chain_metric_points (metric TEXT NOT NULL, symbol TEXT NOT NULL, "
    "ts_ms BIGINT NOT NULL, value FLOAT, rule_version TEXT NOT NULL, "
    "PRIMARY KEY (metric, symbol, ts_ms)) WITHOUT ROWID"
)


def write_chain_db(
    path: Path, rows: Iterable[Row] = (), *, create: str = _CREATE, wal: bool = True
) -> Path:
    with closing(sqlite3.connect(path)) as conn:
        if wal:
            conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(create)
        conn.commit()
    if found := list(rows):
        add_rows(path, found)
    return path


def add_rows(path: Path, rows: Iterable[Row], *, symbol: str = SYMBOL) -> None:
    with closing(sqlite3.connect(path)) as conn:
        conn.executemany(
            "INSERT INTO chain_metric_points (metric, symbol, ts_ms, value, rule_version) "
            "VALUES (?, ?, ?, ?, ?)",
            [(metric, symbol, ts_ms, value, version) for metric, ts_ms, value, version in rows],
        )
        conn.commit()


def hourly(hours: Sequence[int], *, level: float = 1.0) -> list[Row]:
    """六个链上因子要的全部序列，每个整点一行；数值随整点变化。"""
    singles = {
        "hl.magnet_bias": 0.25, "hl.coverage_pct": 41.0, "hl.smart_net_btc": 100.0,
        "hl.whale_net_btc": -300.0, "hl.underwater_long_usd": 1e6, "hl.underwater_short_usd": 3e6,
    }  # fmt: skip
    rows: list[Row] = []
    for i, ts_ms in enumerate(hours):
        rows += [(name, ts_ms, value * level + i * 0.01, HL) for name, value in singles.items()]
        for venue in ("binance", "bybit", "okx"):
            rows.append((f"cex.lots_long_btc:{venue}", ts_ms, 300.0 * level, LOTS))
            rows.append((f"cex.lots_short_btc:{venue}", ts_ms, 100.0 * level, LOTS))
    return rows


__all__ = ["HL", "LAGGING", "LOTS", "Row", "add_rows", "hourly", "write_chain_db"]
