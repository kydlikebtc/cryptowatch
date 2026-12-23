"""逐笔成交 → 大额主动成交分档单元（`BigTradeCell`）的聚合器，与场所和传输无关。

规则（规格第 8 节）：

1. 同一毫秒、同方向的**连续**成交合并成一笔母单（一笔市价单会被拆成多条成交推送）；
2. 母单名义额达到哪几档门槛就取最高的一档，达不到最低档的丢弃；
3. 按成交均价落进价格桶，按成交时间归到整分钟；数量与笔数累加。

时间上的约定：

- 一分钟走完再过 `grace_ms` 才产出；乱序但没越过宽限的成交照常计入。
- 已产出的分钟在 `revise_minutes` 内如果又来了迟到的大额母单（断线补推、网络卡顿），整分钟
  **重发一遍累计值**——存储是覆盖写入，后写覆盖先写。更早的迟到成交只能丢弃并计数。
- 同一分钟内按成交 id 去重（重连后交易所可能重放）。
- 进程启动后的第一分钟、断线期间的分钟只含看到的部分：大额成交的统计本来就是「不少于」。

聚合器自身持有可变引用，但累加值都是整体替换的不可变元组；产出的 `BigTradeCell` 不可变。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Final

from chain.calc.mathx import floor_bin
from chain.collectors.cex.grid import MINUTE_MS, floor_to
from chain.domain import BigTradeCell, CexVenue, TradeTier

__all__ = ["BigAggConfig", "BigAggStats", "BigTradeAggregator", "Print"]

_TIERS: Final[tuple[TradeTier, TradeTier, TradeTier]] = (1, 2, 3)
_SIZE_DIGITS: Final = 8


@dataclass(frozen=True, slots=True)
class Print:
    """归一化后的一条成交推送。

    Attributes:
        trade_id: 场所内唯一，用于去重。
        base: 标的币数量（合约张数已换算）。
        taker_buy: 主动方是否为买方。
    """

    trade_id: str
    ts_ms: int
    price: float
    base: float
    taker_buy: bool


@dataclass(frozen=True, slots=True)
class BigAggConfig:
    """聚合参数。

    Attributes:
        tiers_usd: 三档母单名义额下限，升序（`panorama_v1.json` 的 `big.tiers_usd`）。
        bin_usd: 价格桶宽（`big.store_bin_usd`）。
        grace_ms: 一分钟走完后再等多久才产出。
        revise_minutes: 已产出的分钟保留多少分钟以便修订。
    """

    tiers_usd: tuple[float, float, float]
    bin_usd: float
    grace_ms: int = 3_000
    revise_minutes: int = 3

    def __post_init__(self) -> None:
        if not 0 < self.tiers_usd[0] < self.tiers_usd[1] < self.tiers_usd[2]:
            raise ValueError(f"tiers_usd 必须为正且严格升序: {self.tiers_usd}")
        if self.bin_usd <= 0 or self.grace_ms < 0 or self.revise_minutes < 1:
            raise ValueError(f"聚合参数非法: {self}")

    def tier_of(self, notional_usd: float) -> TradeTier | None:
        """满足的最高一档；不够最低档为 None。"""
        floors = zip(_TIERS, self.tiers_usd, strict=True)
        matched = [tier for tier, floor in floors if notional_usd >= floor]
        return matched[-1] if matched else None


@dataclass(frozen=True, slots=True)
class BigAggStats:
    """累计计数，写日志用。"""

    prints: int = 0
    parents: int = 0
    big_parents: int = 0
    duplicates: int = 0
    late_dropped: int = 0
    revised: int = 0


@dataclass(frozen=True, slots=True)
class _Parent:
    """正在合并的母单。"""

    ts_ms: int
    taker_buy: bool
    base: float
    quote: float

    def merged(self, trade: Print) -> _Parent:
        return replace(
            self, base=self.base + trade.base, quote=self.quote + trade.price * trade.base
        )


_CellKey = tuple[float, TradeTier]
_CellSum = tuple[float, float, int]
"""(主动买量, 主动卖量, 母单笔数)。"""


@dataclass(frozen=True, slots=True)
class _Minute:
    cells: Mapping[_CellKey, _CellSum]
    dirty: bool
    emitted: bool = False


class BigTradeAggregator:
    """一个场所、一个标的的聚合状态。`add` 喂成交，`drain` 取走完的分钟。"""

    def __init__(self, venue: CexVenue, symbol: str, config: BigAggConfig) -> None:
        self._venue: CexVenue = venue
        self._symbol = symbol
        self._cfg = config
        self._parent: _Parent | None = None
        self._minutes: dict[int, _Minute] = {}
        self._seen: dict[int, set[str]] = {}
        self._oldest_open_ms = 0
        self._stats = BigAggStats()

    @property
    def stats(self) -> BigAggStats:
        """累计计数的快照。"""
        return self._stats

    def add(self, trade: Print) -> None:
        """喂一条成交；重复或过老的只计数。"""
        open_ms = floor_to(trade.ts_ms, MINUTE_MS)
        if open_ms < self._oldest_open_ms:
            self._stats = replace(self._stats, late_dropped=self._stats.late_dropped + 1)
            return
        seen = self._seen.setdefault(open_ms, set())
        if trade.trade_id in seen:
            self._stats = replace(self._stats, duplicates=self._stats.duplicates + 1)
            return
        seen.add(trade.trade_id)
        self._stats = replace(self._stats, prints=self._stats.prints + 1)
        parent = self._parent
        if (
            parent is not None
            and parent.ts_ms == trade.ts_ms
            and parent.taker_buy == trade.taker_buy
        ):
            self._parent = parent.merged(trade)
            return
        self._close_parent()
        self._parent = _Parent(trade.ts_ms, trade.taker_buy, trade.base, trade.price * trade.base)

    def drain(self, now_ms: int) -> tuple[BigTradeCell, ...]:
        """走完且过了宽限的分钟：每分钟的全部非空单元，按 `(分钟, 价格桶, 档位)` 升序。"""
        settled_ms = now_ms - self._cfg.grace_ms
        if self._parent is not None and self._parent.ts_ms <= settled_ms:
            self._close_parent()
        cells: list[BigTradeCell] = []
        for open_ms in sorted(self._minutes):
            minute = self._minutes[open_ms]
            if not minute.dirty or open_ms + MINUTE_MS > settled_ms:
                continue
            cells.extend(self._cells(open_ms, minute))
            if minute.emitted:
                self._stats = replace(self._stats, revised=self._stats.revised + 1)
            self._minutes[open_ms] = replace(minute, dirty=False, emitted=True)
        self._forget(floor_to(settled_ms, MINUTE_MS) - self._cfg.revise_minutes * MINUTE_MS)
        return tuple(cells)

    # ------------------------------------------------------------ 内部
    def _close_parent(self) -> None:
        """母单合并完毕：够档的记进所在分钟。"""
        parent, self._parent = self._parent, None
        if parent is None:
            return
        tier = self._cfg.tier_of(parent.quote)
        self._stats = replace(self._stats, parents=self._stats.parents + 1)
        if tier is None:
            return
        self._stats = replace(self._stats, big_parents=self._stats.big_parents + 1)
        open_ms = floor_to(parent.ts_ms, MINUTE_MS)
        minute = self._minutes.get(open_ms, _Minute({}, dirty=True))
        key = (floor_bin(parent.quote / parent.base, self._cfg.bin_usd), tier)
        buy, sell, count = minute.cells.get(key, (0.0, 0.0, 0))
        added = (
            (buy + parent.base, sell, count + 1)
            if parent.taker_buy
            else (buy, sell + parent.base, count + 1)
        )
        self._minutes[open_ms] = replace(minute, cells={**minute.cells, key: added}, dirty=True)

    def _cells(self, open_ms: int, minute: _Minute) -> list[BigTradeCell]:
        return [
            BigTradeCell(
                venue=self._venue,
                symbol=self._symbol,
                open_ms=open_ms,
                price_bin=price_bin,
                tier=tier,
                buy_base=round(buy, _SIZE_DIGITS),
                sell_base=round(sell, _SIZE_DIGITS),
                n=count,
            )
            for (price_bin, tier), (buy, sell, count) in sorted(minute.cells.items())
        ]

    def _forget(self, before_ms: int) -> None:
        """丢掉 `before_ms` 之前的分钟；之后再来的更老成交一律算迟到。"""
        if before_ms <= self._oldest_open_ms:
            return
        self._oldest_open_ms = before_ms
        self._minutes = {ts: m for ts, m in self._minutes.items() if ts >= before_ms}
        self._seen = {ts: ids for ts, ids in self._seen.items() if ts >= before_ms}
