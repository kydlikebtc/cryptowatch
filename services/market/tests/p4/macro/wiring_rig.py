"""宏观接线测试共用的假件与造数据小工具。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from market.domain import BarHtf, HtfInterval, MarketKind, Venue
from market.p4.macro.gate import Pulled
from market.p4.macro.wiring_rules import PaceRules
from netkit import CollectorError, SourceHealth
from quant.series import DAY_MS, HOUR_MS

PACE = PaceRules(check_s=60, timeout_s=50, retry_base_s=100, retry_max_s=350)


def hourly(
    last_close_ms: int, prices: Sequence[float], *, venue: Venue = "binance", symbol: str = "QQQ",
    interval: HtfInterval = "1h",
) -> list[BarHtf]:  # fmt: skip
    """连续的 K 线，最后一根收盘在 `last_close_ms`。"""
    step = HOUR_MS if interval == "1h" else DAY_MS
    n = len(prices)
    return [
        BarHtf(venue, "perp", symbol, interval, last_close_ms - step * (n - i), p, p, p, p, 1.0)
        for i, p in enumerate(prices)
    ]


@dataclass
class Klines:
    """按 (周期) 给预先放好的 K 线；没放就报错，像接口失败一样。"""

    bars: dict[HtfInterval, list[BarHtf]] = field(default_factory=dict)
    calls: list[tuple[HtfInterval, int]] = field(default_factory=list)

    async def fetch_klines_htf(
        self, market: MarketKind, symbol: str, interval: HtfInterval, limit: int
    ) -> list[BarHtf]:
        self.calls.append((interval, limit))
        if interval not in self.bars:
            raise CollectorError("https://example.test/klines?symbol=QQQUSDT 失败")
        return self.bars[interval][-limit:]


@dataclass
class FakePull:
    """闸门后面的取数动作：`error` 不为 None 时抛它。"""

    next_ms: int = 0
    sharp: bool = False
    error: BaseException | None = None
    calls: list[int] = field(default_factory=list)
    closed: int = 0

    async def run(self, now_ms: int) -> Pulled:
        self.calls.append(now_ms)
        if self.error is not None:
            raise self.error
        return Pulled(written=7, next_ms=self.next_ms, sharp=self.sharp)

    def health(self) -> SourceHealth:
        return SourceHealth("fake.rest", self.error is None)

    async def aclose(self) -> None:
        self.closed += 1
