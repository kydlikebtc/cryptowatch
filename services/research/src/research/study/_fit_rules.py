"""定权用的阈值（`rules/fit_v2.json`）：准入门槛、滚动前推的长度、族内收缩、分档分位与披露句。

全部是自定基线；改数字要连同 `rule_version` 一起改，报告里会写出用的是哪一版。
样本门槛与多重检验的 q 沿用因子研究的 `study_v2.json`，这里不重复写。
第 2 版的门槛与第 1 版逐项相同，只多登记了两条：换用新因子集时底稿取绑定那版因子集的评分
规则；校正后的 q 离门槛多近算「临界」（只决定报告怎么写）。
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

__all__ = ["DEFAULT_FIT_FILE", "FitNotes", "FitRules", "ScreenRules", "fit_rules",
           "parse_fit_rules"]  # fmt: skip

_log = get_logger(__name__)
DEFAULT_FIT_FILE: Final = "fit_v2.json"
_STEP_H: Final = 4

Count = Annotated[int, Field(gt=0)]
Positive = Annotated[float, Field(gt=0)]


class _Rules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class ScreenRules(_Rules):
    """核心层因子的准入门槛。"""

    min_folds: Count = Field(description="样本够的测试窗少于它：谈不上稳定，不入选")
    min_same_sign_share: Annotated[float, Field(gt=0.5, le=1)] = Field(
        description="各测试窗 IC 与整体 IC 同号的比例下限"
    )
    min_abs_t: Positive = Field(description="Newey–West 调整后 |t| 的下限")
    min_n_eff: Count
    fdr_for_all: bool = Field(
        description="true：全部因子都须通过 BH-FDR；false：只要求先验方向为 0 的因子"
    )


class FitNotes(_Rules):
    """回测定权版的固定披露句模板；花括号里的字段由定权流程填。"""

    trained: str = Field(min_length=1)
    satellite: str = Field(min_length=1)
    bands: str = Field(min_length=1)

    @model_validator(mode="after")
    def _fillable(self) -> Self:
        try:
            self.trained.format(start="", end="", hypotheses=1)
            self.satellite.format(points=1)
            self.bands.format(pctiles="")
        except (KeyError, IndexError) as exc:
            raise ValueError(f"披露句里有填不上的字段: {exc}") from exc
        return self


class FitRules(_Rules):
    """`fit_v2.json`。"""

    rule_version: str = Field(min_length=1)
    base_scorer: str = Field(min_length=1, description="门槛、上限、卫星层与对照组取自哪一版")
    base_by_factor_set: dict[str, str] = Field(
        default_factory=dict,
        description="因子集版本 → 底稿；没列出的用 base_scorer。列出的那版必须与它权重相同",
    )
    borderline_q_share: Annotated[float, Field(gt=0, lt=1)] = Field(
        description="校正后的 q 超过门槛的这个比例，报告就把该入选项列为临界；不影响入选"
    )
    aux_windows_h: tuple[Count, ...] = Field(description="主目标窗口之外的辅看窗口，升序")
    min_train_days: Count = Field(description="开发区短于它：拒绝定权")
    train_months: Count
    test_months: Count
    screen: ScreenRules
    family_shrink: Annotated[float, Field(ge=0, le=1)] = Field(
        description="ICIR 权重向族内等权收缩的比例"
    )
    ridge_penalty: Positive = Field(description="对照组岭回归的罚项（特征标准化后，按样本数平均）")
    band_pctiles: tuple[int, int, int, int]
    min_band_cells: Count = Field(description="训练期有分数的格少于它：沿用预设分档")
    notes: FitNotes

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        windows, cuts = self.aux_windows_h, (0, *self.band_pctiles, 100)
        if any(a >= b for a, b in pairwise(cuts)):
            raise ValueError("band_pctiles 必须严格升序且在 (0, 100) 内")
        if any(a >= b for a, b in pairwise(windows)) or any(h % _STEP_H for h in windows):
            raise ValueError(f"aux_windows_h 必须严格升序，且都是 {_STEP_H} 小时的整数倍")
        return self

    def base_for(self, factor_set_version: str) -> str:
        """这版因子集用哪一版评分规则作底稿：规则文件与因子集是绑定的，不能混用。"""
        return self.base_by_factor_set.get(factor_set_version, self.base_scorer)


def parse_fit_rules(raw: bytes) -> FitRules:
    """解析并校验规则文件的内容。

    Raises:
        StudyError: 内容有误。
    """
    try:
        return validate_model(
            FitRules, parse_json(raw, name=DEFAULT_FIT_FILE), name=DEFAULT_FIT_FILE
        )
    except RulesError as exc:
        raise StudyError(f"定权规则文件有误: {exc}") from exc


@cache
def fit_rules() -> FitRules:
    """读取包内规则文件；一次进程只读一遍。

    Raises:
        StudyError: 读不到或内容有误。
    """
    try:
        raw = resources.files(__package__).joinpath("rules", DEFAULT_FIT_FILE).read_bytes()
    except OSError as exc:
        raise StudyError(f"定权规则文件有误: {exc}") from exc
    rules = parse_fit_rules(raw)
    _log.info("fit_rules_loaded", rule_version=rules.rule_version,
              screen=rules.screen.model_dump(), base_scorer=rules.base_scorer,
              base_by_factor_set=rules.base_by_factor_set)  # fmt: skip
    return rules
