"""币安 REST 采集器：现货 + U 本位（场所 "binance"）。端点依据见 README_rest.md。

能力：1m K 线（现货 / 永续，含主动买入量；另有永续标记价 K 线，基差历史用）、1h / 4h / 1d K 线、
永续 OI（含历史）、资金费率、标记价 / 指数价 / 最新价 / 现货价、现货订单簿。
币本位见 `binance_coinm_rest.py`。
"""

from __future__ import annotations

import asyncio
from typing import Any, Final

from market.collectors.cex import binance_parse_rest as bp
from market.collectors.cex.common_rest import RestBase, as_mapping, build_book
from market.collectors.cex.oi_history_rest import OiQuery
from market.domain import (
    Bar1m,
    BarHtf,
    BookSnap,
    FundingSnap,
    HtfInterval,
    MarketKind,
    OiSnap,
    PriceSnap,
    Venue,
)
from market.ports_p5 import OiPeriod
from netkit import Params, ResponseFormatError

__all__ = ["GROUP_FAPI", "GROUP_SPOT", "BinanceRestCollector"]

GROUP_SPOT: Final = "spot"
GROUP_FAPI: Final = "fapi"

_INTERVAL_1M: Final = "1m"
_HTF_MS: Final[dict[HtfInterval, int]] = {
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
    "1w": 604_800_000,
}
_KLINES: Final[dict[MarketKind, tuple[str, str]]] = {
    "spot": (GROUP_SPOT, "/api/v3/klines"),
    "perp": (GROUP_FAPI, "/fapi/v1/klines"),
    # 标记价 K 线：参数、limit 上限（1500）与权重分档都和 /fapi/v1/klines 相同，成交量列恒为 "0"。
    "mark": (GROUP_FAPI, "/fapi/v1/markPriceKlines"),
}
_W_SPOT_KLINES: Final = 2
_W_SPOT_TICKER: Final = 2
_W_FAPI_SINGLE: Final = 1
_W_FAPI_FUNDING_INFO: Final = 1  # 官方权重 0（另有 500 次 / 5 分钟 / IP），这里按一次请求计。
_W_FAPI_OI_HISTORY: Final = 1  # 官方权重 0（另有 1000 次 / 5 分钟 / IP），同上。


