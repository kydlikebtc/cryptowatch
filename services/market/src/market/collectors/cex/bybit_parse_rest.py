"""Bybit V5 REST 响应的纯解析函数（kline、mark-price-kline、tickers、open-interest）。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from common.logging import get_logger
from market.collectors.cex.common_rest import (
    PCT,
    as_list,
    as_mapping,
    build_bar_1m,
    first_item,
    need_float,
    need_int,
    need_positive,
    to_float,
    to_int,
)
from market.domain import OI_BOTH_SIDES, Bar1m, FundingSnap, OiSnap
from netkit import ResponseFormatError

__all__ = [
    "parse_funding",
    "parse_klines_1m",
    "parse_mark_opens",
    "parse_oi",
    "parse_oi_history",
    "price_oi_history",
    "result_of",
    "ticker_item",
    "ticker_price",
]

_log = get_logger(__name__).bind(venue="bybit")

# K 线数组的列：开盘时刻、开、高、低、收、成交量（线性合约为 base 币）、成交额。
_K_OPEN_MS: Final = 0
_K_OHLC: Final = slice(1, 5)
_K_VOLUME: Final = 5
_K_MIN_COLUMNS: Final = 6
_K_OPEN: Final = 1
_MARK_MIN_COLUMNS: Final = 5  # 标记价 K 线没有成交量与成交额两列


def parse_klines_1m(result: Mapping[str, Any], symbol: str) -> list[Bar1m]:
    """`result.list`（按开盘时刻降序）→ `Bar1m`；REST 不带主动买卖量。"""
    what = "bybit kline"
    bars: list[Bar1m] = []
    for row in as_list(result.get("list"), what):
        columns = as_list(row, what)
        if len(columns) < _K_MIN_COLUMNS:
            raise ResponseFormatError(
                f"{what}: 每行至少 {_K_MIN_COLUMNS} 列，实际 {len(columns)} 列"
            )
        bars.append(
            build_bar_1m(
                "bybit",
                "perp",
                symbol,
                open_ms=columns[_K_OPEN_MS],
                ohlc=columns[_K_OHLC],
                vol_base=columns[_K_VOLUME],
            )
        )
    return bars


def ticker_item(result: Mapping[str, Any], what: str) -> Mapping[str, Any]:
    """`tickers` 的 `result.list` 里唯一的那个合约。"""
    return first_item(result.get("list"), what)


def _single_side(item: Mapping[str, Any], single: str, both: str, symbol: str) -> float | None:
    """单边字段 `single` 的值；缺失时退回双边字段 `both` ÷ 2 并记日志；两个都没有为 None。"""
    value = to_float(item.get(single))
    if value is not None:
        return value
    two_sided = to_float(item.get(both))
    if two_sided is None:
        return None
    value = two_sided / OI_BOTH_SIDES
    _log.warning(
        "oi_single_side_missing",
        symbol=symbol,
        missing=single,
        raw=item.get(single),
        fallback=both,
        two_sided=two_sided,
        used=value,
    )
    return value


def parse_oi(item: Mapping[str, Any], symbol: str, ts_ms: int) -> OiSnap:
    """线性合约 ticker → **单边**未平仓量。

    官方字段定义：`singleOpenInterest`（base 币数量）/ `singleOpenInterestValue`（美元）是单边，
    `openInterest` / `openInterestValue` 是多空两侧之和。取前者；缺失时各自退回双边值 ÷ 2 并记
    `oi_single_side_missing` 日志，绝不把双边值原样当单边用。美元值两个都没有时按标记价折算。

    Raises:
        ResponseFormatError: 单边、双边的币数量都缺失或非法，数值为负，或需要折算却没有标记价。
    """
    oi_base = _single_side(item, "singleOpenInterest", "openInterest", symbol)
    if oi_base is None:
        raise ResponseFormatError(
            "bybit tickers: singleOpenInterest 与 openInterest 都缺失或非法，"
            f"实际是 {item.get('singleOpenInterest')!r} / {item.get('openInterest')!r}"
        )
    oi_usd = _single_side(item, "singleOpenInterestValue", "openInterestValue", symbol)
    if oi_usd is None:
        oi_usd = oi_base * need_positive(item.get("markPrice"), "bybit markPrice")
    if oi_base < 0 or oi_usd < 0:
        raise ResponseFormatError(f"bybit tickers: 持仓量为负 {oi_base} / {oi_usd}")
    return OiSnap("bybit", symbol, ts_ms, oi_base, oi_usd)


def parse_oi_history(result: Mapping[str, Any], symbol: str) -> dict[int, float]:
    """`open-interest` 的 `result.list` → {快照时刻: **单边**未平仓量（base 币）}。

    取 `singleOpenInterest`；历史行缺它时用两侧之和 `openInterest` ÷ 2，整页只记一条日志。
    """
    what = "bybit open-interest"
    sizes: dict[int, float] = {}
    halved = 0
    for row in as_list(result.get("list"), what):
        item = as_mapping(row, what)
        single = to_float(item.get("singleOpenInterest"))
        if single is None or single <= 0:
            both = need_positive(item.get("openInterest"), f"{what} openInterest")
            single = both / OI_BOTH_SIDES
            halved += 1
        sizes[need_int(item.get("timestamp"), f"{what} timestamp")] = single
    if halved:
        _log.warning(
            "oi_history_single_side_missing", symbol=symbol, rows=halved, of=len(sizes),
            fallback="openInterest",
        )  # fmt: skip
    return sizes


def parse_mark_opens(result: Mapping[str, Any]) -> dict[int, float]:
    """`mark-price-kline` 的 `result.list` → {开盘时刻: 开盘价}，即该时刻的标记价。"""
    what = "bybit mark-price-kline"
    opens: dict[int, float] = {}
    for row in as_list(result.get("list"), what):
        columns = as_list(row, what)
        if len(columns) < _MARK_MIN_COLUMNS:
            raise ResponseFormatError(f"{what}: 每行至少 {_MARK_MIN_COLUMNS} 列")
        opens[need_int(columns[_K_OPEN_MS], what)] = need_positive(columns[_K_OPEN], what)
    return opens


def price_oi_history(
    sizes: Mapping[int, float], marks: Mapping[int, float], symbol: str
) -> list[OiSnap]:
    """币数量 × 同一时刻的标记价；没有标记价的时刻折不成美元，整点丢掉并记日志。"""
    unpriced = [ts for ts in sizes if ts not in marks]
    if unpriced:
        _log.warning(
            "oi_history_price_missing", symbol=symbol, points=len(unpriced), of=len(sizes),
            first_ms=min(unpriced),
        )  # fmt: skip
    return [
        OiSnap("bybit", symbol, ts, size, size * marks[ts])
        for ts, size in sorted(sizes.items())
        if ts in marks
    ]


def parse_funding(item: Mapping[str, Any], symbol: str, ts_ms: int) -> FundingSnap:
    """线性合约 ticker：`fundingRate`（小数）、`fundingIntervalHour`、`nextFundingTime`。"""
    rate = need_float(item.get("fundingRate"), "bybit fundingRate")
    interval_h = need_positive(item.get("fundingIntervalHour"), "bybit fundingIntervalHour")
    next_ms = to_int(item.get("nextFundingTime"))
    return FundingSnap(
        venue="bybit",
        symbol=symbol,
        ts_ms=ts_ms,
        rate_pct=rate * PCT,
        interval_h=interval_h,
        next_funding_ms=next_ms if next_ms else None,
    )


def ticker_price(item: Mapping[str, Any], field: str) -> float | None:
    """ticker 里的一个价格字段；缺失或非正数为 None。"""
    price = to_float(item.get(field))
    return price if price is not None and price > 0 else None


def result_of(body: object, path: str) -> tuple[Mapping[str, Any], int | None]:
    """拆开统一外壳后的 `(result, time)`；业务码检查在采集器里。"""
    envelope = as_mapping(body, path)
    return as_mapping(envelope.get("result"), f"{path} result"), to_int(envelope.get("time"))
