"""三所成交流的协议细节：地址、订阅、心跳、报文 → `Print`。

对照官方文档（2026-12-23 核对）并用真实报文录制夹具：

- **币安 U 本位** `<symbol>@aggTrade`：地址 `wss://fstream.binance.com/market/ws/<流名>`
  （Market 路由，流名小写；不带路由的旧地址收不到数据）。每 100ms 推送，按价格与主动方向聚合，
  不含保险基金与 ADL 成交。`T` 成交时间、`p` 价、`q` 量（币，含 RPI 单；`nq` 不含）、
  `m` 买方是否挂单方（true = 主动卖）、`a` 聚合成交 id。单条连接最长 24 小时。没有订阅应答。
- **Bybit** `publicTrade.<symbol>`：`S` 主动方向、`v` 量（币）、`T` 成交时间、`i` 成交 id、
  `BT` 大宗成交（场外协商，不计）。每 20 秒发 `{"op":"ping"}`。
- **OKX** `trades`：按「主动单 + 价格」聚合，`side` 主动方向、`sz` **张数**（× 面值）、
  `tradeId` 聚合里最后一笔的 id。30 秒没有数据会被断开，发文本 `ping`。
  `{"event":"notice","code":"64008"}` 表示服务升级、即将断开，应主动重连。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final, Protocol

from chain.collectors.cex.big_agg import Print
from chain.collectors.cex.okx_api import FaceLoader, swap_id
from chain.collectors.cex.parsing import (
    as_list,
    as_mapping,
    need_int,
    need_positive,
    parse_json_object,
)
from chain.domain import CexVenue
from common.logging import get_logger
from netkit import CollectorError, ResponseFormatError

__all__ = [
    "BINANCE_FAPI_WS_URL",
    "BYBIT_WS_URL",
    "OKX_WS_URL",
    "BigCodec",
    "BinanceBigCodec",
    "BybitBigCodec",
    "Decoded",
    "Ignored",
    "OkxBigCodec",
    "Prints",
    "Rejected",
    "Subscribed",
]

BINANCE_FAPI_WS_URL: Final = "wss://fstream.binance.com/market/ws"
BYBIT_WS_URL: Final = "wss://stream.bybit.com/v5/public/linear"
OKX_WS_URL: Final = "wss://ws.okx.com/ws/v5/public"
_AGG_TRADE: Final = "aggTrade"
_BYBIT_TOPIC: Final = "publicTrade."
_BYBIT_SIDES: Final[Mapping[str, bool]] = MappingProxyType({"Buy": True, "Sell": False})
_OKX_SIDES: Final[Mapping[str, bool]] = MappingProxyType({"buy": True, "sell": False})
_OKX_CHANNEL: Final = "trades"
_OKX_PONG: Final = "pong"
_OKX_UPGRADE: Final = "64008"
_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class Subscribed:
    """订阅确认。"""


@dataclass(frozen=True, slots=True)
class Prints:
    """一条报文里的成交，按撮合顺序；可能为空（只有大宗成交）。"""

    items: tuple[Print, ...]


@dataclass(frozen=True, slots=True)
class Ignored:
    """与成交无关的报文（心跳应答、提示）。"""


@dataclass(frozen=True, slots=True)
class Rejected:
    """订阅被拒或服务端通知即将断开：需要断开重连。"""

    reason: str


Decoded = Subscribed | Prints | Ignored | Rejected


class BigCodec(Protocol):
    """一个场所的成交流协议。"""

    @property
    def venue(self) -> CexVenue: ...

    @property
    def heartbeat(self) -> str | None:
        """应用层心跳文本；None 表示不需要。"""
        ...

    def url(self, symbol: str) -> str: ...

    def subscribe_messages(self, symbol: str) -> tuple[str, ...]: ...

    async def prepare(self, symbol: str) -> None:
        """每次建连前的准备（合约面值）；失败抛 `CollectorError`，按建连失败退避。"""
        ...

    def decode(self, text: str, symbol: str) -> Decoded:
        """解码一条报文；结构与文档不符抛 `ResponseFormatError`。"""
        ...


def _compact(body: Mapping[str, Any]) -> str:
    return json.dumps(body, separators=(",", ":"))


class BinanceBigCodec:
    """币安 U 本位 `aggTrade`。"""

    def __init__(self, base_url: str, quote: str) -> None:
        self._base_url = base_url.rstrip("/")
        self._quote = quote

    @property
    def venue(self) -> CexVenue:
        """币安。"""
        return "binance"

    @property
    def heartbeat(self) -> str | None:
        """服务端发 ping 帧，库自动回 pong，不需要应用层心跳。"""
        return None

    def url(self, symbol: str) -> str:
        """流名写在路径里。"""
        return f"{self._base_url}/{symbol.lower()}{self._quote.lower()}@{_AGG_TRADE}"

    def subscribe_messages(self, symbol: str) -> tuple[str, ...]:
        """不需要订阅报文。"""
        return ()

    async def prepare(self, symbol: str) -> None:
        """成交量已是币数量，无需准备。"""

    def decode(self, text: str, symbol: str) -> Decoded:
        """只认本合约的 `aggTrade`。"""
        body = parse_json_object(text)
        if body.get("e") != _AGG_TRADE or body.get("s") != f"{symbol}{self._quote}":
            return Ignored()
        maker_is_buyer = body.get("m")
        if not isinstance(maker_is_buyer, bool):
            raise ResponseFormatError(f"aggTrade 的 m 不是布尔值: {maker_is_buyer!r}")
        trade = Print(
            trade_id=str(need_int(body.get("a"), "aggTrade a")),
            ts_ms=need_int(body.get("T"), "aggTrade T"),
            price=need_positive(body.get("p"), "aggTrade p"),
            base=need_positive(body.get("q"), "aggTrade q"),
            taker_buy=not maker_is_buyer,
        )
        return Prints((trade,))


class BybitBigCodec:
    """Bybit `publicTrade`。"""

    def __init__(self, url: str, quote: str) -> None:
        self._url = url
        self._quote = quote

    @property
    def venue(self) -> CexVenue:
        """Bybit。"""
        return "bybit"

    @property
    def heartbeat(self) -> str | None:
        """应用层 ping。"""
        return _compact({"op": "ping"})

    def url(self, symbol: str) -> str:
        """各合约同一地址。"""
        return self._url

    def subscribe_messages(self, symbol: str) -> tuple[str, ...]:
        """订阅一个 topic。"""
        return (_compact({"op": "subscribe", "args": [self._topic(symbol)]}),)

    async def prepare(self, symbol: str) -> None:
        """成交量已是币数量，无需准备。"""

    def decode(self, text: str, symbol: str) -> Decoded:
        """订阅应答、成交推送；大宗成交（`BT`）剔除。"""
        body = parse_json_object(text)
        if "topic" in body:
            if body["topic"] != self._topic(symbol):
                return Ignored()
            rows = [
                as_mapping(row, "publicTrade") for row in as_list(body.get("data"), "publicTrade")
            ]
            return Prints(tuple(_bybit_print(row) for row in rows if row.get("BT") is not True))
        if body.get("op") == "subscribe":
            if body.get("success") is True:
                return Subscribed()
            return Rejected(f"订阅被拒: {body.get('ret_msg')!s:.120}")
        return Ignored()

    def _topic(self, symbol: str) -> str:
        return f"{_BYBIT_TOPIC}{symbol}{self._quote}"


def _bybit_print(row: Mapping[str, Any]) -> Print:
    side = _BYBIT_SIDES.get(str(row.get("S")))
    trade_id = row.get("i")
    if side is None or not isinstance(trade_id, str) or not trade_id:
        raise ResponseFormatError(f"publicTrade 方向或 id 非法: S={row.get('S')!r} i={trade_id!r}")
    return Print(
        trade_id=trade_id,
        ts_ms=need_int(row.get("T"), "publicTrade T"),
        price=need_positive(row.get("p"), "publicTrade p"),
        base=need_positive(row.get("v"), "publicTrade v"),
        taker_buy=side,
    )


class OkxBigCodec:
    """OKX `trades`；合约面值在每次建连前刷新。"""

    def __init__(self, face: FaceLoader, url: str, quote: str) -> None:
        self._load_face = face
        self._url = url
        self._quote = quote
        self._face: float | None = None

    @property
    def venue(self) -> CexVenue:
        """OKX。"""
        return "okx"

    @property
    def heartbeat(self) -> str | None:
        """纯文本 ping。"""
        return "ping"

    def url(self, symbol: str) -> str:
        """各合约同一地址。"""
        return self._url

    def subscribe_messages(self, symbol: str) -> tuple[str, ...]:
        """订阅一个频道。"""
        arg = {"channel": _OKX_CHANNEL, "instId": swap_id(symbol, self._quote)}
        return (_compact({"op": "subscribe", "args": [arg]}),)

    async def prepare(self, symbol: str) -> None:
        """刷新面值；刷新失败但已有旧值时沿用旧值（面值极少变动），否则向上抛。"""
        try:
            self._face = await self._load_face(symbol)
        except CollectorError as exc:
            if self._face is None:
                raise
            _log.warning("okx_contract_size_stale", symbol=symbol, error=str(exc))

    def decode(self, text: str, symbol: str) -> Decoded:
        """应答、提示、成交推送。"""
        if text == _OKX_PONG:
            return Ignored()
        body = parse_json_object(text)
        event = body.get("event")
        if event is not None:
            return _okx_event(str(event), body)
        arg = body.get("arg")
        if not isinstance(arg, dict) or arg.get("channel") != _OKX_CHANNEL:
            return Ignored()
        if arg.get("instId") != swap_id(symbol, self._quote):
            return Ignored()
        if self._face is None:
            raise ResponseFormatError("合约面值尚未加载，无法换算张数")
        rows = as_list(body.get("data"), "trades")
        return Prints(tuple(_okx_print(as_mapping(row, "trades"), self._face) for row in rows))


def _okx_event(event: str, body: Mapping[str, Any]) -> Decoded:
    code = str(body.get("code") or "")
    if event == "subscribe":
        return Subscribed()
    if event == "error":
        return Rejected(f"订阅被拒: {code} {body.get('msg')!s:.120}")
    if event == "notice" and code == _OKX_UPGRADE:
        return Rejected("服务端升级，连接即将关闭")
    if event == "notice":
        _log.warning("okx_ws_notice", code=code, msg=f"{body.get('msg')!s:.160}")
    return Ignored()


def _okx_print(row: Mapping[str, Any], face: float) -> Print:
    side = _OKX_SIDES.get(str(row.get("side")))
    if side is None:
        raise ResponseFormatError(f"trades 方向非法: {row.get('side')!r}")
    return Print(
        trade_id=str(need_int(row.get("tradeId"), "trades tradeId")),
        ts_ms=need_int(row.get("ts"), "trades ts"),
        price=need_positive(row.get("px"), "trades px"),
        base=need_positive(row.get("sz"), "trades sz") * face,
        taker_buy=side,
    )