class BinanceRestCollector(RestBase):
    """实现 1m / 高周期 K 线、OI 及其历史、资金费率、价格、现货订单簿七种能力协议。"""

    venue: Venue = "binance"
    kline_markets: frozenset[MarketKind] = frozenset({"spot", "perp", "mark"})
    book_markets: frozenset[MarketKind] = frozenset({"spot"})

    # ------------------------------------------------------------ K 线
    async def fetch_klines_1m(
        self, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> list[Bar1m]:
        self._require_market(market, self.kline_markets)
        page = (
            self._opt.binance_spot_kline_page
            if market == "spot"
            else self._opt.binance_perp_kline_page
        )

        async def fetch_window(lower: int, upper: int) -> list[Bar1m]:
            # startTime / endTime 都按开盘时刻、两端含；窗口恰好 `page` 分钟，一页取完。
            params: Params = {
                "symbol": self._pair(symbol),
                "interval": _INTERVAL_1M,
                "startTime": lower,
                "endTime": upper - 1,
                "limit": page,
            }
            return bp.parse_klines_1m(await self._klines(market, params, page), market, symbol)

        return await self._paged_klines(market, symbol, (start_ms, end_ms), page, fetch_window)

    async def fetch_klines_htf(
        self, market: MarketKind, symbol: str, interval: HtfInterval, limit: int
    ) -> list[BarHtf]:
        self._require_market(market, self.kline_markets)
        if limit < 1:
            raise ValueError(f"limit 必须 ≥ 1: {limit}")
        # 多取一根：最新一根通常未收盘，会被剔除。
        params: Params = {"symbol": self._pair(symbol), "interval": interval, "limit": limit + 1}
        body = await self._klines(market, params, limit + 1)
        deadline = self._clock.now_ms() - self._opt.kline_close_grace_ms - _HTF_MS[interval]
        closed = [
            bar
            for bar in bp.parse_klines_htf(body, market, symbol, interval)
            if bar.open_ms <= deadline
        ]
        self._log.debug(
            "klines_htf_fetched", market=market, symbol=symbol, interval=interval, bars=len(closed)
        )
        return closed[-limit:]

    # ------------------------------------------------------------ 快照
    async def fetch_oi(self, symbol: str) -> OiSnap:
        pair = self._pair(symbol)
        oi_body, premium = await asyncio.gather(
            self._fapi("/fapi/v1/openInterest", {"symbol": pair}), self._premium(pair)
        )
        oi_base, ts_ms = bp.parse_open_interest(oi_body, "binance openInterest")
        snap = OiSnap(
            venue=self.venue,
            symbol=symbol,
            ts_ms=ts_ms if ts_ms is not None else self._clock.now_ms(),
            oi_base=oi_base,
            oi_usd=oi_base * premium.mark_price,
        )
        self._log.debug("oi_fetched", symbol=symbol, oi_base=snap.oi_base, oi_usd=snap.oi_usd)
        return snap

    async def fetch_oi_history(
        self, symbol: str, start_ms: int, end_ms: int, period: OiPeriod
    ) -> list[OiSnap]:
        page = self._opt.binance_oi_page
        oldest_ms = self._clock.now_ms() - self._opt.binance_oi_history_ms

        async def fetch_window(lower: int, upper: int) -> list[OiSnap]:
            params: Params = {
                "symbol": self._pair(symbol),
                "period": period,
                "startTime": lower,
                "endTime": upper - 1,
                "limit": page,
            }
            body = await self._fapi("/futures/data/openInterestHist", params, _W_FAPI_OI_HISTORY)
            return bp.parse_oi_history(body, symbol)

        query = OiQuery(start_ms, end_ms, period, page, oldest_ms)
        return await self._oi_history(symbol, query, fetch_window)

    async def fetch_funding(self, symbol: str) -> FundingSnap:
        pair = self._pair(symbol)
        premium, info = await asyncio.gather(
            self._premium(pair),
            self._optional(
                "fundingInfo", self._fapi("/fapi/v1/fundingInfo", None, _W_FAPI_FUNDING_INFO)
            ),
        )
        if premium.funding_rate_pct is None:
            raise ResponseFormatError(f"binance premiumIndex: {pair} 没有 lastFundingRate")
        interval_h = None if info is None else bp.funding_interval_h(info, pair)
        if interval_h is None:
            interval_h = self._opt.binance_default_funding_interval_h
            self._log.warning("funding_interval_defaulted", symbol=symbol, interval_h=interval_h)
        return FundingSnap(
            venue=self.venue,
            symbol=symbol,
            ts_ms=premium.ts_ms,
            rate_pct=premium.funding_rate_pct,
            interval_h=interval_h,
            next_funding_ms=premium.next_funding_ms,
        )

    async def fetch_prices(self, symbol: str) -> PriceSnap:
        pair = self._pair(symbol)
        premium, last, spot = await asyncio.gather(
            self._optional("premiumIndex", self._premium(pair)),
            self._optional(
                "perp_last", self._last_price(GROUP_FAPI, "/fapi/v2/ticker/price", pair)
            ),
            self._optional("spot_last", self._last_price(GROUP_SPOT, "/api/v3/ticker/price", pair)),
        )
        self._require_any("价格", premium, last, spot)
        return PriceSnap(
            venue=self.venue,
            symbol=symbol,
            ts_ms=premium.ts_ms if premium is not None else self._clock.now_ms(),
            mark_price=None if premium is None else premium.mark_price,
            index_price=None if premium is None else premium.index_price,
            last_price=last,
            spot_price=spot,
        )

    async def fetch_book(self, market: MarketKind, symbol: str, depth_pct: float) -> BookSnap:
        self._require_market(market, self.book_markets)
        limit = self._opt.binance_depth_limit
        body = as_mapping(
            await self._get(
                GROUP_SPOT,
                "/api/v3/depth",
                {"symbol": self._pair(symbol), "limit": limit},
                bp.depth_weight(limit),
            ),
            "binance depth",
        )
        bids, asks = bp.parse_depth_side(body, "bids"), bp.parse_depth_side(body, "asks")
        # 响应不带时刻；一侧返回的档数少于请求的档数，说明该侧挂单已全部给出。
        snap = build_book(
            (self.venue, market, symbol),
            self._clock.now_ms(),
            bids,
            asks,
            depth_pct,
            exhausted=(len(bids) < limit, len(asks) < limit),
        )
        self._log.debug(
            "book_fetched",
            symbol=symbol,
            bids=len(snap.bids),
            asks=len(snap.asks),
            covered_pct=round(snap.covered_pct, 4),
        )
        return snap

    # ------------------------------------------------------------ 内部
    def _pair(self, symbol: str) -> str:
        return f"{symbol}{self._opt.linear_quote}"

    async def _get(self, group: str, path: str, params: Params | None, weight: int) -> Any:
        if group == GROUP_SPOT:
            base, per_token = self._opt.binance_spot_url, self._opt.binance_spot_weight_per_token
        else:
            base, per_token = self._opt.binance_fapi_url, self._opt.binance_fapi_weight_per_token
        return await self._http.get_json(
            f"{base}{path}", params, group=group, cost=weight / per_token
        )

    async def _fapi(self, path: str, params: Params | None, weight: int = _W_FAPI_SINGLE) -> Any:
        return await self._get(GROUP_FAPI, path, params, weight)

    async def _klines(self, market: MarketKind, params: Params, limit: int) -> Any:
        group, path = _KLINES[market]
        weight = _W_SPOT_KLINES if market == "spot" else bp.perp_kline_weight(limit)
        return await self._get(group, path, params, weight)

    async def _premium(self, pair: str) -> bp.PremiumIndex:
        body = await self._fapi("/fapi/v1/premiumIndex", {"symbol": pair})
        return bp.parse_premium_index(body, "binance premiumIndex")

    async def _last_price(self, group: str, path: str, pair: str) -> float:
        weight = _W_SPOT_TICKER if group == GROUP_SPOT else _W_FAPI_SINGLE
        return bp.parse_ticker_price(
            await self._get(group, path, {"symbol": pair}, weight), f"binance {path}"
        )
