"""面板测试共用的合成行情：带种子的随机游走，覆盖每个有长历史的因子要用的全部序列。

数据直接写进研究库，走真实的仓储与读取器；同一个种子永远得到同样的数据。
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from quant.factors.metrics import BREAKOUT_STATES, METRICS, WAVE_PHASES
from quant.series import DAY_MS, HOUR_MS, TF_MS, Bar, Point
from research.reader import aggregate
from research.storage.engine import ResearchStore
from research.storage.series import StoredTf

M15 = TF_MS["15m"]
STEP = 4 * HOUR_MS
T0 = 1_704_067_200_000
"""2024-01-01 00:00 UTC，周一。"""
BarKey = tuple[str, str, StoredTf]


@dataclass(frozen=True)
class World:
    """一份合成历史：K 线与点序列，按时刻升序。"""

    bars: Mapping[BarKey, Sequence[Bar]]
    points: Mapping[str, Sequence[Point]]

    def until(self, cut_ms: int) -> World:
        """只留下截止时刻已经可得的数据（截断重算用）。"""
        return World(
            {key: [b for b in bars if b.close_ms <= cut_ms] for key, bars in self.bars.items()},
            {key: [p for p in rows if p.avail_ms <= cut_ms] for key, rows in self.points.items()},
        )

    def save(self, store: ResearchStore, symbol: str = "BTC") -> None:
        """写进研究库。"""
        for (venue, market, tf), bars in self.bars.items():
            store.series.upsert_bars(venue, market, symbol, tf, bars)
        for metric, points in self.points.items():
            store.series.upsert_points(metric, symbol, points)


def random_walk(
    rng: random.Random, days: int, *, start_ms: int = T0, vol: float = 0.0015
) -> list[Bar]:
    """15m 随机游走：没有任何可预测的成分。"""
    price, out = 60_000.0, []
    for open_ms in range(start_ms, start_ms + days * DAY_MS, M15):
        close = price * math.exp(rng.gauss(0, vol))
        high, low = max(price, close) * 1.0005, min(price, close) * 0.9995
        volume = rng.uniform(50, 150)
        buy = volume * rng.uniform(0.4, 0.6)
        out.append(Bar(open_ms, open_ms + M15, price, high, low, close, volume, buy,
                       volume - buy, 1.0))  # fmt: skip
        price = close
    return out


def _scaled(rng: random.Random, bars: Sequence[Bar], spread: float) -> list[Bar]:
    """同一条价格路径加一点噪声：另一个市场 / 场所。"""
    out = []
    for b in bars:
        k = 1 + rng.gauss(0, spread)
        buy = b.vol_base * rng.uniform(0.4, 0.6)
        out.append(Bar(b.open_ms, b.close_ms, b.open * k, b.high * k, b.low * k, b.close * k,
                       b.vol_base, buy, b.vol_base - buy, 1.0))  # fmt: skip
    return out


def _snaps(start_ms: int, end_ms: int, step_ms: int, value: Callable[[], float]) -> list[Point]:
    return [Point(ts, ts, value(), None) for ts in range(start_ms, end_ms + 1, step_ms)]


def _daily(start_ms: int, end_ms: int, lag_h: int, value: Callable[[], float]) -> list[Point]:
    return [
        Point(ts, ts + DAY_MS + lag_h * HOUR_MS, value(), None)
        for ts in range(start_ms, end_ms, DAY_MS)
        if ts + DAY_MS + lag_h * HOUR_MS <= end_ms
    ]


def _structure_points(rng: random.Random, start_ms: int, end_ms: int) -> dict[str, list[Point]]:
    out: dict[str, list[Point]] = {}
    grid = range(start_ms, end_ms + 1, HOUR_MS)
    for spec in METRICS:
        if not spec.name.startswith("p2."):
            continue
        if spec.kind == "text":
            states = BREAKOUT_STATES if "breakout" in spec.name else WAVE_PHASES
            out[spec.name] = [Point(ts, ts, None, rng.choice(states)) for ts in grid]
        else:
            out[spec.name] = [Point(ts, ts, rng.uniform(0.1, 3), None) for ts in grid]
    return out


def build_world(days: int = 130, seed: int = 7) -> World:
    """`days` 天的全套历史；末尾时刻是 `T0 + days 天`。"""
    rng = random.Random(seed)  # noqa: S311 - 合成数据，不是安全用途
    end_ms = T0 + days * DAY_MS
    perp = random_walk(rng, days)
    fifteen = {
        ("binance", "perp"): perp,
        ("binance", "spot"): _scaled(rng, perp, 0.0002),
        ("binance", "mark"): _scaled(rng, perp, 0.0003),
        ("coinbase", "spot"): _scaled(rng, perp, 0.0004),
    }
    bars: dict[BarKey, Sequence[Bar]] = {}
    for (venue, market), rows in fifteen.items():
        bars[(venue, market, "15m")] = rows
        bars[(venue, market, "1h")] = aggregate(rows, "1h", end_ms)
    spot = {b.open_ms: b.close for b in fifteen[("binance", "spot")]}
    basis = [
        Point(b.open_ms, b.close_ms, (b.close / spot[b.open_ms] - 1) * 100, None)
        for b in fifteen[("binance", "mark")]
    ]
    points: dict[str, list[Point]] = {
        "basis_pct:binance": basis,
        "oi_base:bybit": _snaps(T0, end_ms, HOUR_MS, lambda: rng.uniform(9e4, 1.1e5)),
        "dvol": _snaps(T0, end_ms, HOUR_MS, lambda: rng.uniform(40, 70)),
        "ls.acct:bybit": _snaps(T0, end_ms, HOUR_MS, lambda: rng.uniform(0.8, 2)),
        "qqq_px:binance": _snaps(T0, end_ms, HOUR_MS, lambda: rng.uniform(480, 520)),
        "stable_cap_usd": _daily(T0, end_ms, 6, lambda: rng.uniform(1.4e11, 1.6e11)),
        "onchain.nrpl_usd": _daily(T0, end_ms, 3, lambda: rng.gauss(0, 1e9)),
        "onchain.cdd": _daily(T0, end_ms, 3, lambda: rng.uniform(1e6, 9e6)),
        **{
            f"funding_8h_pct:{venue}": _snaps(
                T0, end_ms, 8 * HOUR_MS, lambda: rng.gauss(0.01, 0.01)
            )
            for venue in ("binance", "bybit")
        },
        **_structure_points(rng, T0, end_ms),
    }  # fmt: skip
    return World(bars, points)
