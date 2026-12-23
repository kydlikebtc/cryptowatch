"""清算估算测试的公用构造器，以及一份**逐 lot 直译规格 7.2** 的独立实现（刻意写得笨，用来对拍）。"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from heapq import heappop, heappush
from typing import Final

from chain.calc.liq_est import (
    Bucket5m,
    BucketMinute,
    CalibrationInputs,
    LiqEstInputs,
    LiqEstState,
)
from chain.calc.liq_est.types import LotBook
from chain.domain import CexVenue, LiqMinute
from chain.rules import LiqEstRules, load_liq_est_rules
from contract import LiqProfileId, PositionSide

MIN: Final = 60_000
STEP: Final = 5 * MIN
HOUR: Final = 60 * MIN
DAY: Final = 24 * HOUR
START_MS: Final = 1_796_083_200_000
"""2026-12-01 00:00:00 UTC。"""
PRICE: Final = 100_000.0
OI: Final = 50_000.0
RULES: Final[LiqEstRules] = load_liq_est_rules()
MMR: Final[Mapping[CexVenue, float]] = {"binance": 0.004, "bybit": 0.0033, "okx": 0.004}


def bucket(
    index: int,
    d_oi: float | None = 0.0,
    *,
    price: float = PRICE,
    low: float | None = None,
    high: float | None = None,
    oi_start: float = OI,
    share: float | None = 0.5,
    venue: CexVenue = "binance",
    minutes: Sequence[tuple[float, float]] | None = None,
) -> Bucket5m:
    """第 `index` 个 5 分钟桶；缺省只有一根典型价为 `price` 的分钟条。"""
    rows = [(price, 10.0)] if minutes is None else minutes
    return Bucket5m(
        venue=venue,
        open_ms=START_MS + index * STEP,
        high=price if high is None else high,
        low=price if low is None else low,
        oi_start=None if d_oi is None else oi_start,
        oi_end=None if d_oi is None else oi_start + d_oi,
        oi_res=None if d_oi is None else "5m",
        taker_buy_share=share,
        minutes=tuple(BucketMinute(typical, volume) for typical, volume in rows),
    )


def random_buckets(
    count: int, seed: int, *, venues: Sequence[CexVenue] = ("binance",), vol_bp: float = 12.0,
    oi: float = OI, burst: int = 1,
) -> list[Bucket5m]:  # fmt: skip
    """共用一条价格路径、各自有 OI 与主动占比的随机历史，按 `(open_ms, venue)` 升序。

    `burst` > 1 时 OI 只在每 `burst` 个桶的第一个里变动（幅度按平方根放大），开仓价集中在少数价位。
    """
    rng = random.Random(seed)  # noqa: S311 —— 可复现的测试数据
    price, levels = PRICE, dict.fromkeys(venues, oi)
    out: list[Bucket5m] = []
    for index in range(count):
        path = [price := price * (1 + rng.gauss(0, vol_bp) / 1e4) for _ in range(5)]
        for venue in venues:
            d_oi = rng.gauss(0, levels[venue] * 0.0012 * math.sqrt(burst))
            d_oi = d_oi if index % burst == 0 else 0.0
            out.append(
                bucket(
                    index, d_oi, oi_start=levels[venue], share=rng.uniform(0.1, 0.9), venue=venue,
                    low=min(path) * 0.9995, high=max(path) * 1.0005,
                    minutes=[(p, rng.uniform(1, 50)) for p in path],
                )
            )  # fmt: skip
            levels[venue] += d_oi
    return out


def book_usd(books: Sequence[LotBook], profile: LiqProfileId, side: PositionSide | None = None) -> (
    float
):  # fmt: skip
    """某档（某侧）按规则权重合成的在场名义额。"""
    weights = {tier.lev: tier.w for tier in RULES.profiles[profile].leverage}
    return math.fsum(
        weights[book.lev] * book.total_usd * book.scale
        for book in books
        if book.profile == profile and side in (None, book.side)
    )


def liq_inputs(state: LiqEstState | None, price: float | None = PRICE, **extra: object) -> (
    LiqEstInputs
):  # fmt: skip
    """块的输入；`extra` 覆盖任意字段。"""
    fields: dict[str, object] = {
        "symbol": "BTC",
        "now_ms": START_MS + 40 * DAY,
        "price": price,
        "state": state,
        "oi_base": {"binance": OI, "bybit": OI, "okx": OI},
        "mmr": MMR,
        "liq_minutes": (),
        "liq_orders": (),
        "calibration": None,
        **extra,
    }
    return LiqEstInputs(**fields)  # type: ignore[arg-type]


# ---------------------------------------------------------------- 逐 lot 的独立实现


@dataclass
class NaiveLot:
    side: PositionSide
    lev: float
    price: float
    qty: float


@dataclass
class NaiveModel:
    """一档 × 一所：每分钟 × 每个杠杆 × 每侧一笔 lot，不归并；不处理窗口过期与 OI 上限。"""

    profile: LiqProfileId
    mmr: float
    rules: LiqEstRules = RULES
    lots: list[NaiveLot] = field(default_factory=list)

    def usd(self, side: PositionSide) -> float:
        return math.fsum(lot.qty * lot.price for lot in self.lots if lot.side == side)

    def step(
        self, item: Bucket5m, *, unit: bool = False
    ) -> dict[tuple[PositionSide, float], float]:
        """返回 (侧, 杠杆) → 被扫名义额；`unit=True` 时每档权重按 1 计。"""
        rule = self.rules.profiles[self.profile]
        swept: dict[tuple[PositionSide, float], float] = {}
        kept: list[NaiveLot] = []
        for lot in self.lots:
            hit = lot.price >= item.low if lot.side == "long" else lot.price <= item.high
            if hit:
                key = (lot.side, lot.lev)
                swept[key] = swept.get(key, 0.0) + lot.qty * lot.price
            else:
                kept.append(lot)
        self.lots = kept
        self._scale(0.5 ** (5 / (rule.half_life_h * 60)), 0.5 ** (5 / (rule.half_life_h * 60)))
        if item.oi_start is None or item.oi_end is None or item.oi_start <= 0:
            return swept
        delta, taker = item.oi_end - item.oi_start, self.rules.taker_share
        noise = self.rules.noise
        if abs(delta) < max(item.oi_start * noise.oi_pct / 100, noise.min_base):
            return swept
        share = taker.default if item.taker_buy_share is None else item.taker_buy_share
        r = min(max(share, taker.lo), taker.hi)
        if delta < 0:
            closed = -delta / item.oi_start
            self._scale(max(0.0, 1 - 2 * (1 - r) * closed), max(0.0, 1 - 2 * r * closed))
            return swept
        volume = sum(minute.vol_base for minute in item.minutes)
        for minute in item.minutes:
            for tier in rule.leverage:
                qty = delta * minute.vol_base / volume * (1.0 if unit else tier.w)
                entry, lev = minute.typical, tier.lev
                long_px = entry * (1 - 1 / lev) / (1 - self.mmr)
                short_px = entry * (1 + 1 / lev) / (1 + self.mmr)
                self.lots.append(NaiveLot("long", lev, long_px, qty * r))
                self.lots.append(NaiveLot("short", lev, short_px, qty * (1 - r)))
        return swept

    def _scale(self, long: float, short: float) -> None:
        for lot in self.lots:
            lot.qty *= long if lot.side == "long" else short


class LotHeap:
    """`NaiveModel` 的快版本（同样逐 lot、不归并），给几十天的合成历史用；名义额按权重 1 记。

    每侧一个按「离现价远近」排的堆；衰减与平仓记在公共乘数里。过期的 lot 弹出时丢弃。
    """

    def __init__(self, profile: LiqProfileId, mmr: float, rules: LiqEstRules = RULES) -> None:
        self._naive = NaiveModel(profile, mmr, rules)
        self._window_ms = rules.profiles[profile].window_h * HOUR
        self._heaps: dict[PositionSide, list[tuple[float, int, float, float]]] = {
            "long": [], "short": [],
        }  # fmt: skip
        self._scale: dict[PositionSide, float] = {"long": 1.0, "short": 1.0}

    def step(self, item: Bucket5m) -> dict[tuple[PositionSide, float], float]:
        """返回 (侧, 杠杆) → 被扫名义额。"""
        swept: dict[tuple[PositionSide, float], float] = {}
        limits: dict[PositionSide, float] = {"long": -item.low, "short": item.high}
        for side, limit in limits.items():
            heap = self._heaps[side]
            while heap and heap[0][0] <= limit:
                _, opened_ms, lev, usd = heappop(heap)
                if opened_ms >= item.open_ms - self._window_ms:
                    at = (side, lev)
                    swept[at] = swept.get(at, 0.0) + usd * self._scale[side]
        # 借逐 lot 实现算这一桶的衰减、平仓与新 lot：放两笔单位仓位进去看它们怎么变。
        far: dict[PositionSide, float] = {"long": 1e-9, "short": 1e18}
        self._naive.lots = [NaiveLot(side, 0.0, far[side], 1.0) for side in far]
        self._naive.step(item, unit=True)
        for lot in self._naive.lots:
            if lot.lev == 0:
                self._scale[lot.side] *= lot.qty
        for lot in self._naive.lots:
            if lot.lev > 0:
                key = -lot.price if lot.side == "long" else lot.price
                usd = lot.qty * lot.price / self._scale[lot.side]
                heappush(self._heaps[lot.side], (key, item.open_ms, lot.lev, usd))
        return swept


def synthetic_calibration(
    days: int,
    weights: Mapping[float, float],
    *,
    discounts: Mapping[CexVenue, float],
    seed: int = 5,
    noise: float = 0.0,
    vol_bp: float = 12.0,
    burst: int = 1,
    rules: LiqEstRules = RULES,
) -> CalibrationInputs:
    """一段合成历史：实际强平额 = 折扣 × Σ 预设权重 × 被扫名义额。

    被扫名义额由 `LotHeap` 算，不经过被测代码。`rules` 是「真实世界」的参数（半衰期等），`noise` 是
    乘在每个桶上的随机误差幅度。每个 5 分钟桶给一行，没有强平也给，表示那时流是通的。
    """
    rng = random.Random(seed)  # noqa: S311 —— 可复现的测试数据
    buckets = random_buckets(days * 288, seed, venues=tuple(discounts), vol_bp=vol_bp, burst=burst)
    heaps = {venue: LotHeap("major", MMR[venue], rules) for venue in discounts}
    rows: list[LiqMinute] = []
    for item in buckets:
        usd: dict[PositionSide, float] = {"long": 0.0, "short": 0.0}
        for (side, lev), swept in heaps[item.venue].step(item).items():
            usd[side] += swept * weights[lev] * discounts[item.venue]
        long, short = (usd[s] * rng.uniform(1 - noise, 1 + noise) for s in ("long", "short"))
        rows.append(
            LiqMinute(item.venue, "BTC", item.open_ms, long, short, True, item.venue == "binance")
        )
    return CalibrationInputs(
        symbol="BTC", now_ms=START_MS + days * DAY, buckets=tuple(buckets), mmr=MMR,
        liq_minutes=tuple(rows), liq_orders=(),
    )  # fmt: skip
