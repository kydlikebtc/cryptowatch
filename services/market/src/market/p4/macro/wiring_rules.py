"""接线规则（`rules/macro_wiring_v1.json`）：采集节奏与重试间隔、助推因子的读数文案、不可用说明。

条目的门槛、标题与署名在 `macro_v2.json`（见 `ruleset.py`），这里只有「什么时候拉、怎么说」。
`MARKET_P4_RULES_DIR` 给了目录就只读目录里的同名文件，缺文件是配置错误，不悄悄退回包内默认。
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Annotated, Final, Self

from pydantic import Field, model_validator

from common.logging import get_logger
from market.rules.model import Pos, PosInt, RuleModel
from quant.rules import read_rules, validate_model

__all__ = [
    "WIRING_FILE",
    "BoosterTexts",
    "MacroWiringRules",
    "PaceRules",
    "SourcePaces",
    "load_wiring_rules",
]

_log = get_logger(__name__)

WIRING_FILE: Final = "macro_wiring_v1.json"
_RULES_SUBDIR: Final = "rules"
_MS_PER_S: Final = 1000
_MAX_DOUBLINGS: Final = 30
_DEFAULT_REASON: Final = "default"

Text = Annotated[str, Field(min_length=1)]


class PaceRules(RuleModel):
    """一类来源的节奏。

    `check_s` 只是「多久看一眼到没到时刻」，不是请求间隔：真正的请求间隔由来源自己的周期定。
    调度器的余量是半个主周期（缺省 30 秒），所以 85 秒正好每个主周期看一次。
    """

    check_s: PosInt
    timeout_s: PosInt = Field(description="一次采集最多多久；必须短于 check_s，由来源自己先超时")
    retry_base_s: PosInt = Field(description="第一次失败后隔多久再试，之后每次翻倍")
    retry_max_s: PosInt = Field(description="重试间隔的上限")
    unreached_retry_s: PosInt = Field(
        default=60,
        description="根本没连上对方（请求没送出去，不占额度）时先隔多久再试；试满 retry_base_s "
        "这么久还不行就回到上面的节奏",
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.timeout_s >= self.check_s:
            raise ValueError("timeout_s 必须小于 check_s")
        if self.retry_max_s < self.retry_base_s:
            raise ValueError("retry_max_s 不能小于 retry_base_s")
        return self

    @property
    def quick_tries(self) -> int:
        """没连上时最多快试几次：总时长不超过原来第一次重试的间隔。"""
        return self.retry_base_s // self.unreached_retry_s

    def retry_ms(self, failures: int) -> int:
        """连续失败 `failures` 次（≥ 1）之后，到下次尝试的间隔。"""
        doubled = self.retry_base_s * 2 ** min(failures - 1, _MAX_DOUBLINGS)
        return min(doubled, self.retry_max_s) * _MS_PER_S


class SourcePaces(RuleModel):
    """三类来源各自的节奏。"""

    qqq: PaceRules
    onchain: PaceRules
    calendar: PaceRules


class BoosterTexts(RuleModel):
    """`E_btc_qqq` 的读数文案；`{value}` 是百分点的绝对值，`{days}` 是窗口天数。"""

    level_band_pp: Annotated[float, Field(ge=0)] = Field(
        description="差距小于它（百分点）说成「基本同步」；只影响措辞，不影响数值"
    )
    ahead: Text
    behind: Text
    level: Text
    unavailable: dict[str, Text] = Field(description="因子的原因代码 → 说明；必须有 default")

    @model_validator(mode="after")
    def _placeholders(self) -> Self:
        for name in ("ahead", "behind", "level"):
            if "{value}" not in getattr(self, name):
                raise ValueError(f"{name} 必须含 {{value}} 占位符")
        if _DEFAULT_REASON not in self.unavailable:
            raise ValueError(f"unavailable 必须有 {_DEFAULT_REASON}")
        return self

    def why(self, reason: str | None) -> str:
        """某个原因代码的说明。"""
        return self.unavailable.get(reason or _DEFAULT_REASON, self.unavailable[_DEFAULT_REASON])


class MacroWiringRules(RuleModel):
    """宏观接线的全部规则。"""

    rule_version: Text
    paces: SourcePaces
    qqq_settle_s: PosInt = Field(description="整点后多久去取刚收盘的 1h 条")
    onchain_history_days: PosInt = Field(
        description="进程第一次拉链上数据取多少天（要盖住分位与因子基线的窗口）"
    )
    calendar_refresh_s: PosInt = Field(description="没有新一轮 macro 块时，多久重算一次日历")
    next_high_refresh_h: Pos = Field(
        description="下一事件没变时隔多久重写一次 cal.next_high_ms；要明显短于因子的 max_age_h"
    )
    disabled_reason: Text
    pending_reason: Text
    build_failed_reason: Text
    internal_reason: Text
    booster: BoosterTexts


def load_wiring_rules(rules_dir: Path | None = None) -> MacroWiringRules:
    """读接线规则；`rules_dir` 为 None 时用包内文件。

    Raises:
        quant.rules.RulesError: 读不到或内容有误。
    """
    if rules_dir is not None:
        data = read_rules(WIRING_FILE, rules_dir / WIRING_FILE)
    else:
        packaged = resources.files(__package__).joinpath(_RULES_SUBDIR, WIRING_FILE)
        with resources.as_file(packaged) as path:
            data = read_rules(WIRING_FILE, path)
    rules = validate_model(MacroWiringRules, data, name=WIRING_FILE)
    _log.info("macro_wiring_rules_loaded", rule_version=rules.rule_version,
              external=rules_dir is not None)  # fmt: skip
    return rules
