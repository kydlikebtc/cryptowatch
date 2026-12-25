"""读契约守护（P3 规格 1.3、2.5）：持仓服务 `chain` 以只读方式直接读行情库的这三张表，
外加键值表 `p4_kv` 里的一个键（`sentinel.context`，可以没有）。

这里失败说明改动会让 `chain` 读不到数据：
- 只是给表**加列**：对方不受影响，把新列补进下面的清单即可；
- 改名、删列、改含义，或把 `user_version` 调低：先和 `chain` 的读取器
  （`services/chain/src/chain/marketdb/schema.py`）一起改，再动这里。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Connection

from market.domain import Bar1m, TradeBucket
from market.domain_p2 import LiqBucket
from market.p4.models import KvRow
from market.storage.engine import create_db_engine
from market.storage.migrate import schema_version
from market.storage.repo import MarketRepo

T0 = 1_797_984_000_000
MIN_USER_VERSION = 2
# 表 → 全部列名（声明顺序）。`chain` 按列名读，不依赖顺序。
CONTRACT: dict[str, tuple[str, ...]] = {
    "bars_1m": (
        "venue", "market", "symbol", "open_ms", "open", "high", "low", "close", "vol_base",
        "buy_base", "sell_base",
    ),
    "trade_buckets": (
        "venue", "market", "symbol", "open_ms", "buy_base", "sell_base", "trades", "complete",
    ),
    "liq_buckets": (
        "venue", "symbol", "open_ms", "long_usd", "short_usd", "events", "complete", "lower_bound",
    ),
}  # fmt: skip


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[Connection]:
    """一份由行情服务自己建出来、三张表各有一行的库。"""
    engine = create_db_engine(f"sqlite:///{tmp_path / 'market.db'}")
    repo = MarketRepo(engine)
    repo.upsert_bars_1m([Bar1m("okx", "perp", "BTC", T0, 1.0, 2.0, 0.5, 1.5, 10.0)])
    repo.upsert_trade_buckets([TradeBucket("okx", "perp", "BTC", T0, 6.0, 4.0, 3, complete=True)])
    repo.upsert_liq_buckets(
        [LiqBucket("binance", "BTC", T0, 5.0, 7.0, 2, complete=False, lower_bound=True)]
    )
    with engine.connect() as connection:
        yield connection
    repo.close()


def test_schema_version_is_new_enough(conn: Connection) -> None:
    assert schema_version(conn) >= MIN_USER_VERSION


@pytest.mark.parametrize("table", sorted(CONTRACT))
def test_column_names_are_unchanged(conn: Connection, table: str) -> None:
    rows = conn.exec_driver_sql(f"PRAGMA table_info({table})")
    assert tuple(row[1] for row in rows) == CONTRACT[table]


def test_the_key_value_table_keeps_its_columns() -> None:
    """上下文句存在 `p4_kv`（P6 规格 4.3）；它由另一套建表逻辑建出来，所以直接核对表定义。"""
    assert KvRow.__tablename__ == "p4_kv"
    assert {"key", "value"} <= set(KvRow.__table__.columns.keys())


def test_values_keep_their_storage_format(conn: Connection) -> None:
    """对方用原生 SQL 读：布尔存 0 / 1，时刻是毫秒整数，没有买卖量的条存 NULL。"""
    bar = conn.exec_driver_sql("SELECT open_ms, buy_base, sell_base FROM bars_1m").one()
    assert tuple(bar) == (T0, None, None)
    bucket = conn.exec_driver_sql("SELECT open_ms, buy_base, complete FROM trade_buckets").one()
    assert tuple(bucket) == (T0, 6.0, 1)
    liq = conn.exec_driver_sql("SELECT long_usd, short_usd, complete, lower_bound FROM liq_buckets")
    assert tuple(liq.one()) == (5.0, 7.0, 0, 1)
