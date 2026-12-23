"""info 接口响应 → 领域类型（纯函数）。字段含义对照官方文档，2026-12-23 用真实响应核对过。

- `clearinghouseState`：`szi` 带符号（多正空负）；`liquidationPx` 可为 null；时刻在顶层 `time`。
- `userFillsByTime`：时间升序；`fee` 为负表示返佣；强平成交多一个
  `liquidation{liquidatedUser?, markPx, method}`；对手方的成交也会带，要看 `liquidatedUser` 是谁。
- `metaAndAssetCtxs`：`[meta, ctxs]`，`meta.universe[i]` 与 `ctxs[i]` 按下标对应；`funding` 是每小时
  费率的小数；`openInterest` 是多空两侧之和。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final, cast

from chain.collectors.hl.values import (
    PCT,
    as_list,
    as_mapping,
    need_address,
    need_bool,
    need_float,
    need_int,
    need_non_negative,
    need_positive,
    need_str,
    positive_or_none,
    to_float,
)
from chain.domain import HlAccountState, HlCtx, HlFill, HlPosition, MarginMode, TakerSide
from common.logging import get_logger
from netkit import ExchangeApiError, ResponseFormatError

__all__ = [
    "SIDES",
    "USD_FEE_TOKENS",
    "parse_account",
    "parse_ctx",
    "parse_fill",
    "parse_fills",
    "parse_meta_ctx",
]

_log = get_logger(__name__)

SIDES: Final[Mapping[str, TakerSide]] = {"B": "buy", "A": "sell"}
"""接口的方向字母：官方记法 B = Bid = 买，A = Ask = 卖。"""
USD_FEE_TOKENS: Final = frozenset({"USDC", "USDT0", "USDH", "USDE"})
"""美元稳定币：`spotMeta` 里实际用作计价币的四种（2026-12-23）。别的币付的手续费不折算，记 None。"""
_MARGIN_MODES: Final = frozenset({"cross", "isolated"})
_META_PARTS: Final = 2
_INFO_PATH: Final = "/info"


def parse_account(body: object, address: str, symbol: str) -> HlAccountState:
    """`clearinghouseState` 的响应（WS 用户级订阅推来的内层对象结构相同）。

    没有任何仓位的地址返回空 `positions`。只保留 `symbol` 的仓位；其他标的只计数，坏了不影响结果。
    """
    root = as_mapping(body, "clearinghouseState")
    ts_ms = need_int(root, "time")
    margin = as_mapping(root.get("marginSummary"), "marginSummary")
    held = [
        as_mapping(as_mapping(item, "assetPositions[]").get("position"), "position")
        for item in as_list(root.get("assetPositions"), "assetPositions")
    ]
    opened = [row for row in held if to_float(row.get("szi")) != 0.0]
    return HlAccountState(
        address=address,
        ts_ms=ts_ms,
        account_value_usd=need_float(margin, "accountValue"),
        total_ntl_usd=need_non_negative(margin, "totalNtlPos"),
        maint_margin_usd=need_non_negative(root, "crossMaintenanceMarginUsed"),
        withdrawable_usd=need_float(root, "withdrawable"),
        positions=tuple(
            _parse_position(row, address, symbol, ts_ms)
            for row in opened
            if row.get("coin") == symbol
        ),
        n_positions=len(opened),
    )


def _parse_position(row: Mapping[str, Any], address: str, symbol: str, ts_ms: int) -> HlPosition:
    leverage = as_mapping(row.get("leverage"), "leverage")
    funding = as_mapping(row.get("cumFunding"), "cumFunding")
    return HlPosition(
        address=address,
        symbol=symbol,
        ts_ms=ts_ms,
        size_base=need_float(row, "szi"),
        entry_price=need_positive(row, "entryPx"),
        position_usd=need_non_negative(row, "positionValue"),
        unrealized_usd=need_float(row, "unrealizedPnl"),
        liq_price=positive_or_none(row.get("liquidationPx")),
        margin_mode=_margin_mode(leverage.get("type")),
        leverage=need_positive(leverage, "value"),
        margin_used_usd=need_non_negative(row, "marginUsed"),
        funding_since_open_usd=need_float(funding, "sinceOpen"),
    )


def _margin_mode(raw: object) -> MarginMode:
    """不认识的保证金模式按全仓处理并告警：它只用于展示，不值得为此丢掉一个大户的仓位。"""
    if raw in _MARGIN_MODES:
        return cast(MarginMode, raw)
    _log.warning("hl_margin_mode_unknown", raw=str(raw)[:32], used="cross")
    return "cross"


def parse_fills(body: object, address: str) -> list[HlFill]:
    """`userFillsByTime` 的一页，保持接口给的顺序。任何一行坏了整页失败：缺一笔就会切错回合。"""
    rows = as_list(body, "userFillsByTime")
    return [parse_fill(row, address) for row in rows]


def parse_fill(raw: object, address: str) -> HlFill:
    """一笔成交明细。`coin` 原样保留：现货是 `@107`，第三方部署的永续带前缀 `xyz:XYZ100`。"""
    row = as_mapping(raw, "userFillsByTime[]")
    side = SIDES.get(str(row.get("side")))
    if side is None:
        raise ResponseFormatError(f"字段 side 取值不认识: {str(row.get('side'))[:16]!r}")
    fee_token = row.get("feeToken")
    in_usd = isinstance(fee_token, str) and fee_token.strip() in USD_FEE_TOKENS
    liq_user, liq_method = _liquidation(row.get("liquidation"))
    return HlFill(
        address=address,
        symbol=need_str(row, "coin"),
        ts_ms=need_int(row, "time"),
        price=need_non_negative(row, "px"),
        size_base=need_non_negative(row, "sz"),
        side=side,
        dir=need_str(row, "dir"),
        start_position_base=need_float(row, "startPosition"),
        closed_pnl_usd=need_float(row, "closedPnl"),
        fee_usd=to_float(row.get("fee")) if in_usd else None,
        crossed=need_bool(row, "crossed"),
        oid=need_int(row, "oid"),
        tid=need_int(row, "tid"),
        hash=need_str(row, "hash"),
        liq_user=liq_user,
        liq_method=liq_method,
    )


def _liquidation(raw: object) -> tuple[str | None, str | None]:
    """（被强平的地址，方式）。文档里 `liquidatedUser` 是可选的：没给就无法确认是谁，留 None。"""
    if raw is None:
        return None, None
    row = as_mapping(raw, "liquidation")
    user, method = row.get("liquidatedUser"), row.get("method")
    address = None if user is None else need_address(user, "liquidation.liquidatedUser")
    return address, method if isinstance(method, str) else None


def parse_meta_ctx(body: object, symbol: str, ts_ms: int) -> HlCtx:
    """从 `metaAndAssetCtxs` 取出一个标的。

    Raises:
        ExchangeApiError: 永续列表里没有这个标的（`unknown_symbol`）或已下架（`delisted`）。
        ResponseFormatError: 结构与文档不符。
    """
    parts = as_list(body, "metaAndAssetCtxs")
    if len(parts) != _META_PARTS:
        raise ResponseFormatError(f"metaAndAssetCtxs: 期望 [meta, ctxs]，实际 {len(parts)} 项")
    universe = as_list(as_mapping(parts[0], "meta").get("universe"), "meta.universe")
    ctxs = as_list(parts[1], "ctxs")
    if len(universe) != len(ctxs):
        raise ResponseFormatError(
            f"metaAndAssetCtxs: universe（{len(universe)}）与 ctxs（{len(ctxs)}）长度不一致"
        )
    for raw, ctx in zip(universe, ctxs, strict=True):
        entry = as_mapping(raw, "meta.universe[]")
        if entry.get("name") != symbol:
            continue
        if entry.get("isDelisted") is True:
            raise ExchangeApiError(f"HL 永续 {symbol} 已下架", path=_INFO_PATH, code="delisted")
        return parse_ctx(ctx, symbol, ts_ms)
    raise ExchangeApiError(f"HL 永续列表里没有 {symbol}", path=_INFO_PATH, code="unknown_symbol")


def parse_ctx(raw: object, symbol: str, ts_ms: int) -> HlCtx:
    """一个标的的上下文；REST 与 WS `activeAssetCtx` 的内层对象结构相同，都不带时刻。"""
    ctx = as_mapping(raw, "assetCtx")
    return HlCtx(
        symbol=symbol,
        ts_ms=ts_ms,
        mark_price=need_positive(ctx, "markPx"),
        oracle_price=need_positive(ctx, "oraclePx"),
        mid_price=positive_or_none(ctx.get("midPx")),
        oi_base=need_non_negative(ctx, "openInterest"),
        funding_rate_pct=need_float(ctx, "funding") * PCT,
        day_volume_usd=to_float(ctx.get("dayNtlVlm")),
    )
