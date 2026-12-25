"""数据接入的规则（`rules/feeds_v1.json`）：发布延迟、记录缺口、采集节奏与限速。

`MARKET_P4_RULES_DIR` 给了目录就只读目录里的同名文件，缺文件是配置错误，不悄悄退回包内默认
（与 `market.p4.macro` 的规则同一约定）。
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Annotated, Final

from pydantic import Field

from common.logging import get_logger
from market.rules.model import Pos, PosInt, RuleModel
from quant.rules import read_rules, validate_model

__all__ = [
    "FEEDS_FILE",
    "CollectRules",
    "FeedsRules",
    "LsRatioRules",
    "ReaderRules",
    "RecorderRules",
    "StructureFeedRules",
    "load_feeds_rules",
]

_log = get_logger(__name__)

FEEDS_FILE: Final = "feeds_v1.json"
_RULES_SUBDIR: Final = "rules"


class ReaderRules(RuleModel):
    """读取器。"""

    stable_cap_delay_h: Annotated[float, Field(ge=0)] = Field(
        description="稳定币市值的发布延迟：可得时刻 = 该 UTC 日结束 + 它"
    )


class RecorderRules(RuleModel):
    """期权派生量记录。"""

    gap_cycles: Pos = Field(description="超过这么多个期权周期没有新点就告警")


class StructureFeedRules(RuleModel):
    """P2 结构序列。"""

    write_window_s: PosInt = Field(
        description="整点后多久还没凑齐数据就放弃这一格；从整点 + 面板延迟起算"
    )


class LsRatioRules(RuleModel):
    """多空比采集。"""

    points: Annotated[int, Field(ge=2, le=500)] = Field(
        description="每次至少取最近几个 5 分钟点，用来补上一两轮失败留下的洞；停得更久会自动多取"
    )
    rps: Pos = Field(description="每个来源自己的限速，次 / 秒")
    burst: PosInt
    max_concurrency: PosInt


class CollectRules(RuleModel):
    """P4 采集的调度。"""

    wait_share: Annotated[float, Field(gt=0, le=0.5)] = Field(
        description="一轮最多等 P4 采集多久，占主周期的比例；没做完的留在后台继续"
    )
    retry_s: PosInt = Field(description="失败后隔多久重试（不长于该来源自己的周期）")


class FeedsRules(RuleModel):
    """数据接入的全部规则。"""

    rule_version: str = Field(min_length=1)
    reader: ReaderRules
    recorder: RecorderRules
    structure: StructureFeedRules
    lsratio: LsRatioRules
    collect: CollectRules


def load_feeds_rules(rules_dir: Path | None = None) -> FeedsRules:
    """读 `feeds_v1.json`；`rules_dir` 为 None 时用包内文件。

    Raises:
        quant.rules.RulesError: 读不到或内容有误。
    """
    if rules_dir is not None:
        data = read_rules(FEEDS_FILE, rules_dir / FEEDS_FILE)
    else:
        packaged = resources.files(__package__).joinpath(_RULES_SUBDIR, FEEDS_FILE)
        with resources.as_file(packaged) as path:
            data = read_rules(FEEDS_FILE, path)
    rules = validate_model(FeedsRules, data, name=FEEDS_FILE)
    _log.info("p4_feeds_rules_loaded", rule_version=rules.rule_version,
              external=rules_dir is not None)  # fmt: skip
    return rules
