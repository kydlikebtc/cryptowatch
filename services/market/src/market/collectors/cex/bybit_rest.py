"""Bybit REST 采集器（V5，线性永续）。端点依据见 README_rest.md。

能力：永续 1m K 线（不含主动买卖量）、OI（单边口径）、资金费率、标记价 / 指数价 / 最新价 / 现货价。
OI、费率与永续价格都来自同一个端点 `/v5/market/tickers`。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, Final

from market.collectors.cex import bybit_parse_rest as yp
from market.collectors.cex.common_rest import MINUTE_MS, RestBase, as_mapping
from market.domain import Bar1m, FundingSnap, MarketKind, OiSnap, PriceSnap, Venue
from netkit import DEFAULT_GROUP, ExchangeApiError, Params, RetryableResponseError

__all__ = ["BybitRestCollector"]

_RET_OK: Final = "0"
_CATEGORY_LINEAR: Final = "linear"
_CATEGORY_SPOT: Final = "spot"
_INTERVAL_1M: Final = "1"
_P_KLINE: Final = "/v5/market/kline"
_P_TICKERS: Final = "/v5/market/tickers"


class BybitRestCollector(RestBase):
    """`Klines1mSource`（perp）+ `OiSource` + `FundingSource` + `PriceSource`。"""

    venue: Venue = "bybit"
    kline_markets: frozenset[MarketKind] = frozenset({"perp"})

    async def fetch_klines_1m(
        self, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> list[Bar1m]:
        self._require_market(market, self.kline_markets)
        page = self._opt.bybit_kline_page

        async def fetch_window(lower: int, upper: int) -> list[Bar1m]:
            # start / end 按开盘时刻、两端含；窗口恰好 `page` 分钟，一页取完（返回按时间降序）。
            params: Params = {
                "category": _CATEGORY_LINEAR,
                "symbol": self._pair(symbol),
                "interval": _INTERVAL_1M,
                "start": lower,
                "end": upper - MINUTE_MS,
                "limit": page,
            }
            result, _ = await self._get(_P_KLINE, params)
            return yp.parse_klines_1m(result, symbol)

        return await self._paged_klines(market, symbol, (start_ms, end_ms), page, fetch_window)

    async def fetch_oi(self, symbol: str) -> OiSnap:
        item, ts_ms = await self._ticker(_CATEGORY_LINEAR, symbol)
        snap = yp.parse_oi(item, symbol, ts_ms)
        self._log.debug("oi_fetched", symbol=symbol, oi_base=snap.oi_base, oi_usd=snap.oi_usd)
        return snap

    async def fetch_funding(self, symbol: str) -> FundingSnap:
        item, ts_ms = await self._ticker(_CATEGORY_LINEAR, symbol)
        return yp.parse_funding(item, symbol, ts_ms)

    async def fetch_prices(self, symbol: str) -> PriceSnap:
        perp, spot = await asyncio.gather(
            self._optional("perp_ticker", self._ticker(_CATEGORY_LINEAR, symbol)),
            self._optional("spot_ticker", self._ticker(_CATEGORY_SPOT, symbol)),
        )
        self._require_any("价格", perp, spot)
        perp_item: Mapping[str, Any] = {} if perp is None else perp[0]
        ts_source = perp if perp is not None else spot
        return PriceSnap(
            venue=self.venue,
            symbol=symbol,
            ts_ms=self._clock.now_ms() if ts_source is None else ts_source[1],
            mark_price=yp.ticker_price(perp_item, "markPrice"),
            index_price=yp.ticker_price(perp_item, "indexPrice"),
            last_price=yp.ticker_price(perp_item, "lastPrice"),
            spot_price=None if spot is None else yp.ticker_price(spot[0], "lastPrice"),
        )

    # ------------------------------------------------------------ 内部
    def _pair(self, symbol: str) -> str:
        return f"{symbol}{self._opt.linear_quote}"

    async def _ticker(self, category: str, symbol: str) -> tuple[Mapping[str, Any], int]:
        params: Params = {"category": category, "symbol": self._pair(symbol)}
        result, ts_ms = await self._get(_P_TICKERS, params)
        item = yp.ticker_item(result, f"bybit tickers {category}")
        return item, ts_ms if ts_ms is not None else self._clock.now_ms()

    async def _get(self, path: str, params: Params) -> tuple[Mapping[str, Any], int | None]:
        """GET 并拆开统一外壳 `{retCode, retMsg, result, time}`。"""
        body = as_mapping(
            await self._http.get_json(
                f"{self._opt.bybit_url}{path}",
                params,
                group=DEFAULT_GROUP,
                check=self._check_retryable,
            ),
            path,
        )
        code = str(body.get("retCode"))
        if code != _RET_OK:
            message = f"{path} 业务错误 {code}: {body.get('retMsg', '')}"
            raise ExchangeApiError(message, path=path, code=code)
        return yp.result_of(body, path)

    def _check_retryable(self, body: Any) -> None:
        if isinstance(body, dict) and str(body.get("retCode")) in self._opt.bybit_retryable_codes:
            raise RetryableResponseError(f"可重试的业务错误 {body.get('retCode')}")
