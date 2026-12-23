"""评分规则文件 `scorer_<版本>.json` 的模型、加载与校验（P4 规格 5.1）。

版本标识 = `scorer_version` + `config_hash`（规范 JSON 的 sha256 前 12 位）+ `factor_set_version`。
规则文件一经上线不再修改：要改权重就出新文件、新版本。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from common.logging import get_logger
from quant.factors.spec import FactorSet, FactorSpec
from quant.rules import config_hash, ensure, read_rules, validate_model

__all__ = [
    "BAND_CODES",
    "SCORE_MAX",
    "SCORE_MIN",
    "WEIGHT_TOTAL",
    "Band",
    "BandCode",
    "Caps",
    "ConflictRule",
    "Holdout",
    "Layer",
    "LoadedScorer",
    "Provenance",
    "ScorerNotes",
    "ScorerRules",
    "ScorerStatus",
    "Tier",
    "Weight",
    "load_scorer",
    "parse_scorer",
    "scorer_filename",
]

_log = get_logger(__name__)

ScorerStatus = Literal["experimental", "calibrated"]
"""experimental：先验等权或未晋升；calibrated：回测定权且留出集核对过。"""
Layer = Literal["core", "satellite"]
"""core：A 级因子，由 ≥ 2 年回测定权；satellite：B / C 级，方向取先验、权重有上限。"""
BandCode = Literal["strong_bear", "bear", "neutral", "bull", "strong_bull"]
"""分档代码，由空到多。"""

BAND_CODES: Final[tuple[BandCode, ...]] = ("strong_bear", "bear", "neutral", "bull", "strong_bull")
WEIGHT_TOTAL: Final = 100
SCORE_MIN: Final = -100
SCORE_MAX: Final = 100


class _Rules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class Tier(_Rules):
    """得分档：`|norm| ≥ abs_norm_gte` 时乘 `mult`；按从高到低取第一个满足的，都不满足得 0。"""

    abs_norm_gte: Annotated[float, Field(gt=0, le=1)]
    mult: Annotated[float, Field(gt=0, le=1)]


class Weight(_Rules):
    """一个因子的权重。不在 `weights` 里、或权重为 0 的因子只展示不计分（页面上的 watch 层）。"""

    factor: str = Field(min_length=1)
    weight: Annotated[int, Field(ge=0, le=WEIGHT_TOTAL)]
    sign: Literal[1, -1] = Field(description="1：norm 越大越加分；-1 相反；类别因子恒为 1")
    layer: Layer
    cat_map: dict[str, Annotated[float, Field(ge=-1, le=1)]] | None = Field(
        None, description="类别因子专用且必填：类别 → [-1, 1] 的分值，键恰好覆盖该因子的 categories"
    )


class Caps(_Rules):
    """权重上限。"""

    single: Annotated[int, Field(gt=0)]
    family: Annotated[int, Field(gt=0)]
    satellite_each: Annotated[int, Field(gt=0)]
    satellite_total: Annotated[int, Field(gt=0)]


class Band(_Rules):
    """一个分档，覆盖整数分数的闭区间 `[min_score, max_score]`。

    分数恒为整数，所以「s ≤ −50 强空、−50 < s ≤ −15 偏空」写成 [−100, −50] 与 [−49, −15]，
    边界归属没有歧义。五档首尾相接覆盖 −100…100。
    """

    code: BandCode
    label: str = Field(min_length=1)
    min_score: int
    max_score: int


class ConflictRule(_Rules):
    """拥挤冲突提示：分档偏多而该因子分位 ≥ `pctile_hi`，或偏空而分位 ≤ `pctile_lo`。

    分位由该因子的 `norm` 反推：`(norm + 1) ÷ 2 × 100`，所以标准化方法必须是 pctile / pct_given。
    """

    factor: str = Field(min_length=1)
    pctile_hi: Annotated[float, Field(gt=50, le=100)]
    pctile_lo: Annotated[float, Field(ge=0, lt=50)]


class Holdout(_Rules):
    """留出集核对结果。`checked=false` 时三个数字都为 None。"""

    checked: bool
    ic: float | None = None
    t_adj: float | None = None
    n_eff: Annotated[int, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def _all_or_nothing(self) -> Self:
        numbers = (self.ic, self.t_adj, self.n_eff)
        if any((value is not None) != self.checked for value in numbers):
            raise ValueError("ic / t_adj / n_eff 必须与 checked 同时有值或同时为空")
        return self


class Provenance(_Rules):
    """回测定权的出处；先验等权版没有（整个对象为 null）。"""

    run_id: str = Field(min_length=1)
    data_hash: str = Field(min_length=1)
    train_from_ms: Annotated[int, Field(ge=0)]
    train_to_ms: Annotated[int, Field(ge=0)]
    n_bars: Annotated[int, Field(gt=0)] = Field(description="训练区间的正式格数")
    n_eff: Annotated[int, Field(gt=0)] = Field(
        description="有效样本数，约 n_bars ÷（target_h ÷ 4）"
    )
    hypotheses_tested: Annotated[int, Field(gt=0)]
    holdout: Holdout
    generated_ms: Annotated[int, Field(ge=0)]


class ScorerNotes(_Rules):
    """随规则文件下发的固定披露句（规格 12.3）；页面逐句原样显示。"""

    base: tuple[str, ...] = Field(min_length=1, description="任何时候都要显示的句子")
    shadow: str = Field(min_length=1, description="有影子版本并行时追加")
    proxy: str = Field(min_length=1, description="计分因子里有 parity=proxy 时追加")
    unlicensed: str = Field(min_length=1, description="有计分因子因许可未清被剔除时追加")


class ScorerRules(_Rules):
    """一版评分规则（整个文件）。"""

    scorer_version: str = Field(pattern=r"^scorer_v[0-9]+(_[0-9]+)*$")
    status: ScorerStatus
    factor_set_version: str = Field(min_length=1)
    target_h: Annotated[int, Field(gt=0)] = Field(description="主目标窗口，小时")
    min_coverage: Annotated[float, Field(gt=0, le=1)] = Field(
        description="有数据的因子权重占比低于它时分数与分档都为 null"
    )
    tiers: tuple[Tier, ...] = Field(min_length=1)
    weights: tuple[Weight, ...] = Field(min_length=1)
    caps: Caps
    bands: tuple[Band, ...]
    conflict: ConflictRule
    notes: ScorerNotes
    provenance: Provenance | None

    def weight_of(self) -> Mapping[str, Weight]:
        """因子 id → 权重项。"""
        return {item.factor: item for item in self.weights}


@dataclass(frozen=True, slots=True)
class LoadedScorer:
    """校验通过的评分规则与它的配置哈希（两者一起才唯一确定一个版本）。"""

    rules: ScorerRules
    config_hash: str


def scorer_filename(version: str) -> str:
    """评分版本名 → 规则文件名：`scorer_v0_1` → `scorer_v0_1.json`。"""
    return f"{version}.json"


def _shape_problems(rules: ScorerRules) -> list[str]:
    problems: list[str] = []
    floors = [tier.abs_norm_gte for tier in rules.tiers]
    if any(b >= a for a, b in pairwise(floors)):
        problems.append("tiers 必须按 abs_norm_gte 严格降序")
    if tuple(band.code for band in rules.bands) != BAND_CODES:
        problems.append(f"bands 必须依次为 {list(BAND_CODES)}")
    else:
        edges = [(band.min_score, band.max_score) for band in rules.bands]
        joined = all(b[0] == a[1] + 1 for a, b in pairwise(edges))
        spans = edges[0][0] == SCORE_MIN and edges[-1][1] == SCORE_MAX
        if not joined or not spans or any(lo > hi for lo, hi in edges):
            problems.append(f"bands 必须首尾相接覆盖 {SCORE_MIN}…{SCORE_MAX}")
    if rules.status == "calibrated" and (
        rules.provenance is None or not rules.provenance.holdout.checked
    ):
        problems.append("status=calibrated 必须带 provenance 且核对过留出集")
    return problems


def _weight_problems(rules: ScorerRules, specs: Mapping[str, FactorSpec]) -> list[str]:
    problems: list[str] = []
    repeated = sorted(k for k, n in Counter(w.factor for w in rules.weights).items() if n > 1)
    if repeated:
        problems.append(f"weights 里因子重复: {repeated}")
    total = sum(item.weight for item in rules.weights)
    if total != WEIGHT_TOTAL:
        problems.append(f"权重合计必须是 {WEIGHT_TOTAL}，实际 {total}")
    family: defaultdict[str, int] = defaultdict(int)
    satellite = 0
    for item in rules.weights:
        spec = specs.get(item.factor)
        if spec is None:
            problems.append(f"因子不在因子集里: {item.factor}")
            continue
        problems.extend(_item_problems(item, spec, rules))
        family[spec.family] += item.weight
        satellite += item.weight if item.layer == "satellite" else 0
    over = {k: v for k, v in family.items() if v > rules.caps.family}
    if over:
        problems.append(f"单族权重超过上限 {rules.caps.family}: {over}")
    if satellite > rules.caps.satellite_total:
        problems.append(f"卫星层合计 {satellite} 超过上限 {rules.caps.satellite_total}")
    return problems


def _item_problems(item: Weight, spec: FactorSpec, rules: ScorerRules) -> list[str]:
    problems: list[str] = []
    cap = rules.caps.satellite_each if item.layer == "satellite" else rules.caps.single
    if item.weight > min(cap, rules.caps.single):
        problems.append(f"{item.factor} 的权重 {item.weight} 超过上限 {cap}")
    if item.layer == "core" and spec.history_class != "A":
        problems.append(f"{item.factor} 是 {spec.history_class} 级，核心层只放 A 级因子")
    if set(item.cat_map or {}) != set(spec.categories):
        problems.append(f"{item.factor} 的 cat_map 必须恰好覆盖类别 {list(spec.categories)}")
    if spec.categories and item.sign != 1:
        problems.append(f"{item.factor} 是类别因子，方向写在 cat_map 里，sign 必须为 1")
    if rules.provenance is None and item.weight > 0 and item.sign != spec.prior_sign:
        problems.append(f"{item.factor} 未经回测，sign 必须等于先验方向 {spec.prior_sign}")
    return problems


def _conflict_problems(rules: ScorerRules, specs: Mapping[str, FactorSpec]) -> list[str]:
    spec = specs.get(rules.conflict.factor)
    if spec is None:
        return [f"conflict.factor 不在因子集里: {rules.conflict.factor}"]
    if spec.norm.method not in ("pctile", "pct_given"):
        return [f"conflict.factor 必须是按分位标准化的因子: {rules.conflict.factor}"]
    return []


def parse_scorer(data: Mapping[str, Any], factors: FactorSet, *, name: str) -> LoadedScorer:
    """校验评分规则字典并算配置哈希。

    校验项：权重合计 100、单因子 / 单族 / 卫星层上限、因子都在因子集里、核心层只放 A 级、
    类别映射齐全、分档首尾相接；`provenance` 为 null 的版本 `sign` 必须等于因子的 `prior_sign`。

    Args:
        data: 规则文件的原文字典（哈希按它算）。
        factors: 该评分引用的因子集；`factor_set_version` 必须一致。
        name: 用于报错与日志的文件名。

    Raises:
        RulesError: 模型或语义不符。
    """
    rules = validate_model(ScorerRules, data, name=name)
    specs = factors.by_id()
    problems = [
        *_shape_problems(rules), *_weight_problems(rules, specs), *_conflict_problems(rules, specs)
    ]  # fmt: skip
    if rules.factor_set_version != factors.factor_set_version:
        problems.append(
            f"factor_set_version 不一致: {rules.factor_set_version} ≠ {factors.factor_set_version}"
        )
    ensure(problems, name=name)
    return LoadedScorer(rules=rules, config_hash=config_hash(data))


def load_scorer(version: str, factors: FactorSet, *, rules_dir: Path | None = None) -> LoadedScorer:
    """按版本名读取评分规则；`rules_dir` 为 None 时用包内文件。

    Raises:
        RulesError: 读不到、内容有误，或文件里的 `scorer_version` 与文件名不符。
    """
    filename = scorer_filename(version)
    path = None if rules_dir is None else rules_dir / filename
    where = filename if path is None else str(path)
    loaded = parse_scorer(read_rules(filename, path), factors, name=where)
    if loaded.rules.scorer_version != version:
        ensure([f"scorer_version 是 {loaded.rules.scorer_version}，应为 {version}"], name=where)
    _log.info("scorer_loaded", path=where, scorer_version=version, config_hash=loaded.config_hash,
              status=loaded.rules.status, factors=len(loaded.rules.weights))  # fmt: skip
    return loaded
