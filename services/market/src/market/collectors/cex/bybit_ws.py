"""Bybit USDT 永续成交流（V5 公共 WS）。

对照官方文档（bybit-exchange.github.io/docs/v5，2026-12 核实并实录）：

- 地址 `wss://stream.bybit.com/v5/public/linear`；
  订阅 `{"op":"subscribe","args":["publicTrade.BTCUSDT"]}`，
  应答 `{"success":true,"op":"subscribe",...}`。
- 心跳：每 20 秒发 `{"op":"ping"}`，应答 `{"success":true,"ret_msg":"pong","op":"ping"}`。
- 成交报文 `{"topic":"publicTrade.BTCUSDT","type":"snapshot","ts":...,"data":[...]}`，
  `data` 按撮合时间升序，
  一条报文最多 1024 笔。字段：`T` 成交时间(ms)、`S` **taker 方向**（Buy / Sell）、`v` 成交量
  （USDT 永续为标的币数量）、`i` 成交 id（UUID）、`BT` 是否大宗成交、`seq` 跨序号（多条报文可相同，
  **不连续**，不能用来查缺口）。
- 限制：同一域名 5 分钟内建连不超过 500 次；断线后尽快重连。

没有连续序号，所以缺口只能按「断线区间」判定；去重靠成交 id。大宗成交（`BT=true`）是场外协商成交，
不代表盘口上的主动买卖，不计入。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Final

from common.clock import Clock
from market.collectors.cex.trade_agg import AggConfig, Trade
from market.collectors.cex.trades_ws import (
    Decoded,
    Ignored,
    Rejected,
    Subscribed,
    TradeBatch,
    WsTradeStream,
    parse_json_object,
    to_float,
    to_int,
)
from market.collectors.cex.transport_ws import WsConfig, WsConnect, websockets_connect
from market.config import Settings
from market.domain import MarketKind, Venue
from netkit import ResponseFormatError

__all__ = ["BYBIT_LINEAR_WS_URL", "BybitTradeCodec", "bybit_trade_stream"]

BYBIT_LINEAR_WS_URL: Final = "wss://stream.bybit.com/v5/public/linear"
_TOPIC_PREFIX: Final = "publicTrade."
_SIDES: Final[Mapping[str, bool]] = {"Buy": True, "Sell": False}


class BybitTradeCodec:
    """Bybit `publicTrade.<symbol>` 的协议细节。"""

    def __init__(self, *, url: str = BYBIT_LINEAR_WS_URL, quote: str = "USDT") -> None:
        self._url = url
        self._quote = quote

    @property
    def venue(self) -> Venue:
        return "bybit"

    @property
    def market(self) -> MarketKind:
        return "perp"

    @property
    def url(self) -> str:
        return self._url

    @property
    def heartbeat(self) -> str | None:
        return json.dumps({"op": "ping"}, separators=(",", ":"))

    def topic(self, symbol: str) -> str:
        return f"{_TOPIC_PREFIX}{symbol}{self._quote}"

    def subscribe_messages(self, symbol: str) -> tuple[str, ...]:
        request = {"op": "subscribe", "args": [self.topic(symbol)]}
        return (json.dumps(request, separators=(",", ":")),)

    async def prepare(self, symbol: str) -> None:
        """Bybit 的成交量已是标的币数量，无需准备。"""

    def decode(self, text: str, symbol: str) -> Decoded:
        body = parse_json_object(text)
        if "topic" in body:
            if body["topic"] != self.topic(symbol):
                return Ignored()
            return TradeBatch(_trades(body.get("data")))
        if body.get("op") == "subscribe":
            if body.get("success") is True:
                return Subscribed()
            return Rejected(f"订阅被拒: {body.get('ret_msg')!s:.120}")
        return Ignored()


def _trades(data: object) -> tuple[Trade, ...]:
    if not isinstance(data, list):
        raise ResponseFormatError("publicTrade 的 data 不是数组")
    return tuple(_trade(row) for row in data if _is_book_trade(row))


def _is_book_trade(row: object) -> bool:
    if not isinstance(row, dict):
        raise ResponseFormatError("publicTrade 的成交不是对象")
    return row.get("BT") is not True


def _trade(row: Mapping[str, Any]) -> Trade:
    side = _SIDES.get(str(row.get("S")))
    trade_id = row.get("i")
    if side is None or not isinstance(trade_id, str) or not trade_id:
        raise ResponseFormatError(f"成交方向或 id 非法: S={row.get('S')!r} i={trade_id!r}")
    return Trade(trade_id=trade_id, ts_ms=to_int(row, "T"), base=to_float(row, "v"), taker_buy=side)


def bybit_trade_stream(
    settings: Settings,
    clock: Clock,
    *,
    connect: WsConnect | None = None,
    agg: AggConfig | None = None,
) -> WsTradeStream:
    """按运行配置组装 Bybit 永续成交流；`connect` 缺省用真实的 `websockets` 传输。"""
    config = WsConfig.from_settings(settings, app_heartbeat=True)
    return WsTradeStream(
        BybitTradeCodec(),
        connect=connect or websockets_connect(config),
        config=config,
        clock=clock,
        agg=agg,
    )
