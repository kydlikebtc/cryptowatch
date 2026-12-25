"""$1,000 成本带与原班地址登记（规格 5.5）。"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Final

from chain.calc.hl._units import HOUR_MS, pct_of, total_size, usd_m
from chain.calc.mathx import floor_bin
from chain.domain import (
    HlCohortRow,
    HlPosition,
    HlPositionChange,
    HlPositionCur,
    PositionSide,
    TrackedPosition,
)
from chain.rules import HlCalcRules
from chain.rules.hl_calc import CostBandRules
from contract import CostBand, CostBandState

__all__ = [
    "build_cost_bands",
    "cost_bands_with_history",
    "flow_window_watched",
    "hide_unwatched_flows",
    "update_cohorts",
]

_PCT: Final = 100.0


def _band_state(
    lo: float, long_size: float, short_size: float, price: float, cfg: CostBandRules
) -> CostBandState:
    if lo <= price < lo + cfg.width_usd:
        return "at_price"
    if abs(long_size - short_size) / max(long_size, short_size) * _PCT < cfg.mixed_diff_pct:
        return "mixed"
    below = lo < price
    if long_size > short_size:
        return "long_profit_below" if below else "long_trapped_above"
    return "short_trapped_below" if below else "short_profit_above"


def _remaining(row: HlCohortRow, position: HlPosition | None) -> float:
    """该地址登记的那笔仓位还剩多少：已关闭或方向变了为 0，加过仓也只算到初始数量。"""
    if row.closed_ms is not None or position is None or position.side != row.side:
        return 0.0
    return min(abs(position.size_base), row.first_size_base)


def _cohort_remain_pct(
    rows: Sequence[HlCohortRow],
    current: Mapping[str, HlPosition | None],
    min_n: int,
    max_unknown_pct: float | None,
) -> float | None:
    known = [r for r in rows if r.closed_ms is not None or r.address in current]
    if len({r.address for r in known}) < min_n:
        return None
    total = math.fsum(r.first_size_base for r in rows)
    known_size = math.fsum(r.first_size_base for r in known)
    if max_unknown_pct is not None and (total - known_size) / total * _PCT > max_unknown_pct:
        return None
    return pct_of(math.fsum(_remaining(r, current.get(r.address)) for r in known), known_size)


def _split_flow(change: HlPositionChange) -> tuple[float, float]:
    """一次变化里 `(加仓, 减仓)` 的数量；反手拆成减掉旧仓与新开反向仓。"""
    before, after = abs(change.prev_size), abs(change.new_size)
    if change.prev_size * change.new_size < 0:
        return after, before
    return max(after - before, 0.0), max(before - after, 0.0)


def _flows_usd_m(
    changes: Sequence[HlPositionChange], lo: float, now_ms: int, cfg: CostBandRules
) -> tuple[float, float]:
    """回看窗口内、观测价落在该带的 `(加仓, 减仓)` 金额。"""
    since_ms = now_ms - cfg.flow_window_h * HOUR_MS
    near = [
        c
        for c in changes
        if since_ms <= c.ts_ms <= now_ms and floor_bin(c.mark_price, cfg.width_usd) == lo
    ]
    parts = [(_split_flow(c), c.mark_price) for c in near]
    return (
        usd_m(math.fsum(add * mark for (add, _), mark in parts)),
        usd_m(math.fsum(sub * mark for (_, sub), mark in parts)),
    )


def flow_window_watched(watched_since_ms: int | None, now_ms: int, cfg: CostBandRules) -> bool:
    """加减仓的回看窗口（两端都含）里是不是一直有人看着；`watched_since_ms` 见 `watched_since`。"""
    return watched_since_ms is not None and watched_since_ms <= now_ms - cfg.flow_window_h * HOUR_MS


def hide_unwatched_flows(
    bands: Sequence[CostBand], watched_since_ms: int | None, *, now_ms: int, rules: HlCalcRules
) -> tuple[CostBand, ...]:
    """回看窗口里有一段没人看着（停机、休眠、没落库）时，加仓、减仓都给 null，其余字段不动。

    不是只剔掉跨断档的那几笔：剔掉之后剩下的不是「近 1 小时」的全部，看着像真的小了。
    """
    if flow_window_watched(watched_since_ms, now_ms, rules.cost_band):
        return tuple(bands)
    unknown = {"add_1h_usd_m": None, "sub_1h_usd_m": None}
    return tuple(band.model_copy(update=unknown) for band in bands)


def _group(
    fresh: Sequence[TrackedPosition], price: float, cfg: CostBandRules
) -> dict[float, list[HlPosition]]:
    """带下沿 → 仓位；只留现价附近的，超出条数上限时留离现价最近的。"""
    by_band: dict[float, list[HlPosition]] = {}
    for position in (r.position for r in fresh):
        by_band.setdefault(floor_bin(position.entry_price, cfg.width_usd), []).append(position)
    ranked = sorted((abs(lo + cfg.width_usd / 2 - price), lo) for lo in by_band)
    reach = price * cfg.range_pct / _PCT
    return {lo: by_band[lo] for away, lo in ranked[: cfg.max_bands] if away <= reach}


def build_cost_bands(
    fresh: Sequence[TrackedPosition],
    price: float,
    cohorts: Sequence[HlCohortRow],
    changes: Sequence[HlPositionChange],
    *,
    now_ms: int,
    rules: HlCalcRules,
) -> tuple[CostBand, ...]:
    """见 `cost_bands_with_history`；没有「最后一次已知仓位」可用时的写法。"""
    return cost_bands_with_history(
        fresh, price, cohorts, changes, last_known={}, max_unknown_pct=None, now_ms=now_ms,
        rules=rules,
    )  # fmt: skip


def cost_bands_with_history(
    fresh: Sequence[TrackedPosition],
    price: float,
    cohorts: Sequence[HlCohortRow],
    changes: Sequence[HlPositionChange],
    *,
    last_known: Mapping[str, HlPosition | None],
    max_unknown_pct: float | None,
    now_ms: int,
    rules: HlCalcRules,
) -> tuple[CostBand, ...]:
    """带中点在现价 ± `range_pct` 以内的非空带，按 lo 降序，至多 `max_bands` 条。

    - 状态：现价所在带 `at_price`；`|多 − 空| ÷ max(多, 空) < mixed_diff_pct`% 为 `mixed`；
      其余按净方向与带在现价上方 / 下方分为四种。
    - `cohort_remain_pct`：登记在该带的全部原班地址（两个方向合计）
      `Σ min(|当前仓位|, 初始) ÷ Σ 初始 × 100`；已关闭（含反手）的当前仓位按 0 计；没关闭但不在
      `fresh` 里的（已过期，或减到小额转入冷层）用 `last_known` 里的仓位；连它也没有的不知道现状，
      分子分母都不计，但它们的初始数量占比超过 `max_unknown_pct`% 时整体为 null；计入的户数少于
      `cohort_min_n` 也为 null。
    - `add_1h_usd_m` / `sub_1h_usd_m`：只给 `at_price` 带；取 `now_ms` 前 `flow_window_h` 小时内
      `mark_price` 落在该带的变化，|仓位| 变大的部分计加仓、变小的计减仓（反手拆成两部分），
      按 `mark_price` 折美元。

    Args:
        cohorts: 含已关闭的（见 `HlStore.cohorts`）。
        last_known: 地址 → 最后一次轮询看到的仓位（那时已经没有仓位为 None），太旧的由调用方剔除。
        max_unknown_pct: None 不检查。
        changes: 升序；窗口外的忽略。
    """
    cfg = rules.cost_band
    by_band = _group(fresh, price, cfg)
    cohorts_by_band: dict[float, list[HlCohortRow]] = {}
    for row in cohorts:
        cohorts_by_band.setdefault(row.band_lo, []).append(row)
    current = {**last_known, **{r.position.address: r.position for r in fresh}}
    at_price = floor_bin(price, cfg.width_usd)
    return tuple(
        _band(
            lo,
            by_band[lo],
            price,
            _cohort_remain_pct(
                cohorts_by_band.get(lo, ()), current, cfg.cohort_min_n, max_unknown_pct
            ),
            _flows_usd_m(changes, lo, now_ms, cfg) if lo == at_price else (None, None),
            cfg,
        )
        for lo in sorted(by_band, reverse=True)
    )


def _band(
    lo: float,
    positions: Sequence[HlPosition],
    price: float,
    remain_pct: float | None,
    flows: tuple[float, float] | tuple[None, None],
    cfg: CostBandRules,
) -> CostBand:
    def side_size(side: PositionSide) -> float:
        return total_size(p for p in positions if p.side == side)

    long_size, short_size = side_size("long"), side_size("short")
    state = _band_state(lo, long_size, short_size, price, cfg)
    return CostBand(
        lo=lo,
        hi=lo + cfg.width_usd,
        long_usd_m=usd_m(long_size * price),
        short_usd_m=usd_m(short_size * price),
        n=len(positions),
        state_code=state,
        state_label=cfg.labels[state],
        cohort_remain_pct=remain_pct,
        add_1h_usd_m=flows[0],
        sub_1h_usd_m=flows[1],
    )


def update_cohorts(
    open_row: HlCohortRow | None, cur: HlPositionCur, band_width_usd: float
) -> tuple[HlCohortRow, ...]:
    """一次轮询之后原班登记要写入的行（0、1 或 2 行），交给 `HlStore.upsert_cohorts`。

    - 没有登记且有仓位：按当前均价所在带、方向、数量登记一行；
    - 有登记且仓位归零：关闭（`closed_ms = cur.ts_ms`）；
    - 有登记且方向反了：关闭旧行并登记新行；
    - 其余（同方向加减仓）：不写。

    Args:
        open_row: 该地址当前没关闭的登记；没有为 None（一个地址同时至多一行）。
    """
    position = cur.position
    if open_row is not None and position is not None and position.side == open_row.side:
        return ()
    closed = () if open_row is None else (replace(open_row, closed_ms=cur.ts_ms),)
    if position is None:
        return closed
    opened = HlCohortRow(
        band_lo=floor_bin(position.entry_price, band_width_usd),
        side=position.side,
        address=cur.address,
        first_ms=cur.ts_ms,
        first_size_base=abs(position.size_base),
    )
    return (*closed, opened)
