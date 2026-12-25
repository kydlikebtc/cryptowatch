"""结构口径对照的统计：事件 24 小时后的表现、与现状的差、差别是否显著、推荐值。

- **表现**：触发价入场，24 小时后的涨跌顺着事件方向为正（看跌的事件跌了算正）；没有方向的事件（波段
  进入箱体阶段）不算。收益函数、覆盖度与最小样本数同线上的事后表现（`quant.labels`、`OutcomeRules`）。
- **与现状之差**：两档的事件大部分是同一批，不能当两组独立样本比。按周把两边的事件汇总，算每一周对
  「平均收益之差」的贡献，再对这串贡献做 Newey–West 检验（滞后一周）：同一周里互相重叠的 24 小时窗口
  不会被重复计数，两边共有的事件自动抵消，只剩多出来、少掉的那些在起作用。
- **多重检验**：全部档位 × 判断用的规则一起做 BH 校正，不挑着看。
- **推荐值**：判法在跑之前就写死——校正后 p < 0.05、样本够、前后两半时段的差同号，三条都满足且变好，
  才建议改；同一档在另一条规则上显著变差则不算。否则一律「没有足够证据改变现状」。
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from statistics import fmean
from typing import Final

from market.runtime._structure_replay import EventFact
from market.runtime._structure_variants import SWITCHES, SwitchId
from quant.labels import Label, directed, forward_label
from quant.outcomes import OutcomeRules
from quant.series import DAY_MS, HOUR_MS, Bar
from quant.stats.effn import non_overlapping
from quant.stats.fdr import bh_adjusted
from quant.stats.newey_west import newey_west_mean

__all__ = [
    "ALPHA",
    "WINDOW_H",
    "Advice",
    "Cell",
    "Gap",
    "Perf",
    "Returns",
    "Sample",
    "adjusted",
    "advise",
    "gap_between",
    "perf_of",
]

WINDOW_H: Final = 24
ALPHA: Final = 0.05
_WINDOW_MS: Final = WINDOW_H * HOUR_MS
_WEEK_MS: Final = 7 * DAY_MS
_WEEK_LAG: Final = 1
_PCT: Final = 100


@dataclass(frozen=True, slots=True)
class Sample:
    """一个算得出表现的事件。`key` 相同才算两档里的同一个事件（同一件事、同一时刻）。"""

    key: tuple[str, int]
    ts_ms: int
    ret_pct: float


@dataclass(frozen=True, slots=True)
class Perf:
    """一条规则的事件在一档口径下的表现。

    Attributes:
        events: 事件数。
        n / n_eff: 算得出表现的事件数 / 其中互不重叠的。
        avg_pct / win_pct: 顺着事件方向的平均涨跌、涨跌为正的占比，%；样本不足时为 None。
    """

    rule_id: str
    events: int
    n: int
    n_eff: int
    avg_pct: float | None
    win_pct: float | None


@dataclass(frozen=True, slots=True)
class Gap:
    """一条规则的表现与现状之差。

    Attributes:
        added / removed: 比现状多出来、少掉的样本数（同一件事换了时刻，两边各算一个）。
        added_avg_pct / removed_avg_pct: 它们各自的平均表现，%；样本不足为 None。
        diff_pct: 平均表现之差（这一档 − 现状），百分点；任一边样本不足为 None。
        t / p: 检验结果；两边完全相同、样本不足、或这一段不检验时为 None。
        q: 多重检验校正后的 p；没有参加检验为 None。
        steady: 前后两半时段的差是否同号。
    """

    rule_id: str
    added: int
    removed: int
    added_avg_pct: float | None
    removed_avg_pct: float | None
    diff_pct: float | None
    t: float | None = None
    p: float | None = None
    q: float | None = None
    steady: bool = False

    @property
    def is_same(self) -> bool:
        """与现状是同一批样本。"""
        return self.added == 0 and self.removed == 0


@dataclass(frozen=True, slots=True)
class Cell:
    """参加判断的一格：某处开关的某一档，在某条规则上的表现与差。"""

    switch: SwitchId
    value: str
    perf: Perf
    gap: Gap


@dataclass(frozen=True, slots=True)
class Advice:
    """一处开关的推荐值。`value` 为现状的写法时即「不改」。"""

    switch: SwitchId
    value: str
    keep: bool
    reason: str


class Returns:
    """事件 → 24 小时后顺着方向的涨跌；同一时刻同一价格只算一次。

    Args:
        bars: 主序列 15m 条，升序。
        end_ms: 这段历史的终点。窗口越过它的事件不算，晚于它的条一根也不留。
        rules: 事后表现的规则（覆盖度下限）。
    """

    def __init__(self, bars: Sequence[Bar], end_ms: int, rules: OutcomeRules) -> None:
        self._bars = tuple(bars[: bisect_right(bars, end_ms, key=lambda bar: bar.close_ms)])
        self._end_ms = end_ms
        self._need = rules.min_coverage_pct / _PCT
        self._known: dict[tuple[int, float], Label | None] = {}

    def _label(self, ts_ms: int, price: float) -> Label | None:
        if (ts_ms, price) not in self._known:
            label = forward_label(
                self._bars, ts_ms, WINDOW_H, min_coverage=self._need, entry_px=price
            )
            self._known[ts_ms, price] = label if isinstance(label, Label) else None
        return self._known[ts_ms, price]

    def samples(self, events: Iterable[EventFact]) -> tuple[Sample, ...]:
        """这些事件里算得出表现的，按时刻升序。"""
        out: list[Sample] = []
        for event in events:
            if event.dir == 0 or event.price is None or event.ts_ms + _WINDOW_MS > self._end_ms:
                continue
            label = self._label(event.ts_ms, event.price)
            if label is not None:
                ret = directed(label, event.dir).ret_pct
                out.append(Sample((event.dedup_key, event.ts_ms), event.ts_ms, ret))
        return tuple(sorted(out, key=lambda s: (s.ts_ms, s.key)))


def perf_of(rule_id: str, events: int, samples: Sequence[Sample], min_n: int) -> Perf:
    """汇总一条规则的表现；样本少于 `min_n` 时只给个数，不给统计值。"""
    n_eff = len(non_overlapping([s.ts_ms for s in samples], _WINDOW_MS))
    if len(samples) < min_n:
        return Perf(rule_id, events, len(samples), n_eff, None, None)
    wins = sum(s.ret_pct > 0 for s in samples)
    return Perf(rule_id, events, len(samples), n_eff, fmean(s.ret_pct for s in samples),
                _PCT * wins / len(samples))  # fmt: skip


def _mean(samples: Sequence[Sample], min_n: int = 1) -> float | None:
    return fmean(s.ret_pct for s in samples) if len(samples) >= min_n else None


def _by_week(samples: Sequence[Sample]) -> Mapping[int, tuple[float, int]]:
    weeks: dict[int, tuple[float, int]] = {}
    for sample in samples:
        total, n = weeks.get(sample.ts_ms // _WEEK_MS, (0.0, 0))
        weeks[sample.ts_ms // _WEEK_MS] = (total + sample.ret_pct, n + 1)
    return weeks


def _pull(week: tuple[float, int], mean: float, n: int) -> float:
    """这一周把一边的平均值拉离了多少。"""
    return (week[0] - mean * week[1]) / n


def _t_value(base: Sequence[Sample], other: Sequence[Sample]) -> float | None:
    """「平均表现之差」的 t 值。

    平均值是一个比值（合计 ÷ 个数），两边又大半是同一批事件，所以不直接比两组数，而是把差写成逐周
    贡献之和：第 w 周的贡献 = 其中的事件把两边平均值各拉离了多少，再相减。贡献的平均加回差本身，
    喂给现成的均值检验，得到的就是考虑了周内重叠与相邻周相关的标准误。
    """
    left, right = _by_week(base), _by_week(other)
    base_mean, other_mean = fmean(s.ret_pct for s in base), fmean(s.ret_pct for s in other)
    first, last = min(*left, *right), max(*left, *right)
    weeks, none = last - first + 1, (0.0, 0)
    diff = other_mean - base_mean
    series = [
        diff + weeks * (
            _pull(right.get(week, none), other_mean, len(other))
            - _pull(left.get(week, none), base_mean, len(base))
        )
        for week in range(first, last + 1)
    ]  # fmt: skip
    tested = newey_west_mean(series, _WEEK_LAG)
    return None if tested is None else tested.t


def _is_steady(base: Sequence[Sample], other: Sequence[Sample], middle_ms: int) -> bool:
    diffs: list[float] = []
    for early in (True, False):
        left = _mean([s for s in base if (s.ts_ms < middle_ms) is early])
        right = _mean([s for s in other if (s.ts_ms < middle_ms) is early])
        if left is None or right is None:
            return False
        diffs.append(right - left)
    return diffs[0] * diffs[1] > 0


def gap_between(
    rule_id: str, base: Sequence[Sample], other: Sequence[Sample], *, min_n: int,
    middle_ms: int | None,
) -> Gap:  # fmt: skip
    """一条规则在某一档与现状之间的差（`q` 留空，由 `adjusted` 统一校正）。

    Args:
        base / other: 现状与这一档的样本，升序。
        min_n: 样本少于它就只给个数，不给平均值，也不检验。
        middle_ms: 把时段分成前后两半的时刻；None 表示这一段只列示、不检验。
    """
    before, after = {s.key for s in base}, {s.key for s in other}
    added = [s for s in other if s.key not in before]
    removed = [s for s in base if s.key not in after]
    base_mean, other_mean = _mean(base, min_n), _mean(other, min_n)
    diff = None if base_mean is None or other_mean is None else other_mean - base_mean
    gap = Gap(
        rule_id, len(added), len(removed), _mean(added, min_n), _mean(removed, min_n), diff
    )  # fmt: skip
    if gap.is_same or diff is None or middle_ms is None:
        return gap
    t = _t_value(base, other)
    p = None if t is None else math.erfc(abs(t) / math.sqrt(2))
    return replace(gap, t=t, p=p, steady=_is_steady(base, other, middle_ms))


def adjusted(cells: Sequence[Cell]) -> tuple[Cell, ...]:
    """把检验过的全部格子放在一起做 BH 校正，填上 `q`；没检验的原样返回。"""
    tested = [cell.gap.p for cell in cells if cell.gap.p is not None]
    fixed = iter(bh_adjusted(tested))
    return tuple(
        cell if cell.gap.p is None else replace(cell, gap=replace(cell.gap, q=next(fixed)))
        for cell in cells
    )


def _clear(cell: Cell, sign: int) -> bool:
    """这一格是否显著地变好（1）或变差（-1）。"""
    gap = cell.gap
    return (
        gap.q is not None and gap.q < ALPHA and gap.steady
        and gap.diff_pct is not None and gap.diff_pct * sign > 0
    )  # fmt: skip


def advise(switch: SwitchId, cells: Sequence[Cell], min_n: int) -> Advice:
    """按写死的判法给一处开关的推荐值；`cells` 是它各档的格子（已校正），按档位顺序。"""
    default = SWITCHES[switch].default
    good = [cell for cell in cells if _clear(cell, 1)]
    bad = {cell.value for cell in cells if _clear(cell, -1)}
    chosen = next((cell for cell in good if cell.value not in bad), None)
    if chosen is not None:
        gap = chosen.gap
        return Advice(
            switch, chosen.value, keep=False,
            reason=f"{gap.rule_id} 的平均表现比现状高 {gap.diff_pct:.2f} 个百分点"
            f"（{chosen.perf.n} 个样本，校正后 p = {gap.q:.3f}，前后两半同向）",
        )  # fmt: skip
    tested = [cell for cell in cells if cell.gap.q is not None]
    if not tested:
        return Advice(
            switch, default, keep=True,
            reason=f"没有足够证据改变现状：各档要么与现状是同一批事件，要么样本不足 {min_n} 个",
        )  # fmt: skip
    best = min(tested, key=lambda cell: (cell.gap.q or 0.0, cell.gap.p or 0.0))
    return Advice(switch, default, keep=True,
                  reason=f"没有足够证据改变现状：检验了 {len(tested)} 格，最接近显著的是 "
                  f"{_describe(best)}{_caveat(best, bad)}")  # fmt: skip


def _describe(cell: Cell) -> str:
    gap = cell.gap
    return (
        f"{cell.value} 档的 {gap.rule_id}（{cell.perf.n} 个样本，平均表现与现状相差 "
        f"{gap.diff_pct or 0.0:+.2f} 个百分点，校正后 p = {gap.q or 0.0:.2f}）"
    )


def _caveat(best: Cell, bad: set[str]) -> str:
    """看着显著却没采纳时说明原因。"""
    gap = best.gap
    if gap.q is not None and gap.q < ALPHA and not gap.steady:
        return "，但前后两半时段的差方向相反"
    return f"；{'、'.join(sorted(bad))} 档显著变差" if bad else ""
