"""因子研究用到的描述统计：配对、逐月 IC、五分位、稳定性切片、自相关与秩相关矩阵。

都是纯函数，只看传进来的样本。结论（t、p）在 `research.study._inference`。
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from statistics import StatisticsError, correlation, fmean, median, stdev
from typing import Final

from quant.factors.panel import PanelRow
from quant.labels import Label
from quant.series import OFFICIAL_STEP_MS
from quant.stats.rank import average_ranks, spearman

__all__ = ["BUCKETS", "MonthlyIc", "Pairs", "autocorr_1", "bucket_returns", "is_monotonic",
           "monthly_ic", "norms_of", "pair_up", "rank_correlations", "stability_cuts"]  # fmt: skip

BUCKETS: Final = 5
_MIN_MONTHS: Final = 2


@dataclass(frozen=True, slots=True)
class Pairs:
    """因子与标签都有值的格，按时刻升序。"""

    ts_ms: tuple[int, ...]
    x: tuple[float, ...]
    y: tuple[float, ...]

    def pick(self, keep: Sequence[int]) -> Pairs:
        """按下标取一部分。"""
        return Pairs(
            tuple(self.ts_ms[i] for i in keep),
            tuple(self.x[i] for i in keep),
            tuple(self.y[i] for i in keep),
        )


def norms_of(factor_id: str, rows: Iterable[PanelRow]) -> dict[int, float]:
    """一个因子在各正式格上的标准化值；取不到的格不在里面。"""
    found: dict[int, float] = {}
    for row in rows:
        value = row.get(factor_id) if row.official else None
        if value is not None and value.norm is not None:
            found[row.ts_ms] = value.norm
    return found


def pair_up(norms: Mapping[int, float], labels: Mapping[int, Label]) -> Pairs:
    """同一格上的因子值与未来收益；任一侧缺失的格剔除。"""
    times = tuple(ts_ms for ts_ms in norms if ts_ms in labels)
    return Pairs(times, tuple(norms[ts] for ts in times), tuple(labels[ts].ret_pct for ts in times))


@dataclass(frozen=True, slots=True)
class MonthlyIc:
    """逐自然月 IC 的汇总；`n_months` 是算得出 IC 的月数，不足两个月时没有标准差与 ICIR。"""

    n_months: int
    mean: float | None = None
    std: float | None = None
    icir: float | None = None


def _calendar(ts_ms: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(ts_ms / 1000, dt.UTC)


def monthly_ic(pairs: Pairs, min_n: int) -> MonthlyIc:
    """按 UTC 自然月分别算 IC；当月样本少于 `min_n` 格的月不算。"""
    months: defaultdict[tuple[int, int], list[int]] = defaultdict(list)
    for i, ts_ms in enumerate(pairs.ts_ms):
        day = _calendar(ts_ms)
        months[day.year, day.month].append(i)
    ics: list[float] = []
    for members in months.values():
        month = pairs.pick(members)
        ic = spearman(month.x, month.y) if len(members) >= min_n else None
        if ic is not None:
            ics.append(ic)
    if len(ics) < _MIN_MONTHS:
        return MonthlyIc(len(ics), fmean(ics) if ics else None)
    mean, std = fmean(ics), stdev(ics)
    return MonthlyIc(len(ics), mean, std, mean / std if std > 0 else None)


def bucket_returns(pairs: Pairs, min_mean_n: int) -> list[tuple[int, int, float, float]]:
    """五分位分层：（组号 1–5，样本数，平均收益，中位收益），空组不列。

    按平均秩分组，所以并列的值一定在同一组；取值很少的因子会有空组。
    平均每组不足 `min_mean_n` 格时整张表为空。
    """
    n = len(pairs.x)
    if n < BUCKETS * min_mean_n:
        return []
    groups: defaultdict[int, list[float]] = defaultdict(list)
    for rank, ret in zip(average_ranks(pairs.x), pairs.y, strict=True):
        groups[min(BUCKETS, int((rank - 0.5) * BUCKETS / n) + 1)].append(ret)
    return [(b, len(groups[b]), fmean(groups[b]), median(groups[b])) for b in sorted(groups)]


def is_monotonic(means: Sequence[float]) -> bool | None:
    """各组平均收益是否单调（升或降都算）；不足 3 组无从谈起，为 None。"""
    if len(means) < 3:
        return None
    ordered = sorted(means)
    return list(means) in (ordered, ordered[::-1])


def stability_cuts(pairs: Pairs, above: Mapping[int, bool]) -> list[tuple[str, Pairs]]:
    """稳定性切片：先是有样本的各年，再是日线均线之上 / 之下（没有样本也列出来）。"""
    years: defaultdict[int, list[int]] = defaultdict(list)
    sides: dict[bool, list[int]] = {True: [], False: []}
    for i, ts_ms in enumerate(pairs.ts_ms):
        years[_calendar(ts_ms).year].append(i)
        if ts_ms in above:
            sides[above[ts_ms]].append(i)
    return [
        *((f"year:{year}", pairs.pick(years[year])) for year in sorted(years)),
        ("regime:above_ma55", pairs.pick(sides[True])),
        ("regime:below_ma55", pairs.pick(sides[False])),
    ]


def autocorr_1(norms: Mapping[int, float]) -> float | None:
    """因子值与下一个正式格的相关；只用真正相邻的两格，不足 3 对或没有变化为 None。"""
    linked = [ts for ts in norms if ts + OFFICIAL_STEP_MS in norms]
    if len(linked) < 3:
        return None
    try:
        return correlation(
            [norms[ts] for ts in linked], [norms[ts + OFFICIAL_STEP_MS] for ts in linked]
        )
    except StatisticsError:
        return None


def rank_correlations(
    columns: Mapping[str, Mapping[int, float]], min_n: int
) -> list[tuple[str, str, float, int]]:
    """两两秩相关：（左，右，ρ，同时有值的格数）；共同样本不足或一侧不变的不列。"""
    found: list[tuple[str, str, float, int]] = []
    for left, right in combinations(columns, 2):
        a, b = columns[left], columns[right]
        shared = [ts for ts in a if ts in b]
        if len(shared) < min_n:
            continue
        rho = spearman([a[ts] for ts in shared], [b[ts] for ts in shared])
        if rho is not None:
            found.append((left, right, rho, len(shared)))
    return found
