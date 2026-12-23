"""OKX 响应 → domain 类型的纯函数（不碰网络与时钟）。字段含义见 README.md 的端点核实表。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from squeeze.collectors.parsing import (
    PCT,
    normalize_sym,
    pct_change,
    sorted_klines,
    sorted_oi,
    to_float,
    to_int,
)
from squeeze.domain import Kline, MarketRow, OiPoint

__all__ = [
    "FundingMeta",
    "SwapFilter",
    "SwapMeta",
    "build_market_rows",
    "latest_ratio",
    "latest_taker_ratio",
    "oldest_ts",
    "parse_candles",
    "parse_funding",
    "parse_index_prices",
    "parse_mark_prices",
    "parse_oi_hist",
    "parse_open_interest",
    "parse_spot_bases",
    "parse_swaps",
]

_STATE_LIVE = "live"
_CT_LINEAR = "linear"
_CONFIRMED = "1"
_HOUR_MS = 3_600_000
# K 线数组：[ts, o, h, l, c, vol(张), volCcy(base), volCcyQuote(quote), confirm]
_C_TS, _C_OPEN, _C_HIGH, _C_LOW, _C_CLOSE, _C_QUOTE_VOL, _C_CONFIRM = 0, 1, 2, 3, 4, 7, 8
_C_MIN_LEN = 9
# OI 历史数组：[ts, oi(张), oiCcy(币), oiUsd(美元)]
_OI_TS, _OI_USD, _OI_MIN_LEN = 0, 3, 4
# 主动买卖量数组：[ts, sellVol, buyVol]
_T_TS, _T_SELL, _T_BUY, _T_MIN_LEN = 0, 1, 2, 3
_R_MIN_LEN = 2


@dataclass(frozen=True, slots=True)
class SwapFilter:
    """「哪些合约算 USDT 本位加密永续」的筛选条件（来自配置）。"""

    quote_ccy: str
    inst_categories: Sequence[str]
    multiplier_prefixes: Sequence[str]


@dataclass(frozen=True, slots=True)
class SwapMeta:
    """一个永续合约的静态信息。

    Attributes:
        sym: 归一后的 base 币种。
        index_id: 对应指数的标识（如 "BTC-USDT"），用于查指数价。
        contract_size: 一张合约对应的 base 币数量 = ctVal × ctMult（线性合约）；未知为 None。
    """

    sym: str
    index_id: str
    contract_size: float | None


@dataclass(frozen=True, slots=True)
class FundingMeta:
    """资金费率与结算间隔。"""

    rate_pct: float | None
    interval_h: int | None


def _dicts(rows: Sequence[Any]) -> list[Mapping[str, Any]]:
    return [row for row in rows if isinstance(row, dict)]


def _by_inst(rows: Sequence[Any]) -> dict[str, Mapping[str, Any]]:
    return {row["instId"]: row for row in _dicts(rows) if isinstance(row.get("instId"), str)}


def parse_swaps(instruments: Sequence[Any], flt: SwapFilter) -> dict[str, SwapMeta]:
    """instruments(SWAP) → {instId: SwapMeta}，只保留在交易中的 USDT 结算线性加密永续。"""
    result: dict[str, SwapMeta] = {}
    for inst_id, item in _by_inst(instruments).items():
        if not _is_wanted_swap(item, flt):
            continue
        family = item.get("instFamily") or item.get("uly") or ""
        base = str(family).split("-")[0] or inst_id.split("-")[0]
        ct_val, ct_mult = to_float(item.get("ctVal")), to_float(item.get("ctMult"))
        size = ct_val * ct_mult if ct_val is not None and ct_mult is not None else None
        result[inst_id] = SwapMeta(
            sym=normalize_sym(base, flt.multiplier_prefixes),
            index_id=str(family) or f"{base}-{flt.quote_ccy}",
            contract_size=size if size is not None and size > 0 else None,
        )
    return result


def _is_wanted_swap(item: Mapping[str, Any], flt: SwapFilter) -> bool:
    return (
        item.get("state") == _STATE_LIVE
        and item.get("settleCcy") == flt.quote_ccy
        and item.get("ctType") == _CT_LINEAR
        and item.get("instCategory") in flt.inst_categories
    )


def parse_funding(rows: Sequence[Any]) -> dict[str, FundingMeta]:
    """funding-rate → {instId: FundingMeta}。

    结算间隔按官方文档的说法取 `nextFundingTime − fundingTime`；不是整数小时就报未知。
    """
    result: dict[str, FundingMeta] = {}
    for inst_id, item in _by_inst(rows).items():
        rate = to_float(item.get("fundingRate"))
        result[inst_id] = FundingMeta(
            rate_pct=None if rate is None else rate * PCT,
            interval_h=_interval_h(item.get("fundingTime"), item.get("nextFundingTime")),
        )
    return result


def _interval_h(funding_time: object, next_funding_time: object) -> int | None:
    current, upcoming = to_int(funding_time), to_int(next_funding_time)
    if current is None or upcoming is None:
        return None
    gap = upcoming - current
    if gap <= 0 or gap % _HOUR_MS != 0:
        return None
    return gap // _HOUR_MS


def _positive_field(rows: Sequence[Any], field: str) -> dict[str, float]:
    result: dict[str, float] = {}
    for inst_id, item in _by_inst(rows).items():
        value = to_float(item.get(field))
        if value is not None and value > 0:
            result[inst_id] = value
    return result


def parse_mark_prices(rows: Sequence[Any]) -> dict[str, float]:
    """mark-price → {instId: 标记价格}。"""
    return _positive_field(rows, "markPx")


def parse_index_prices(rows: Sequence[Any]) -> dict[str, float]:
    """index-tickers → {指数标识: 指数价格}。"""
    return _positive_field(rows, "idxPx")


def parse_open_interest(rows: Sequence[Any]) -> dict[str, float]:
    """open-interest → {instId: 美元计持仓量}（交易所直接给出 `oiUsd`）。"""
    return _positive_field(rows, "oiUsd")


def build_market_rows(
    swaps: Mapping[str, SwapMeta],
    tickers: Sequence[Any],
    funding: Mapping[str, FundingMeta],
    marks: Mapping[str, float],
    indexes: Mapping[str, float],
) -> list[MarketRow]:
    """把 tickers 与费率、标记价、指数价按 instId 拼成粗筛行；没有 ticker 或价格无效的跳过。"""
    ticker_by = _by_inst(tickers)
    rows: list[MarketRow] = []
    for inst_id, meta in swaps.items():
        ticker = ticker_by.get(inst_id)
        priced = None if ticker is None else _price_volume(ticker, meta)
        if priced is None:
            continue
        last, chg, vol_usd = priced
        fund = funding.get(inst_id)
        rows.append(
            MarketRow(
                exchange="okx",
                sym=meta.sym,
                inst_id=inst_id,
                price=last,
                chg_24h_pct=chg,
                vol_24h_usd=vol_usd,
                funding_pct=None if fund is None else fund.rate_pct,
                mark_price=marks.get(inst_id),
                index_price=indexes.get(meta.index_id),
            )
        )
    return rows


def _price_volume(ticker: Mapping[str, Any], meta: SwapMeta) -> tuple[float, float, float] | None:
    """ticker → (最新价, 24h 涨跌幅百分数, 24h 美元成交额)；任一无效返回 None。

    OKX ticker 不直接给涨跌幅，用 `last ÷ open24h − 1`；成交额用 base 币成交量 × 最新价近似。
    """
    last, open_24h = to_float(ticker.get("last")), to_float(ticker.get("open24h"))
    if last is None or last <= 0 or open_24h is None:
        return None
    chg = pct_change(last, open_24h)
    base_vol = _base_volume(ticker, meta)
    if chg is None or base_vol is None:
        return None
    return last, chg, base_vol * last


def _base_volume(ticker: Mapping[str, Any], meta: SwapMeta) -> float | None:
    """24h 成交量（base 币数量）：优先 `volCcy24h`；缺失时用张数 × 合约面值（ctVal × ctMult）。"""
    vol_ccy = to_float(ticker.get("volCcy24h"))
    if vol_ccy is not None:
        return vol_ccy
    contracts = to_float(ticker.get("vol24h"))
    if contracts is None or meta.contract_size is None:
        return None
    return contracts * meta.contract_size


def parse_spot_bases(
    instruments: Sequence[Any], quote_ccy: str, multiplier_prefixes: Sequence[str]
) -> frozenset[str]:
    """instruments(SPOT) → 有 USDT 现货交易对的 base 集合（归一后）。"""
    bases: set[str] = set()
    for item in _dicts(instruments):
        base = item.get("baseCcy")
        live = item.get("state") == _STATE_LIVE and item.get("quoteCcy") == quote_ccy
        if live and isinstance(base, str) and base:
            bases.add(normalize_sym(base, multiplier_prefixes))
    return frozenset(bases)


def _arrays(rows: Sequence[Any], min_len: int) -> list[list[Any]]:
    return [row for row in rows if isinstance(row, list) and len(row) >= min_len]


def parse_oi_hist(rows: Sequence[Any]) -> tuple[OiPoint, ...]:
    """open-interest-history → 升序 OI 历史（接口返回降序）。"""
    points: list[OiPoint] = []
    for row in _arrays(rows, _OI_MIN_LEN):
        ts, usd = to_int(row[_OI_TS]), to_float(row[_OI_USD])
        if ts is not None and usd is not None:
            points.append(OiPoint(ts_ms=ts, oi_usd=usd))
    return sorted_oi(points)


def latest_ratio(rows: Sequence[Any]) -> float | None:
    """多空比 [ts, ratio] → 时间戳最新一行的比值；无数据返回 None。"""
    latest: tuple[int, float] | None = None
    for row in _arrays(rows, _R_MIN_LEN):
        ts, value = to_int(row[0]), to_float(row[1])
        if ts is not None and value is not None and (latest is None or ts > latest[0]):
            latest = (ts, value)
    return None if latest is None else latest[1]


def latest_taker_ratio(rows: Sequence[Any], *, now_ms: int, period_ms: int) -> float | None:
    """主动买卖量 [ts, sellVol, buyVol] → 最近一个已走完周期的买 ÷ 卖。

    无数据或卖量为 0 返回 None。
    """
    latest: tuple[int, float] | None = None
    for row in _arrays(rows, _T_MIN_LEN):
        ts, sell, buy = to_int(row[_T_TS]), to_float(row[_T_SELL]), to_float(row[_T_BUY])
        if ts is None or sell is None or buy is None or sell <= 0:
            continue
        if ts + period_ms <= now_ms and (latest is None or ts > latest[0]):
            latest = (ts, buy / sell)
    return None if latest is None else latest[1]


def parse_candles(rows: Sequence[Any]) -> tuple[Kline, ...]:
    """candles → 升序、只含已收盘（confirm == "1"）的 K 线；`vol_usd` 取 `volCcyQuote`。"""
    klines: list[Kline] = []
    for row in _arrays(rows, _C_MIN_LEN):
        kline = _kline(row)
        if kline is not None:
            klines.append(kline)
    return sorted_klines(klines)


def _kline(row: Sequence[Any]) -> Kline | None:
    open_ms = to_int(row[_C_TS])
    prices = [to_float(row[i]) for i in (_C_OPEN, _C_HIGH, _C_LOW, _C_CLOSE)]
    if open_ms is None or row[_C_CONFIRM] != _CONFIRMED or any(p is None for p in prices):
        return None
    o, h, low, c = (p for p in prices if p is not None)
    return Kline(open_ms, o, h, low, c, to_float(row[_C_QUOTE_VOL]))


def oldest_ts(rows: Sequence[Any]) -> int | None:
    """一页 K 线里最早的开盘时刻（不管是否收盘），用于向前翻页。"""
    stamps = [to_int(row[_C_TS]) for row in rows if isinstance(row, list) and row]
    valid = [value for value in stamps if value is not None]
    return min(valid) if valid else None
