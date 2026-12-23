"""初始组合库的逐周重估与汇总：规则与行情服务每周一做的那一步相同，只是从头把每一周补齐。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict
from typing import Any, Final

from common.logging import get_logger
from quant.pivots.combos import ComboStat, combos_of, reestimate
from quant.pivots.conditions import CONDITION_IDS, ConditionId
from quant.pivots.models import ComboRules, PivotRules, ThresholdPick, precision_of
from quant.pivots.truth import BaseRates, ConfirmedPivot, PivotKind, PivotRow, base_rates
from quant.series import DAY_MS, TF_MS, Bar, bucket_open

__all__ = ["KINDS", "kind_summary", "stats_summary", "weekly_stats"]

_log = get_logger(__name__)
KINDS: Final[tuple[PivotKind, ...]] = ("high", "low")
_WEEK_MS: Final = TF_MS["1w"]


def _rules_at(
    rules: ComboRules, first_seen: Mapping[ConditionId, int], week_ms: int
) -> tuple[ComboRules, int]:
    """那一周参与组合的条件：延迟加入的条件各自从第一次有数据起算天数，没满的先去掉。"""
    ready = {
        cid: need
        for cid, need in rules.delayed_conditions.items()
        if cid in first_seen and week_ms - first_seen[cid] >= need * DAY_MS
    }
    kept = rules.model_copy(update={"delayed_conditions": ready})
    return kept, max(ready.values(), default=0)


def _first_seen(rows: Sequence[PivotRow]) -> dict[ConditionId, int]:
    """每个条件第一次有数据的那根条。"""
    found: dict[ConditionId, int] = {}
    for row in rows:
        for value in row.conditions:
            if value.hit is not None:
                found[value.id] = min(row.bar_ms, found.get(value.id, row.bar_ms))
    return found


def _rates(
    rows: Sequence[PivotRow],
    bars: Sequence[Bar],
    pivots: Sequence[ConfirmedPivot],
    kind: PivotKind,
    rules: PivotRules,
    span_ms: tuple[int, int],
) -> BaseRates:
    return base_rates(rows, bars, pivots, kind, from_ms=span_ms[0], as_of_ms=span_ms[1],
                      reach=rules.hit_reach_bars)  # fmt: skip


def weekly_stats(
    rows: Sequence[PivotRow],
    bars_4h: Sequence[Bar],
    pivots: Sequence[ConfirmedPivot],
    rules: PivotRules,
    from_ms: int,
    to_ms: int,
) -> tuple[ComboStat, ...]:
    """`(from_ms, to_ms]` 里每个周一、两个方向、全部组合的重估结果，按（周，方向，组合）排列。

    每一周只用那一刻已决的行；防抖状态从第一周起逐周接续。

    Args:
        rows: 两个方向的样本行。
        bars_4h: 主序列的 4H 条，算「全部 K 线」基准率用。
        from_ms: 真值从这里起连续；第一次重估在它之后的第一个周一。
    """
    first = bucket_open(from_ms, "1w") + _WEEK_MS
    window_ms, seen = rules.combos.window_d * DAY_MS, _first_seen(rows)
    previous: tuple[ComboStat, ...] = ()
    out: list[ComboStat] = []
    weeks = range(first, to_ms + 1, _WEEK_MS)
    for week_ms in weeks:
        combo_rules, days = _rules_at(rules.combos, seen, week_ms)
        combos = combos_of(combo_rules, days)
        span = (max(from_ms, week_ms - window_ms), week_ms)
        rates = {kind: _rates(rows, bars_4h, pivots, kind, rules, span).rows for kind in KINDS}
        previous = reestimate(rows, previous, week_ms, rates, combos, combo_rules)
        out += previous
    active = sum(stat.active for stat in previous)
    _log.info("pivot_weeks_estimated", weeks=len(weeks), stats=len(out), active_last=active)
    return tuple(out)


def stats_summary(stats: Sequence[ComboStat]) -> dict[str, Any]:
    """组合统计的概览：行数、周数、逐周达标与激活的个数、最后一周仍激活的组合。"""
    weeks: dict[int, dict[str, int]] = {}
    for stat in stats:
        week = weeks.setdefault(stat.week_ms, {"tested": 0, "qualified": 0, "active": 0})
        week["tested"] += stat.n > 0
        week["qualified"] += stat.qualified
        week["active"] += stat.active
    last_ms = max(weeks, default=None)
    ever = {(s.kind, s.combo_id) for s in stats if s.active}
    return {
        "rows": len(stats),
        "weeks": [{"week_ms": week_ms, **counts} for week_ms, counts in sorted(weeks.items())],
        "ever_active": sorted(f"{kind}:{name}" for kind, name in ever),
        "active_last_week": [asdict(s) for s in stats if s.active and s.week_ms == last_ms],
    }


def _condition_counts(rows: Sequence[PivotRow]) -> dict[str, dict[str, int]]:
    """每个条件在多少行上有数据、多少行上成立；没有长历史的条件 `known` 恒为 0。"""
    flags = {cid: [row.conditions[i].hit for row in rows] for i, cid in enumerate(CONDITION_IDS)}
    return {
        cid: {"known": sum(h is not None for h in hits), "hit": sum(h is True for h in hits)}
        for cid, hits in flags.items()
    }


def kind_summary(
    rows: Sequence[PivotRow],
    bars_4h: Sequence[Bar],
    pivots: Sequence[ConfirmedPivot],
    kind: PivotKind,
    rules: PivotRules,
    span_ms: tuple[int, int],
) -> dict[str, Any]:
    """一个方向的概览：样本行数、两个基准率、各条件的可用性、四个模型默认阈值下的样本内精度。

    收盘时拐点已经确认的行单列在 `confirmed_on_close`，不计入 `hits`，也不进基准率与精度。
    """
    mine = [row for row in rows if row.kind == kind]
    rates = _rates(mine, bars_4h, pivots, kind, rules, span_ms)
    picks = {m.id: ThresholdPick(m.id, m.threshold, span_ms[1]) for m in rules.models}
    models = {
        model.id: asdict(
            precision_of(model, picks[model.id], mine, kind, rates.rows, span_ms[1], rules)
        )
        for model in rules.models
    }
    return {
        "rows": len(mine),
        "hits": sum(row.is_pivot is True and not row.confirmed_on_close for row in mine),
        "confirmed_on_close": sum(row.confirmed_on_close for row in mine),
        "misses": sum(row.is_pivot is False for row in mine),
        "undecided": sum(row.is_pivot is None for row in mine),
        "base_rate_rows": rates.rows,
        "base_rate_all_bars": rates.all_bars,
        "n_bars": rates.n_bars,
        "conditions": _condition_counts(mine),
        "models": models,
    }
