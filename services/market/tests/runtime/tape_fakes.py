"""成交回补测试用的假成交接口：编号逐一连续、每分钟固定几笔，可以翻到第 1 笔。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from market.domain import Bar1m, TradeBucket, Venue
from market.domain_p6 import TradePrint
from market.runtime.tuning import MINUTE_MS
from netkit import CollectorError

SYMBOL = "BTC"
STEP_MS = 15_000
"""每 15 秒一笔：每分钟 4 笔，主动买、主动卖交替，各 2 笔。"""
SIZE = 2.5
BASE_ID = 1_000_000


@dataclass(slots=True)
class FakeTape:
    """`TradeHistorySource` 的替身。

    Attributes:
        epoch_ms: 编号 `BASE_ID` 那一笔的时刻（整分钟）。
        now_ms: 当前时刻；更晚的成交还不存在。
        missing: 接口里缺掉的编号。
        size_of: 按编号改写成交量（造偏差）。
        fail_next: 接下来几次请求依次抛出的错误。
    """

    epoch_ms: int
    now_ms: Callable[[], int]
    first_id: int = 1
    missing: frozenset[int] = frozenset()
    size_of: Callable[[int], float] = lambda _: SIZE
    fail_next: list[CollectorError] = field(default_factory=list)
    calls: list[tuple[int | None, int]] = field(default_factory=list)
    on_call: Callable[[int], object] = lambda _: None

    @property
    def venue(self) -> Venue:
        return "coinbase"

    def ts_of(self, trade_id: int) -> int:
        return self.epoch_ms + (trade_id - BASE_ID) * STEP_MS

    def id_at(self, ts_ms: int) -> int:
        """时刻 `ts_ms` 当时或之前最近的一笔。"""
        return BASE_ID + (ts_ms - self.epoch_ms) // STEP_MS

    def print_of(self, trade_id: int) -> TradePrint:
        return TradePrint(trade_id, self.ts_of(trade_id), self.size_of(trade_id), trade_id % 2 == 0)

    async def fetch_trades_before(
        self, symbol: str, before_id: int | None, limit: int
    ) -> tuple[TradePrint, ...]:
        assert symbol == SYMBOL
        self.calls.append((before_id, limit))
        self.on_call(len(self.calls))
        if self.fail_next:
            raise self.fail_next.pop(0)
        newest = self.id_at(self.now_ms())
        top = newest if before_id is None else min(before_id - 1, newest)
        found: list[TradePrint] = []
        while top >= self.first_id and len(found) < limit:
            if top not in self.missing:
                found.append(self.print_of(top))
            top -= 1
        return tuple(reversed(found))


def bar(open_ms: int, vol: float = 4 * SIZE) -> Bar1m:
    """Coinbase 的 1m 条：没有主动买卖量。"""
    return Bar1m("coinbase", "spot", SYMBOL, open_ms, 100.0, 101.0, 99.0, 100.0, vol)


def live_bucket(
    open_ms: int, *, buy: float = 2 * SIZE, sell: float = 2 * SIZE, complete: bool = True,
    trades: int = 4,
) -> TradeBucket:  # fmt: skip
    """实时成交流产出的桶。"""
    return TradeBucket("coinbase", "spot", SYMBOL, open_ms, buy, sell, trades, complete)


def minutes(start_ms: int, end_ms: int) -> range:
    return range(start_ms, end_ms, MINUTE_MS)
