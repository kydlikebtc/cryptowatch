"""造一份行情库文件：三张表的结构从真实的 `market.db` 原样导出（`user_version` 2 与 3 相同）。"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Final

MARKET_DDL: Final = """
CREATE TABLE bars_1m ( venue VARCHAR NOT NULL, market VARCHAR NOT NULL, symbol VARCHAR NOT NULL,
  open_ms INTEGER NOT NULL, open DOUBLE NOT NULL, high DOUBLE NOT NULL, low DOUBLE NOT NULL,
  close DOUBLE NOT NULL, vol_base DOUBLE NOT NULL, buy_base DOUBLE, sell_base DOUBLE,
  PRIMARY KEY (venue, market, symbol, open_ms) );
CREATE TABLE trade_buckets ( venue VARCHAR NOT NULL, market VARCHAR NOT NULL,
  symbol VARCHAR NOT NULL, open_ms INTEGER NOT NULL, buy_base DOUBLE NOT NULL,
  sell_base DOUBLE NOT NULL, trades INTEGER NOT NULL, complete BOOLEAN NOT NULL,
  PRIMARY KEY (venue, market, symbol, open_ms) );
CREATE TABLE liq_buckets ( venue VARCHAR NOT NULL, symbol VARCHAR NOT NULL,
  open_ms INTEGER NOT NULL, long_usd DOUBLE NOT NULL, short_usd DOUBLE NOT NULL,
  events INTEGER NOT NULL, complete BOOLEAN NOT NULL, lower_bound BOOLEAN NOT NULL,
  PRIMARY KEY (venue, symbol, open_ms) );
CREATE TABLE calc_states ( key VARCHAR NOT NULL, payload VARCHAR NOT NULL, PRIMARY KEY (key) );
CREATE INDEX ix_bars_1m_open_ms ON bars_1m (open_ms);
CREATE INDEX ix_trade_buckets_open_ms ON trade_buckets (open_ms);
CREATE INDEX ix_liq_buckets_open_ms ON liq_buckets (open_ms);
"""

KV_DDL: Final = """
CREATE TABLE p4_kv ( "key" VARCHAR NOT NULL, value VARCHAR NOT NULL, updated_ms INTEGER NOT NULL,
  PRIMARY KEY ("key") );
"""
"""行情服务的键值表，结构同样从真实的库导出（`user_version` 3 起有）；旧版库没有它。"""

BarRow = tuple[object, ...]


def bar(
    open_ms: int,
    *,
    venue: str = "binance",
    market: str = "perp",
    symbol: str = "BTC",
    buy: float | None = None,
    sell: float | None = None,
) -> BarRow:
    """`bars_1m` 的一行，价格固定、成交量 10。"""
    return (venue, market, symbol, open_ms, 97_000.0, 97_010.0, 96_990.0, 97_005.0, 10.0, buy, sell)


def make_market_db(
    path: Path,
    *,
    version: int = 2,
    bars: Sequence[BarRow] = (),
    buckets: Sequence[tuple[object, ...]] = (),
    liqs: Sequence[tuple[object, ...]] = (),
    ddl: str = MARKET_DDL,
) -> Path:
    """建一份 WAL 模式的行情库并写入给定的行；写完即关闭（等同 market 正常退出）。"""
    raw = sqlite3.connect(path)
    raw.execute("PRAGMA journal_mode=WAL")
    raw.executescript(ddl)
    raw.execute(f"PRAGMA user_version = {version}")
    raw.executemany("INSERT INTO bars_1m VALUES (?,?,?,?,?,?,?,?,?,?,?)", bars)
    raw.executemany("INSERT INTO trade_buckets VALUES (?,?,?,?,?,?,?,?)", buckets)
    raw.executemany("INSERT INTO liq_buckets VALUES (?,?,?,?,?,?,?,?)", liqs)
    raw.commit()
    raw.close()
    return path


def url_of(path: Path) -> str:
    """SQLAlchemy 写法的地址，与 `CHAIN_MARKET_DB_URL` 相同。"""
    return f"sqlite:///{path}"
