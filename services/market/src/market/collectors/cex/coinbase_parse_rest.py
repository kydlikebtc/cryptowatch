"""Coinbase Exchange REST 响应的纯解析函数（candles、ticker、book、trades）。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final

from market.collectors.cex.common_rest import (
    RawLevel,
    as_list,
    as_mapping,
    build_bar_1m,
    need_float,
    need_int,
    need_positive,
)
from market.domain import Bar1m
from market.domain_p6 import TradePrint
from netkit import ResponseFormatError

__all__ = ["parse_book_side", "parse_candles_1m", "parse_iso_ms", "parse_ticker", "parse_trades"]

# K 线数组的列：开盘时刻（秒）、低、高、开、收、成交量（base 币）。
_C_TIME_S: Final = 0
_C_LOW: Final = 1
_C_HIGH: Final = 2
_C_OPEN: Final = 3
_C_CLOSE: Final = 4
_C_VOLUME: Final = 5
_C_COLUMNS: Final = 6
_MS_PER_S: Final = 1000
_LEVEL_MIN_COLUMNS: Final = 2
_TAKER_BUY_BY_MAKER_SIDE: Final[Mapping[object, bool]] = {"sell": True, "buy": False}
"""`side` 是**挂单方**的方向：挂的是卖单，就是有人主动买。"""


def parse_candles_1m(body: object, symbol: str) -> list[Bar1m]:
    """K 线数组（降序，列为 时刻 / 低 / 高 / 开 / 收 / 量）→ `Bar1m`；REST 不带主动买卖量。"""
    what = "coinbase candles"
    bars: list[Bar1m] = []
    for row in as_list(body, what):
        columns = as_list(row, what)
        if len(columns) < _C_COLUMNS:
            raise ResponseFormatError(f"{what}: 每行应有 {_C_COLUMNS} 列，实际 {len(columns)} 列")
        bars.append(
            build_bar_1m(
                "coinbase",
                "spot",
                symbol,
                open_ms=need_int(columns[_C_TIME_S], what) * _MS_PER_S,
                ohlc=(columns[_C_OPEN], columns[_C_HIGH], columns[_C_LOW], columns[_C_CLOSE]),
                vol_base=columns[_C_VOLUME],
            )
        )
    return bars


def parse_iso_ms(value: object, what: str) -> int:
    """ISO 8601 时刻（Coinbase 给到纳秒，如 `2026-12-19T05:40:30.160927451Z`）→ UTC 毫秒。"""
    if not isinstance(value, str):
        raise ResponseFormatError(f"{what}: 期望时间字符串，实际是 {value!r}")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ResponseFormatError(f"{what}: 无法解析时间 {value!r}") from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return int(moment.timestamp() * _MS_PER_S)


def parse_ticker(body: Mapping[str, Any]) -> tuple[float, int]:
    """`ticker` → (最新成交价, 成交时刻)。"""
    what = "coinbase ticker"
    return (
        need_positive(body.get("price"), f"{what} price"),
        parse_iso_ms(body.get("time"), f"{what} time"),
    )


def parse_book_side(body: Mapping[str, Any], side: str) -> list[RawLevel]:
    """`book?level=2` 的一侧：`[[价格, 该价位总量, 订单数], …]`。"""
    what = f"coinbase book {side}"
    levels: list[RawLevel] = []
    for row in as_list(body.get(side), what):
        columns = as_list(row, what)
        if len(columns) < _LEVEL_MIN_COLUMNS:
            raise ResponseFormatError(f"{what}: 每档至少应有价格与数量两列")
        levels.append((need_positive(columns[0], what), need_float(columns[1], what)))
    return levels


def parse_trades(body: object) -> tuple[TradePrint, ...]:
    """`trades`（按编号降序）→ 升序的逐笔成交。"""
    what = "coinbase trades"
    prints: list[TradePrint] = []
    for row in as_list(body, what):
        item = as_mapping(row, what)
        taker_buy = _TAKER_BUY_BY_MAKER_SIDE.get(item.get("side"))
        if taker_buy is None:
            raise ResponseFormatError(f"{what}: 未知的 side {item.get('side')!r}")
        prints.append(
            TradePrint(
                trade_id=need_int(item.get("trade_id"), f"{what} trade_id"),
                ts_ms=parse_iso_ms(item.get("time"), f"{what} time"),
                base=need_positive(item.get("size"), f"{what} size"),
                taker_buy=taker_buy,
            )
        )
    return tuple(sorted(prints, key=lambda trade: trade.trade_id))
