"""Bybit USDT 永续强平流（V5 公共 WS，`allLiquidation.<symbol>`）。

对照官方文档（bybit-exchange.github.io/docs/v5/websocket/public/all-liquidation 与 changelog，
2026-12-23 核实）：

- 地址同成交流 `wss://stream.bybit.com/v5/public/linear`；
  订阅 `{"op":"subscribe","args":["allLiquidation.BTCUSDT"]}`，
  应答 `{"success":true,"op":"subscribe",…}`；
  心跳 `{"op":"ping"}`，应答 `ret_msg="pong"`（订阅应答、心跳应答、订阅被拒三种报文已实录）。
- **是全量、不是抽样**：文档写明该主题推送 Bybit 上发生的全部强平，推送间隔 500ms。
  旧主题 `liquidation.<symbol>`（每秒只推一条）已在 2025-02-20 的更新日志里标为弃用，
  文档页也已撤下，不能再用。所以每个桶 `lower_bound=False`。
- 报文 `{"topic":"allLiquidation.BTCUSDT","type":"snapshot","ts":…,"data":[{…}, …]}`，
  `data` 是数组，每个元素：`T` 时间(ms)、`s` 合约名、`S` **仓位方向**、`v` 成交量、`p` 破产价。
- 方向与币安相反：`S` 是被强平**仓位**的方向，文档原文说明收到 `Buy` 表示多头被强平。
- 金额口径：`v × p`（USDT 永续的 `v` 是标的币数量；`p` 是破产价，不是成交均价——该主题不给均价）。

强平数据报文没能实录到（三次各约 30 秒，所订标的期间都没有强平），上面的字段结构取自官方文档的
示例；多空方向的含义按文档原文实现，未能用实录数据交叉验证。

报文不带 id：同一条报文里可以有两笔时间、方向、数量都相同的强平，所以去重标识用
「报文时间 + 数组下标 + 成交时间」，只防同一条报文被重复送达。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Final

from common.clock import Clock
from market.collectors.cex.bybit_ws import BYBIT_LINEAR_WS_URL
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

__all__ = ["BybitLiqCodec", "bybit_liq_stream"]

_TOPIC_PREFIX: Final = "allLiquidation."
_LONG_SIDE: Final[Mapping[str, bool]] = {"Buy": True, "Sell": False}
"""仓位方向 → 被强平的是否是多头。"""


class BybitLiqCodec:
    """Bybit `allLiquidation.<symbol>` 的协议细节。"""

    def __init__(self, *, url: str = BYBIT_LINEAR_WS_URL, quote: str = "USDT") -> None:
        self._url = url
        self._quote = quote

    @property
    def venue(self) -> Venue:
        return "bybit"

    @property
    def lower_bound(self) -> bool:
        """全量推送，不是下限估计。"""
        return False

    @property
    def heartbeat(self) -> str:
        return json.dumps({"op": "ping"}, separators=(",", ":"))

    def url(self, symbol: str) -> str:
        return self._url

    def topic(self, symbol: str) -> str:
        return f"{_TOPIC_PREFIX}{symbol}{self._quote}"

    def subscribe_messages(self, symbol: str) -> tuple[str, ...]:
        request = {"op": "subscribe", "args": [self.topic(symbol)]}
        return (json.dumps(request, separators=(",", ":")),)

    def decode(self, text: str, symbol: str) -> LiqDecoded:
        body = parse_json_object(text)
        if "topic" in body:
            if body["topic"] != self.topic(symbol):
                return Ignored()
            return LiqBatch(_events(body.get("data"), body.get("ts")))
        if body.get("op") == "subscribe":
            if body.get("success") is True:
                return Subscribed()
            return Rejected(f"订阅被拒: {body.get('ret_msg')!s:.120}")
        return Ignored()


def _events(data: object, message_ts: object) -> tuple[LiqEvent, ...]:
    if not isinstance(data, list):
        raise ResponseFormatError("allLiquidation 的 data 不是数组")
    return tuple(_event(row, index, message_ts) for index, row in enumerate(data))


def _event(row: object, index: int, message_ts: object) -> LiqEvent:
    if not isinstance(row, dict):
        raise ResponseFormatError("allLiquidation 的强平不是对象")
    long_side = _LONG_SIDE.get(str(row.get("S")))
    if long_side is None:
        raise ResponseFormatError(f"仓位方向非法: S={row.get('S')!r}")
    ts_ms = to_int(row, "T")
    return LiqEvent(
        event_id=f"{message_ts}:{index}:{ts_ms}",
        ts_ms=ts_ms,
        usd=_notional(row),
        long_side=long_side,
    )


def _notional(row: Mapping[str, Any]) -> float:
    """名义金额：成交量（标的币）× 破产价。"""
    return to_float(row, "v") * to_float(row, "p")


def bybit_liq_stream(
    settings: Settings,
    clock: Clock,
    *,
    connect: WsConnect | None = None,
    agg: LiqAggConfig | None = None,
) -> WsLiqStream:
    """按运行配置组装 Bybit 强平流；`connect` 缺省用真实的 `websockets` 传输。"""
    config = WsConfig.from_settings(settings, app_heartbeat=True)
    return WsLiqStream(
        BybitLiqCodec(),
        connect=connect or websockets_connect(config),
        config=config,
        clock=clock,
        agg=agg,
    )
