"""批次状态机的输入：读一段原始数据、清点缺了什么、这一轮能推进到哪个整点（规格 6.1）。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from chain.calc import cex as cex_calc
from chain.calc.cex import CexHour
from chain.collectors.cex.backfill import DEFAULT_PLAN
from chain.domain import CexVenue, MktBar1m, OiPoint, TakerPoint
from chain.ports import ChainStore, MarketReader
from chain.rules import CexRules
from chain.runtime.market_view import oi_window, read_bars, settled_end
from chain.runtime.receipts import GapGate, InputKind, Loader, Shortfall, count_spans
from chain.runtime.tuning import HOUR_MS, MINUTE_MS, S_MS, STEP5_MS, Tuning, floor_to
from common.logging import get_logger

__all__ = ["CexInputs", "HourSlice", "grace_ms", "has_taker", "load_hours"]

_log = get_logger(__name__)
_MINUTES: Final = HOUR_MS // MINUTE_MS
_OI_POINTS: Final = HOUR_MS // STEP5_MS


def grace_ms(rules: CexRules, tuning: Tuning) -> int:
    """一个边界的 OI 最多等多久：正常滞后 + 全部重试 + 余量。"""
    fetch = rules.fetch
    return round(
        (fetch.delay_s + fetch.retries * fetch.retry_gap_s + tuning.settle_margin_s) * S_MS
    )


def has_taker(venue: CexVenue) -> bool:
    """该所有没有 1 小时主动买卖量可以退回（只有 OKX 有）。"""
    return any(plan.metric == "taker" and plan.res == "1h" for plan in DEFAULT_PLAN[venue])


def _flow_minutes(bars: Sequence[MktBar1m]) -> Counter[int]:
    """整点 → 这个小时里带买卖量的分钟数。"""
    return Counter(floor_to(bar.open_ms, HOUR_MS) for bar in bars if bar.net_base is not None)


def _owed_taker(
    venue: CexVenue,
    hours: Sequence[CexHour],
    bars: Sequence[MktBar1m],
    taker: Sequence[TakerPoint],
) -> tuple[Shortfall, ...]:
    """该用官方 1 小时值、但还没拿到的小时：成交流不足 60 分钟就算，哪怕已经够门槛先用上了。

    只记「净量为空」的话，57 分钟的小时会一直停在残缺的成交流上，结果就随官方值到得早晚而变。
    """
    if not has_taker(venue):
        return ()
    flows, known = _flow_minutes(bars), {point.ts_ms for point in taker}
    return tuple(
        Shortfall("taker", venue, hour.open_ms, hour.open_ms + HOUR_MS, 0)
        for hour in hours
        if flows[hour.open_ms] < _MINUTES and hour.open_ms not in known
    )


@dataclass(frozen=True, slots=True)
class HourSlice:
    """一段历史聚合出来的小时，以及这段里没给齐的输入。"""

    hours: tuple[CexHour, ...]
    short: tuple[Shortfall, ...]


def oi_moments(points: Sequence[OiPoint]) -> list[int]:
    """有 OI 点的时刻，去重升序；5 分钟与 1 小时点落在同一刻算一个。"""
    return sorted({point.ts_ms for point in points})


@dataclass(frozen=True, slots=True)
class CexInputs:
    """一个标的的全部批次输入。只读库，不留状态。"""

    symbol: str
    store: ChainStore
    market: MarketReader
    rules: CexRules
    tuning: Tuning

    # ------------------------------------------------------------ 读一段
    def read(self, venue: CexVenue, start_ms: int, end_ms: int) -> HourSlice:
        """读一段原始数据并聚合成小时；`start_ms` 必须是整点。

        Raises:
            chain.errors.MarketDbError: 读行情库失败，或库现在读不到。
            chain.errors.StorageError: 读本服务的库失败。
        """
        bars = read_bars(self.market, venue, "perp", self.symbol, start_ms, end_ms)
        return self.aggregate(venue, bars, start_ms, end_ms)

    def aggregate(
        self, venue: CexVenue, bars: Sequence[MktBar1m], start_ms: int, end_ms: int
    ) -> HourSlice:
        """把读好的 1 分钟条与库里的 OI、主动买卖量聚合成小时。"""
        margin = HOUR_MS  # 整点两端的 OI 允许有几分钟偏差
        points = oi_window(self.store, venue, self.symbol, start_ms - margin, end_ms + 1)
        taker = self._official(venue, bars, start_ms, end_ms)
        hours = cex_calc.aggregate_hours(
            venue,
            bars,
            points,
            taker,
            start_ms=start_ms,
            end_ms=end_ms,
            rules=self.rules,
        )
        owed = _owed_taker(venue, hours, bars, taker)
        return HourSlice(hours, (*self._short(venue, bars, points, start_ms, end_ms), *owed))

    def _official(
        self, venue: CexVenue, bars: Sequence[MktBar1m], start_ms: int, end_ms: int
    ) -> tuple[TakerPoint, ...]:
        """这一段里已经收全的官方 1 小时值；半截的当作还没公布。"""
        points = self.store.taker_points(venue, self.symbol, "1h", start_ms, end_ms)
        settled = cex_calc.settled_taker(bars, points)
        if len(settled) < len(points):
            partial = sorted({p.ts_ms for p in points} - {p.ts_ms for p in settled})
            _log.info("cex_taker_unsettled", venue=venue, hours=partial)
        return settled

    def _short(
        self,
        venue: CexVenue,
        bars: Sequence[MktBar1m],
        points: Sequence[OiPoint],
        start_ms: int,
        end_ms: int,
    ) -> tuple[Shortfall, ...]:
        """1 分钟条与 OI 没给齐的小时。OI 数的是 `(开盘, 收盘]`：期末那一点最容易晚到。"""
        minutes = count_spans(
            "bars", venue, [bar.open_ms for bar in bars],
            start_ms=start_ms, end_ms=end_ms, step_ms=HOUR_MS, expected=_MINUTES,
        )  # fmt: skip
        oi = count_spans(
            "oi", venue, [ts - 1 for ts in oi_moments(points)],
            start_ms=start_ms, end_ms=end_ms, step_ms=HOUR_MS, expected=_OI_POINTS,
        )  # fmt: skip
        return (*minutes, *oi)

    def loaders(self) -> dict[InputKind, Loader]:
        """核对欠账用的读法，口径与 `_short`、`_owed_taker` 一致。"""

        def bars(venue: CexVenue, lo: int, hi: int) -> Sequence[int]:
            return [b.open_ms for b in self.market.bars_1m(venue, "perp", self.symbol, lo, hi)]

        def oi(venue: CexVenue, lo: int, hi: int) -> Sequence[int]:
            return oi_moments(oi_window(self.store, venue, self.symbol, lo + 1, hi + 1))

        def taker(venue: CexVenue, lo: int, hi: int) -> Sequence[int]:
            if not self.store.taker_points(venue, self.symbol, "1h", lo, hi):
                return []  # 多半还没有，省得每轮都去读行情库
            held = self.market.bars_1m(venue, "perp", self.symbol, lo, hi)
            if not held:
                return []  # 库暂时打不开：没有 K 线可比，不能当成补上了
            return [p.ts_ms for p in self._official(venue, held, lo, hi)]

        return {"bars": bars, "oi": oi, "taker": taker}

    # ------------------------------------------------------------ 推进到哪
    def target(self, venue: CexVenue, cursor_ms: int, now_ms: int, gate: GapGate) -> int:
        """这一轮能推进到的整点；数据没到齐就停在它前面。

        从零重建（`cursor_ms` 为 0）时不等行情缺口：历史里可能有永远补不上的，而且重建出来的结果
        之后还会按回执重新核对。

        Raises:
            chain.errors.MarketDbError, chain.errors.StorageError: 读库失败。
        """
        end_ms = settled_end(
            self.market, self.store, venue, self.symbol, now_ms,
            step_ms=HOUR_MS, grace_ms=grace_ms(self.rules, self.tuning),
        )  # fmt: skip
        if end_ms <= cursor_ms:
            return end_ms
        end_ms = self._wait_taker(venue, end_ms, now_ms)
        if not cursor_ms or end_ms <= cursor_ms:
            return end_ms
        gap_ms = self._first_gap(venue, cursor_ms, end_ms)
        return gate.limit(venue, gap_ms, end_ms, now_ms)

    def _wait_taker(self, venue: CexVenue, end_ms: int, now_ms: int) -> int:
        """成交流缺了分钟的小时要用官方 1 小时值，它比 OI 晚几分钟，多等一会儿。

        等到 `taker_grace_s` 还没有就先按手上的成交流推进，并记进回执：之后补到了会从零重建。
        """
        if not has_taker(venue) or now_ms >= end_ms + round(self.tuning.taker_grace_s * S_MS):
            return end_ms
        open_ms = end_ms - HOUR_MS
        bars = self.market.bars_1m(venue, "perp", self.symbol, open_ms, end_ms)
        flows = _flow_minutes(bars)[open_ms]
        if flows >= _MINUTES:
            return end_ms
        if self._official(venue, bars, open_ms, end_ms):
            return end_ms
        _log.info("cex_taker_awaited", venue=venue, hour_ms=open_ms, flow_minutes=flows)
        return open_ms

    def _first_gap(self, venue: CexVenue, start_ms: int, end_ms: int) -> int | None:
        """待推进区间里第一个缺 1 分钟条的小时；都齐为 None。"""
        bars = read_bars(self.market, venue, "perp", self.symbol, start_ms, end_ms)
        gaps = count_spans(
            "bars", venue, [bar.open_ms for bar in bars],
            start_ms=start_ms, end_ms=end_ms, step_ms=HOUR_MS, expected=_MINUTES,
        )  # fmt: skip
        return gaps[0].start_ms if gaps else None


def load_hours(
    market: MarketReader,
    store: ChainStore,
    venue: CexVenue,
    symbol: str,
    start_ms: int,
    end_ms: int,
    rules: CexRules,
) -> tuple[CexHour, ...]:
    """一段历史的小时（`cex-replay` 用）；没有行情为空，由调用方说明。"""
    bars = market.bars_1m(venue, "perp", symbol, start_ms, end_ms)
    inputs = CexInputs(symbol, store, market, rules, Tuning())
    return inputs.aggregate(venue, bars, start_ms, end_ms).hours
