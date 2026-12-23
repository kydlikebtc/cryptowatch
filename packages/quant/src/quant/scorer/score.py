"""打分：一行面板 + 一版规则 → 分数、分档与逐因子得分（P4 规格 5.1）。

缺数据的因子整个剔除、权重不参与分母，绝不按 0 分计入；剩余权重低于门槛时分数为 None。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Final, Literal

from quant.factors.panel import PanelRow
from quant.factors.spec import FactorSet, FactorSpec, FactorValue
from quant.scorer.model import (
    WEIGHT_TOTAL,
    Band,
    BandCode,
    ConflictRule,
    Layer,
    LoadedScorer,
    Tier,
    Weight,
)

__all__ = [
    "Conflict",
    "Contribution",
    "ExcludeReason",
    "ScoreResult",
    "band_of",
    "disclosure_notes",
    "score_row",
    "top_contributions",
]

ExcludeReason = Literal["missing", "unlicensed"]
"""权重被剔除的原因：missing = `norm` / `cat` 为空；unlicensed = 因子的 `license_cleared=false`
（两者同时成立时记 unlicensed：数据来了也不会计分）。"""

_NOISE_DIGITS: Final = 9
"""取整前先抹掉的浮点噪声位数，免得 2.4999999999999996 被当成不到一半。"""
_BULLISH: Final[frozenset[BandCode]] = frozenset({"bull", "strong_bull"})
_BEARISH: Final[frozenset[BandCode]] = frozenset({"bear", "strong_bear"})


@dataclass(frozen=True, slots=True)
class Contribution:
    """一个权重大于 0 的因子对分数的贡献。

    Attributes:
        factor_id: 因子 id。
        weight / sign / layer: 取自规则文件。
        norm / cat: 取自面板；类别因子只有 `cat`。
        points: 得分，范围 ±weight：数值因子 `weight × sign × mult(|norm|) × sgn(norm)`，
            类别因子 `weight × cat_map[cat]`；被剔除时为 None（不是 0）。
        excluded: 被剔除的原因；参与计分为 None。
    """

    factor_id: str
    weight: int
    sign: int
    layer: Layer
    norm: float | None
    cat: str | None
    points: float | None
    excluded: ExcludeReason | None


@dataclass(frozen=True, slots=True)
class Conflict:
    """拥挤冲突提示：只提示，不改分数。`active=false` 时 `reason` 为 None。"""

    active: bool
    reason: str | None


@dataclass(frozen=True, slots=True)
class ScoreResult:
    """一格上某一版评分的完整结果（落 `p4_score_values`，拼 `score` 块）。

    Attributes:
        scorer_version / config_hash / factor_set_version: 版本标识三件套。
        ts_ms / official: 同面板行。
        score: `round(100 × Σpoints ÷ W)`，−100…100 的整数，W 为参与计分因子的权重和；
            `coverage < min_coverage` 时为 None。
        band: 分档代码；`score` 为 None 时为 None。
        coverage: W ÷ 100，0–1。
        core_coverage: 核心层里参与计分的权重和 ÷ 核心层权重和，0–1；只展示，不参与判断。
        n_used / n_total: 参与计分的因子数 / 权重大于 0 的因子数。
        contributions: 全部权重大于 0 的因子，顺序同规则文件（含被剔除的）。
        conflict: 拥挤冲突提示。
    """

    scorer_version: str
    config_hash: str
    factor_set_version: str
    ts_ms: int
    official: bool
    score: int | None
    band: BandCode | None
    coverage: float
    core_coverage: float
    n_used: int
    n_total: int
    contributions: tuple[Contribution, ...]
    conflict: Conflict


_NO_CONFLICT: Final = Conflict(active=False, reason=None)


def _numeric_points(norm: float, weight: Weight, tiers: Sequence[Tier]) -> float:
    mult = next((tier.mult for tier in tiers if abs(norm) >= tier.abs_norm_gte), 0.0)
    if mult == 0:
        return 0.0
    return weight.weight * weight.sign * mult * math.copysign(1.0, norm)


def _points(value: FactorValue, weight: Weight, tiers: Sequence[Tier]) -> float | None:
    """一个因子的得分；取不到值为 None。"""
    if weight.cat_map is None:
        return None if value.norm is None else _numeric_points(value.norm, weight, tiers)
    if value.cat is None:
        return None
    if value.cat not in weight.cat_map:
        raise ValueError(f"{value.factor_id} 的类别 {value.cat!r} 不在 cat_map 里")
    return weight.weight * weight.cat_map[value.cat] + 0.0  # + 0.0：不让 −0.0 流出去


def _contribution(
    value: FactorValue, weight: Weight, spec: FactorSpec, tiers: Sequence[Tier]
) -> Contribution:
    points = _points(value, weight, tiers)
    excluded: ExcludeReason | None = None
    if not spec.license_cleared:
        points, excluded = None, "unlicensed"
    elif points is None:
        excluded = "missing"
    return Contribution(
        factor_id=weight.factor, weight=weight.weight, sign=weight.sign, layer=weight.layer,
        norm=value.norm, cat=value.cat, points=points, excluded=excluded,
    )  # fmt: skip


def _contributions(
    row: PanelRow, scorer: LoadedScorer, factors: FactorSet
) -> tuple[Contribution, ...]:
    values = {value.factor_id: value for value in row.values}
    specs = factors.by_id()
    scored = [item for item in scorer.rules.weights if item.weight > 0]
    absent = [w.factor for w in scored if w.factor not in values or w.factor not in specs]
    if absent:
        raise ValueError(f"面板行里没有计分因子: {absent}")
    return tuple(
        _contribution(values[w.factor], w, specs[w.factor], scorer.rules.tiers) for w in scored
    )


def _round(value: float) -> int:
    exact = Decimal(str(round(value, _NOISE_DIGITS)))
    return int(exact.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _conflict(
    band: BandCode | None, rule: ConflictRule, row: PanelRow, specs: Mapping[str, FactorSpec]
) -> Conflict:
    """分档与拥挤因子的极端分位同向时提示；中性、没有分数、因子缺数据都不提示。"""
    value = row.get(rule.factor)
    if band is None or value is None or value.norm is None:
        return _NO_CONFLICT
    pctile = round((value.norm + 1) / 2 * 100, _NOISE_DIGITS)
    where = f"{specs[rule.factor].label}处在历史第 {pctile:.0f} 百分位"
    if band in _BULLISH and pctile >= rule.pctile_hi:
        reason = f"分档偏多，而{where}（≥ {rule.pctile_hi:g}）：多头一侧偏拥挤"
    elif band in _BEARISH and pctile <= rule.pctile_lo:
        reason = f"分档偏空，而{where}（≤ {rule.pctile_lo:g}）：空头一侧偏拥挤"
    else:
        return _NO_CONFLICT
    return Conflict(active=True, reason=reason)


def score_row(row: PanelRow, scorer: LoadedScorer, factors: FactorSet) -> ScoreResult:
    """给一行面板打分。线上与影子版本各调用一次，互不影响。

    `round` 用「四舍五入、.5 远离零」而不是银行家舍入，保证多空对称（−2.5 → −3，2.5 → 3）。

    Args:
        row: 面板行（正式格或小时预览都可以，正式与否只影响落库）。
        scorer: 已加载的评分规则。
        factors: 该规则引用的因子集（取 `license_cleared`、`prior_sign`）。

    Raises:
        ValueError: 面板行与规则的 `factor_set_version` 不一致，或权重里的因子不在这一行里。
    """
    rules = scorer.rules
    if row.factor_set_version != rules.factor_set_version:
        raise ValueError(f"因子集版本不一致: {row.factor_set_version} ≠ {rules.factor_set_version}")
    items = _contributions(row, scorer, factors)
    used = [item for item in items if item.points is not None]
    weight = sum(item.weight for item in used)
    core_total = sum(item.weight for item in items if item.layer == "core")
    core_used = sum(item.weight for item in used if item.layer == "core")
    coverage = weight / WEIGHT_TOTAL
    score: int | None = None
    band: BandCode | None = None
    if coverage >= rules.min_coverage:
        total = math.fsum(item.points for item in used if item.points is not None)
        score = _round(100 * total / weight)
        band = band_of(score, rules.bands).code
    return ScoreResult(
        scorer_version=rules.scorer_version, config_hash=scorer.config_hash,
        factor_set_version=rules.factor_set_version, ts_ms=row.ts_ms, official=row.official,
        score=score, band=band, coverage=coverage,
        core_coverage=core_used / core_total if core_total else 0.0,
        n_used=len(used), n_total=len(items), contributions=items,
        conflict=_conflict(band, rules.conflict, row, factors.by_id()),
    )  # fmt: skip


def band_of(score: int, bands: Sequence[Band]) -> Band:
    """整数分数落在哪一档。

    Raises:
        ValueError: 分数不在 −100…100 内。
    """
    for band in bands:
        if band.min_score <= score <= band.max_score:
            return band
    raise ValueError(f"分数不在任何分档里: {score}")


def top_contributions(result: ScoreResult, limit: int) -> tuple[Contribution, ...]:
    """按 |points| 降序取前 `limit` 个非零贡献；同值按规则文件顺序。被剔除的不算。"""
    scored = [item for item in result.contributions if item.points]
    return tuple(sorted(scored, key=lambda item: -abs(item.points or 0.0))[:limit])


def disclosure_notes(
    scorer: LoadedScorer, factors: FactorSet, *, has_shadow: bool
) -> tuple[str, ...]:
    """拼出 `score.disclosure.notes`：`base` 全部句子，再按条件追加 shadow / proxy / unlicensed。

    Args:
        has_shadow: 是否有影子版本并行。
    """
    notes = scorer.rules.notes
    specs = factors.by_id()
    scored = [specs[item.factor] for item in scorer.rules.weights if item.weight > 0]
    extra = (
        (has_shadow, notes.shadow),
        (any(spec.parity == "proxy" for spec in scored), notes.proxy),
        (any(not spec.license_cleared for spec in scored), notes.unlicensed),
    )
    return (*notes.base, *(text for wanted, text in extra if wanted))
