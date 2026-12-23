"""规则 `profiles_v1.json`：地址画像、标签、动向事件（规格 5.6）。

**自定基线 · 实验规则 · 门槛待用户确认**：前端必须标出「实验规则」与规则版本。
"""

from __future__ import annotations

from pathlib import Path
from typing import Final, Literal, Self

from pydantic import Field, model_validator

from chain.rules._base import (
    NonNegInt,
    Pct,
    Pos,
    PosInt,
    RuleDoc,
    RuleModel,
    load_rule_doc,
    parse_rule_doc,
)
from contract import MAX_RECENT_MOVES

__all__ = [
    "PROFILES_FILE",
    "MarketMakerRules",
    "MoveRules",
    "ProfileRules",
    "SelectRules",
    "SmartRules",
    "WeakRules",
    "WhaleRules",
    "load_profiles",
    "parse_profiles",
]

PROFILES_FILE: Final = "profiles_v1.json"


class MarketMakerRules(RuleModel):
    """`mm` 做市类：两个条件满足其一。"""

    min_fills: PosInt = Field(description="成交条数达到它")
    min_maker_pct: Pct = Field(description="挂单占比达到它，且回合数达到 min_rounds")
    min_rounds: PosInt


class SmartRules(RuleModel):
    """`smart` 常盈利：全部满足。"""

    min_rounds: PosInt
    min_win_rate_pct: Pct
    min_net_pnl_usd: Pos
    max_liq_n: NonNegInt


class WeakRules(RuleModel):
    """`weak` 常亏损：前三项全部满足，或被强平次数达到 `min_liq_n`。"""

    min_rounds: PosInt
    max_win_rate_pct: Pct
    max_net_pnl_usd: float = Field(lt=0, description="净盈亏不高于它（负数）")
    min_liq_n: PosInt


class WhaleRules(RuleModel):
    """鲸标记。"""

    min_usd: Pos = Field(description="配置标的的名义额达到它")


class MoveRules(RuleModel):
    """动向事件。"""

    min_usd: Pos = Field(description="变动名义额不小于它才出事件")
    merge_window_s: Pos = Field(description="同地址同方向的多笔成交并成一个事件的窗口")
    mismatch_pct: Pct = Field(description="预测仓位与实际相差超过它时记日志（一律以实际为准）")
    recent_max: PosInt = Field(le=MAX_RECENT_MOVES, description="事件里带几条之前的动作")


class SelectRules(RuleModel):
    """哪些地址做画像。"""

    leaderboard_top_n: PosInt = Field(description="排行榜近月盈利最多的多少个")
    leaderboard_bottom_n: PosInt = Field(description="近月亏损最多的多少个")
    max_addresses: PosInt
    refresh_h: Pos = Field(description="每个地址多久增量更新一次")


class ProfileRules(RuleDoc):
    """`profiles_v1.json`。"""

    stage: Literal["experimental"] = Field(description="恒为实验规则，前端据此标注")
    window_days: PosInt = Field(description="判标签的窗口")
    short_window_days: PosInt = Field(description="动向卡展示的短窗口")
    mm: MarketMakerRules
    smart: SmartRules
    weak: WeakRules
    whale: WhaleRules
    moves: MoveRules
    select: SelectRules

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.short_window_days >= self.window_days:
            raise ValueError("short_window_days 必须小于 window_days")
        if self.weak.max_win_rate_pct >= self.smart.min_win_rate_pct:
            raise ValueError("weak 与 smart 的胜率区间不能重叠")
        return self


def parse_profiles(raw: str | bytes) -> ProfileRules:
    """解析并校验；失败抛 `RuleFileError`。"""
    return parse_rule_doc(raw, ProfileRules, PROFILES_FILE)


def load_profiles(path: Path | None = None) -> ProfileRules:
    """读取；`path` 为 None 用包内默认。失败抛 `RuleFileError`。"""
    return load_rule_doc(ProfileRules, PROFILES_FILE, path)
