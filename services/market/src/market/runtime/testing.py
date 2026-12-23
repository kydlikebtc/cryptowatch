"""测试替身：不连网的假采集器、假流与可拨动的时钟。

供本包的单测与集成测试使用；生产代码不依赖本模块。假采集器各自只实现对应场所
真实支持的能力（运行时用 `isinstance` 判断能力，所以要分成几个类）。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Final

from market.domain import (
    Bar1m,
    BarHtf,
    BookLevel,
    BookSnap,
    DvolPoint,
    FundingSnap,
    HlAssetCtx,
    HtfInterval,
    LastPrice,
    MarketKind,
    OiSnap,
    OptionChain,
    OptionQuote,
    PriceSnap,
    SourceHealth,
    StablecoinCap,
    TradeBucket,
    Venue,
)
from market.domain_p2 import LiqBucket
from market.runtime.tuning import DAY_MS, HTF_MS, MINUTE_MS
from netkit import CollectorError

__all__ = [
    "FakeDvolOptions",
    "FakeFullVenue",
    "FakeHl",
    "FakeLiqStream",
    "FakeMacro",
    "FakeOiVenue",
    "FakeOptions",
    "FakePerpVenue",
    "FakePriceStream",
    "FakeSpotVenue",
    "FakeTradeStream",
    "ManualClock",
    "make_bar",
]

BASE_PRICE: Final = 97_000.0


@dataclass(slots=True)
class ManualClock:
    """可拨动的时钟（测试里推进时间用）。"""

    ms: int

    def now_ms(self) -> int:
        return self.ms

    def advance(self, delta_ms: int) -> None:
        self.ms += delta_ms


def make_bar(venue: Venue, market: MarketKind, symbol: str, open_ms: int) -> Bar1m:
    """确定性的 1m 条；只有币安带主动买卖量。"""
    close = BASE_PRICE + (open_ms // MINUTE_MS) % 50
    buy = 6.0 if venue == "binance" else None
    sell = 4.0 if venue == "binance" else None
    return Bar1m(venue, market, symbol, open_ms, close - 5, close + 10, close - 10, close, 10.0,
                 buy, sell)  # fmt: skip


@dataclass(slots=True)
class _Base:
    """假采集器的公共部分。

    Attributes:
        fail: 这些方法名被调用时抛 `CollectorError`。
        hang: 这些方法名被调用时一直挂起（测时间预算）。
        calls: 调用记录 `(方法名, 参数…)`。
        ok: `health()` 自报是否可用。
    """

    venue: Venue
    clock: ManualClock
    fail: set[str] = field(default_factory=set)
    hang: set[str] = field(default_factory=set)
    calls: list[tuple[object, ...]] = field(default_factory=list)
    ok: bool = True
    closed: int = 0

    async def _enter(self, name: str, *args: object) -> None:
        self.calls.append((name, *args))
        if name in self.hang:
            await asyncio.Event().wait()
        if name in self.fail:
            raise CollectorError(f"{self.venue} {name} 失败")

    def called(self, name: str) -> list[tuple[object, ...]]:
        return [call for call in self.calls if call[0] == name]

    def health(self) -> SourceHealth:
        return SourceHealth(
            source=f"{self.venue}.rest",
            ok=self.ok,
            last_ok_ms=self.clock.now_ms() if self.ok else None,
            latency_ms=12 if self.ok else None,
            error=None if self.ok else "连续失败",
        )

    async def aclose(self) -> None:
        self.closed += 1


class _Klines(_Base):
    markets: frozenset[MarketKind] = frozenset({"perp"})

    @property
    def kline_markets(self) -> frozenset[MarketKind]:
        return self.markets

    async def fetch_klines_1m(
        self, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> list[Bar1m]:
        await self._enter("fetch_klines_1m", market, start_ms, end_ms)
        return [make_bar(self.venue, market, symbol, t) for t in range(start_ms, end_ms, MINUTE_MS)]


class _Snaps(_Base):
    async def fetch_oi(self, symbol: str) -> OiSnap:
        await self._enter("fetch_oi")
        return OiSnap(self.venue, symbol, self.clock.now_ms(), 1000.0, 1000.0 * BASE_PRICE)

    async def fetch_funding(self, symbol: str) -> FundingSnap:
        await self._enter("fetch_funding")
        return FundingSnap(self.venue, symbol, self.clock.now_ms(), 0.01, 8.0)

    async def fetch_prices(self, symbol: str) -> PriceSnap:
        await self._enter("fetch_prices")
        return PriceSnap(self.venue, symbol, self.clock.now_ms(), BASE_PRICE + 10, BASE_PRICE,
                         BASE_PRICE + 5, BASE_PRICE - 5)  # fmt: skip


class _Book(_Base):
    @property
    def book_markets(self) -> frozenset[MarketKind]:
        return frozenset({"spot"})

    async def fetch_book(self, market: MarketKind, symbol: str, depth_pct: float) -> BookSnap:
        await self._enter("fetch_book", market, depth_pct)
        return BookSnap(
            self.venue, market, symbol, self.clock.now_ms(),
            bids=(BookLevel(BASE_PRICE - 50, 12.0),), asks=(BookLevel(BASE_PRICE + 50, 9.0),),
            depth_pct=depth_pct, covered_pct=depth_pct,
        )  # fmt: skip


class FakePerpVenue(_Klines, _Snaps):
    """Bybit / OKX：永续 1m K 线 + OI / 费率 / 价格。"""


class FakeFullVenue(_Klines, _Snaps, _Book):
    """币安：现货 + 永续 1m K 线、高周期 K 线、OI / 费率 / 价格、现货订单簿。"""

    markets = frozenset({"spot", "perp"})

    async def fetch_klines_htf(
        self, market: MarketKind, symbol: str, interval: HtfInterval, limit: int
    ) -> list[BarHtf]:
        await self._enter("fetch_klines_htf", interval, limit)
        step = HTF_MS[interval]
        last_open = self.clock.now_ms() // step * step - step
        return [
            BarHtf(self.venue, market, symbol, interval, last_open - i * step,
                   BASE_PRICE, BASE_PRICE + 100, BASE_PRICE - 100, BASE_PRICE + i, 500.0)
            for i in reversed(range(limit))
        ]  # fmt: skip


class FakeSpotVenue(_Klines, _Book):
    """Coinbase：现货 1m K 线、现货价、现货订单簿。"""

    markets = frozenset({"spot"})

    async def fetch_prices(self, symbol: str) -> PriceSnap:
        await self._enter("fetch_prices")
        return PriceSnap(self.venue, symbol, self.clock.now_ms(), spot_price=BASE_PRICE + 20)


class FakeOiVenue(_Base):
    """币安币本位：只有 OI。"""

    async def fetch_oi(self, symbol: str) -> OiSnap:
        await self._enter("fetch_oi")
        return OiSnap(self.venue, symbol, self.clock.now_ms(), 300.0, 300.0 * BASE_PRICE)


class FakeHl(_Base):
    async def fetch_asset_ctx(self, symbol: str) -> HlAssetCtx:
        await self._enter("fetch_asset_ctx")
        return HlAssetCtx(symbol, self.clock.now_ms(), BASE_PRICE + 8, BASE_PRICE, 250.0, 0.00125)


class FakeOptions(_Base):
    async def fetch_chain(self, symbol: str) -> OptionChain:
        await self._enter("fetch_chain")
        now_ms = self.clock.now_ms()
        quote = OptionQuote(f"{symbol}-X-100000-C", now_ms + DAY_MS, 100_000.0, "call", 5.0, 1.0,
                            55.0, BASE_PRICE)  # fmt: skip
        return OptionChain(self.venue, symbol, now_ms, BASE_PRICE, (quote,))

    async def fetch_dvol(self, symbol: str) -> DvolPoint:
        await self._enter("fetch_dvol")
        return DvolPoint(symbol, self.clock.now_ms(), 48.5)


class FakeDvolOptions(FakeOptions):
    """带 DVOL 日度历史的 Deribit（P2 助推因子的一年分位用）；点打在每天收盘的 00:00 UTC。"""

    async def fetch_dvol_history(self, symbol: str, start_ms: int, end_ms: int) -> list[DvolPoint]:
        await self._enter("fetch_dvol_history", start_ms, end_ms)
        first = -(-start_ms // DAY_MS) * DAY_MS
        return [
            DvolPoint(symbol, day_ms, 40.0 + (day_ms // DAY_MS) % 20)
            for day_ms in range(first, end_ms, DAY_MS)
        ]


class FakeMacro(_Base):
    async def fetch_stablecoin_caps(self, days: int) -> list[StablecoinCap]:
        await self._enter("fetch_stablecoin_caps", days)
        day = self.clock.now_ms() // DAY_MS * DAY_MS
        return [StablecoinCap(day - i * DAY_MS, 3.0e11 - i * 1e8) for i in reversed(range(days))]


class FakeTradeStream:
    """成交流：依次产出预置的桶，然后一直挂着（像真实的无限流）；`crash_first` 让首次迭代抛异常。"""

    def __init__(
        self,
        venue: Venue,
        market: MarketKind,
        buckets: Sequence[TradeBucket],
        *,
        crash_first: bool = False,
    ) -> None:
        self._venue: Venue = venue
        self._market: MarketKind = market
        self._buckets = tuple(buckets)
        self._crash = crash_first
        self.iterations = 0
        self.closed = 0
        self.drained = asyncio.Event()

    @property
    def venue(self) -> Venue:
        return self._venue

    @property
    def market(self) -> MarketKind:
        return self._market

    async def buckets(self, symbol: str) -> AsyncIterator[TradeBucket]:
        self.iterations += 1
        if self._crash and self.iterations == 1:
            raise RuntimeError("成交流意外崩溃")
        for bucket in self._buckets:
            yield bucket
        self.drained.set()
        await asyncio.Event().wait()

    def health(self) -> SourceHealth:
        return SourceHealth(f"{self._venue}.ws", ok=True, last_ok_ms=1)

    async def aclose(self) -> None:
        self.closed += 1


class FakeLiqStream:
    """强平流：依次产出预置的桶，然后一直挂着；`crash_first` 让首次迭代抛异常。"""

    def __init__(
        self, venue: Venue, buckets: Sequence[LiqBucket], *, crash_first: bool = False
    ) -> None:
        self._venue: Venue = venue
        self._buckets = tuple(buckets)
        self._crash = crash_first
        self.iterations = 0
        self.closed = 0
        self.drained = asyncio.Event()

    @property
    def venue(self) -> Venue:
        return self._venue

    async def buckets(self, symbol: str) -> AsyncIterator[LiqBucket]:
        self.iterations += 1
        if self._crash and self.iterations == 1:
            raise RuntimeError("强平流意外崩溃")
        for bucket in self._buckets:
            yield bucket
        self.drained.set()
        await asyncio.Event().wait()

    def health(self) -> SourceHealth:
        return SourceHealth(f"{self._venue}.liq.ws", ok=True, last_ok_ms=1)

    async def aclose(self) -> None:
        self.closed += 1


class FakePriceStream:
    """价格流：测试往 `queue` 里放价，流就产出。"""

    def __init__(self, venue: Venue = "binance") -> None:
        self._venue: Venue = venue
        self.queue: asyncio.Queue[LastPrice] = asyncio.Queue()
        self.closed = 0

    @property
    def venue(self) -> Venue:
        return self._venue

    async def ticks(self, symbol: str) -> AsyncIterator[LastPrice]:
        while True:
            yield await self.queue.get()

    def health(self) -> SourceHealth:
        return SourceHealth(f"{self._venue}.ws", ok=True, last_ok_ms=1)

    async def aclose(self) -> None:
        self.closed += 1
