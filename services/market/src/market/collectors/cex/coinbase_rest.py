"""Coinbase REST 采集器（Coinbase Exchange 公开行情，现货）。端点依据见 README_rest.md。

能力：现货 1m K 线（不含主动买卖量）、现货价、现货订单簿、按成交编号往回翻页的公开成交。
没有永续，不实现 OI / 费率。
"""

from __future__ import annotations

from typing import Any, Final

from market.collectors.cex import coinbase_parse_rest as cp
from market.collectors.cex.common_rest import MINUTE_MS, RestBase, as_mapping, build_book
from market.domain import Bar1m, BookSnap, MarketKind, PriceSnap, Venue
from market.domain_p6 import TradePrint
from netkit import DEFAULT_GROUP, Params

__all__ = ["GROUP_TRADES", "CoinbaseRestCollector"]

GROUP_TRADES: Final = "trades"
"""成交翻页的限流分组：回补是后台慢活，单独限速。"""

_GRANULARITY_1M_S: Final = 60
_MS_PER_S: Final = 1000


class CoinbaseRestCollector(RestBase):
    """`Klines1mSource`（spot）+ `PriceSource` + `BookSource`（spot）+ `TradeHistorySource`。"""

    venue: Venue = "coinbase"
    kline_markets: frozenset[MarketKind] = frozenset({"spot"})
    book_markets: frozenset[MarketKind] = frozenset({"spot"})

    async def fetch_klines_1m(
        self, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> list[Bar1m]:
        self._require_market(market, self.kline_markets)
        page = self._opt.coinbase_candle_page

        async def fetch_window(lower: int, upper: int) -> list[Bar1m]:
            # start / end 是 Unix 秒、按开盘时刻两端含；一次请求超过 300 根会被整体拒绝。
            params: Params = {
                "granularity": _GRANULARITY_1M_S,
                "start": lower // _MS_PER_S,
                "end": (upper - MINUTE_MS) // _MS_PER_S,
            }
            return cp.parse_candles_1m(await self._get(symbol, "candles", params), symbol)

        return await self._paged_klines(market, symbol, (start_ms, end_ms), page, fetch_window)

    async def fetch_prices(self, symbol: str) -> PriceSnap:
        body = as_mapping(await self._get(symbol, "ticker", None), "coinbase ticker")
        price, ts_ms = cp.parse_ticker(body)
        return PriceSnap(venue=self.venue, symbol=symbol, ts_ms=ts_ms, spot_price=price)

    async def fetch_book(self, market: MarketKind, symbol: str, depth_pct: float) -> BookSnap:
        self._require_market(market, self.book_markets)
        body = as_mapping(
            await self._get(symbol, "book", {"level": self._opt.coinbase_book_level}),
            "coinbase book",
        )
        # level=2 是完整的聚合订单簿，两侧都不会被档数截断。
        snap = build_book(
            (self.venue, market, symbol),
            cp.parse_iso_ms(body.get("time"), "coinbase book time"),
            cp.parse_book_side(body, "bids"),
            cp.parse_book_side(body, "asks"),
            depth_pct,
            exhausted=(True, True),
        )
        self._log.debug(
            "book_fetched",
            symbol=symbol,
            bids=len(snap.bids),
            asks=len(snap.asks),
            auction_mode=body.get("auction_mode"),
        )
        return snap

    async def fetch_trades_before(
        self, symbol: str, before_id: int | None, limit: int
    ) -> tuple[TradePrint, ...]:
        """见 `market.ports_p6.TradeHistorySource`；`after` 是开区间，往更早的翻。"""
        params: dict[str, str | int] = {"limit": limit}
        if before_id is not None:
            params["after"] = before_id
        return cp.parse_trades(await self._get(symbol, "trades", params, group=GROUP_TRADES))

    async def _get(
        self, symbol: str, resource: str, params: Params | None, *, group: str = DEFAULT_GROUP
    ) -> Any:
        product = f"{symbol}-{self._opt.coinbase_quote}"
        url = f"{self._opt.coinbase_url}/products/{product}/{resource}"
        return await self._http.get_json(url, params, group=group)
