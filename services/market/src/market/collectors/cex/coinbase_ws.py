"""Coinbase Exchange 现货成交流（公开行情 WS，无需鉴权）。

对照官方文档（docs.cdp.coinbase.com/exchange/websocket-feed，2026-12 核实并实录）：

- 地址 `wss://ws-feed.exchange.coinbase.com`；建连后 5 秒内必须发订阅，否则被断开。
  订阅 `{"type":"subscribe","product_ids":["BTC-USD"],"channels":["matches","heartbeat"]}`，
  应答 `{"type":"subscriptions",...}`。
- `matches` 频道：订阅后第一条是 `last_match`（订阅前的最后一笔，不属于我们的窗口），
  之后是 `match`。字段：`trade_id`（整数，按产品逐笔 +1，实录 220 笔无跳号）、
  `size`（标的币数量）、`time`（ISO 8601，微秒）、
  `side` 是 **maker 方向**：`sell` = 卖单被吃 = taker 买入，`buy` = taker 卖出。
  文档明示该频道可能丢消息，所以用 `trade_id` 的连续性查缺口。
- `heartbeat` 频道每秒一条，用作连接保活判定（文档没有应用层 ping 的要求）。
- 出错时推 `{"type":"error","message":...,"reason":...}`。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from common.clock import Clock
from market.collectors.cex.trade_agg import AggConfig, Trade
from market.collectors.cex.trades_ws import (
    Decoded,
    Ignored,
    Rejected,
    SeqAnchor,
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

__all__ = ["COINBASE_WS_URL", "CoinbaseTradeCodec", "coinbase_trade_stream"]

COINBASE_WS_URL: Final = "wss://ws-feed.exchange.coinbase.com"
_MAKER_SIDE_TO_TAKER_BUY: Final[Mapping[str, bool]] = {"sell": True, "buy": False}
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_ONE_MS: Final = timedelta(milliseconds=1)


class CoinbaseTradeCodec:
    """Coinbase `matches` 频道的协议细节。"""

    def __init__(self, *, url: str = COINBASE_WS_URL, quote: str = "USD") -> None:
        self._url = url
        self._quote = quote

    @property
    def venue(self) -> Venue:
        return "coinbase"

    @property
    def market(self) -> MarketKind:
        return "spot"

    @property
    def url(self) -> str:
        return self._url

    @property
    def heartbeat(self) -> str | None:
        return None

    def product_id(self, symbol: str) -> str:
        return f"{symbol}-{self._quote}"

    def subscribe_messages(self, symbol: str) -> tuple[str, ...]:
        request = {
            "type": "subscribe",
            "product_ids": [self.product_id(symbol)],
            "channels": ["matches", "heartbeat"],
        }
        return (json.dumps(request, separators=(",", ":")),)

    async def prepare(self, symbol: str) -> None:
        """现货成交量已是标的币数量，无需准备。"""

    def decode(self, text: str, symbol: str) -> Decoded:
        body = parse_json_object(text)
        kind = body.get("type")
        if kind == "subscriptions":
            return Subscribed()
        if kind == "error":
            detail = f"{body.get('message')!s:.80} {body.get('reason') or ''!s:.80}".strip()
            return Rejected(f"订阅被拒: {detail}")
        if kind not in ("match", "last_match") or body.get("product_id") != self.product_id(symbol):
            return Ignored()
        trade = _trade(body)
        if kind == "last_match":
            return SeqAnchor(seq=int(trade.trade_id), ts_ms=trade.ts_ms)
        return TradeBatch((trade,))


def _trade(row: Mapping[str, Any]) -> Trade:
    taker_buy = _MAKER_SIDE_TO_TAKER_BUY.get(str(row.get("side")))
    if taker_buy is None:
        raise ResponseFormatError(f"match 的 side 非法: {row.get('side')!r}")
    trade_id = to_int(row, "trade_id")
    return Trade(
        trade_id=str(trade_id),
        ts_ms=_iso_to_ms(row.get("time")),
        base=to_float(row, "size"),
        taker_buy=taker_buy,
        seq_first=trade_id,
        seq_last=trade_id,
    )


def _iso_to_ms(raw: object) -> int:
    """`2026-12-19T05:42:34.538424Z` → UTC 毫秒（向下取整）。"""
    if not isinstance(raw, str):
        raise ResponseFormatError(f"match 的 time 不是字符串: {raw!r}")
    try:
        moment = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ResponseFormatError(f"match 的 time 不是 ISO 8601: {raw!r}") from exc
    if moment.tzinfo is None:
        raise ResponseFormatError(f"match 的 time 缺时区: {raw!r}")
    return (moment - _EPOCH) // _ONE_MS


def coinbase_trade_stream(
    settings: Settings,
    clock: Clock,
    *,
    connect: WsConnect | None = None,
    agg: AggConfig | None = None,
) -> WsTradeStream:
    """按运行配置组装 Coinbase 现货成交流；`connect` 缺省用真实的 `websockets` 传输。"""
    config = WsConfig.from_settings(settings, app_heartbeat=False)
    return WsTradeStream(
        CoinbaseTradeCodec(),
        connect=connect or websockets_connect(config),
        config=config,
        clock=clock,
        agg=agg,
    )
