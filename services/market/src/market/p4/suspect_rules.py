"""疑似拐点任务的规则：运行节奏（`rules/suspect_v1.json`）+ 条件 / 模型 / 组合库 + 因子集。

`MARKET_P4_RULES_DIR` 给了目录就只读目录里的同名文件，缺文件是配置错误（与 `feeds.py` 同一约定）。
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Final

from pydantic import Field

from common.logging import get_logger
from market.p4.panel_job import load_factors
from market.rules.model import PosInt, RuleModel
from quant.factors.spec import FactorSet
from quant.pivots.models import DEFAULT_PIVOTS_FILE, PivotRules, load_pivot_rules
from quant.rules import read_rules, validate_model

__all__ = ["SUSPECT_FILE", "SuspectConfig", "SuspectTaskRules", "load_config"]

_log = get_logger(__name__)

SUSPECT_FILE: Final = "suspect_v1.json"
_RULES_SUBDIR: Final = "rules"


class SuspectTaskRules(RuleModel):
    """运行节奏，不影响统计口径。"""

    rule_version: str = Field(min_length=1)
    panel_wait_min: PosInt = Field(
        description="4H 收盘后最多等因子面板多少分钟，要比 60 大一点；面板任务记着还欠的格另等"
    )
    bars_per_cycle: PosInt = Field(description="一轮最多补算多少根 4H 条，免得首次启动卡住主循环")


@dataclass(frozen=True, slots=True)
class SuspectConfig:
    """任务用到的全部规则。"""

    task: SuspectTaskRules
    pivots: PivotRules
    factors: FactorSet


def _load_task(rules_dir: Path | None) -> SuspectTaskRules:
    if rules_dir is not None:
        data = read_rules(SUSPECT_FILE, rules_dir / SUSPECT_FILE)
    else:
        packaged = resources.files(__package__).joinpath(_RULES_SUBDIR, SUSPECT_FILE)
        with resources.as_file(packaged) as path:
            data = read_rules(SUSPECT_FILE, path)
    return validate_model(SuspectTaskRules, data, name=SUSPECT_FILE)


def load_config(rules_dir: Path | None) -> SuspectConfig:
    """读三份规则；`rules_dir` 为 None 时用各包内的文件。

    Raises:
        quant.rules.RulesError: 有一份读不到或内容有误。
    """
    config = SuspectConfig(
        task=_load_task(rules_dir),
        pivots=load_pivot_rules(None if rules_dir is None else rules_dir / DEFAULT_PIVOTS_FILE),
        factors=load_factors(rules_dir),
    )
    _log.info(
        "suspect_rules_loaded",
        task_version=config.task.rule_version,
        pivots_version=config.pivots.rule_version,
        external=rules_dir is not None,
    )
    return config
