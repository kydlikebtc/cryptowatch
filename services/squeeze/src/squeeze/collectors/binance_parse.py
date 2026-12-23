"""币安响应 → domain 类型的纯函数（不碰网络与时钟）。字段含义见 README.md 的端点核实表。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from squeeze.collectors.parsing import (
    PCT,
    as_list,
    normalize_sym,
    sorted_klines,
    sorted_oi,
    to_float,
    to_int,
)
from squeeze.domain import Kline, MarketRow, OiPoint

__all__ = [
    "PerpFilter",
    "build_market_rows",
    "kline_weight",
    "last_open_ms",
    "latest_ratio",
    "parse_funding_intervals",
    "parse_klines",
    "parse_mark_prices",
    "parse_oi_hist",
    "parse_perp_symbols",
    "parse_spot_bases",
]

_STATUS_TRADING = "TRADING"
# K 线数组下标：[开盘时间, 开, 高, 低, 收, 成交量(base), 收盘时间, 成交额(quote), ...]
_K_OPEN_MS, _K_OPEN, _K_HIGH, _K_LOW, _K_CLOSE, _K_CLOSE_MS, _K_QUOTE_VOL = 0, 1, 2, 3, 4, 6, 7
_K_MIN_LEN = 8
# GET /fapi/v1/klines 的权重表：(limit 上界（不含）, 权重)，超过最后一档按 _K_WEIGHT_MAX。
_K_WEIGHT_TABLE = ((100, 1), (500, 2), (1001, 5))
_K_WEIGHT_MAX = 10


@dataclass(frozen=True, slots=True)
class PerpFilter:
    """「哪些合约算 USDT 本位加密永续」的筛选条件（来自配置）。"""

    quote_ccy: str
    contract_types: Sequence[str]
    underlying_types: Sequence[str]
    multiplier_prefixes: Sequence[str]


def parse_perp_symbols(exchange_info: object, flt: PerpFilter) -> dict[str, str]:
    """exchangeInfo → {symbol: 归一后的 base}，只保留在交易中的 USDT 本位加密永续。"""
    info = exchange_info if isinstance(exchange_info, dict) else {}
    result: dict[str, str] = {}
    for item in as_list(info.get("symbols"), "exchangeInfo.symbols"):
        if not isinstance(item, dict) or not _is_wanted_perp(item, flt):
            continue
        symbol, base = item.get("symbol"), item.get("baseAsset")
        if isinstance(symbol, str) and isinstance(base, str) and symbol and base:
            result[symbol] = normalize_sym(base, flt.multiplier_prefixes)
    return result


def _is_wanted_perp(item: Mapping[str, Any], flt: PerpFilter) -> bool:
    return (
        item.get("status") == _STATUS_TRADING
        and item.get("quoteAsset") == flt.quote_ccy
        and item.get("contractType") in flt.contract_types
        and item.get("underlyingType") in flt.underlying_types
    )


def _index_by_symbol(raw: object, what: str) -> dict[str, Mapping[str, Any]]:
    return {
        item["symbol"]: item
        for item in as_list(raw, what)
        if isinstance(item, dict) and isinstance(item.get("symbol"), str)
    }


def build_market_rows(
    symbols: Mapping[str, str], tickers: object, premium: object | None
) -> list[MarketRow]:
    """把 24h ticker 与 premiumIndex 按 symbol 拼成粗筛行；没有 ticker 或价格无效的合约跳过。"""
    ticker_by = _index_by_symbol(tickers, "ticker/24hr")
    premium_by = _index_by_symbol(premium, "premiumIndex") if premium is not None else {}
    rows: list[MarketRow] = []
    for symbol, sym in symbols.items():
        row = _market_row(symbol, sym, ticker_by.get(symbol), premium_by.get(symbol, {}))
        if row is not None:
            rows.append(row)
    return rows


def _market_row(
    symbol: str, sym: str, ticker: Mapping[str, Any] | None, premium: Mapping[str, Any]
) -> MarketRow | None:
    if ticker is None:
        return None
    price = to_float(ticker.get("lastPrice"))
    chg = to_float(ticker.get("priceChangePercent"))
    vol = to_float(ticker.get("quoteVolume"))
    if price is None or price <= 0 or chg is None or vol is None:
        return None
    funding = to_float(premium.get("lastFundingRate"))
    return MarketRow(
        exchange="binance",
        sym=sym,
        inst_id=symbol,
        price=price,
        chg_24h_pct=chg,
        vol_24h_usd=vol,
        funding_pct=None if funding is None else funding * PCT,
        mark_price=_positive(premium.get("markPrice")),
        index_price=_positive(premium.get("indexPrice")),
    )


def _positive(value: object) -> float | None:
    number = to_float(value)
    return number if number is not None and number > 0 else None


def parse_mark_prices(premium: object) -> dict[str, float]:
    """premiumIndex → {symbol: 标记价格}。"""
    result: dict[str, float] = {}
    for symbol, item in _index_by_symbol(premium, "premiumIndex").items():
        mark = _positive(item.get("markPrice"))
        if mark is not None:
            result[symbol] = mark
    return result


def parse_spot_bases(
    spot_info: object, quote_ccy: str, multiplier_prefixes: Sequence[str]
) -> frozenset[str]:
    """现货 exchangeInfo → 有 USDT 现货交易对的 base 集合（归一后）。"""
    info = spot_info if isinstance(spot_info, dict) else {}
    bases: set[str] = set()
    for item in as_list(info.get("symbols"), "spot exchangeInfo.symbols"):
        if not isinstance(item, dict):
            continue
        base = item.get("baseAsset")
        tradable = item.get("status") == _STATUS_TRADING and item.get("isSpotTradingAllowed", True)
        if tradable and item.get("quoteAsset") == quote_ccy and isinstance(base, str) and base:
            bases.add(normalize_sym(base, multiplier_prefixes))
    return frozenset(bases)


def parse_funding_intervals(funding_info: object) -> dict[str, int]:
    """fundingInfo → {symbol: 结算间隔小时}。该端点只列出调整过费率上下限或间隔的合约。"""
    result: dict[str, int] = {}
    for symbol, item in _index_by_symbol(funding_info, "fundingInfo").items():
        hours = to_int(item.get("fundingIntervalHours"))
        if hours is not None and hours > 0:
            result[symbol] = hours
    return result


def parse_oi_hist(raw: object) -> tuple[OiPoint, ...]:
    """openInterestHist → 升序 OI 历史；`sumOpenInterestValue` 即美元名义价值。"""
    points: list[OiPoint] = []
    for item in as_list(raw, "openInterestHist"):
        if not isinstance(item, dict):
            continue
        ts, value = to_int(item.get("timestamp")), to_float(item.get("sumOpenInterestValue"))
        if ts is not None and value is not None:
            points.append(OiPoint(ts_ms=ts, oi_usd=value))
    return sorted_oi(points)


def latest_ratio(raw: object, field: str, what: str) -> float | None:
    """统计类端点（多空比、主动买卖比）→ 时间戳最新一行的 `field`；无数据返回 None。"""
    latest: tuple[int, float] | None = None
    for item in as_list(raw, what):
        if not isinstance(item, dict):
            continue
        ts, value = to_int(item.get("timestamp")), to_float(item.get(field))
        if ts is not None and value is not None and (latest is None or ts > latest[0]):
            latest = (ts, value)
    return None if latest is None else latest[1]


def parse_klines(raw: object, now_ms: int) -> tuple[Kline, ...]:
    """klines → 升序、只含已收盘（收盘时间 < now）的 K 线；`vol_usd` 取报价币成交额。"""
    klines: list[Kline] = []
    for row in as_list(raw, "klines"):
        kline = _kline(row, now_ms)
        if kline is not None:
            klines.append(kline)
    return sorted_klines(klines)


def _kline(row: object, now_ms: int) -> Kline | None:
    if not isinstance(row, list) or len(row) < _K_MIN_LEN:
        return None
    open_ms, close_ms = to_int(row[_K_OPEN_MS]), to_int(row[_K_CLOSE_MS])
    prices = [to_float(row[i]) for i in (_K_OPEN, _K_HIGH, _K_LOW, _K_CLOSE)]
    if open_ms is None or close_ms is None or close_ms >= now_ms:
        return None
    if any(p is None for p in prices):
        return None
    o, h, low, c = (p for p in prices if p is not None)
    return Kline(open_ms, o, h, low, c, to_float(row[_K_QUOTE_VOL]))


def last_open_ms(raw: object) -> int | None:
    """一页 K 线里最晚的开盘时刻（不管是否收盘），用于翻页。"""
    opens = [
        to_int(row[_K_OPEN_MS]) for row in as_list(raw, "klines") if isinstance(row, list) and row
    ]
    valid = [value for value in opens if value is not None]
    return max(valid) if valid else None


def kline_weight(limit: int) -> int:
    """GET /fapi/v1/klines 的请求权重，随 `limit` 分档。"""
    for upper, weight in _K_WEIGHT_TABLE:
        if limit < upper:
            return weight
    return _K_WEIGHT_MAX
