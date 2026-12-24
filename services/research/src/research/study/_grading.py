"""归级核对：按登记过的规则，每个因子该是哪一级、现在是哪一级（P4 规格 3.3.1）。

规则只看三件事——是否同口径、是不是数值型、开发区里有值的时段够不够长——不看任何检验结果。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet, FactorSpec, HistoryClass, load_factor_set
from quant.series import DAY_MS
from research.study._rules import StudyRules

__all__ = ["Grade", "grade_factors", "grading_body"]


@dataclass(frozen=True, slots=True)
class Grade:
    """一个因子的归级核对。

    Attributes:
        history_days: 开发区里首末两个有值的格相隔的天数；一格都没有为 None。
        rule_applies: 是否满足归级规则。
        expected / actual: 该是哪一级、因子集里写的是哪一级。
    """

    factor_id: str
    history_days: float | None
    rule_applies: bool
    expected: HistoryClass
    actual: HistoryClass


def _history_days(factor_id: str, rows: Sequence[PanelRow]) -> float | None:
    stamps = [
        row.ts_ms
        for row in rows
        if (value := row.get(factor_id)) is not None
        and (value.raw is not None or value.cat is not None)
    ]
    return (stamps[-1] - stamps[0]) / DAY_MS if stamps else None


def _grade(
    spec: FactorSpec, rows: Sequence[PanelRow], original: dict[str, FactorSpec], min_days: int
) -> Grade:
    days = _history_days(spec.id, rows)
    applies = (
        spec.parity == "same" and not spec.categories and days is not None and days >= min_days
    )
    before = original.get(spec.id, spec).history_class
    return Grade(spec.id, days, applies, "A" if applies else before, spec.history_class)


def grade_factors(
    rows: Sequence[PanelRow], factors: FactorSet, rules: StudyRules
) -> tuple[Grade, ...]:
    """逐个因子核对；`rows` 只能是开发区的行。不满足规则的沿用第 1 版的级别（只升不降）。"""
    original = dict(load_factor_set().by_id())
    minimum = rules.grading.min_history_days
    return tuple(_grade(spec, rows, original, minimum) for spec in factors.factors)


def grading_body(grades: Sequence[Grade], rules: StudyRules) -> dict[str, Any]:
    """报告里的一节。"""
    return {
        **rules.grading.model_dump(mode="json"),
        "mismatched": [item.factor_id for item in grades if item.expected != item.actual],
        "factors": [asdict(item) for item in grades],
    }
