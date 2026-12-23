"""清算估算模型的输入：读一段历史、清点缺了什么、哪几所跟得上（规格 7.1）。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from chain.calc import liq_est as liq_calc
from chain.calc.liq_est import Bucket5m
from chain.domain import CexVenue, MktBar1m, OiPoint
from chain.ports import ChainStore, MarketReader
from chain.rules import LiqEstRules
from chain.runtime.cex_inputs import oi_moments
from chain.runtime.market_view import oi_window, read_bars, settled_end
from chain.runtime.receipts import GapGate, InputKind, Loader, Shortfall, count_spans
from chain.runtime.tuning import HOUR_MS, MINUTE_MS, STEP5_MS

__all__ = ["BucketSlice", "Horizon", "LiqInputs", "load_buckets"]

_MINUTES: Final = STEP5_MS // MINUTE_MS


@dataclass(frozen=True, slots=True)
class BucketSlice:
    """一段历史的 5 分钟桶（按 `(open_ms, venue)` 升序），以及这段里没给齐的输入。"""

    buckets: tuple[Bucket5m, ...]
    short: tuple[Shortfall, ...]


@dataclass(frozen=True, slots=True)
class Horizon:
    """这一轮能推进到哪，以及行情断更、跟不上的所。"""

    end_ms: int
    lagging: tuple[CexVenue, ...] = ()


@dataclass(frozen=True, slots=True)
class LiqInputs:
    """一个标的的全部模型输入。只读库，不留状态。"""

    symbol: str
    venues: tuple[CexVenue, ...]
    store: ChainStore
    market: MarketReader
    rules: LiqEstRules

    # ------------------------------------------------------------ 读一段
    def read(self, start_ms: int, end_ms: int) -> BucketSlice:
        """各所这一段的桶混排。

        OKX 早期的 OI 只有 1 小时点，要靠整小时的成交量分摊，所以历史分段一律按整点切。

        Raises:
            chain.errors.MarketDbError: 读行情库失败，或库现在读不到。
            chain.errors.StorageError: 读本服务的库失败。
        """
        found: list[Bucket5m] = []
        short: list[Shortfall] = []
        for venue in self.venues:
            bars = read_bars(self.market, venue, "perp", self.symbol, start_ms, end_ms)
            marks = self.market.bars_1m(venue, "mark", self.symbol, start_ms, end_ms)
            points = oi_window(self.store, venue, self.symbol, start_ms, end_ms + 1)
            found += liq_calc.build_buckets(
                venue, bars, marks, points, start_ms=start_ms, end_ms=end_ms, rules=self.rules
            )
            short += _short(venue, bars, marks, points, start_ms, end_ms)
        found.sort(key=lambda bucket: (bucket.open_ms, bucket.venue))
        return BucketSlice(tuple(found), tuple(short))

    def loaders(self) -> dict[InputKind, Loader]:
        """核对欠账用的读法，口径与 `_short` 一致。"""

        def opens(kind: str) -> Loader:
            return lambda venue, lo, hi: [
                bar.open_ms for bar in self.market.bars_1m(venue, kind, self.symbol, lo, hi)
            ]

        def oi(venue: CexVenue, lo: int, hi: int) -> Sequence[int]:
            return oi_moments(oi_window(self.store, venue, self.symbol, lo + 1, hi + 1))

        return {"bars": opens("perp"), "mark": opens("mark"), "oi": oi}

    # ------------------------------------------------------------ 推进到哪
    def horizon(self, cursor_ms: int, now_ms: int, grace_ms: int, gate: GapGate) -> Horizon:
        """各所同一时刻的桶必须一次给齐，所以取跟得上的那些所里最早的边界。

        落后超过一小时的所不再等：它的行情断了，不该拖住另外两所，但也不许拿旧仓位继续参与合成。
        从零重建（`cursor_ms` 为 0）时不等行情缺口，理由同 `CexInputs.target`。

        Raises:
            chain.errors.MarketDbError, chain.errors.StorageError: 读库失败。
        """
        ends = {
            venue: settled_end(
                self.market, self.store, venue, self.symbol, now_ms,
                step_ms=STEP5_MS, grace_ms=grace_ms,
            )
            for venue in self.venues
        }  # fmt: skip
        newest = max(ends.values(), default=0)
        alive = [venue for venue, end in ends.items() if end and newest - end <= HOUR_MS]
        lagging = tuple(venue for venue in self.venues if newest and venue not in alive)
        end_ms = min((ends[venue] for venue in alive), default=0)
        if cursor_ms and end_ms > cursor_ms:
            limits = [
                gate.limit(venue, self._first_gap(venue, cursor_ms, end_ms), end_ms, now_ms)
                for venue in alive
            ]
            end_ms = min(limits)
        return Horizon(end_ms, lagging)

    def _first_gap(self, venue: CexVenue, start_ms: int, end_ms: int) -> int | None:
        """待推进区间里第一个缺 1 分钟条的 5 分钟桶；都齐为 None。"""
        bars = read_bars(self.market, venue, "perp", self.symbol, start_ms, end_ms)
        gaps = _count("bars", venue, [b.open_ms for b in bars], start_ms, end_ms, _MINUTES)
        return gaps[0].start_ms if gaps else None


def _short(
    venue: CexVenue,
    bars: Sequence[MktBar1m],
    marks: Sequence[MktBar1m],
    points: Sequence[OiPoint],
    start_ms: int,
    end_ms: int,
) -> list[Shortfall]:
    """三种输入各自没给齐的 5 分钟桶；OI 数的是 `(开盘, 收盘]`，口径同 `CexInputs`。"""
    oi = [ts - 1 for ts in oi_moments(points)]
    return [
        *_count("bars", venue, [bar.open_ms for bar in bars], start_ms, end_ms, _MINUTES),
        *_count("mark", venue, [bar.open_ms for bar in marks], start_ms, end_ms, _MINUTES),
        *_count("oi", venue, oi, start_ms, end_ms, 1),
    ]


def _count(
    kind: InputKind, venue: CexVenue, moments: list[int], start_ms: int, end_ms: int, expected: int
) -> list[Shortfall]:
    return count_spans(
        kind, venue, moments,
        start_ms=start_ms, end_ms=end_ms, step_ms=STEP5_MS, expected=expected,
    )  # fmt: skip


def load_buckets(
    market: MarketReader,
    store: ChainStore,
    venues: tuple[CexVenue, ...],
    symbol: str,
    start_ms: int,
    end_ms: int,
    rules: LiqEstRules,
) -> tuple[Bucket5m, ...]:
    """`LiqInputs.read` 的桶部分（`liq-calibrate` 用）。"""
    return LiqInputs(symbol, venues, store, market, rules).read(start_ms, end_ms).buckets
