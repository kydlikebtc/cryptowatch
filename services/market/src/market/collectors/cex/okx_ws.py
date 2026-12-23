"""OKX USDT 永续成交流（V5 公共 WS）与合约面值加载。

对照官方文档（www.okx.com/docs-v5，2026-12 核实并实录）：

- 地址 `wss://ws.okx.com/ws/v5/public`（443 端口；实录时 8443 端口会推 64010「即将下线」提示）。
  订阅 `{"op":"subscribe","args":[{"channel":"trades","instId":"BTC-USDT-SWAP"}]}`，
  应答 `{"event":"subscribe",...}`，
  失败 `{"event":"error","code":...,"msg":...}`。
- 心跳：30 秒内没有订阅或没有数据推送连接会被断开；发送文本 `ping`，应答文本 `pong`。
- `trades` 频道按「taker 订单 + 成交价 + 来源」聚合：`tradeId` 是聚合里最后一笔的 id，
  `count` 是聚合笔数
  （即覆盖 `tradeId − count + 1 … tradeId`，实录 235 条 / 475 笔无跳号），`side` 是 **taker 方向**，
  `ts` 成交时间(ms)，`sz` 对合约是**张数**（可为小数）。
- 张数换算：`GET /api/v5/public/instruments?instType=SWAP&instId=...`（限流 20 次 / 2 秒）的 `ctVal`
  对正向合约以标的币计（BTC-USDT-SWAP 为 0.01 BTC），标的币数量 = `sz × ctVal × ctMult`。
- 限制：每 IP 每秒建连 3 次；每条连接每小时订阅 / 退订 / 登录合计 480 次。
- `{"event":"notice","code":"64008"}`：服务升级，60 秒后断开，应主动重连。
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final

from common.clock import Clock
from common.logging import get_logger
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
from market.collectors.cex.transport_ws import (
    AUX_GROUP,
    WsConfig,
    WsConnect,
    aux_http_client,
    websockets_connect,
)
from market.config import Settings
from market.domain import MarketKind, Venue
from netkit import CollectorError, ExchangeApiError, HttpClient, ResponseFormatError

__all__ = [
    "OKX_INSTRUMENTS_URL",
    "OKX_PUBLIC_WS_URL",
    "ContractSizeLoader",
    "OkxTradeCodec",
    "okx_contract_size_loader",
    "okx_trade_stream",
]

OKX_PUBLIC_WS_URL: Final = "wss://ws.okx.com/ws/v5/public"
OKX_INSTRUMENTS_URL: Final = "https://www.okx.com/api/v5/public/instruments"
_CHANNEL: Final = "trades"
_PONG: Final = "pong"
_NOTICE_UPGRADE: Final = "64008"
_SIDES: Final[Mapping[str, bool]] = {"buy": True, "sell": False}
_log = get_logger(__name__)

ContractSizeLoader = Callable[[str], Awaitable[float]]
"""按合约名（`BTC-USDT-SWAP`）返回一张合约对应的标的币数量；失败抛 `CollectorError`。"""


class OkxTradeCodec:
    """OKX `trades` 频道的协议细节；合约面值在每次建连前刷新。"""

    def __init__(
        self,
        contract_size: ContractSizeLoader,
        *,
        url: str = OKX_PUBLIC_WS_URL,
        quote: str = "USDT",
    ) -> None:
        self._load_size = contract_size
        self._url = url
        self._quote = quote
        self._size: float | None = None

    @property
    def venue(self) -> Venue:
        return "okx"

    @property
    def market(self) -> MarketKind:
        return "perp"

    @property
    def url(self) -> str:
        return self._url

    @property
    def heartbeat(self) -> str | None:
        return "ping"

    def inst_id(self, symbol: str) -> str:
        return f"{symbol}-{self._quote}-SWAP"

    def subscribe_messages(self, symbol: str) -> tuple[str, ...]:
        request = {
            "op": "subscribe",
            "args": [{"channel": _CHANNEL, "instId": self.inst_id(symbol)}],
        }
        return (json.dumps(request, separators=(",", ":")),)

    async def prepare(self, symbol: str) -> None:
        """刷新合约面值；刷新失败但已有旧值时沿用旧值（面值极少变动），否则向上抛。"""
        inst_id = self.inst_id(symbol)
        try:
            self._size = await self._load_size(inst_id)
        except CollectorError as exc:
            if self._size is None:
                raise
            _log.warning("okx_contract_size_stale", inst_id=inst_id, error=str(exc))

    def decode(self, text: str, symbol: str) -> Decoded:
        if text == _PONG:
            return Ignored()
        body = parse_json_object(text)
        event = body.get("event")
        if event is not None:
            return _decode_event(str(event), body)
        arg = body.get("arg")
        if not isinstance(arg, dict) or arg.get("channel") != _CHANNEL:
            return Ignored()
        if arg.get("instId") != self.inst_id(symbol):
            return Ignored()
        data = body.get("data")
        if not isinstance(data, list):
            raise ResponseFormatError("trades 的 data 不是数组")
        if self._size is None:
            raise ResponseFormatError("合约面值尚未加载，无法换算张数")
        return TradeBatch(tuple(_trade(row, self._size) for row in data))


def _decode_event(event: str, body: Mapping[str, Any]) -> Decoded:
    code = str(body.get("code") or "")
    if event == "subscribe":
        return Subscribed()
    if event == "error":
        return Rejected(f"订阅被拒: {code} {body.get('msg')!s:.120}")
    if event == "notice" and code == _NOTICE_UPGRADE:
        return Rejected("服务端升级，连接即将关闭")
    if event == "notice":
        _log.warning("okx_ws_notice", code=code, msg=f"{body.get('msg')!s:.160}")
    return Ignored()


def _trade(row: object, contract_size: float) -> Trade:
    if not isinstance(row, dict):
        raise ResponseFormatError("trades 的成交不是对象")
    side = _SIDES.get(str(row.get("side")))
    if side is None:
        raise ResponseFormatError(f"成交方向非法: {row.get('side')!r}")
    last_id = to_int(row, "tradeId")
    count = to_int(row, "count")
    if count < 1:
        raise ResponseFormatError(f"聚合笔数非法: {count}")
    return Trade(
        trade_id=str(last_id),
        ts_ms=to_int(row, "ts"),
        base=to_float(row, "sz") * contract_size,
        taker_buy=side,
        count=count,
        seq_first=last_id - count + 1,
        seq_last=last_id,
    )


def okx_contract_size_loader(
    http: HttpClient, *, group: str = AUX_GROUP, url: str = OKX_INSTRUMENTS_URL
) -> ContractSizeLoader:
    """用公开的合约信息接口取面值：只接受以标的币计价的正向合约。"""

    async def _load(inst_id: str) -> float:
        body = await http.get_json(url, {"instType": "SWAP", "instId": inst_id}, group=group)
        if not isinstance(body, dict):
            raise ResponseFormatError("instruments 响应不是 JSON 对象")
        if str(body.get("code")) != "0":
            raise ExchangeApiError(
                f"instruments 返回错误: {body.get('msg')!s:.120}",
                path="/api/v5/public/instruments",
                code=str(body.get("code")),
            )
        data = body.get("data")
        if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
            raise ResponseFormatError(f"instruments 没有返回唯一的 {inst_id}")
        return _contract_size(data[0], inst_id)

    return _load


def _contract_size(row: Mapping[str, Any], inst_id: str) -> float:
    base = inst_id.split("-", 1)[0]
    if row.get("instId") != inst_id or row.get("ctType") != "linear" or row.get("ctValCcy") != base:
        raise ResponseFormatError(
            f"{inst_id} 不是以 {base} 计面值的正向合约: "
            f"ctType={row.get('ctType')!r} ctValCcy={row.get('ctValCcy')!r}"
        )
    size = to_float(row, "ctVal") * to_float(row, "ctMult")
    _log.info("okx_contract_size", inst_id=inst_id, base_per_contract=size)
    return size


def okx_trade_stream(
    settings: Settings,
    clock: Clock,
    *,
    connect: WsConnect | None = None,
    contract_size: ContractSizeLoader | None = None,
    agg: AggConfig | None = None,
) -> WsTradeStream:
    """按运行配置组装 OKX 永续成交流。

    `contract_size` 缺省时自建一个只用于合约信息接口的 REST 客户端，随成交流一起关闭。
    """
    config = WsConfig.from_settings(settings, app_heartbeat=True)
    http = None
    if contract_size is None:
        http = aux_http_client(settings, clock, venue="okx", source="okx.ws.instruments")
        contract_size = okx_contract_size_loader(http)
    return WsTradeStream(
        OkxTradeCodec(contract_size),
        connect=connect or websockets_connect(config),
        config=config,
        clock=clock,
        agg=agg,
        on_close=http.aclose if http is not None else None,
    )
