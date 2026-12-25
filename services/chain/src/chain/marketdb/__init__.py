"""只读市场库读取器（规格 2.5）。运行时只用 `open_market_reader`。"""

from __future__ import annotations

from chain.marketdb.connection import UnavailableError, market_db_path
from chain.marketdb.context import ContextNote, ContextReader
from chain.marketdb.reader import DisabledMarketReader, SqliteMarketReader
from chain.ports import MarketReader
from common.clock import Clock
from common.logging import get_logger

__all__ = ["ContextNote", "ContextReader", "open_market_reader"]

_log = get_logger(__name__)


def open_market_reader(db_url: str | None, clock: Clock) -> MarketReader:
    """以只读方式打开行情库；**从不写入**，也不因为库有问题而抛异常。

    `db_url` 为 None、文件不存在、版本或列不符时返回「不可用」的读取器：`health().ok` 为 False、
    `error` 写明原因、读方法返回空。文件后来出现或升级好之后，下一次读取时自动重试打开。
    """
    try:
        path = market_db_path(db_url)
    except UnavailableError as exc:
        _log.warning("market_db_disabled", reason=str(exc))
        return DisabledMarketReader(str(exc))
    return SqliteMarketReader(path, clock)
