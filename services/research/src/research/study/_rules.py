"""研究用的阈值（`rules/study_v2.json`）：标签取哪条行情、样本门槛、多重检验的 q 等。

全部是自定基线；改数字要连同 `rule_version` 一起改，报告里会写出用的是哪一版。第 2 版没有动第 1 版的
任何数字，只补登记：开发区终点、归级规则、类别因子一族、事件基准差的检验、证据文件的判法。
"""

from __future__ import annotations

from functools import cache
from importlib import resources
from itertools import pairwise
from typing import Annotated, Final, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from common.logging import get_logger
from quant.rules import RulesError, parse_json, validate_model
from research.errors import StudyError

__all__ = [
    "DEFAULT_STUDY_FILE",
    "CategoryRules",
    "EdgeRules",
    "EvidenceRules",
    "GradingRules",
    "LabelRules",
    "StudyRules",
    "study_rules",
]

_log = get_logger(__name__)
DEFAULT_STUDY_FILE: Final = "study_v2.json"

Count = Annotated[int, Field(gt=0)]
Share = Annotated[float, Field(gt=0, lt=1)]


class _Rules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class LabelRules(_Rules):
    """标签（未来收益）取哪条行情；与线上事后表现同一条。"""

    venue: str = Field(min_length=1)
    market: str = Field(min_length=1)
    min_coverage_pct: Annotated[float, Field(gt=0, le=100)]

    @property
    def min_coverage(self) -> float:
        """覆盖度下限，0–1。"""
        return self.min_coverage_pct / 100


class GradingRules(_Rules):
    """归级规则：哪些因子算 A 级。先登记再动手，不看检验结果挑选。"""

    min_history_days: Count = Field(description="开发区里首末两个有值的格至少相隔多少天")
    rule: str = Field(min_length=1)
    disclosure: str = Field(min_length=1, description="这条规则是什么时候定的；定权报告原样写出")


class CategoryRules(_Rules):
    """类别因子一族怎么检验。"""

    merge: dict[str, tuple[Annotated[int, Field(ge=0)], ...]] = Field(
        description="带点的类别只保留哪几段（从 0 数）；没列出的因子用原样的类别"
    )
    rule: str = Field(min_length=1)

    def label(self, factor_id: str, text: str) -> str:
        """检验时用的类别名：合并后的，或原样的。"""
        keep = self.merge.get(factor_id)
        if keep is None:
            return text
        parts = text.split(".")
        return ".".join(parts[i] for i in keep if i < len(parts))


class EdgeRules(_Rules):
    """事件研究里「相对基准的差」怎么检验。"""

    rule: str = Field(min_length=1)


class EvidenceRules(_Rules):
    """证据文件（`evidence_v1.json`）的口径。"""

    windows_h: tuple[Count, ...] = Field(min_length=1)
    scorers: tuple[str, ...] = Field(min_length=1, description="同一段历史上检验哪几版评分")
    families: str = Field(min_length=1)
    folds: str = Field(min_length=1)
    verdict: str = Field(min_length=1)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if any(a >= b for a, b in pairwise(self.windows_h)):
            raise ValueError("evidence.windows_h 必须严格升序")
        return self


class StudyRules(_Rules):
    """`study_v2.json`。"""

    rule_version: str = Field(min_length=1)
    label: LabelRules
    fdr_q: Share = Field(description="BH 假发现率")
    min_n_eff_test: Count = Field(description="有效样本数低于它：给 IC，不给 t 与 p，不算检验过")
    min_month_n: Count = Field(description="一个自然月至少多少格才算月度 IC（满月约 180 格）")
    min_bucket_n: Count = Field(description="五分位平均每组至少多少格，不足则整张表不给")
    min_cut_n: Count = Field(description="稳定性切片至少多少格才给 IC")
    min_corr_n: Count = Field(description="两个因子同时有值的格数低于它：不给相关系数")
    cluster_rho: Share = Field(description="|ρ| 超过它归为一簇")
    regime_ma_days: Count = Field(description="分行情用的日线均线天数")
    full_cycle_days: Count = Field(description="样本短于它：报告首页注明覆盖不了完整牛熊")
    one_sided_share_pct: Annotated[float, Field(gt=50, le=100)] = Field(
        description="均线某一侧的时间占比超过它：报告首页注明行情偏单边"
    )
    dev_end_ms: Count = Field(
        description="登记过的开发区终点（留出集第一格的时刻）；面板再怎么延长，没开封都读不到它之后"
    )
    grading: GradingRules
    category: CategoryRules
    event_edge: EdgeRules
    evidence: EvidenceRules


@cache
def study_rules() -> StudyRules:
    """读取并校验包内规则文件；一次进程只读一遍。

    Raises:
        StudyError: 读不到或内容有误。
    """
    try:
        raw = resources.files(__package__).joinpath("rules", DEFAULT_STUDY_FILE).read_bytes()
        data = parse_json(raw, name=DEFAULT_STUDY_FILE)
        rules = validate_model(StudyRules, data, name=DEFAULT_STUDY_FILE)
    except (OSError, RulesError) as exc:
        raise StudyError(f"研究规则文件有误: {exc}") from exc
    _log.info("study_rules_loaded", rule_version=rules.rule_version, fdr_q=rules.fdr_q)
    return rules
