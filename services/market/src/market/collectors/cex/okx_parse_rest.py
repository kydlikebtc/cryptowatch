"""OKX V5 REST 响应的纯解析函数。

覆盖 history-candles、持仓量及其历史、小时主动买卖量、funding-rate、价格类端点。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final

from market.collectors.cex.common_rest import (
    PCT,
    as_list,
    build_bar_1m,
    need_float,
    need_int,
    need_positive,
    to_float,
)
from market.domain import Bar1m, FundingSnap, OiSnap
from market.domain_p6 import TakerHour
from netkit import ResponseFormatError

__all__ = [
    "contract_face_base",
    "item_price",
    "parse_candles_1m",
    "parse_funding",
    "parse_oi_base",
    "parse_oi_history",
    "parse_taker_hours",
]

# K 线数组的列：开盘时刻、开、高、低、收、vol（张）、volCcy（合约为 base 币数量）、
# volCcyQuote、confirm。
_C_OPEN_MS: Final = 0
_C_OHLC: Final = slice(1, 5)
_C_VOL_CCY: Final = 6
_C_CONFIRM: Final = 8
_C_MIN_COLUMNS: Final = 9
_CONFIRMED: Final = "1"
_HOUR_MS: Final = 3_600_000
# 持仓量历史的列：周期起点、张数、base 币数量、美元。
_OI_START_MS: Final = 0
_OI_CCY: Final = 2
_OI_USD: Final = 3
_OI_MIN_COLUMNS: Final = 4
# 主动买卖量的列：周期起点、主动卖、主动买（卖在前）。
_TV_START_MS: Final = 0
_TV_SELL: Final = 1
_TV_BUY: Final = 2
_TV_MIN_COLUMNS: Final = 3


def parse_candles_1m(rows: Sequence[object], symbol: str) -> list[Bar1m]:
    """K 线数组（降序）→ `Bar1m`；只留 `confirm == "1"` 的已收盘条，成交量取 `volCcy`（币数量）。"""
    what = "okx history-candles"
    bars: list[Bar1m] = []
    for row in rows:
        columns = as_list(row, what)
        if len(columns) < _C_MIN_COLUMNS:
            raise ResponseFormatError(
                f"{what}: 每行至少 {_C_MIN_COLUMNS} 列，实际 {len(columns)} 列"
            )
        if columns[_C_CONFIRM] != _CONFIRMED:
            continue
        bars.append(
            build_bar_1m(
                "okx",
                "perp",
                symbol,
                open_ms=columns[_C_OPEN_MS],
                ohlc=columns[_C_OHLC],
                vol_base=columns[_C_VOL_CCY],
            )
        )
    return bars


def parse_oi_base(item: Mapping[str, Any], face_base: float | None) -> float | None:
    """未平仓量换成币数量：优先用交易所给的 `oiCcy`，没有就用 张数 × 面值；都没有为 None。"""
    oi_ccy = to_float(item.get("oiCcy"))
    if oi_ccy is not None and oi_ccy >= 0:
        return oi_ccy
    contracts = to_float(item.get("oi"))
    if contracts is None or contracts < 0 or face_base is None:
        return None
    return contracts * face_base


def parse_oi_history(
    rows: Sequence[object], symbol: str, step_ms: int, final_before_ms: int
) -> list[OiSnap]:
    """`open-interest-history`（降序）→ 快照。

    行的时刻是周期**起点**，值却是周期**结束时**的（与实时值逐点比对过）：快照时刻 = 起点 + 周期。
    晚于 `final_before_ms` 的还在变（进行中，或刚结束还没更新到位），不要。
    """
    what = "okx open-interest-history"
    snaps: list[OiSnap] = []
    for row in rows:
        columns = as_list(row, what)
        if len(columns) < _OI_MIN_COLUMNS:
            raise ResponseFormatError(f"{what}: 每行至少 {_OI_MIN_COLUMNS} 列")
        ts_ms = need_int(columns[_OI_START_MS], what) + step_ms
        if ts_ms > final_before_ms:
            continue
        oi_base, oi_usd = (need_positive(columns[i], what) for i in (_OI_CCY, _OI_USD))
        snaps.append(OiSnap("okx", symbol, ts_ms, oi_base, oi_usd))
    return snaps


def parse_taker_hours(rows: Sequence[object], symbol: str, final_before_ms: int) -> list[TakerHour]:
    """`taker-volume-contract`（降序，`unit=0` 时单位为币）→ 小时主动买卖量。

    结束时刻晚于 `final_before_ms` 的不要：进行中的一行主动买恒为 0，刚结束的还会变。
    """
    what = "okx taker-volume-contract"
    hours: list[TakerHour] = []
    for row in rows:
        columns = as_list(row, what)
        if len(columns) < _TV_MIN_COLUMNS:
            raise ResponseFormatError(f"{what}: 每行至少 {_TV_MIN_COLUMNS} 列")
        open_ms = need_int(columns[_TV_START_MS], what)
        sell, buy = (need_float(columns[i], what) for i in (_TV_SELL, _TV_BUY))
        if min(sell, buy) < 0:
            raise ResponseFormatError(f"{what}: 数量为负 卖={sell} 买={buy}")
        if open_ms + _HOUR_MS <= final_before_ms:
            hours.append(TakerHour("okx", "perp", symbol, open_ms, buy_base=buy, sell_base=sell))
    return hours


def contract_face_base(item: Mapping[str, Any]) -> float:
    """`instruments` 的一项 → 线性合约一张对应多少个 base 币（`ctVal × ctMult`）。"""
    what = "okx instruments"
    if item.get("ctType") != "linear":
        raise ResponseFormatError(f"{what}: 只支持线性合约，实际 ctType={item.get('ctType')!r}")
    return need_positive(item.get("ctVal"), f"{what} ctVal") * need_positive(
        item.get("ctMult"), f"{what} ctMult"
    )


def parse_funding(item: Mapping[str, Any], symbol: str) -> FundingSnap:
    """`funding-rate` 的一项。

    `fundingRate` 是将在 `fundingTime` 结算的本期预测费率；结算间隔按官方文档取
    `nextFundingTime − fundingTime`。
    """
    what = "okx funding-rate"
    funding_ms = need_int(item.get("fundingTime"), f"{what} fundingTime")
    next_ms = need_int(item.get("nextFundingTime"), f"{what} nextFundingTime")
    if next_ms <= funding_ms:
        raise ResponseFormatError(f"{what}: 结算时刻不递增 {funding_ms} → {next_ms}")
    return FundingSnap(
        venue="okx",
        symbol=symbol,
        ts_ms=need_int(item.get("ts"), f"{what} ts"),
        rate_pct=need_float(item.get("fundingRate"), f"{what} fundingRate") * PCT,
        interval_h=(next_ms - funding_ms) / _HOUR_MS,
        next_funding_ms=funding_ms,
    )


def item_price(item: Mapping[str, Any], field: str, what: str) -> tuple[float, int]:
    """价格类端点的一项 → (价格, 数据时刻)。"""
    return (
        need_positive(item.get(field), f"{what} {field}"),
        need_int(item.get("ts"), f"{what} ts"),
    )
