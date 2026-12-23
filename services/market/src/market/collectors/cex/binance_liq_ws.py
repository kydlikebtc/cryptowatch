"""币安 U 本位永续强平流（`<symbol>@forceOrder`）。

对照官方文档（developers.binance.com 的 Futures (USDⓈ-M) WebSocket Market Streams，
2026-12-23 核实并实录）：

- 强平流属于 Market 路由：`wss://fstream.binance.com/market/ws/btcusdt@forceOrder`（流名小写）。
  旧的无路由地址只剩 Public 路由的数据，2026-04-23 起已下线。
- **只是下限估计**：文档原文为每个标的在 1000ms 内只把**最大的一条**强平单作为快照推送
  （2026-04-10 起由「最新的一条」改为「最大的一条」），这 1 秒里其余的强平单不会出现；
  1 秒内没有强平就什么都不推。所以每个桶 `lower_bound=True`。
- 报文 `{"e":"forceOrder","E":事件时间,"o":{…}}`，`o` 里：`s` 合约名、`S` **强平单的方向**
  （SELL / BUY）、`q` 委托量、`p` 委托价、`ap` 成交均价、`z` 累计成交量、`l` 末笔成交量、
  `X` 订单状态、`T` 成交时间(ms)。实录里另有 `ps`、`st`（`st=1` 为 U 本位），不使用。
  U 本位合约的数量单位是标的币。
- 方向：强平单是把被强平仓位平掉的那张单，卖单（SELL）平的是多头、买单（BUY）平的是空头。
  文档对 `S` 只写了「Side」，这层对应关系是按强平单的定义推得的；实录的三条卖单出现在
  价格下跌过程中，与之相符。
- 金额口径：`z × ap`（实际成交的名义金额）；累计成交量或均价为 0（尚未成交）时退回 `q × p`。
- 流名写在地址里，建连即订阅、没有订阅应答。这里建连后发一次
  `{"method":"LIST_SUBSCRIPTIONS","id":1}`，应答 `{"result":["btcusdt@forceOrder"],"id":1}`
  当作订阅确认；之后每个心跳间隔再发一次（`id=2`），既判活又复核订阅还在。
  该方法与应答格式见文档 Live Subscribing/Unsubscribing to streams；错误应答带 `code` / `msg`。
- 连接规则：单条连接最长 24 小时；服务端每 3 分钟发 ping 帧（`websockets` 自动回 pong）；
  每条连接每秒最多发 10 条消息（这里每个心跳间隔才发 1 条）。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Final

from common.clock import Clock
from market.collectors.cex.binance_ws import BINANCE_USDM_MARKET_WS_URL
from market.collectors.cex.liq_agg import LiqAggConfig, LiqEvent
from market.collectors.cex.liq_ws import LiqBatch, LiqDecoded, WsLiqStream
from market.collectors.cex.trades_ws import (
    Ignored,
    Rejected,
    Subscribed,
    parse_json_object,
    to_float,
    to_int,
)
from market.collectors.cex.transport_ws import WsConfig, WsConnect, websockets_connect
from market.config import Settings
from market.domain import Venue
from netkit import ResponseFormatError

__all__ = ["BinanceLiqCodec", "binance_liq_stream"]

_EVENT: Final = "forceOrder"
_METHOD_LIST: Final = "LIST_SUBSCRIPTIONS"
_ID_SUBSCRIBE: Final = 1
_ID_HEARTBEAT: Final = 2
_LONG_SIDE: Final[Mapping[str, bool]] = {"SELL": True, "BUY": False}
"""强平单方向 → 被强平的是否是多头。"""
_REASON_CHARS: Final = 120


def _request(request_id: int) -> str:
    return json.dumps({"method": _METHOD_LIST, "id": request_id}, separators=(",", ":"))


class BinanceLiqCodec:
    """币安 `<symbol>@forceOrder` 的协议细节。"""

    def __init__(self, *, base_url: str = BINANCE_USDM_MARKET_WS_URL, quote: str = "USDT") -> None:
        self._base_url = base_url.rstrip("/")
        self._quote = quote

    @property
    def venue(self) -> Venue:
        return "binance"

    @property
    def lower_bound(self) -> bool:
        """每个标的每秒只推最大的一条：下限估计。"""
        return True

    @property
    def heartbeat(self) -> str:
        return _request(_ID_HEARTBEAT)

    def stream(self, symbol: str) -> str:
        return f"{symbol.lower()}{self._quote.lower()}@{_EVENT}"

    def url(self, symbol: str) -> str:
        return f"{self._base_url}/{self.stream(symbol)}"

    def subscribe_messages(self, symbol: str) -> tuple[str, ...]:
        return (_request(_ID_SUBSCRIBE),)

    def decode(self, text: str, symbol: str) -> LiqDecoded:
        body = parse_json_object(text)
        if body.get("e") == _EVENT:
            return self._order(body.get("o"), symbol)
        if "result" in body:
            return self._listing(body["result"], symbol)
        refusal = _refusal(body)
        return Rejected(refusal) if refusal is not None else Ignored()

    def _listing(self, result: object, symbol: str) -> LiqDecoded:
        """`LIST_SUBSCRIPTIONS` 的应答是流名数组；其他请求的应答 `result` 为 null。"""
        if not isinstance(result, list):
            return Ignored()
        stream = self.stream(symbol)
        return Subscribed() if stream in result else Rejected(f"订阅列表里没有 {stream}")

    def _order(self, order: object, symbol: str) -> LiqDecoded:
        if not isinstance(order, dict):
            raise ResponseFormatError("forceOrder 的 o 不是对象")
        if order.get("s") != f"{symbol}{self._quote}":
            return Ignored()
        long_side = _LONG_SIDE.get(str(order.get("S")))
        if long_side is None:
            raise ResponseFormatError(f"强平单方向非法: S={order.get('S')!r}")
        ts_ms = to_int(order, "T")
        event_id = f"{ts_ms}:{order.get('S')}:{order.get('q')}:{order.get('p')}"
        event = LiqEvent(event_id=event_id, ts_ms=ts_ms, usd=_notional(order), long_side=long_side)
        return LiqBatch((event,))


def _notional(order: Mapping[str, Any]) -> float:
    """名义金额：累计成交量 × 成交均价；尚未成交时退回委托量 × 委托价。"""
    filled = to_float(order, "z", positive=False)
    average = to_float(order, "ap", positive=False)
    if filled > 0 and average > 0:
        return filled * average
    return to_float(order, "q") * to_float(order, "p")


def _refusal(body: Mapping[str, Any]) -> str | None:
    """请求被拒的应答（`{"code":…,"msg":…}`，有的包在 `error` 里）→ 简短原因。"""
    error = body.get("error")
    detail = error if isinstance(error, dict) else body
    if "code" not in detail:
        return None
    return f"请求被拒: {detail.get('code')} {detail.get('msg')!s:.{_REASON_CHARS}}"


def binance_liq_stream(
    settings: Settings,
    clock: Clock,
    *,
    connect: WsConnect | None = None,
    agg: LiqAggConfig | None = None,
) -> WsLiqStream:
    """按运行配置组装币安强平流；`connect` 缺省用真实的 `websockets` 传输。"""
    config = WsConfig.from_settings(settings, app_heartbeat=True)
    return WsLiqStream(
        BinanceLiqCodec(),
        connect=connect or websockets_connect(config),
        config=config,
        clock=clock,
        agg=agg,
    )
