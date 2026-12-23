"""WS 报文 → 帧与领域类型（纯函数）。协议细节对照官方文档，2026-12-23 用真实报文核对过。

- 订阅：`{"method":"subscribe","subscription":{...}}`；确认是 `subscriptionResponse`，
  被拒是 `{"channel":"error","data":"<原因>"}`（连接不断）；不认识的币种服务端直接断开连接。
- 心跳：服务端 60 秒没有下发过消息就断开；发 `{"method":"ping"}`，应答 `{"channel":"pong"}`。
- `trades`：订阅后的第一条是最近约 30 笔成交的快照（没有标记），之后是增量；数组内时间升序。
  `side` 是**主动方**的方向（官方记法：Side is aggressing side for trades），B = 买、A = 卖；
  `users` 是 `[买方, 卖方]`。`tid` 是 50 位散列，全局唯一要用 `(time, coin, tid)`。
- `clearinghouseState`：`{dex, user, clearinghouseState}`，内层与 REST 响应相同、带 `time`。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from chain.collectors.hl.parse_info import SIDES, parse_account, parse_ctx
from chain.collectors.hl.values import (
    as_list,
    as_mapping,
    need_address,
    need_int,
    need_positive,
    need_str,
    redact,
)
from chain.domain import HlAccountState, HlCtx, HlTrade
from netkit import ResponseFormatError

__all__ = [
    "PING",
    "Ack",
    "Data",
    "Frame",
    "Pong",
    "Refused",
    "TradeBatch",
    "Unknown",
    "decode",
    "parse_active_ctx",
    "parse_trades",
    "parse_user_state",
    "subscribe_message",
]

PING: Final = json.dumps({"method": "ping"})
_USERS: Final = 2
_TEXT_CHARS: Final = 200
_DUPLICATE_PREFIX: Final = "Already "


@dataclass(frozen=True, slots=True)
class Ack:
    """订阅确认。"""


@dataclass(frozen=True, slots=True)
class Pong:
    """心跳应答。"""


@dataclass(frozen=True, slots=True)
class Refused:
    """服务端拒绝了一条订阅；`reason` 已脱敏。"""

    reason: str


@dataclass(frozen=True, slots=True)
class Data:
    """一条业务数据。"""

    channel: str
    payload: object


@dataclass(frozen=True, slots=True)
class Unknown:
    """与我们无关的频道（协议新增的提示类报文），忽略。"""

    channel: str


@dataclass(frozen=True, slots=True)
class TradeBatch:
    """一批成交的解析结果。

    Attributes:
        trades: 解析成功的，升序。
        errors: 解析失败的那几笔的原因（已脱敏）。
    """

    trades: tuple[HlTrade, ...]
    errors: tuple[str, ...] = ()


Frame = Ack | Pong | Refused | Data | Unknown
_DATA_CHANNELS: Final = frozenset({"trades", "activeAssetCtx", "clearinghouseState"})


def subscribe_message(subscription: Mapping[str, str]) -> str:
    """一条订阅请求。"""
    return json.dumps({"method": "subscribe", "subscription": dict(subscription)})


def decode(text: str) -> Frame:
    """识别报文种类；不是 JSON 对象或没有 `channel` 抛 `ResponseFormatError`。"""
    try:
        body = json.loads(text)
    except ValueError as exc:
        raise ResponseFormatError(f"报文不是合法 JSON: {redact(text[:_TEXT_CHARS])!r}") from exc
    channel = need_str(as_mapping(body, "WS 报文"), "channel")
    if channel == "subscriptionResponse":
        return Ack()
    if channel == "pong":
        return Pong()
    if channel == "error":
        return _error(str(body.get("data")))
    if channel in _DATA_CHANNELS:
        return Data(channel, body.get("data"))
    return Unknown(channel)


def _error(text: str) -> Frame:
    """「Already subscribed / unsubscribed」说明订阅本来就在，不算被拒。"""
    reason = redact(text)[:_TEXT_CHARS]
    return Unknown(reason) if text.startswith(_DUPLICATE_PREFIX) else Refused(reason)


def parse_trades(payload: object, symbol: str) -> TradeBatch:
    """`trades` 频道的一批成交，按 `ts_ms` 稳定升序；别的标的直接略过。

    逐笔解析：坏的那几笔记进 `errors`，不连累同一批里的其他成交。整体不是数组才抛
    `ResponseFormatError`。
    """
    trades: list[HlTrade] = []
    errors: list[str] = []
    for raw in as_list(payload, "trades"):
        try:
            row = as_mapping(raw, "trades[]")
            if row.get("coin") == symbol:
                trades.append(_parse_trade(row, symbol))
        except ResponseFormatError as exc:
            errors.append(str(exc))
    return TradeBatch(tuple(sorted(trades, key=lambda t: t.ts_ms)), tuple(errors))


def _parse_trade(row: Mapping[str, Any], symbol: str) -> HlTrade:
    side = SIDES.get(str(row.get("side")))
    if side is None:
        raise ResponseFormatError(f"字段 side 取值不认识: {str(row.get('side'))[:16]!r}")
    users = as_list(row.get("users"), "users")
    if len(users) != _USERS:
        raise ResponseFormatError(f"users: 期望 [买方, 卖方]，实际 {len(users)} 项")
    return HlTrade(
        symbol=symbol,
        ts_ms=need_int(row, "time"),
        price=need_positive(row, "px"),
        size_base=need_positive(row, "sz"),
        taker_side=side,
        buyer=need_address(users[0], "users[0]"),
        seller=need_address(users[1], "users[1]"),
        tid=need_int(row, "tid"),
        hash=need_str(row, "hash"),
    )


def parse_active_ctx(payload: object, symbol: str, recv_ms: int) -> HlCtx | None:
    """`activeAssetCtx` 的一条；别的标的返回 None。报文不带时刻，用收到的时刻。"""
    row = as_mapping(payload, "activeAssetCtx")
    if row.get("coin") != symbol:
        return None
    return parse_ctx(row.get("ctx"), symbol, recv_ms)


def parse_user_state(payload: object, symbol: str) -> HlAccountState:
    """用户级 `clearinghouseState` 的一条。"""
    row = as_mapping(payload, "clearinghouseState")
    address = need_address(row.get("user"), "user")
    return parse_account(row.get("clearinghouseState"), address, symbol)
