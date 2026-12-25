"""长稳跑用的假行情（`market.runtime.soak`）：一条确定性的价格走势，以及由它推出的各类分钟数据。

灌库与每一轮的假采集器都从这里取数，所以两边接得上；同样的参数总给同样的数，两次跑可以直接比。
只在整点存一个锚点价，分钟价由相邻锚点插值再加一点抖动，走势多长都只占几百 KB，不会混进内存读数。
数值只求量级与真实的相近（成交、持仓、费率、强平各自的大小与波动），不代表任何真实行情。
"""

from __future__ import annotations

import math
from array import array
from dataclasses import dataclass
from random import Random
from typing import Final

from market.domain import (
    Bar1m,
    BarHtf,
    FundingSnap,
    HtfInterval,
    MarketKind,
    OiSnap,
    PriceSnap,
    TradeBucket,
    Venue,
)
from market.domain_p2 import LiqBucket
from market.runtime.tuning import HOUR_MS, HTF_MS, MINUTE_MS

__all__ = [
    "BAR_SERIES",
    "FUNDING_VENUES",
    "LIQ_VENUES",
    "OI_VENUES",
    "PRICE_VENUES",
    "TRADE_SERIES",
    "PriceTape",
    "wobble",
]

BAR_SERIES: Final[tuple[tuple[Venue, MarketKind], ...]] = (
    ("binance", "perp"), ("binance", "spot"), ("binance", "mark"), ("bybit", "perp"),
    ("okx", "perp"), ("coinbase", "spot"), ("binance_coinm", "perp"),
)  # fmt: skip
"""线上在存的 1m K 线序列。"""
TRADE_SERIES: Final[tuple[tuple[Venue, MarketKind], ...]] = (
    ("bybit", "perp"), ("okx", "perp"), ("coinbase", "spot"),
)  # fmt: skip
LIQ_VENUES: Final[tuple[Venue, ...]] = ("binance", "bybit")
OI_VENUES: Final[tuple[Venue, ...]] = ("binance", "bybit", "okx", "binance_coinm", "hyperliquid")
FUNDING_VENUES: Final[tuple[Venue, ...]] = ("binance", "bybit", "okx", "hyperliquid")
PRICE_VENUES: Final[tuple[Venue, ...]] = ("binance", "bybit", "okx", "coinbase", "hyperliquid")

_BASE_PRICE: Final = 97_000.0
_HOURLY_VOL: Final = 0.0048
"""每小时对数收益的标准差，约合年化 45%。"""
_REGIME_H: Final = 120
_REGIME_DRIFT: Final = 0.0009
_PULL: Final = 0.0006
"""每小时往基准价拉回多少：几百天的走势也不会跑到离谱的价位。"""
_JITTER: Final = 0.0009
_MINUTE_VOL: Final[dict[Venue, float]] = {
    "binance": 90.0, "bybit": 40.0, "okx": 35.0, "coinbase": 8.0, "binance_coinm": 12.0,
}  # fmt: skip
_OI_BASE: Final[dict[Venue, float]] = {
    "binance": 95_000.0, "bybit": 55_000.0, "okx": 30_000.0, "binance_coinm": 20_000.0,
    "hyperliquid": 25_000.0,
}  # fmt: skip
_HAS_FLOW: Final = frozenset({"binance", "binance_coinm"})
"""K 线自带主动买卖量的场所；其余场所的买卖量来自成交桶。"""
_GAP_SHARE: Final = 0.004
"""多大比例的分钟断过线（`complete=False`）。"""

_MASK: Final = (1 << 64) - 1
_UNIT: Final = 2.0**-53


def wobble(n: int, salt: int) -> float:
    """[0, 1) 的确定性伪随机数：不用保存状态，按时刻随取随有。"""
    x = (n * 0x9E3779B97F4A7C15 + salt * 0xBF58476D1CE4E5B9) & _MASK
    x = ((x ^ (x >> 31)) * 0x94D049BB133111EB) & _MASK
    return float((x ^ (x >> 29)) >> 11) * _UNIT


