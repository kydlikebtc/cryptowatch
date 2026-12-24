"""币安采集器：USDⓈ-M 合约 + 现货的公开只读行情。端点依据见 README.md。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from common.clock import Clock
from common.logging import get_logger
from squeeze.collectors import binance_parse as bp
from squeeze.collectors.config import CollectorSettings
from squeeze.collectors.deep import ErrorLog, collect_parts, describe, guarded, scan_symbols
from squeeze.collectors.errors import CollectorError
from squeeze.collectors.http import HttpClient, Params
from squeeze.collectors.parsing import sorted_klines, to_float
from squeeze.domain import DeepRow, Kline, MarketRow, OiPoint, ScanLoad, SourceHealth

__all__ = ["GROUP_DATA", "GROUP_FAPI", "GROUP_SPOT", "BinanceCollector"]

_log = get_logger(__name__).bind(exchange="binance")

# 限流分组：/fapi 按权重计，/futures/data 按请求数计，现货主机单独计权重。
GROUP_FAPI: Final = "fapi"
GROUP_DATA: Final = "data"
GROUP_SPOT: Final = "spot"

# 官方文档标注的请求权重。
_W_EXCHANGE_INFO: Final = 1
_W_TICKER_ALL: Final = 40
_W_PREMIUM_ALL: Final = 10
_W_OPEN_INTEREST: Final = 1
_W_SPOT_EXCHANGE_INFO: Final = 20
_W_REQUEST: Final = 1
_DATA_PARTS: Final = 4  # 每个合约的 /futures/data 请求数：OI 历史、两种多空比、主动买卖量

_M15_MS: Final = 900_000
_INTERVAL_15M: Final = "15m"


@dataclass(frozen=True, slots=True)
class _Shared:
    """一批深扫共用、只拉一次的数据；拉取失败为 None。"""

    marks: Mapping[str, float] | None
    intervals: Mapping[str, int] | None


class BinanceCollector:
    """`ExchangeCollector` 的币安实现。"""

    name: str = "binance"

    def __init__(self, http: HttpClient, settings: CollectorSettings, clock: Clock) -> None:
        self._http = http
        self._settings = settings
        self._clock = clock
        self._errors = ErrorLog(limit=settings.error_log_limit)

    # ------------------------------------------------------------ 协议方法
    async def fetch_universe(self) -> list[MarketRow]:
        info, tickers = await asyncio.gather(
            self._fapi("/fapi/v1/exchangeInfo", cost=_W_EXCHANGE_INFO),
            self._fapi("/fapi/v1/ticker/24hr", cost=_W_TICKER_ALL),
        )
        premium = await guarded(
            self._fapi("/fapi/v1/premiumIndex", cost=_W_PREMIUM_ALL),
            default=None,
            on_error=self._note("universe", "premiumIndex"),
        )
        s = self._settings
        symbols = bp.parse_perp_symbols(
            info,
            bp.PerpFilter(
                s.quote_ccy,
                s.binance_contract_types,
                s.binance_underlying_types,
                s.sym_multiplier_prefixes,
            ),
        )
        rows = bp.build_market_rows(symbols, tickers, premium)
        _log.info(
            "universe_fetched",
            listed=len(symbols),
            rows=len(rows),
            skipped=len(symbols) - len(rows),
            has_premium=premium is not None,
        )
        return rows

    async def fetch_spot_bases(self) -> frozenset[str]:
        s = self._settings
        raw = await self._http.get_json(
            f"{s.binance_spot_url}/api/v3/exchangeInfo",
            {"permissions": "SPOT", "symbolStatus": "TRADING", "showPermissionSets": "false"},
            group=GROUP_SPOT,
            cost=_W_SPOT_EXCHANGE_INFO,
        )
        bases = bp.parse_spot_bases(raw, s.quote_ccy, s.sym_multiplier_prefixes)
        _log.info("spot_bases_fetched", count=len(bases))
        return bases

    async def fetch_deep(self, inst_ids: Sequence[str]) -> list[DeepRow]:
        if not inst_ids:
            return []
        shared = await self._fetch_shared()

        async def scan_one(symbol: str) -> tuple[DeepRow | None, Mapping[str, CollectorError]]:
            return await self._deep_one(symbol, shared)

        return await scan_symbols(
            inst_ids,
            scan_one,
            exchange=self.name,
            concurrency=self._settings.deep_concurrency,
            errors=self._errors,
            log=_log,
        )

    async def fetch_klines_15m(self, inst_id: str, start_ms: int, end_ms: int) -> list[Kline]:
        if start_ms >= end_ms:
            return []
        page = self._settings.klines_15m_page
        collected: list[Kline] = []
        cursor, pages = start_ms, 0
        while cursor < end_ms:
            limit = min(page, -(-(end_ms - cursor) // _M15_MS))
            raw = await self._klines(
                inst_id, _INTERVAL_15M, limit, {"startTime": cursor, "endTime": end_ms - 1}
            )
            pages += 1
            collected.extend(bp.parse_klines(raw, self._clock.now_ms()))
            newest = bp.last_open_ms(raw)
            if newest is None or len(raw) < limit:
                break
            cursor = newest + _M15_MS
        klines = [k for k in sorted_klines(collected) if start_ms <= k.open_ms < end_ms]
        _log.debug("klines_15m_fetched", inst_id=inst_id, pages=pages, bars=len(klines))
        return klines

    def health(self) -> SourceHealth:
        return self._http.health()

    # ------------------------------------------------------------ 协议之外
    def pop_errors(self) -> tuple[str, ...]:
        """取走并清空自上次调用以来的错误摘要（供引擎写进 `run.errors`）。"""
        return self._errors.pop()

    def scan_loads(self, symbols: int) -> tuple[ScanLoad, ...]:
        """深扫 `symbols` 个合约的一轮在各限流分组上的开销（与上面各请求的 `cost` 一一对应）。"""
        s = self._settings
        shared = _W_EXCHANGE_INFO + _W_TICKER_ALL + 2 * _W_PREMIUM_ALL + _W_REQUEST
        per_symbol = _W_OPEN_INTEREST + sum(
            bp.kline_weight(bars + 1) for bars in (s.klines_1d_bars, s.klines_4h_bars)
        )
        data_cost = symbols * _DATA_PARTS * _W_REQUEST
        return (
            ScanLoad(
                GROUP_FAPI,
                shared + symbols * per_symbol,
                s.binance_weight_per_s,
                s.binance_weight_burst,
            ),
            ScanLoad(GROUP_DATA, data_cost, s.binance_data_rps, s.binance_data_burst),
            ScanLoad(
                GROUP_SPOT,
                _W_SPOT_EXCHANGE_INFO,
                s.binance_spot_weight_per_s,
                s.binance_spot_weight_burst,
            ),
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------ 内部
    async def _fapi(self, path: str, params: Params | None = None, *, cost: float) -> Any:
        url = f"{self._settings.binance_fapi_url}{path}"
        return await self._http.get_json(url, params, group=GROUP_FAPI, cost=cost)

    async def _data(self, name: str, symbol: str, limit: int) -> Any:
        """/futures/data/* 统计端点：权重 0，但有按 IP 的请求数限制。"""
        url = f"{self._settings.binance_fapi_url}/futures/data/{name}"
        params: Params = {"symbol": symbol, "period": self._settings.stat_period, "limit": limit}
        return await self._http.get_json(url, params, group=GROUP_DATA, cost=_W_REQUEST)

    async def _klines(
        self, symbol: str, interval: str, limit: int, extra: Params | None = None
    ) -> Any:
        params: Params = {"symbol": symbol, "interval": interval, "limit": limit, **(extra or {})}
        return await self._fapi("/fapi/v1/klines", params, cost=bp.kline_weight(limit))

    def _note(self, scope: str, part: str) -> Callable[[CollectorError], None]:
        def on_error(exc: CollectorError) -> None:
            _log.warning("optional_fetch_failed", scope=scope, part=part, reason=describe(exc))
            self._errors.add(f"{self.name}:{scope}:{part}:{describe(exc)}")

        return on_error

    async def _fetch_shared(self) -> _Shared:
        premium, funding = await asyncio.gather(
            guarded(
                self._fapi("/fapi/v1/premiumIndex", cost=_W_PREMIUM_ALL),
                default=None,
                on_error=self._note("deep", "premiumIndex"),
            ),
            guarded(
                # fundingInfo 权重 0，与 fundingRate 共享 500 次 / 5 分钟的 IP 限制；每批只调一次。
                self._fapi("/fapi/v1/fundingInfo", cost=_W_REQUEST),
                default=None,
                on_error=self._note("deep", "fundingInfo"),
            ),
        )
        return _Shared(
            marks=None if premium is None else bp.parse_mark_prices(premium),
            intervals=None if funding is None else bp.parse_funding_intervals(funding),
        )

    async def _deep_one(
        self, symbol: str, shared: _Shared
    ) -> tuple[DeepRow | None, Mapping[str, CollectorError]]:
        s = self._settings
        values, failures = await collect_parts(
            {
                "oi": self._open_interest(symbol),
                "oi_hist": self._oi_hist(symbol),
                "top_ls": self._ratio("topLongShortPositionRatio", "longShortRatio", symbol),
                "glb_ls": self._ratio("globalLongShortAccountRatio", "longShortRatio", symbol),
                "taker_bs": self._ratio("takerlongshortRatio", "buySellRatio", symbol),
                "klines_1d": self._closed_klines(symbol, "1d", s.klines_1d_bars),
                "klines_4h": self._closed_klines(symbol, "4h", s.klines_4h_bars),
            }
        )
        if not values:
            return None, failures
        row = DeepRow(
            exchange="binance",
            inst_id=symbol,
            oi_usd=_oi_usd(values.get("oi"), shared.marks, symbol),
            oi_hist=values.get("oi_hist", ()),
            fr_int_h=self._funding_interval(symbol, shared.intervals),
            top_ls=values.get("top_ls"),
            glb_ls=values.get("glb_ls"),
            taker_bs=values.get("taker_bs"),
            klines_1d=values.get("klines_1d", ()),
            klines_4h=values.get("klines_4h", ()),
        )
        return row, failures

    async def _open_interest(self, symbol: str) -> float | None:
        raw = await self._fapi("/fapi/v1/openInterest", {"symbol": symbol}, cost=_W_OPEN_INTEREST)
        return to_float(raw.get("openInterest")) if isinstance(raw, dict) else None

    async def _oi_hist(self, symbol: str) -> tuple[OiPoint, ...]:
        raw = await self._data("openInterestHist", symbol, self._settings.oi_hist_points)
        return bp.parse_oi_hist(raw)

    async def _ratio(self, endpoint: str, field: str, symbol: str) -> float | None:
        return bp.latest_ratio(await self._data(endpoint, symbol, 1), field, endpoint)

    async def _closed_klines(self, symbol: str, interval: str, bars: int) -> tuple[Kline, ...]:
        # 多取一根：最新一根通常未收盘，会被剔除。
        raw = await self._klines(symbol, interval, bars + 1)
        return bp.parse_klines(raw, self._clock.now_ms())

    def _funding_interval(self, symbol: str, intervals: Mapping[str, int] | None) -> int | None:
        if intervals is None:
            return None
        return intervals.get(symbol, self._settings.binance_default_funding_interval_h)


def _oi_usd(
    contracts: float | None, marks: Mapping[str, float] | None, symbol: str
) -> float | None:
    """当前 OI 美元价值 = openInterest（base 币数量）× 标记价格；任一缺失为 None。"""
    mark = None if marks is None else marks.get(symbol)
    if contracts is None or mark is None:
        return None
    return contracts * mark
