"""疑似拐点的规则文件与四个并行模型（P4 规格 6.2 / 6.3）。

模型只加总「看得见」的条件：数据不可用的条件不计分，也不当作未命中，另列在 `unavailable` 里。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from common.logging import get_logger
from quant.pivots.conditions import CONDITION_IDS, ConditionId, ConditionValue
from quant.pivots.truth import PivotKind, PivotRow, counted_rows
from quant.rules import ensure, read_rules, validate_model
from quant.series import DAY_MS, OFFICIAL_STEP_MS
from quant.stats.wilson import wilson_interval

__all__ = [
    "DEFAULT_PIVOTS_FILE",
    "MODEL_IDS",
    "SCORE_CAP",
    "ComboRules",
    "ConditionRule",
    "ModelId",
    "ModelRule",
    "ModelScore",
    "PivotRules",
    "Precision",
    "ThresholdPick",
    "load_pivot_rules",
    "parse_pivot_rules",
    "precision_of",
    "score_model",
    "select_threshold",
]

_log = get_logger(__name__)

DEFAULT_PIVOTS_FILE: Final = "pivot_models_v1.json"
ModelId = Literal["M1", "M2", "M3", "M4"]
MODEL_IDS: Final[tuple[ModelId, ...]] = ("M1", "M2", "M3", "M4")
SCORE_CAP: Final = 100
"""模型得分封顶。"""
_GATE: Final[ConditionId] = "X1"


class _Rules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class ConditionRule(_Rules):
    """一个条件的名称与阈值；`params` 的键见 `quant.pivots.conditions`。"""

    id: ConditionId
    label: str = Field(min_length=1)
    params: dict[str, float]


class ModelRule(_Rules):
    """一个模型：条件 → 分值；`X1` 是所有模型共同的门槛，不写在 `points` 里。"""

    id: ModelId
    label: str = Field(min_length=1)
    points: dict[ConditionId, Annotated[int, Field(gt=0, le=SCORE_CAP)]] = Field(min_length=1)
    threshold: Annotated[int, Field(gt=0, le=SCORE_CAP)] = Field(description="默认阈值")


class ComboRules(_Rules):
    """组合库的参数（规格 6.4）。"""

    conditions: tuple[ConditionId, ...] = Field(description="参与组合的条件，不含门槛 X1")
    delayed_conditions: dict[ConditionId, Annotated[int, Field(gt=0)]] = Field(
        description="数据累积满这么多天后才加入组合的条件"
    )
    sizes: tuple[Annotated[int, Field(ge=2, le=3)], ...]
    window_d: Annotated[int, Field(gt=0)]
    min_n: Annotated[int, Field(gt=0)]
    lift_floor: Annotated[float, Field(gt=1)] = Field(
        description="Wilson 下界要高于样本行基准率的这么多倍"
    )
    fdr_q: Annotated[float, Field(gt=0, lt=1)]
    streak_weeks: Annotated[int, Field(gt=0)] = Field(description="连续几周达标 / 不达标才切换")


class PivotRules(_Rules):
    """`pivot_models_v1.json`。"""

    rule_version: str = Field(min_length=1)
    lookback_bars: Annotated[int, Field(gt=1)] = Field(description="X1：多少根 4H 内的新高 / 新低")
    hit_reach_bars: Annotated[int, Field(ge=0)] = Field(description="命中的容差根数")
    conditions: tuple[ConditionRule, ...]
    models: tuple[ModelRule, ...]
    threshold_min_fires: Annotated[int, Field(gt=0)] = Field(description="重选阈值要求的最少触发数")
    oos_min_n: Annotated[int, Field(gt=0)] = Field(description="样本外行数不足它时展示样本内数字")
    combos: ComboRules


@dataclass(frozen=True, slots=True)
class ModelScore:
    """一个模型在一条样本行上的得分。

    Attributes:
        model_id: 模型编号。
        score: 命中条件的分值之和，封顶 100；门槛 X1 不成立为 0。
        threshold: 这次用的阈值。
        fired: `score ≥ threshold`。
        unavailable: 数据不可用的条件（它们的分值没有计入，前端要标出）。
    """

    model_id: ModelId
    score: int
    threshold: int
    fired: bool
    unavailable: tuple[ConditionId, ...]


@dataclass(frozen=True, slots=True)
class ThresholdPick:
    """某个模型的阈值与它的选定时刻；`fixed_ms` 之后才出现的行才算样本外。"""

    model_id: ModelId
    threshold: int
    fixed_ms: int


@dataclass(frozen=True, slots=True)
class Precision:
    """触发行里命中的占比与区间，0–1。

    Attributes:
        n: 触发且已决的行数（口径见 `truth.counted_rows`）。
        hits: 其中命中的行数。
        precision / ci_low / ci_high: `n = 0` 时为 None；Wilson 95%。
        lift: `precision ÷ 样本行基准率`；缺任一项为 None。
        in_sample: True 表示样本外行数不足 `oos_min_n`，给的是样本内数字。
    """

    n: int
    hits: int
    precision: float | None
    ci_low: float | None
    ci_high: float | None
    lift: float | None
    in_sample: bool


def _problems(rules: PivotRules) -> list[str]:
    problems: list[str] = []
    if tuple(rule.id for rule in rules.conditions) != CONDITION_IDS:
        problems.append(f"conditions 必须依次为 {list(CONDITION_IDS)}")
    if tuple(rule.id for rule in rules.models) != MODEL_IDS:
        problems.append(f"models 必须依次为 {list(MODEL_IDS)}")
    for model in rules.models:
        if _GATE in model.points:
            problems.append(f"{model.id} 的 points 不许含门槛 {_GATE}")
        if sum(model.points.values()) < model.threshold:
            problems.append(f"{model.id} 的分值合计达不到阈值 {model.threshold}")
    combo_ids = (*rules.combos.conditions, *rules.combos.delayed_conditions)
    if _GATE in combo_ids or len(set(combo_ids)) != len(combo_ids):
        problems.append(f"combos 的条件不许重复、不许含门槛 {_GATE}")
    return problems


def parse_pivot_rules(data: Mapping[str, Any], *, name: str = DEFAULT_PIVOTS_FILE) -> PivotRules:
    """校验规则字典。

    Raises:
        RulesError: 字段不符，或条件 / 模型不齐、分值达不到阈值。
    """
    rules = validate_model(PivotRules, data, name=name)
    ensure(_problems(rules), name=name)
    return rules


def load_pivot_rules(path: Path | None = None) -> PivotRules:
    """读取规则；`path` 为 None 时用包内 `pivot_models_v1.json`。

    Raises:
        RulesError: 读不到或内容有误。
    """
    where = DEFAULT_PIVOTS_FILE if path is None else str(path)
    rules = parse_pivot_rules(read_rules(DEFAULT_PIVOTS_FILE, path), name=where)
    _log.info("pivot_rules_loaded", path=where, rule_version=rules.rule_version)
    return rules


def score_model(
    model: ModelRule, conditions: Sequence[ConditionValue], threshold: int
) -> ModelScore:
    """给一个模型打分；`conditions` 是 12 个条件的取值（含门槛 X1）。

    Raises:
        ValueError: 缺少门槛或模型用到的条件。
    """
    hits = {c.id: c.hit for c in conditions}
    absent = [cid for cid in (_GATE, *model.points) if cid not in hits]
    if absent:
        raise ValueError(f"{model.id} 用到的条件没有给全: {absent}")
    gate = hits[_GATE]
    points = sum(value for cid, value in model.points.items() if hits[cid]) if gate else 0
    score = min(SCORE_CAP, points)
    return ModelScore(
        model_id=model.id,
        score=score,
        threshold=threshold,
        fired=score >= threshold,
        unavailable=tuple(cid for cid in (_GATE, *model.points) if hits[cid] is None),
    )


def _reachable(model: ModelRule) -> tuple[int, ...]:
    """该模型能得到的全部正分值，升序。"""
    totals = {0}
    for value in model.points.values():
        totals |= {min(SCORE_CAP, total + value) for total in totals}
    return tuple(sorted(totals - {0}))


def _tally(
    model: ModelRule, rows: Sequence[PivotRow], threshold: int, *, after_ms: int | None = None
) -> tuple[int, int]:
    """触发行的（行数, 命中数）；`after_ms` 给了就只数收盘晚于它的行。"""
    fired = [
        row
        for row in rows
        if (after_ms is None or row.bar_ms + OFFICIAL_STEP_MS > after_ms)
        and score_model(model, row.conditions, threshold).fired
    ]
    return len(fired), sum(1 for row in fired if row.is_pivot)


def select_threshold(
    model: ModelRule, rows: Sequence[PivotRow], kind: PivotKind, at_ms: int, rules: PivotRules
) -> ThresholdPick:
    """每周重选阈值：在可达分值里取训练窗内精度最高、且触发数 ≥ `threshold_min_fires` 的点。

    精度并列取更高的阈值；没有满足的保持 `model.threshold`。只用 `counted_rows` 里的行，
    训练窗与组合库相同（`combos.window_d` 天，按决出时刻左开右闭）。
    """
    from_ms = at_ms - rules.combos.window_d * DAY_MS
    seen = counted_rows(rows, kind, as_of_ms=at_ms, from_ms=from_ms)
    tallies = {level: _tally(model, seen, level) for level in _reachable(model)}
    usable = {
        level: hits / n for level, (n, hits) in tallies.items() if n >= rules.threshold_min_fires
    }
    best = max(usable, key=lambda level: (usable[level], level), default=model.threshold)
    _log.info(
        "pivot_threshold_selected",
        model_id=model.id,
        kind=kind,
        at_ms=at_ms,
        rows=len(seen),
        tallies=tallies,
        threshold=best,
        default=not usable,
    )
    return ThresholdPick(model.id, best, at_ms)


def precision_of(
    model: ModelRule,
    pick: ThresholdPick,
    rows: Sequence[PivotRow],
    kind: PivotKind,
    base_rate: float | None,
    as_of_ms: int,
    rules: PivotRules,
) -> Precision:
    """某模型的历史精度：优先用样本外（收盘晚于 `pick.fixed_ms`）的行，不足 `oos_min_n` 行时用
    全部已决行并标 `in_sample=True`。收盘时拐点已经确认的行两种情形都不计。

    Args:
        base_rate: 样本行基准率（`BaseRates.rows`），0–1；None 时 `lift` 为 None。
    """
    seen = counted_rows(rows, kind, as_of_ms=as_of_ms)
    n, hits = _tally(model, seen, pick.threshold, after_ms=pick.fixed_ms)
    in_sample = n < rules.oos_min_n
    if in_sample:
        n, hits = _tally(model, seen, pick.threshold)
    interval = wilson_interval(hits, n)
    precision = hits / n if n else None
    low, high = (None, None) if interval is None else interval
    lift = precision / base_rate if precision is not None and base_rate else None
    return Precision(n, hits, precision, low, high, lift, in_sample)
