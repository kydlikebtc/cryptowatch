"""证据文件 `evidence_v1.json`：每个因子、每版评分在长历史开发区上检验出了什么（P4 规格 5.3）。

由研究侧的 `python -m research.evidence` 生成，随规则目录发布；行情侧只读它，把结论原样放进评分块。
只含开发区的数字：`to_ms` 不晚于 `dev_end_ms`，后者是登记过的开发区终点（留出集第一格）。

文件不含任何判法的阈值——它们登记在研究规则里；这里只检查结论与数字之间不自相矛盾。
"""

from __future__ import annotations

from collections.abc import Mapping
from itertools import pairwise
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from common.logging import get_logger
from quant.rules import read_rules, validate_model

__all__ = [
    "DEFAULT_EVIDENCE_FILE",
    "EVIDENCE_VERSION",
    "Evidence",
    "EvidenceVerdict",
    "EvidenceWindow",
    "FactorEvidence",
    "ScorerEvidence",
    "load_evidence",
    "parse_evidence",
]

_log = get_logger(__name__)

EVIDENCE_VERSION: Final = "evidence-v1"
DEFAULT_EVIDENCE_FILE: Final = "evidence_v1.json"

EvidenceVerdict = Literal["supports", "opposite", "not_significant", "insufficient"]
"""supports：过了多重检验且与计分方向一致（没有预设方向的因子只表示「有关联」）；opposite：过了但方向
相反；not_significant：样本够，没过；insufficient：样本不够或没有长历史。"""

_Id = Annotated[str, Field(min_length=1)]
_Ms = Annotated[int, Field(ge=0)]
_TESTED: Final = ("supports", "opposite")


class _File(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class EvidenceWindow(_File):
    """一个收益窗口上的检验结果。"""

    window_h: Annotated[int, Field(gt=0)]
    ic: Annotated[float, Field(ge=-1, le=1)] = Field(
        description="因子标准化值（评分则是总分）与未来收益的秩相关；方向是否相反看 verdict"
    )
    t_adj: float = Field(description="按收益重叠调整过的 t 值")
    n_eff: Annotated[int, Field(ge=0)] = Field(description="互不重叠的有效样本数，向下取整")
    same_sign_folds: Annotated[int, Field(ge=0)] = Field(description="与整体 IC 同号的折数")
    folds: Annotated[int, Field(gt=0)] = Field(description="样本足够、参与投票的折数")
    passed_fdr: bool = Field(description="在它所属的那一族里是否通过多重检验")

    @model_validator(mode="after")
    def _votes(self) -> Self:
        if self.same_sign_folds > self.folds:
            raise ValueError("same_sign_folds 不能多于 folds")
        return self


class FactorEvidence(_File):
    """一个因子的结论。"""

    verdict: EvidenceVerdict
    windows: tuple[EvidenceWindow, ...] = Field(description="按窗口升序；样本不足时为空")

    @model_validator(mode="after")
    def _agrees(self) -> Self:
        hours = [item.window_h for item in self.windows]
        if any(a >= b for a, b in pairwise(hours)):
            raise ValueError("windows 必须按 window_h 严格升序")
        if (self.verdict == "insufficient") != (not self.windows):
            raise ValueError("只有 insufficient 才能（且必须）没有窗口")
        if (self.verdict in _TESTED) != any(item.passed_fdr for item in self.windows):
            raise ValueError("supports / opposite 必须至少有一个窗口过了多重检验，其余一个都不能有")
        return self


class ScorerEvidence(FactorEvidence):
    """一版评分的结论。"""

    in_sample: bool = Field(description="权重是否就是在这段历史上定的；是则数字偏乐观")


class Evidence(_File):
    """整份证据文件。"""

    evidence_version: Literal["evidence-v1"]
    run_id: _Id = Field(description="研究库里的运行编号")
    data_hash: _Id = Field(description="参与运行的数据的指纹")
    from_ms: _Ms = Field(description="开发区第一格")
    to_ms: _Ms = Field(description="开发区最后一格")
    dev_end_ms: _Ms = Field(description="登记过的开发区终点")
    factors: dict[_Id, FactorEvidence]
    scorers: dict[_Id, ScorerEvidence]

    @model_validator(mode="after")
    def _dev_only(self) -> Self:
        if not self.from_ms <= self.to_ms <= self.dev_end_ms:
            raise ValueError("必须 from_ms ≤ to_ms ≤ dev_end_ms：证据只能来自开发区")
        return self


def parse_evidence(data: Mapping[str, Any], *, name: str = DEFAULT_EVIDENCE_FILE) -> Evidence:
    """校验证据字典。

    Raises:
        RulesError: 字段不符，结论与数字矛盾，或区间越过了开发区终点。
    """
    return validate_model(Evidence, data, name=name)


def load_evidence(path: Path | None = None) -> Evidence:
    """读取证据文件；`path` 为 None 时用包内 `evidence_v1.json`。

    Raises:
        RulesError: 读不到或内容有误。
    """
    where = DEFAULT_EVIDENCE_FILE if path is None else str(path)
    evidence = parse_evidence(read_rules(DEFAULT_EVIDENCE_FILE, path), name=where)
    _log.info("evidence_loaded", path=where, run_id=evidence.run_id,
              factors=len(evidence.factors), scorers=list(evidence.scorers))  # fmt: skip
    return evidence
