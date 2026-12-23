"""校准用的样本：实际强平额按 5 分钟桶归集，以及模型在同一段历史上的重放（规格 7.4）。"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from chain.calc.liq_est._engine import STEP_MS, Engine, group_by_time
from chain.calc.liq_est.types import Bucket5m, CalibrationInputs
from chain.domain import LiqMinute, LiqOrder
from chain.rules import LiqEstRules
from contract import CexVenue, LiqProfileId, PositionSide

__all__ = ["SIDES", "Actuals", "Replay", "Snapshot", "collect_actuals", "replay"]

SIDES: Final[tuple[PositionSide, ...]] = ("long", "short")

_Key = tuple[CexVenue, PositionSide]


@dataclass(frozen=True, slots=True)
class Actuals:
    """实际强平额。

    Attributes:
        usd: (场所, 侧) → 桶开盘时刻 → 金额；没有强平的桶不在里面。
        observed: 场所 → 有数据且没有断流的桶（没有强平也算有数据）。
    """

    usd: Mapping[_Key, Mapping[int, float]]
    observed: Mapping[CexVenue, frozenset[int]]

    def total(self, side: PositionSide, open_ms: int) -> float:
        """一个桶里各所合计；断流的场所不计。"""
        return math.fsum(
            self.usd.get((venue, side), {}).get(open_ms, 0.0)
            for venue, seen in self.observed.items()
            if open_ms in seen
        )


@dataclass(frozen=True, slots=True)
class Snapshot:
    """某一时刻的在场分布：(场所, 侧) → 价位桶序号 → 各杠杆合成的名义额。"""

    at_ms: int
    price: float
    raw: Mapping[_Key, Mapping[int, float]]


@dataclass(frozen=True, slots=True)
class Replay:
    """一次重放的结果：(场所, 侧) → 桶开盘时刻 → 各杠杆被扫掉的名义额（权重 1）。"""

    levs: tuple[float, ...]
    swept: Mapping[_Key, Mapping[int, tuple[float, ...]]]
    snapshots: tuple[Snapshot, ...]


def collect_actuals(minutes: Sequence[LiqMinute], orders: Sequence[LiqOrder]) -> Actuals:
    """把实际强平归到 5 分钟桶。

    逐分钟桶：桶内有数据、且没有断流分钟才算「有数据」。带价强平单没有逐分钟的完整性标记：
    只用于没有逐分钟桶的场所，把首末两单之间都算有数据。
    """
    seen: dict[CexVenue, set[int]] = {}
    broken: dict[CexVenue, set[int]] = {}
    usd: dict[_Key, dict[int, float]] = {}

    def book(venue: CexVenue, side: PositionSide, at_ms: int, amount: float) -> None:
        if amount > 0:
            cells = usd.setdefault((venue, side), {})
            cells[at_ms] = cells.get(at_ms, 0.0) + amount

    for row in minutes:
        at_ms = row.open_ms - row.open_ms % STEP_MS
        seen.setdefault(row.venue, set()).add(at_ms)
        if not row.complete:
            broken.setdefault(row.venue, set()).add(at_ms)
        book(row.venue, "long", at_ms, row.long_usd)
        book(row.venue, "short", at_ms, row.short_usd)
    streamed = frozenset(seen)
    for order in orders:
        if order.venue not in streamed:
            at_ms = order.ts_ms - order.ts_ms % STEP_MS
            seen.setdefault(order.venue, set()).add(at_ms)
            book(order.venue, order.side, at_ms, order.size_base * order.price)
    observed = {
        venue: frozenset(times - broken.get(venue, set()))
        if venue in streamed
        else frozenset(range(min(times), max(times) + STEP_MS, STEP_MS))
        for venue, times in seen.items()
    }
    return Actuals(usd, observed)


def replay(
    inputs: CalibrationInputs,
    rules: LiqEstRules,
    profile: LiqProfileId,
    *,
    venues: Collection[CexVenue],
    weights: Mapping[float, float] | None = None,
    snapshot_ms: Collection[int] = (),
) -> Replay:
    """用给定参数在整段历史上重放一档模型。

    Args:
        weights: 快照合成用的杠杆权重；不取快照时可以不给。
        snapshot_ms: 在这些时刻（桶的结束时刻）处理完之后各取一份在场分布。
    """
    engine = Engine(rules, profiles=(profile,))
    levs = tuple(tier.lev for tier in rules.profiles[profile].leverage)
    at = {lev: i for i, lev in enumerate(levs)}
    swept: dict[_Key, dict[int, list[float]]] = {}
    snapshots: list[Snapshot] = []
    wanted = frozenset(snapshot_ms)
    chosen = [bucket for bucket in inputs.buckets if bucket.venue in venues]
    for open_ms, group in group_by_time(chosen):
        for item in engine.advance(open_ms, group, inputs.mmr):
            cells = swept.setdefault((item.venue, item.side), {})
            cells.setdefault(open_ms, [0.0] * len(levs))[at[item.lev]] += item.usd
        if open_ms + STEP_MS in wanted:
            snapshots.append(_snapshot(engine, group, profile, weights or {}))
    frozen = {
        key: {open_ms: tuple(values) for open_ms, values in cells.items()}
        for key, cells in swept.items()
    }
    return Replay(levs, frozen, tuple(snapshots))


def _snapshot(
    engine: Engine, group: Sequence[Bucket5m], profile: LiqProfileId, weights: Mapping[float, float]
) -> Snapshot:
    raw: dict[_Key, dict[int, float]] = {}
    for venue, pool in engine.pools[profile].items():
        for side in SIDES:
            cells = raw.setdefault((venue, side), {})
            for lev, book in zip(pool.levs, pool.books[side], strict=True):
                for index, usd in book.by_bin().items():
                    cells[index] = cells.get(index, 0.0) + weights.get(lev, 0.0) * usd
    price = math.fsum(b.minutes[-1].typical for b in group if b.minutes) / max(
        1, sum(1 for b in group if b.minutes)
    )
    return Snapshot(engine.cursor_ms, price, raw)