def _salt(name: str) -> int:
    """场所与市场 → 互不相同的盐。不用 `hash()`：它每次启动都不一样。"""
    return int.from_bytes(name.encode()[:12], "big")


def _anchors(hours: int, seed: int) -> array[float]:
    rng = Random(seed)  # noqa: S311 造数据，不涉及安全
    home = math.log(_BASE_PRICE)
    level, drift = home, 0.0
    found = array("d")
    for hour in range(hours):
        if hour % _REGIME_H == 0:
            drift = rng.choice((-1.0, 0.0, 1.0)) * _REGIME_DRIFT
        level += drift + rng.gauss(0.0, _HOURLY_VOL) - (level - home) * _PULL
        found.append(math.exp(level))
    return found


@dataclass(frozen=True, slots=True)
class PriceTape:
    """一条走势，覆盖 `[start_ms, end_ms)`。

    Attributes:
        symbol: 标的。
        start_ms: 第一个锚点，整点。
        anchors: 每个整点一个价。
    """

    symbol: str
    start_ms: int
    anchors: array[float]

    @classmethod
    def build(cls, symbol: str, start_ms: int, end_ms: int, seed: int = 7) -> PriceTape:
        """造一条覆盖 `[start_ms, end_ms)` 的走势（起点向下、终点向上取整点）。"""
        first = start_ms // HOUR_MS * HOUR_MS
        hours = -(-(end_ms - first) // HOUR_MS) + 1
        return cls(symbol, first, _anchors(hours, seed))

    @property
    def end_ms(self) -> int:
        """最后一个锚点；再往后没有价。"""
        return self.start_ms + (len(self.anchors) - 1) * HOUR_MS

    def price(self, ms: int) -> float:
        """某一刻的价；按分钟取整。

        Raises:
            ValueError: 超出走势覆盖的范围（造得不够长，是调用方的错）。
        """
        if not self.start_ms <= ms < self.end_ms:
            raise ValueError(f"走势不覆盖这一刻: {ms}")
        hour, rest = divmod(ms - self.start_ms, HOUR_MS)
        left, right = self.anchors[hour], self.anchors[hour + 1]
        minute = rest // MINUTE_MS
        if minute == 0:
            return left
        jitter = (wobble(ms // MINUTE_MS, 1) - 0.5) * _JITTER
        return (left + (right - left) * minute / 60) * (1.0 + jitter)

    # ------------------------------------------------------------ K 线与主动买卖
    def bar(self, venue: Venue, market: MarketKind, open_ms: int) -> Bar1m:
        """一根 1m 条。标记价序列没有成交量；只有币安带主动买卖量。"""
        start, close = self.price(open_ms), self.price(open_ms + MINUTE_MS)
        salt = _salt(f"{market}{venue}")
        reach = 0.0004 * wobble(open_ms, salt)
        high, low = max(start, close) * (1 + reach), min(start, close) * (1 - reach)
        if market == "mark":
            return Bar1m(venue, market, self.symbol, open_ms, start, high, low, close, 0.0)
        volume, buy = self._flow(venue, salt, open_ms, start, close)
        flow = (buy, volume - buy) if venue in _HAS_FLOW else (None, None)
        return Bar1m(venue, market, self.symbol, open_ms, start, high, low, close, volume, *flow)

    def _flow(
        self, venue: Venue, salt: int, open_ms: int, start: float, close: float
    ) -> tuple[float, float]:
        """（成交量, 主动买入量）：价动得越多量越大，买方占比跟着涨跌走。"""
        move = close / start - 1.0
        burst = 0.3 + 1.4 * wobble(open_ms, salt + 1) + min(abs(move) * 1500, 6.0)
        volume = _MINUTE_VOL[venue] * burst
        share = 0.5 + max(-0.3, min(0.3, move * 200)) + 0.2 * (wobble(open_ms, salt + 2) - 0.5)
        return volume, volume * share

    def trades(self, venue: Venue, market: MarketKind, open_ms: int) -> TradeBucket:
        """成交流的一分钟桶，与同一分钟的 K 线同一套量。"""
        start, close = self.price(open_ms), self.price(open_ms + MINUTE_MS)
        salt = _salt(f"{market}{venue}")
        volume, buy = self._flow(venue, salt, open_ms, start, close)
        complete = wobble(open_ms, salt + 3) >= _GAP_SHARE
        count = int(volume * 12) + 1
        return TradeBucket(venue, market, self.symbol, open_ms, buy, volume - buy, count, complete)

    def liquidations(self, venue: Venue, open_ms: int) -> LiqBucket:
        """强平的一分钟桶：多数分钟是 0，价动得急的分钟才有。"""
        move = self.price(open_ms + MINUTE_MS) / self.price(open_ms) - 1.0
        salt = _salt(f"liq{venue}")
        roll = wobble(open_ms, salt)
        size = 0.0 if roll < 0.55 else (roll - 0.55) * 90_000 * (1 + abs(move) * 4000)
        longs, shorts = (size, size * 0.1) if move < 0 else (size * 0.1, size)
        complete = wobble(open_ms, salt + 1) >= _GAP_SHARE
        return LiqBucket(
            venue, self.symbol, open_ms, longs, shorts, int(size / 20_000), complete, True
        )

    # ------------------------------------------------------------ 快照
    def oi(self, venue: Venue, ts_ms: int) -> OiSnap:
        """未平仓量：慢慢起伏，叠一点分钟级的抖动。"""
        salt = _salt(f"oi{venue}")
        days = ts_ms / (24 * HOUR_MS)
        swing = 1 + 0.12 * math.sin(days / 9 + salt % 7) + 0.004 * wobble(ts_ms, salt)
        size = _OI_BASE[venue] * swing
        return OiSnap(venue, self.symbol, ts_ms, size, size * self.price(ts_ms))

    def funding(self, venue: Venue, ts_ms: int) -> FundingSnap:
        """当前费率。Hyperliquid 每小时结算，其余 8 小时。"""
        salt = _salt(f"fr{venue}")
        hours = 1.0 if venue == "hyperliquid" else 8.0
        slow = math.sin(ts_ms / (72 * HOUR_MS) + salt % 5)
        rate = (0.006 + 0.01 * slow + 0.002 * wobble(ts_ms // HOUR_MS, salt)) * hours / 8
        step = int(hours) * HOUR_MS
        return FundingSnap(venue, self.symbol, ts_ms, rate, hours, (ts_ms // step + 1) * step)

    def prices(self, venue: Venue, ts_ms: int) -> PriceSnap:
        """各所能给的几种价；Coinbase 只有现货，Hyperliquid 没有现货。"""
        index = self.price(ts_ms)
        premium = 0.0006 * math.sin(ts_ms / (30 * HOUR_MS))
        spot = index * (1 + 0.0002 * (wobble(ts_ms, _salt(f"px{venue}")) - 0.5))
        if venue == "coinbase":
            return PriceSnap(venue, self.symbol, ts_ms, spot_price=spot)
        mark = index * (1 + premium)
        has_spot = venue != "hyperliquid"
        return PriceSnap(venue, self.symbol, ts_ms, mark, index, mark, spot if has_spot else None)

    # ------------------------------------------------------------ 高周期
    def htf(self, interval: HtfInterval, open_ms: int, symbol: str | None = None) -> BarHtf:
        """一根高周期条，高低点取其间的锚点。"""
        first = (open_ms - self.start_ms) // HOUR_MS
        spread = HTF_MS[interval] // HOUR_MS
        if first < 0 or first + spread >= len(self.anchors):
            raise ValueError(f"走势不覆盖这根条: {interval} {open_ms}")
        path = self.anchors[first : first + spread + 1]
        return BarHtf(
            "binance", "perp", symbol or self.symbol, interval, open_ms,
            path[0], max(path) * 1.0015, min(path) * 0.9985, path[-1], 5_400.0 * spread,
        )  # fmt: skip
