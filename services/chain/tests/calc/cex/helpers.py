"""CEX 估算层测试的公用构造器：小时序列、预热历史、随机路径。"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import replace
from typing import Final

from chain.calc.cex import BatchState, CexHour, CostZone, initial_batch_state, step_batches
from chain.calc.cex.types import Batch
from chain.domain import CexVenue
from chain.rules import CexRules, load_cex_rules
from chain.testing import BASE_PRICE

HOUR: Final = 3_600_000
START_MS: Final = 1_796_083_200_000
"""2026-12-01 00:00:00 UTC。"""
RULES: Final[CexRules] = load_cex_rules()
OI: Final = 100_000.0
WARMUP: Final = 400
"""预热小时数：多于 360 个有效小时，基线可用。"""
WARM_ATR: Final = 400.0


def zone(mid: float, half: float = 100.0) -> CostZone:
    return CostZone(mid - half, mid, mid + half)


def hour(
    index: int,
    d_oi: float | None = 0.0,
    *,
    close: float = BASE_PRICE,
    move: float = 0.0,
    cvd: float | None = 0.0,
    vol: float = 1_000.0,
    span: float = WARM_ATR,
    oi_start: float = OI,
    venue: CexVenue = "binance",
) -> CexHour:
    """第 `index` 个小时：开盘 = 收盘 − `move`，振幅 `span`，成本区以收盘为中心 ±100。"""
    has_flow = cvd is not None
    low = close - span / 2
    return CexHour(
        venue=venue,
        open_ms=START_MS + index * HOUR,
        open=close - move,
        high=low + span,
        low=low,
        close=close,
        vol_base=vol,
        vwap=close,
        cvd_base=cvd,
        oi_start=None if d_oi is None else oi_start,
        oi_end=None if d_oi is None else oi_start + d_oi,
        oi_res=None if d_oi is None else "5m",
        cost_long=zone(close) if has_flow else None,
        cost_short=zone(close) if has_flow else None,
        cost_any=zone(close),
    )


def warm_hours(count: int = WARMUP, *, venue: CexVenue = "binance") -> list[CexHour]:
    """预热：ΔOI 在 +100 与 −100 之间交替、方向不明；门槛 = max(100, OI × 0.5%) = 500 左右。"""
    return [hour(i, 100.0 if i % 2 else -100.0, cvd=0.0, venue=venue) for i in range(count)]


def warm_state(*, venue: CexVenue = "binance") -> BatchState:
    """预热完的状态：ATR = 400，没有批次与 lot；下一个小时的下标是 `WARMUP`。"""
    return step_batches(initial_batch_state(venue, RULES), warm_hours(venue=venue), RULES)


def run(state: BatchState, hours: Sequence[CexHour]) -> list[BatchState]:
    """逐小时推进，返回每一步的状态。"""
    out: list[BatchState] = []
    for item in hours:
        state = step_batches(state, (item,), RULES)
        out.append(state)
    return out


def only(state: BatchState) -> Batch:
    """状态里唯一的批次。"""
    assert len(state.batches) == 1
    return state.batches[0]


def opened(side: str = "long", *, size: float = 1_000.0, cvd: float = 200.0) -> BatchState:
    """预热之后刚出现一个 1000 币的批次（成本区 96,900–97,100）。"""
    sign = {"long": 1.0, "short": -1.0, "unknown": 1.0}[side]
    flow = None if side == "unknown" else sign * cvd
    return step_batches(warm_state(), (hour(WARMUP, size, move=sign * 100, cvd=flow),), RULES)


def random_hours(count: int, seed: int, *, venue: CexVenue = "binance") -> list[CexHour]:
    """随机但可复现的一段历史：价格随机游走，OI 与主动净量带噪声，偶有缺口与缺数据的小时。"""
    rng = random.Random(seed)  # noqa: S311 —— 可复现的测试数据
    price, oi = BASE_PRICE, OI
    hours: list[CexHour] = []
    for index in range(count):
        move = rng.gauss(0, 350)
        price = max(20_000.0, price + move)
        d_oi = rng.gauss(0, 700)
        cvd = move * rng.uniform(-0.2, 0.8)
        item = hour(
            index, d_oi, close=price, move=move, cvd=cvd, vol=rng.uniform(800, 3_000),
            span=abs(move) + rng.uniform(50, 500), oi_start=oi, venue=venue,
        )  # fmt: skip
        oi += d_oi
        draw = rng.random()
        if draw < 0.02:
            continue
        if draw < 0.05:
            item = replace(item, oi_end=None)
        elif draw < 0.10:
            item = replace(item, cvd_base=None, cost_long=None, cost_short=None)
        hours.append(item)
    return hours
