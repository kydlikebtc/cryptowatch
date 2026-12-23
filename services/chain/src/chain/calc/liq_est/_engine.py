"""清算估算模型的逐桶推进（规格 7.2），`step_liq_est` 与 `calibrate` 共用同一份实现。

顺序固定：触价移除 → 时间衰减 → 噪声门槛 → 开仓或平仓。每所每档每个杠杆一本账（见 `_book`），
名义额按**权重 1** 记，权重只在两处用到：输出，以及「在场名义额不超过该所 OI」的上限。
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import groupby
from typing import Final

from chain.calc.liq_est._book import Book
from chain.calc.liq_est.types import Bucket5m, LotBook, OiTrack
from chain.calc.mathx import clamp
from chain.rules import LiqEstRules
from contract import CEX_VENUES, LIQ_PROFILES, CexVenue, LiqProfileId, PositionSide

__all__ = [
    "STEP_MS",
    "Engine",
    "Pool",
    "Sweep",
    "cohort_ms",
    "group_by_time",
    "history_ratio",
]

STEP_MS: Final = 5 * 60_000
_HOUR_MS: Final = 3_600_000
_COHORTS: Final = 36
"""一个窗口切成多少批开仓：lot 按批过期，实际窗口最多比设定长 1/36（归并粒度，不是判定阈值）。"""
_CAP_MARGIN: Final = 1.0 - 1e-12
_PCT: Final = 100.0
_SIDES: Final[tuple[PositionSide, ...]] = ("long", "short")

_Counts = tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class Sweep:
    """一本账在一个桶里被移除的一格；`usd` 按权重 1 计，`index` 是价位桶序号。"""

    profile: LiqProfileId
    venue: CexVenue
    side: PositionSide
    lev: float
    index: int
    usd: float


def cohort_ms(rules: LiqEstRules, profile: LiqProfileId) -> int:
    """一批开仓的时长。"""
    return max(STEP_MS, rules.profiles[profile].window_h * _HOUR_MS // _COHORTS)


def history_ratio(counts: _Counts, rules: LiqEstRules, profile: LiqProfileId) -> float:
    """窗口内有效 OI 桶数 ÷ 应有数量，封顶 1。"""
    expected = rules.profiles[profile].window_h * _HOUR_MS / STEP_MS
    return min(1.0, sum(n for _, n in counts) / expected)


def group_by_time(buckets: Sequence[Bucket5m]) -> Iterable[tuple[int, tuple[Bucket5m, ...]]]:
    """按开盘时刻分组（输入须已按 `(open_ms, venue)` 升序）。"""
    for open_ms, group in groupby(buckets, key=lambda b: b.open_ms):
        yield open_ms, tuple(group)


class Pool:
    """一档 × 一所的全部账本。"""

    __slots__ = (
        "_oldest", "_rules", "books", "capped", "counts", "levs", "profile", "venue", "weights",
    )  # fmt: skip

    def __init__(self, profile: LiqProfileId, venue: CexVenue, rules: LiqEstRules) -> None:
        tiers = rules.profiles[profile].leverage
        width = rules.bands.model_bin_usd
        self.profile: LiqProfileId = profile
        self.venue: CexVenue = venue
        self.levs = tuple(tier.lev for tier in tiers)
        self.weights = tuple(tier.w for tier in tiers)
        self.books: dict[PositionSide, tuple[Book, ...]] = {
            side: tuple(Book(is_long=side == "long", width=width) for _ in tiers) for side in _SIDES
        }
        self.counts: dict[int, int] = {}
        self.capped = 0
        self._oldest = 0
        self._rules = rules

    def usd(self) -> float:
        """在场名义额：各杠杆按规则文件的权重合成，两侧相加。"""
        return math.fsum(
            weight * book.usd
            for side in _SIDES
            for weight, book in zip(self.weights, self.books[side], strict=True)
        )

    def is_touched(self, bucket: Bucket5m) -> bool:
        """这个桶会不会扫掉本所的 lot。"""
        return any(book.is_touched(bucket.low) for book in self.books["long"]) or any(
            book.is_touched(bucket.high) for book in self.books["short"]
        )

    def sweep(self, bucket: Bucket5m) -> list[Sweep]:
        """触价移除：多头强平价 ≥ 桶最低价、空头强平价 ≤ 桶最高价。"""
        out: list[Sweep] = []
        for side in _SIDES:
            price = bucket.low if side == "long" else bucket.high
            for lev, book in zip(self.levs, self.books[side], strict=True):
                out.extend(
                    Sweep(self.profile, self.venue, side, lev, index, usd)
                    for index, usd in book.sweep(price).items()
                )
        return out

    def multiply(self, long_factor: float, short_factor: float) -> None:
        """两侧各乘一个系数。"""
        for side, factor in zip(_SIDES, (long_factor, short_factor), strict=True):
            for book in self.books[side]:
                book.multiply(factor)

    def drop_before(self, cohort: int) -> None:
        """丢掉超出窗口的开仓批与计数；批号没有推进时直接返回。"""
        if cohort <= self._oldest:
            return
        self._oldest = cohort
        for side in _SIDES:
            for book in self.books[side]:
                book.drop_before(cohort)
        self.counts = {c: n for c, n in self.counts.items() if c >= cohort}

    def apply_oi(self, bucket: Bucket5m, mmr: float, cohort: int) -> None:
        """噪声门槛之后开仓或平仓，最后把在场名义额压到该所 OI 以内。"""
        start, end = bucket.oi_start, bucket.oi_end
        if start is None or end is None:
            return
        self.counts[cohort] = self.counts.get(cohort, 0) + 1
        noise = self._rules.noise
        delta = end - start
        if start > 0 and abs(delta) >= max(start * noise.oi_pct / _PCT, noise.min_base):
            share = self._rules.taker_share
            taken = share.default if bucket.taker_buy_share is None else bucket.taker_buy_share
            r = clamp(taken, share.lo, share.hi)
            if delta > 0:
                self._open(bucket, delta, r, mmr, cohort)
            else:
                # 分母是该所全部 OI 存量，不是已跟踪 lot 之和。
                closed = -delta / start
                self.multiply(1 - 2 * (1 - r) * closed, 1 - 2 * r * closed)
        self._cap(end * _last_price(bucket))

    def _open(self, bucket: Bucket5m, delta: float, r: float, mmr: float, cohort: int) -> None:
        volume = math.fsum(minute.vol_base for minute in bucket.minutes)
        equal = 1 / len(bucket.minutes) if bucket.minutes else 0.0
        for minute in bucket.minutes:
            size = delta * (minute.vol_base / volume if volume > 0 else equal)
            for i, lev in enumerate(self.levs):
                long_px = minute.typical * (1 - 1 / lev) / (1 - mmr)
                short_px = minute.typical * (1 + 1 / lev) / (1 + mmr)
                self.books["long"][i].add(long_px, size * r * long_px, cohort)
                self.books["short"][i].add(short_px, size * (1 - r) * short_px, cohort)

    def _cap(self, limit_usd: float) -> None:
        """模型在场名义额不超过该所 OI：OI 从低位连续增减时各项缩减并不严格守恒，这里兜底。"""
        held = self.usd()
        if held > limit_usd:
            self.capped += 1
            factor = max(0.0, limit_usd) / held * _CAP_MARGIN
            self.multiply(factor, factor)


def _last_price(bucket: Bucket5m) -> float:
    return bucket.minutes[-1].typical if bucket.minutes else (bucket.high + bucket.low) / 2


class Engine:
    """可变的模型工作区；同一时刻的各场所必须一次给齐。"""

    def __init__(
        self, rules: LiqEstRules, *, profiles: Sequence[LiqProfileId] = LIQ_PROFILES,
        cursor_ms: int = 0,
    ) -> None:  # fmt: skip
        self.cursor_ms = cursor_ms
        self.pools: dict[LiqProfileId, dict[CexVenue, Pool]] = {name: {} for name in profiles}
        self._rules = rules

    def restore(self, books: Iterable[LotBook], tracks: Iterable[OiTrack]) -> None:
        """装回状态里的账本与计数；规则里已经没有的杠杆档忽略。"""
        width = self._rules.bands.model_bin_usd
        for frozen in books:
            pool = self._pool(frozen.profile, frozen.venue)
            if frozen.lev in pool.levs:
                at = pool.levs.index(frozen.lev)
                thawed = Book.thaw(frozen, width)
                pool.books[frozen.side] = tuple(
                    thawed if i == at else book for i, book in enumerate(pool.books[frozen.side])
                )
        for track in tracks:
            self._pool(track.profile, track.venue).counts = dict(track.counts)

    def freeze(self) -> tuple[tuple[LotBook, ...], tuple[OiTrack, ...]]:
        """写回不可变状态，顺序固定。"""
        books: list[LotBook] = []
        tracks: list[OiTrack] = []
        for pool in self._ordered_pools():
            for side in _SIDES:
                for lev, book in zip(pool.levs, pool.books[side], strict=True):
                    if not book.is_empty:
                        scale, total, cells = book.frozen_parts()
                        books.append(
                            LotBook(pool.profile, pool.venue, side, lev, scale, total, cells)
                        )
            counts = tuple(sorted(pool.counts.items()))
            if counts:
                tracks.append(OiTrack(pool.profile, pool.venue, counts))
        return tuple(books), tuple(tracks)

    def is_touched(self, profile: LiqProfileId, buckets: Sequence[Bucket5m]) -> bool:
        """这一组桶会不会扫掉某档的 lot（决定要不要先算一遍强度）。"""
        pools = self.pools[profile]
        return any(b.venue in pools and pools[b.venue].is_touched(b) for b in buckets)

    def advance(
        self, open_ms: int, buckets: Sequence[Bucket5m], mmr: Mapping[CexVenue, float]
    ) -> list[Sweep]:
        """推进一个 5 分钟时刻，返回被扫掉的格子。"""
        close_ms = open_ms + STEP_MS
        elapsed_ms = close_ms - self.cursor_ms if self.cursor_ms > 0 else STEP_MS
        swept: list[Sweep] = []
        for profile, pools in self.pools.items():
            rule = self._rules.profiles[profile]
            batch_ms = cohort_ms(self._rules, profile)
            oldest = (close_ms - rule.window_h * _HOUR_MS) // batch_ms
            for bucket in buckets:
                swept.extend(self._pool(profile, bucket.venue).sweep(bucket))
            decay = 0.5 ** (elapsed_ms / (rule.half_life_h * _HOUR_MS))
            for pool in pools.values():
                pool.drop_before(oldest)
                pool.multiply(decay, decay)
            for bucket in buckets:
                pools[bucket.venue].apply_oi(bucket, mmr[bucket.venue], open_ms // batch_ms)
        self.cursor_ms = close_ms
        return swept

    def capped(self) -> int:
        """触发「不超过 OI」上限的次数，只用于日志。"""
        return sum(pool.capped for pool in self._ordered_pools())

    def _pool(self, profile: LiqProfileId, venue: CexVenue) -> Pool:
        pools = self.pools[profile]
        if venue not in pools:
            pools[venue] = Pool(profile, venue, self._rules)
        return pools[venue]

    def _ordered_pools(self) -> list[Pool]:
        return [
            pools[venue] for pools in self.pools.values() for venue in CEX_VENUES if venue in pools
        ]
