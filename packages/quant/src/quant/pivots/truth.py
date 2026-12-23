"""疑似拐点的真值与样本行（P4 规格 6.1）。

真值取 P2 小级（4H）ZigZag 自己输出的已确认拐点，不重算。**任何时刻 T 的统计只用
`decided_ms ≤ T` 的行**，截断数据重算结果不变。

命中只认样本条**收盘之后**才确认的拐点。收盘那一刻已经被 ZigZag 当场确认的（长影线回撤够了倍数），
结论当时就看得见，算进来只会抬高「提前预警」的精度；这类行照常落库，但不进任何统计。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from quant.pivots._bar_rules import is_extreme
from quant.pivots.conditions import ConditionValue
from quant.series import OFFICIAL_STEP_MS, Bar

__all__ = [
    "BaseRates",
    "ConfirmedPivot",
    "Decision",
    "PivotKind",
    "PivotRow",
    "base_rates",
    "counted_rows",
    "decide",
    "is_new_extreme",
]

PivotKind = Literal["high", "low"]


@dataclass(frozen=True, slots=True)
class ConfirmedPivot:
    """一枚小级已确认拐点：`extreme_ms` 是极值所在 4H 条的开盘时刻，`confirmed_ms` 是可得时刻。"""

    kind: PivotKind
    price: float
    extreme_ms: int
    confirmed_ms: int


@dataclass(frozen=True, slots=True)
class PivotRow:
    """一条样本行：某根 4H K 线收盘时创了新高（新低），当时的条件取值**冻结**在这里。

    Attributes:
        bar_ms: 该 4H 条的开盘时刻。
        kind: "high" 看是否见顶、"low" 看是否见底。
        conditions: 12 个条件的冻结取值，顺序同规则文件；事后数据再全也不回填。
        is_pivot: True 命中 / False 未命中 / None 未决（不进统计）。
        decided_ms: 让它决出的那根 4H 条的收盘时刻；未决为 None。
    """

    bar_ms: int
    kind: PivotKind
    conditions: tuple[ConditionValue, ...]
    is_pivot: bool | None
    decided_ms: int | None

    @property
    def confirmed_on_close(self) -> bool:
        """收盘时拐点就已确认，不是事后才见分晓。未命中最早也要等窗口走完，所以只会是命中的行。"""
        return self.decided_ms is not None and self.decided_ms <= self.bar_ms + OFFICIAL_STEP_MS


@dataclass(frozen=True, slots=True)
class Decision:
    """对一条未决行的判定。`is_pivot=None` 时 `decided_ms` 为 None（仍未决）。"""

    is_pivot: bool | None
    decided_ms: int | None


@dataclass(frozen=True, slots=True)
class BaseRates:
    """两个基准率，0–1；分母为 0 时为 None。

    Attributes:
        all_bars: 全部 4H 条里「命中」的占比；收盘时拐点已确认的条不进分子也不进分母。
        rows: 样本行（已创新高 / 新低）里命中的占比；**提升倍数对照它**，不对照 `all_bars`。
        n_bars / n_rows: 各自的分母。
    """

    all_bars: float | None
    rows: float | None
    n_bars: int
    n_rows: int


def is_new_extreme(bars_4h: Sequence[Bar], kind: PivotKind, lookback: int) -> bool | None:
    """最后一根的最高（最低）价是否是含它在内 `lookback` 根里的最高（最低）；持平不算。

    Returns:
        判定；连续的条不足 `lookback` 根为 None。

    Raises:
        ValueError: `lookback` 小于 2。
    """
    return is_extreme(bars_4h, kind, lookback)


def _hit_at(
    row: PivotRow, pivots: Sequence[ConfirmedPivot], known_ms: int, reach_ms: int
) -> int | None:
    """最早一枚「极值落在容差内的同方向拐点」的确认时刻；`known_ms` 之后才确认的看不见。"""
    times = [
        p.confirmed_ms
        for p in pivots
        if p.kind == row.kind
        and p.confirmed_ms <= known_ms
        and abs(p.extreme_ms - row.bar_ms) <= reach_ms
    ]
    return min(times, default=None)


def _broken_at(row: PivotRow, bars: Sequence[Bar], reach_ms: int) -> int | None:
    """窗口走完之后第一根越过窗口极值的条的收盘时刻；窗口里一根条都没有时判不了。"""
    window = [b for b in bars if abs(b.open_ms - row.bar_ms) <= reach_ms]
    after = (b for b in bars if b.open_ms > row.bar_ms + reach_ms)
    if not window:
        return None
    if row.kind == "high":
        top = max(b.high for b in window)
        return next((b.close_ms for b in after if b.high > top), None)
    bottom = min(b.low for b in window)
    return next((b.close_ms for b in after if b.low < bottom), None)


def decide(
    row: PivotRow, bars_4h: Sequence[Bar], pivots: Sequence[ConfirmedPivot], *, reach: int
) -> Decision:
    """判定一条样本行：

    - 有同方向已确认拐点的极值落在 `[b − reach, b + reach]`（根）内 → 命中，
      `decided_ms = confirmed_ms`；
    - 先出现价格越过这 `2 × reach + 1` 根的最高（最低）→ 未命中，`decided_ms` = 越过那根的收盘；
    - 都没发生 → 未决。两者都有时取时刻早的那个。

    拐点在样本条收盘时已经确认的，照样判命中（那是事实），由 `PivotRow.confirmed_on_close` 认出来，
    统计一律经 `counted_rows` 剔除。

    Args:
        row: 样本行（已决的原样返回它的判定）。
        bars_4h: 至少从 `b − reach` 到最新一根已收盘的 4H 条，升序。
        pivots: 截至最新一根收盘已确认的小级拐点。
        reach: 命中的容差根数（规则 `hit_reach_bars`，默认 1）。
    """
    if row.is_pivot is not None:
        return Decision(row.is_pivot, row.decided_ms)
    if not bars_4h:
        return Decision(None, None)
    reach_ms = reach * OFFICIAL_STEP_MS
    hit_ms = _hit_at(row, pivots, bars_4h[-1].close_ms, reach_ms)
    broken_ms = _broken_at(row, bars_4h, reach_ms)
    if hit_ms is not None and (broken_ms is None or hit_ms <= broken_ms):
        return Decision(True, hit_ms)
    return Decision(None, None) if broken_ms is None else Decision(False, broken_ms)


def counted_rows(
    rows: Sequence[PivotRow], kind: PivotKind, *, as_of_ms: int, from_ms: int | None = None
) -> tuple[PivotRow, ...]:
    """进统计的行：该方向、决出时刻在 `(from_ms, as_of_ms]` 内，且收盘时拐点还没有确认。

    精度、重选阈值、组合库、样本行基准率共用这一个口径。
    """
    return tuple(
        row
        for row in rows
        if row.kind == kind
        and row.decided_ms is not None
        and row.decided_ms <= as_of_ms
        and (from_ms is None or row.decided_ms > from_ms)
        and not row.confirmed_on_close
    )


def _bar_verdicts(
    pivots: Sequence[ConfirmedPivot], kind: PivotKind, as_of_ms: int, reach: int
) -> tuple[set[int], set[int]]:
    """容差内有拐点的条（开盘时刻）：（收盘之后才确认的, 收盘时已经确认的）。"""
    ahead: set[int] = set()
    known: set[int] = set()
    for pivot in pivots:
        if pivot.kind != kind or pivot.confirmed_ms > as_of_ms:
            continue
        for step in range(-reach, reach + 1):
            open_ms = pivot.extreme_ms + step * OFFICIAL_STEP_MS
            (ahead if pivot.confirmed_ms > open_ms + OFFICIAL_STEP_MS else known).add(open_ms)
    return ahead, known


def base_rates(
    rows: Sequence[PivotRow],
    bars_4h: Sequence[Bar],
    pivots: Sequence[ConfirmedPivot],
    kind: PivotKind,
    *,
    from_ms: int,
    as_of_ms: int,
    reach: int,
) -> BaseRates:
    """`(from_ms, as_of_ms]` 内某一方向的两个基准率；只用 `as_of_ms` 时已决的行与已确认拐点。

    全部 4H 条按收盘时刻、样本行按决出时刻落在窗口里计数；收盘时拐点已经确认的条两边都不计。
    全部条的分母不剔除「还没等到确认」的条：这类条最多只有最近一段，对一年的窗口影响可以忽略，
    但会让该比例略微偏低。
    """
    ahead, known = _bar_verdicts(pivots, kind, as_of_ms, reach)
    closes = {b.open_ms for b in bars_4h if from_ms < b.close_ms <= as_of_ms} - known
    counted = counted_rows(rows, kind, as_of_ms=as_of_ms, from_ms=from_ms)
    n_bars, n_rows = len(closes), len(counted)
    return BaseRates(
        all_bars=len(closes & ahead) / n_bars if n_bars else None,
        rows=sum(1 for row in counted if row.is_pivot) / n_rows if n_rows else None,
        n_bars=n_bars,
        n_rows=n_rows,
    )
