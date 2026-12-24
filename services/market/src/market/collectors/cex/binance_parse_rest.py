"""币安 REST 响应的纯解析函数（现货 `/api/v3`、U 本位 `/fapi/v1`、币本位 `/dapi/v1`）。"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Final

from market.collectors.cex.common_rest import (
    PCT,
    RawLevel,
    as_list,
    as_mapping,
    build_bar_1m,
    need_float,
    need_int,
    need_positive,
    to_float,
    to_int,
)
from market.domain import Bar1m, BarHtf, HtfInterval, MarketKind, OiSnap
from netkit import ResponseFormatError

__all__ = [
    "PremiumIndex",
    "depth_weight",
    "funding_interval_h",
    "parse_coinm_contract_size",
    "parse_coinm_klines_1m",
    "parse_coinm_oi_history",
    "parse_coinm_premium",
    "parse_depth_side",
    "parse_klines_1m",
    "parse_klines_htf",
    "parse_oi_history",
    "parse_open_interest",
    "parse_premium_index",
    "parse_ticker_price",
    "perp_kline_weight",
]

# K 线数组的列：开盘时刻、开、高、低、收、成交量(base)、收盘时刻、成交额、笔数、主动买入量(base)…
_K_OPEN_MS: Final = 0
_K_OHLC: Final = slice(1, 5)
_K_VOLUME: Final = 5
_K_TAKER_BUY_BASE: Final = 9
_K_MIN_COLUMNS: Final = 10

# 币本位 K 线的列序相同、含义不同：第 6 / 10 列是**张数**，币数量在第 8 / 11 列。
_KC_VOLUME_BASE: Final = 7
_KC_TAKER_BUY_BASE: Final = 10
_KC_MIN_COLUMNS: Final = 11

# 币本位 K 线的权重没核对到文档，按 U 本位的分档算。
# U 本位 K 线权重：limit <100 → 1；<500 → 2；≤1000 → 5；>1000 → 10。
_PERP_KLINE_WEIGHTS: Final = ((99, 1), (499, 2), (1000, 5))
_PERP_KLINE_WEIGHT_MAX: Final = 10
# 现货订单簿权重：limit ≤100 → 5；≤500 → 25；≤1000 → 50；≤5000 → 250。
_DEPTH_WEIGHTS: Final = ((100, 5), (500, 25), (1000, 50))
_DEPTH_WEIGHT_MAX: Final = 250
_LEVEL_COLUMNS: Final = 2  # 订单簿一档是 [价格, 数量]


@dataclass(frozen=True, slots=True)
class PremiumIndex:
    """`premiumIndex` 里用得到的字段；费率为单期百分数。"""

    ts_ms: int
    mark_price: float
    index_price: float
    funding_rate_pct: float | None
    next_funding_ms: int | None


def perp_kline_weight(limit: int) -> int:
    """`/fapi/v1/klines` 按 limit 计的权重；`/dapi/v1/klines` 也按它算。"""
    for upper, weight in _PERP_KLINE_WEIGHTS:
        if limit <= upper:
            return weight
    return _PERP_KLINE_WEIGHT_MAX


def depth_weight(limit: int) -> int:
    """`/api/v3/depth` 按 limit 计的权重。"""
    for upper, weight in _DEPTH_WEIGHTS:
        if limit <= upper:
            return weight
    return _DEPTH_WEIGHT_MAX


def _kline_row(row: object, what: str, min_columns: int = _K_MIN_COLUMNS) -> list[Any]:
    columns = as_list(row, what)
    if len(columns) < min_columns:
        raise ResponseFormatError(f"{what}: 每行至少 {min_columns} 列，实际 {len(columns)} 列")
    return columns


def parse_klines_1m(body: object, market: MarketKind, symbol: str) -> list[Bar1m]:
    """K 线数组 → `Bar1m`（含主动买入量；卖出量 = 成交量 − 主动买入量）。

    标记价 K 线（`market == "mark"`）没有成交：成交量列是 "0"，不填买卖量。
    """
    what = f"binance {market} klines"
    has_flow = market != "mark"
    return [
        build_bar_1m(
            "binance",
            market,
            symbol,
            open_ms=columns[_K_OPEN_MS],
            ohlc=columns[_K_OHLC],
            vol_base=columns[_K_VOLUME],
            buy_base=columns[_K_TAKER_BUY_BASE] if has_flow else None,
        )
        for columns in (_kline_row(row, what) for row in as_list(body, what))
    ]


def parse_coinm_klines_1m(body: object, symbol: str) -> list[Bar1m]:
    """币本位 K 线数组 → `Bar1m`，成交量与主动买入量都取币数量那两列。"""
    what = "binance coinm klines"
    rows = (_kline_row(row, what, _KC_MIN_COLUMNS) for row in as_list(body, what))
    return [
        build_bar_1m(
            "binance_coinm",
            "perp",
            symbol,
            open_ms=columns[_K_OPEN_MS],
            ohlc=columns[_K_OHLC],
            vol_base=columns[_KC_VOLUME_BASE],
            buy_base=columns[_KC_TAKER_BUY_BASE],
        )
        for columns in rows
    ]


def parse_klines_htf(
    body: object, market: MarketKind, symbol: str, interval: HtfInterval
) -> list[BarHtf]:
    """K 线数组 → `BarHtf`，按开盘时刻升序。"""
    what = f"binance {market} klines {interval}"
    bars: dict[int, BarHtf] = {}
    for columns in (_kline_row(row, what) for row in as_list(body, what)):
        o, h, low, c = (need_positive(value, what) for value in columns[_K_OHLC])
        open_ms = need_int(columns[_K_OPEN_MS], what)
        volume = need_float(columns[_K_VOLUME], what)
        bars[open_ms] = BarHtf("binance", market, symbol, interval, open_ms, o, h, low, c, volume)
    return [bars[key] for key in sorted(bars)]


def parse_open_interest(body: object, what: str) -> tuple[float, int | None]:
    """`openInterest` → (持仓量, 数据时刻)。U 本位单位是 base 币，币本位是张数。"""
    item = as_mapping(body, what)
    oi = need_float(item.get("openInterest"), f"{what} openInterest")
    if oi < 0:
        raise ResponseFormatError(f"{what}: openInterest 为负 {oi}")
    return oi, to_int(item.get("time"))


def _oi_history_rows(body: object, what: str) -> Iterator[tuple[int, float, float]]:
    """`openInterestHist` 的行 → (快照时刻, `sumOpenInterest`, `sumOpenInterestValue`)。"""
    for row in as_list(body, what):
        item = as_mapping(row, what)
        yield (
            need_int(item.get("timestamp"), f"{what} timestamp"),
            need_positive(item.get("sumOpenInterest"), f"{what} sumOpenInterest"),
            need_positive(item.get("sumOpenInterestValue"), f"{what} sumOpenInterestValue"),
        )


def parse_oi_history(body: object, symbol: str) -> list[OiSnap]:
    """U 本位：两列分别是 base 币数量与美元；`timestamp` 就是快照时刻（与实时值逐点比对过）。"""
    rows = _oi_history_rows(body, "binance openInterestHist")
    return [OiSnap("binance", symbol, ts, base, usd) for ts, base, usd in rows]


def parse_coinm_oi_history(body: object, symbol: str, size_usd: float) -> list[OiSnap]:
    """币本位：两列分别是张数与折成的 base 币数量；美元 = 张数 × 面值，与实时同一个算法。"""
    rows = _oi_history_rows(body, "binance dapi openInterestHist")
    return [
        OiSnap("binance_coinm", symbol, ts, base, contracts * size_usd)
        for ts, contracts, base in rows
    ]


def parse_premium_index(body: object, what: str) -> PremiumIndex:
    """`premiumIndex`（单合约对象）→ 标记价、指数价、当前费率、下次结算时刻。"""
    item = as_mapping(body, what)
    rate = to_float(item.get("lastFundingRate"))
    next_ms = to_int(item.get("nextFundingTime"))
    return PremiumIndex(
        ts_ms=need_int(item.get("time"), f"{what} time"),
        mark_price=need_positive(item.get("markPrice"), f"{what} markPrice"),
        index_price=need_positive(item.get("indexPrice"), f"{what} indexPrice"),
        funding_rate_pct=None if rate is None else rate * PCT,
        # 交割合约的 nextFundingTime 为 0。
        next_funding_ms=next_ms if next_ms else None,
    )


def parse_coinm_premium(body: object, contract: str) -> PremiumIndex:
    """币本位 `premiumIndex` 返回数组（即使带了 symbol）：取出指定合约那一项。"""
    what = "binance dapi premiumIndex"
    for row in as_list(body, what):
        item = as_mapping(row, what)
        if item.get("symbol") == contract:
            return parse_premium_index(item, what)
    raise ResponseFormatError(f"{what}: 没有 {contract}")


def parse_coinm_contract_size(body: object, contract: str) -> float:
    """币本位 `exchangeInfo` → 该合约一张的面值（美元）。"""
    what = "binance dapi exchangeInfo"
    for row in as_list(as_mapping(body, what).get("symbols"), f"{what} symbols"):
        item = as_mapping(row, what)
        if item.get("symbol") == contract:
            return need_positive(item.get("contractSize"), f"{what} contractSize")
    raise ResponseFormatError(f"{what}: 没有 {contract}")


def funding_interval_h(body: object, contract: str) -> float | None:
    """`fundingInfo` → 该合约的结算间隔（小时）；端点没列出该合约时为 None。"""
    what = "binance fundingInfo"
    for row in as_list(body, what):
        item = as_mapping(row, what)
        if item.get("symbol") == contract:
            hours = to_float(item.get("fundingIntervalHours"))
            return hours if hours is not None and hours > 0 else None
    return None


def parse_ticker_price(body: object, what: str) -> float:
    """`ticker/price` → 最新成交价。"""
    return need_positive(as_mapping(body, what).get("price"), f"{what} price")


def parse_depth_side(body: Mapping[str, Any], side: str) -> list[RawLevel]:
    """`depth` 的一侧（"bids" / "asks"）：`[[价格, 数量], …]`。"""
    what = f"binance depth {side}"
    levels: list[RawLevel] = []
    for row in as_list(body.get(side), what):
        pair = as_list(row, what)
        if len(pair) < _LEVEL_COLUMNS:
            raise ResponseFormatError(f"{what}: 每档应有价格与数量两列")
        levels.append((need_positive(pair[0], what), need_float(pair[1], what)))
    return levels
