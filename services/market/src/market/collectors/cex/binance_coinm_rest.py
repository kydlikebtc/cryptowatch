"""币安币本位 REST 采集器（场所 "binance_coinm"，只采 OI）。端点依据见 README_rest.md。

币本位合约按「张」计，一张是固定美元面值（`exchangeInfo.contractSize`，BTCUSD 为 100 美元）：
美元持仓 = 张数 × 面值；币数量 = 美元持仓 ÷ 标记价。
"""

from __future__ import annotations

import asyncio
from typing import Any, Final

from common.clock import Clock
from market.collectors.cex import binance_parse_rest as bp
from market.collectors.cex.common_rest import RestBase
from market.collectors.cex.options_rest import CexRestOptions
from market.domain import OiSnap, Venue
from netkit import HttpClient, Params

__all__ = ["GROUP_DAPI", "BinanceCoinmRestCollector"]

GROUP_DAPI: Final = "dapi"

_W_OPEN_INTEREST: Final = 1
_W_PREMIUM_INDEX: Final = 10
_W_EXCHANGE_INFO: Final = 1


class BinanceCoinmRestCollector(RestBase):
    """`OiSource`：币本位永续的未平仓量。"""

    venue: Venue = "binance_coinm"

    def __init__(self, http: HttpClient, clock: Clock, options: CexRestOptions) -> None:
        super().__init__(http, clock, options)
        # 合约面值是合约规格，不随行情变化：每个合约只查一次 exchangeInfo。
        self._contract_sizes: dict[str, float] = {}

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
