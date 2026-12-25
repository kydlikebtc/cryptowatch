"""长稳跑用的假数据源（`market.runtime.soak`）：不连外网，返回的条数与体积同真实接口。

能力的划分照着真实采集器：各场所给什么、不给什么都一样，运行时按能力安排的作业也就一样多。
订单簿与期权链是一轮里体积最大的两样，档数与合约数取线上见到的量级。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from common.clock import Clock
from market.domain import (
    Bar1m,
    BarHtf,
    BookLevel,
    BookSnap,
    DvolPoint,
    FundingSnap,
    HlAssetCtx,
    HtfInterval,
    MarketKind,
    OiSnap,
    OptionChain,
    OptionQuote,
    PriceSnap,
    SourceHealth,
    StablecoinCap,
    Venue,
)
from market.runtime.soak_db import expiry_days
from market.runtime.soak_tape import PriceTape, wobble
from market.runtime.sources import Sources
from market.runtime.tuning import DAY_MS, HOUR_MS, HTF_MS, MINUTE_MS

__all__ = ["build_soak_sources"]

_BOOK_LEVELS: Final[dict[Venue, int]] = {"binance": 4600, "coinbase": 850}
"""每侧多少档。"""
_STRIKES: Final = 36
"""每个交割日多少个行权价。"""


@dataclass(frozen=True, slots=True)
class _Source:
    """各类假数据源的公共部分。"""

    venue: Venue
    tape: PriceTape
    clock: Clock

    def health(self) -> SourceHealth:
        return SourceHealth(f"{self.venue}.rest", ok=True, last_ok_ms=self.clock.now_ms())

    async def aclose(self) -> None:
        return None


class _Klines(_Source):
    __slots__ = ()

    @property
    def kline_markets(self) -> frozenset[MarketKind]:
        if self.venue == "binance":
            return frozenset({"spot", "perp", "mark"})
        return frozenset({"spot"}) if self.venue == "coinbase" else frozenset({"perp"})

    async def fetch_klines_1m(
        self, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> list[Bar1m]:
        return [self.tape.bar(self.venue, market, at) for at in range(start_ms, end_ms, MINUTE_MS)]


class _Oi(_Source):
    __slots__ = ()

    async def fetch_oi(self, symbol: str) -> OiSnap:
        return self.tape.oi(self.venue, self.clock.now_ms())


class _Prices(_Source):
    __slots__ = ()

    async def fetch_prices(self, symbol: str) -> PriceSnap:
        return self.tape.prices(self.venue, self.clock.now_ms())


class _Funding(_Source):
    __slots__ = ()

    async def fetch_funding(self, symbol: str) -> FundingSnap:
        return self.tape.funding(self.venue, self.clock.now_ms())


class _Book(_Source):
    __slots__ = ()

    @property
    def book_markets(self) -> frozenset[MarketKind]:
        return frozenset({"spot"})

    async def fetch_book(self, market: MarketKind, symbol: str, depth_pct: float) -> BookSnap:
        now_ms = self.clock.now_ms()
        middle = self.tape.price(now_ms)
        return BookSnap(
            self.venue, market, symbol, now_ms, self._side(middle, -1, depth_pct, now_ms),
            self._side(middle, 1, depth_pct, now_ms), depth_pct, depth_pct,
        )  # fmt: skip

    def _side(
        self, middle: float, sign: int, depth_pct: float, now_ms: int
    ) -> tuple[BookLevel, ...]:
        count = _BOOK_LEVELS[self.venue]
        step = middle * depth_pct / 100 / count
        return tuple(
            BookLevel(
                round(middle + sign * step * (i + 0.5), 2),
                round(3.0 * wobble(now_ms // MINUTE_MS + i, 31 + sign) ** 6 + 0.0002, 5),
            )
            for i in range(count)
        )


_WEEK_OFFSET_MS: Final = 4 * DAY_MS
"""周线自周一起，而 1970-01-01 是周四。"""


class _Binance(_Klines, _Oi, _Prices, _Funding, _Book):
    """U 本位永续与现货；高周期 K 线只有它给。"""

    __slots__ = ()

    async def fetch_klines_htf(
        self, market: MarketKind, symbol: str, interval: HtfInterval, limit: int
    ) -> list[BarHtf]:
        step, offset = HTF_MS[interval], _WEEK_OFFSET_MS if interval == "1w" else 0
        closed = (self.clock.now_ms() - offset) // step * step + offset
        return [self.tape.htf(interval, closed - i * step) for i in range(limit, 0, -1)]


class _CoinM(_Klines, _Oi):
    __slots__ = ()


class _Perp(_Klines, _Oi, _Prices, _Funding):
    __slots__ = ()


class _Coinbase(_Klines, _Prices, _Book):
    __slots__ = ()


class _Hyperliquid(_Source):
    __slots__ = ()

    async def fetch_asset_ctx(self, symbol: str) -> HlAssetCtx:
        now_ms = self.clock.now_ms()
        oi, rate = self.tape.oi("hyperliquid", now_ms), self.tape.funding("hyperliquid", now_ms)
        price = self.tape.price(now_ms)
        return HlAssetCtx(symbol, now_ms, price, price, oi.oi_base * 2, rate.rate_pct)


class _Deribit(_Source):
    __slots__ = ()

    async def fetch_chain(self, symbol: str) -> OptionChain:
        now_ms = self.clock.now_ms()
        price = self.tape.price(now_ms)
        quotes = [
            quote for day in expiry_days(now_ms) for quote in _quotes(symbol, day, price, now_ms)
        ]
        return OptionChain(self.venue, symbol, now_ms, price, tuple(quotes))

    async def fetch_dvol(self, symbol: str) -> DvolPoint:
        return DvolPoint(symbol, self.clock.now_ms(), 48.5)

    async def fetch_dvol_history(self, symbol: str, start_ms: int, end_ms: int) -> list[DvolPoint]:
        first = -(-start_ms // DAY_MS) * DAY_MS
        return [
            DvolPoint(symbol, day, 42 + 14 * wobble(day // DAY_MS, 12))
            for day in range(first, end_ms, DAY_MS)
        ]


def _quotes(symbol: str, day_ms: int, price: float, now_ms: int) -> Sequence[OptionQuote]:
    """一个交割日的全部合约；离得越远行权价铺得越开。"""
    days = (day_ms - now_ms) / DAY_MS
    step = 500.0 if days < 10 else 1000.0 if days < 60 else 2500.0
    low = round(price / step) * step - step * _STRIKES / 2
    return [
        OptionQuote(
            f"{symbol}-{day_ms // DAY_MS}-{low + i * step:.0f}-{kind[0].upper()}",
            day_ms + 8 * HOUR_MS, low + i * step, kind,
            round(400 * wobble(day_ms // DAY_MS + i, 41 + len(kind)), 1), 1.0,
            round(45 + 0.02 * (i - _STRIKES / 2) ** 2, 2), price * (1 + days * 0.0001),
        )
        for i in range(_STRIKES)
        for kind in ("call", "put")
    ]  # fmt: skip


class _Llama(_Source):
    __slots__ = ()

    async def fetch_stablecoin_caps(self, days: int) -> list[StablecoinCap]:
        today = self.clock.now_ms() // DAY_MS * DAY_MS
        return [StablecoinCap(today - i * DAY_MS, 3.0e11 - i * 1e8) for i in reversed(range(days))]


def build_soak_sources(tape: PriceTape, clock: Clock) -> Sources:
    """一整套假数据源，与线上装配出来的 REST 部分一一对应；三条流不在其中。"""
    return Sources(
        rest=(
            _Binance("binance", tape, clock), _CoinM("binance_coinm", tape, clock),
            _Perp("bybit", tape, clock), _Perp("okx", tape, clock),
            _Coinbase("coinbase", tape, clock),
        ),
        hl=_Hyperliquid("hyperliquid", tape, clock),
        options=_Deribit("deribit", tape, clock),
        macro=_Llama("defillama", tape, clock),  # type: ignore[arg-type]
    )  # fmt: skip
