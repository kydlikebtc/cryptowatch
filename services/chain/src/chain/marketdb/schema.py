"""只读市场库的读契约 v1（规格 2.5）：最低版本、允许读的表与列、各条查询语句。

`market` 那边有对应的守护测试（`services/market/tests/test_chain_read_contract.py`）：改了这三张表的
列名或把版本号改低，那条测试会先失败。这里要多读一列时，两边一起改。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

__all__ = [
    "BARS_SQL",
    "CONTEXT_KEY",
    "CONTEXT_SQL",
    "LATEST_BAR_SQL",
    "LATEST_PRIMARY_BAR_SQL",
    "LIQ_SQL",
    "MIN_USER_VERSION",
    "OPTIONAL_COLUMNS",
    "REQUIRED_COLUMNS",
]

MIN_USER_VERSION: Final = 2
"""`market.db` 的 `PRAGMA user_version` 下限；更高的版本只要列还在就能读。"""

REQUIRED_COLUMNS: Final[Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {
        "bars_1m": (
            "venue", "market", "symbol", "open_ms", "open", "high", "low", "close",
            "vol_base", "buy_base", "sell_base",
        ),
        "trade_buckets": (
            "venue", "market", "symbol", "open_ms", "buy_base", "sell_base", "trades", "complete",
        ),
        "liq_buckets": (
            "venue", "symbol", "open_ms", "long_usd", "short_usd", "events", "complete",
            "lower_bound",
        ),
    }
)  # fmt: skip
"""必须有的表与列，缺一个整库就按不可用处理。

连同 `OPTIONAL_COLUMNS`，只许读这些表与列（有测试用 SQLite 的授权回调核对）。
"""

OPTIONAL_COLUMNS: Final[Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {"p4_kv": ("key", "value")}
)
"""有就读、没有也不影响其他读法的表：旧版行情库没有 `p4_kv`，那时只是没有上下文句。"""

CONTEXT_KEY: Final = "sentinel.context"
"""行情服务每轮写入上下文句的键；形状见 `chain.marketdb.context`。"""

CONTEXT_SQL: Final = 'SELECT value FROM p4_kv WHERE "key" = ?'

# 买卖量两列取自同一个来源：条自己的（两列都有才算有），否则同分钟 complete=1 的成交流桶，
# 仍没有则两列都为 NULL。桶里一笔成交都没有、K 线却有量的不算：那是主机休眠之类的空档留下的假 0，
# 与行情服务自己读这张表时的规则相同（`market.storage.bars`）。
BARS_SQL: Final = """
SELECT b.venue, b.market, b.symbol, b.open_ms, b.open, b.high, b.low, b.close, b.vol_base,
       CASE WHEN b.buy_base IS NOT NULL AND b.sell_base IS NOT NULL
            THEN b.buy_base ELSE t.buy_base END,
       CASE WHEN b.buy_base IS NOT NULL AND b.sell_base IS NOT NULL
            THEN b.sell_base ELSE t.sell_base END
FROM bars_1m AS b
LEFT JOIN trade_buckets AS t
  ON t.venue = b.venue AND t.market = b.market AND t.symbol = b.symbol
 AND t.open_ms = b.open_ms AND t.complete = 1 AND (t.trades > 0 OR b.vol_base = 0)
WHERE b.venue = ? AND b.market = ? AND b.symbol = ? AND b.open_ms >= ? AND b.open_ms < ?
ORDER BY b.open_ms
"""

LIQ_SQL: Final = """
SELECT venue, symbol, open_ms, long_usd, short_usd, complete, lower_bound
FROM liq_buckets
WHERE symbol = ? AND open_ms >= ? AND open_ms < ? AND venue IN (?, ?, ?)
ORDER BY open_ms, venue
"""

LATEST_BAR_SQL: Final = """
SELECT MAX(open_ms) FROM bars_1m WHERE venue = ? AND market = ? AND symbol = ?
"""

LATEST_PRIMARY_BAR_SQL: Final = """
SELECT MAX(open_ms) FROM bars_1m WHERE venue = 'binance' AND market = 'perp'
"""
"""健康判断用：币安永续最新一根（不限标的——端口的 `health()` 不带标的参数）。"""
