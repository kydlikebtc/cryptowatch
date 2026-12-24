"""币安币本位 REST 采集器（场所 "binance_coinm"）：OI 与它的历史、1m K 线。

端点依据见 README_rest.md。

币本位合约按「张」计，一张是固定美元面值（`exchangeInfo.contractSize`，BTCUSD 为 100 美元）：
美元持仓 = 张数 × 面值；币数量 = 美元持仓 ÷ 标记价。K 线的成交量与主动买入量交易所同时给了张数和
币数量两种，直接取币数量（见 `binance_parse_rest.parse_coinm_klines_1m`），不自己折算。

历史接口（`openInterestHist`）给的张数比 `openInterest` 系统性偏高：2026-12-24 与最近五天的实时值
逐点比对，高 2.6%–4.7%，且比例一直在漂，不是单位问题，文档也没有解释。这里照原样换算，用不用由
调用方与实时值比对后决定（见 `market.runtime.oi_seed`）。
"""

from __future__ import annotations

import asyncio
from typing import Any, Final

from common.clock import Clock
from market.collectors.cex import binance_parse_rest as bp
from market.collectors.cex.common_rest import RestBase
from market.collectors.cex.oi_history_rest import OiQuery
from market.collectors.cex.options_rest import CexRestOptions
from market.domain import Bar1m, MarketKind, OiSnap, Venue
from market.ports_p5 import OiPeriod
from netkit import HttpClient, Params

__all__ = ["GROUP_DAPI", "BinanceCoinmRestCollector"]

GROUP_DAPI: Final = "dapi"

_W_OPEN_INTEREST: Final = 1
_W_PREMIUM_INDEX: Final = 10
_W_EXCHANGE_INFO: Final = 1
_W_OI_HISTORY: Final = 1
_CONTRACT_TYPE: Final = "PERPETUAL"


class BinanceCoinmRestCollector(RestBase):
    """`OiSource` + `OiHistorySource` + `Klines1mSource`（perp）：币本位永续。"""

    venue: Venue = "binance_coinm"
    kline_markets: frozenset[MarketKind] = frozenset({"perp"})

    def __init__(self, http: HttpClient, clock: Clock, options: CexRestOptions) -> None:
        super().__init__(http, clock, options)
        # 合约面值是合约规格，不随行情变化：每个合约只查一次 exchangeInfo。
        self._contract_sizes: dict[str, float] = {}

    async def fetch_klines_1m(
        self, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> list[Bar1m]:
        self._require_market(market, self.kline_markets)
        page = self._opt.binance_perp_kline_page

        async def fetch_window(lower: int, upper: int) -> list[Bar1m]:
            params: Params = {
                "symbol": f"{symbol}USD_PERP",
                "interval": "1m",
                "startTime": lower,
                "endTime": upper - 1,
                "limit": page,
            }
            body = await self._dapi("/dapi/v1/klines", params, bp.perp_kline_weight(page))
            return bp.parse_coinm_klines_1m(body, symbol)

        return await self._paged_klines(market, symbol, (start_ms, end_ms), page, fetch_window)

    async def fetch_oi(self, symbol: str) -> OiSnap:
        contract = f"{symbol}USD_PERP"
        oi_body, premium_body, size_usd = await asyncio.gather(
            self._dapi("/dapi/v1/openInterest", {"symbol": contract}, _W_OPEN_INTEREST),
            self._dapi("/dapi/v1/premiumIndex", {"symbol": contract}, _W_PREMIUM_INDEX),
            self._contract_size(contract),
        )
        contracts, ts_ms = bp.parse_open_interest(oi_body, "binance dapi openInterest")
        premium = bp.parse_coinm_premium(premium_body, contract)
        oi_usd = contracts * size_usd
        snap = OiSnap(
            venue=self.venue,
            symbol=symbol,
            ts_ms=ts_ms if ts_ms is not None else self._clock.now_ms(),
            oi_base=oi_usd / premium.mark_price,
            oi_usd=oi_usd,
        )
        self._log.debug(
            "oi_fetched",
            symbol=symbol,
            contracts=contracts,
            contract_size_usd=size_usd,
            oi_base=snap.oi_base,
            oi_usd=snap.oi_usd,
        )
        return snap

    async def fetch_oi_history(
        self, symbol: str, start_ms: int, end_ms: int, period: OiPeriod
    ) -> list[OiSnap]:
        page = self._opt.binance_oi_page
        size_usd = await self._contract_size(f"{symbol}USD_PERP")
        oldest_ms = self._clock.now_ms() - self._opt.binance_oi_history_ms

        async def fetch_window(lower: int, upper: int) -> list[OiSnap]:
            params: Params = {
                "pair": f"{symbol}USD",
                "contractType": _CONTRACT_TYPE,
                "period": period,
                "startTime": lower,
                "endTime": upper - 1,
                "limit": page,
            }
            body = await self._dapi("/futures/data/openInterestHist", params, _W_OI_HISTORY)
            return bp.parse_coinm_oi_history(body, symbol, size_usd)

        query = OiQuery(start_ms, end_ms, period, page, oldest_ms)
        return await self._oi_history(symbol, query, fetch_window)

    async def _contract_size(self, contract: str) -> float:
        cached = self._contract_sizes.get(contract)
        if cached is not None:
            return cached
        body = await self._dapi("/dapi/v1/exchangeInfo", None, _W_EXCHANGE_INFO)
        size = bp.parse_coinm_contract_size(body, contract)
        self._contract_sizes = {**self._contract_sizes, contract: size}
        self._log.info("contract_size_loaded", contract=contract, contract_size_usd=size)
        return size

    async def _dapi(self, path: str, params: Params | None, weight: int) -> Any:
        return await self._http.get_json(
            f"{self._opt.binance_dapi_url}{path}",
            params,
            group=GROUP_DAPI,
            cost=weight / self._opt.binance_dapi_weight_per_token,
        )
