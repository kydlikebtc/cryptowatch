"""CEX 采集器的假实现：每所只实现自己真实支持的能力（运行时用 `isinstance` 判断）。

数据是确定性的：OI 从 80,000 缓慢上升，多空占比在 0.5–0.6 之间摆动。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import ClassVar, Final

from chain.domain import (
    CEX_BIG_SOURCES,
    CEX_REST_SOURCES,
    BigTradeCell,
    CexVenue,
    LiqOrder,
    MmrTier,
    OiPoint,
    RatioKind,
    RatioPoint,
    SourceHealth,
    TakerPoint,
)
from chain.testing._base import FakeSource, replay_then_wait
from chain.testing.clock import ManualClock
from chain.testing.factories import BASE_PRICE

__all__ = [
    "FakeBigTradeStream",
    "FakeBinance",
    "FakeBybit",
    "FakeCexCollector",
    "FakeOkx",
]

_RES_MS: Final = {"5m": 300_000, "1h": 3_600_000}
_KINDS: Final[dict[str, RatioKind]] = {
    "top_position": "top_position", "top_account": "top_account", "all_account": "all_account",
}  # fmt: skip
_ALL_KINDS: Final = frozenset(_KINDS)


def _grid(start_ms: int, end_ms: int, res: str) -> range:
    step = _RES_MS[res]
    return range(-(-start_ms // step) * step, end_ms, step)


@dataclass(slots=True)
class FakeCexCollector:
    """三所共有的部分：场所、健康、OI 历史、多空统计。"""

    clock: ManualClock
    base: FakeSource = field(init=False)
    venue_name: ClassVar[CexVenue] = "binance"
    kinds: ClassVar[frozenset[str]] = _ALL_KINDS

    def __post_init__(self) -> None:
        self.base = FakeSource(CEX_REST_SOURCES[self.venue_name], self.clock)

    @property
    def venue(self) -> CexVenue:
        """场所。"""
        return self.venue_name

    @property
    def ratio_kinds(self) -> frozenset[str]:
        """支持的口径。"""
        return self.kinds

    async def fetch_oi_history(
        self, symbol: str, start_ms: int, end_ms: int, res: str
    ) -> list[OiPoint]:
        """每个周期边界一个点。"""
        await self.base._enter("fetch_oi_history", start_ms, end_ms, res)
        return [
            OiPoint(
                self.venue, symbol, ts, 80_000 + (ts // 300_000) % 500,
                (80_000 + (ts // 300_000) % 500) * BASE_PRICE, "5m" if res == "5m" else "1h",
            )
            for ts in _grid(start_ms, end_ms, res)
        ]  # fmt: skip

    async def fetch_ratios(
        self, symbol: str, kind: str, start_ms: int, end_ms: int, period: str
    ) -> list[RatioPoint]:
        """占比在 0.5–0.6 之间摆动。"""
        typed = _KINDS.get(kind)
        if typed is None or typed not in self.kinds:
            raise ValueError(f"{self.venue} 不支持口径 {kind}")
        await self.base._enter("fetch_ratios", kind, start_ms, end_ms, period)
        return [
            RatioPoint(
                self.venue, symbol, typed, ts, "5m" if period == "5m" else "1h",
                0.5 + (ts // 300_000 % 11) / 100,
            )
            for ts in _grid(start_ms, end_ms, period)
        ]  # fmt: skip

    def health(self) -> SourceHealth:
        """见 `FakeSource.health`。"""
        return self.base.health()

    async def aclose(self) -> None:
        """可重复调用。"""
        await self.base.aclose()


class FakeBinance(FakeCexCollector):
    """币安：OI 历史 + 三种多空统计。"""


class _WithTiers(FakeCexCollector):
    async def fetch_mmr_tiers(self, symbol: str) -> list[MmrTier]:
        """两档。"""
        await self.base._enter("fetch_mmr_tiers")
        first = 0.0033 if self.venue == "bybit" else 0.004
        now = self.clock.now_ms()
        return [
            MmrTier(self.venue, symbol, 1, 2_000_000.0, first, 100.0, now, "api"),
            MmrTier(self.venue, symbol, 2, 10_000_000.0, 0.005, 90.0, now, "api"),
        ]


class FakeBybit(_WithTiers):
    """Bybit：OI 历史 + 全体账户比 + 保证金档位。"""

    venue_name = "bybit"
    kinds = frozenset({"all_account"})


@dataclass(slots=True)
class FakeOkx(_WithTiers):
    """OKX：全部能力，含主动买卖量与带价强平单。"""

    orders: Sequence[LiqOrder] = ()
    venue_name: ClassVar[CexVenue] = "okx"

    async def fetch_taker(
        self, symbol: str, start_ms: int, end_ms: int, res: str
    ) -> list[TakerPoint]:
        """每周期买 60 卖 40。"""
        await self.base._enter("fetch_taker", start_ms, end_ms, res)
        return [
            TakerPoint(self.venue, symbol, ts, "5m" if res == "5m" else "1h", 60.0, 40.0)
            for ts in _grid(start_ms, end_ms, res)
        ]

    async def fetch_liq_orders(self, symbol: str, since_ms: int) -> list[LiqOrder]:
        """`orders` 里不早于 `since_ms` 的，升序。"""
        await self.base._enter("fetch_liq_orders", since_ms)
        rows = [o for o in self.orders if o.symbol == symbol and o.ts_ms >= since_ms]
        return sorted(rows, key=lambda o: o.ts_ms)


@dataclass(slots=True)
class FakeBigTradeStream:
    """`BigTradeStream`：依次放完给定单元后一直等待，直到被取消。"""

    venue: CexVenue
    clock: ManualClock
    items: Sequence[BigTradeCell] = ()
    base: FakeSource = field(init=False)

    def __post_init__(self) -> None:
        self.base = FakeSource(CEX_BIG_SOURCES[self.venue], self.clock)

    def cells(self, symbol: str) -> AsyncIterator[BigTradeCell]:
        """依次产出 `items`。"""
        self.base.calls.append(("cells", symbol))
        return replay_then_wait(self.items)

    def health(self) -> SourceHealth:
        """见 `FakeSource.health`。"""
        return self.base.health()

    async def aclose(self) -> None:
        """可重复调用。"""
        await self.base.aclose()
