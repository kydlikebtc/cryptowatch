"""规则 `chain_ladder_v1.json`：链上梯度条目的类别、优先级与强度阈值（规格 9.5，自定基线）。

`bucket_usd`、`view_pct`、`strength_high_min` 与 market 的梯度规则取值相同（抄过来，不 import）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final, Literal, Self

from pydantic import Field, model_validator

from chain.rules._base import Pos, PosInt, RuleDoc, RuleModel, load_rule_doc, parse_rule_doc
from contract import LIQ_PROFILES, BandStrength, BatchConfidence, HlTag, LiqProfileId

__all__ = [
    "CHAIN_LADDER_CATS",
    "CHAIN_LADDER_FILE",
    "ChainLadderCat",
    "ChainLadderRules",
    "LadderCatRules",
    "LadderPriorityRules",
    "SmartPriorityRules",
    "load_chain_ladder",
    "parse_chain_ladder",
]

CHAIN_LADDER_FILE: Final = "chain_ladder_v1.json"

ChainLadderCat = Literal[
    "hl_liq", "hl_cost", "liq_est", "hl_liq_past", "hl_smart", "liq_est_swept", "cex_batch",
]  # fmt: skip
CHAIN_LADDER_CATS: Final[tuple[ChainLadderCat, ...]] = (
    "hl_liq", "hl_cost", "liq_est", "hl_liq_past", "hl_smart", "liq_est_swept", "cex_batch",
)  # fmt: skip

Priority = Annotated[int, Field(ge=0, le=100)]


class LadderCatRules(RuleModel):
    """一个类别。"""

    id: ChainLadderCat
    name: str = Field(min_length=1)
    side: Literal["upcoming", "past"]


class SmartPriorityRules(RuleModel):
    """`hl_smart` 的优先级：按标签取，鲸再加分。"""

    by_tag: dict[HlTag, Priority]
    untagged: Priority = Field(description="画像未完成（此时必为鲸）")
    whale_bonus: Priority


class LadderPriorityRules(RuleModel):
    """各类别的优先级；条目数由数组长度决定。"""

    hl_liq: tuple[Priority, ...] = Field(min_length=1, description="每侧按名义额从大到小")
    hl_cost: tuple[Priority, ...] = Field(min_length=1, description="同上")
    liq_est: dict[LiqProfileId, dict[BandStrength, Priority]]
    liq_est_resonance_bonus: Priority
    hl_liq_past: Priority
    hl_smart: SmartPriorityRules
    liq_est_swept: Priority
    cex_batch: dict[BatchConfidence, Priority]

    @model_validator(mode="after")
    def _complete(self) -> Self:
        for name in ("hl_liq", "hl_cost"):
            values = getattr(self, name)
            if list(values) != sorted(values, reverse=True):
                raise ValueError(f"{name} 的优先级必须从高到低")
        if set(self.liq_est) != set(LIQ_PROFILES) or any(
            set(by_strength) != {"high", "med"} for by_strength in self.liq_est.values()
        ):
            raise ValueError("liq_est 必须给出 short / major × high / med 四个优先级")
        if set(self.cex_batch) != {"high", "mid", "low"}:
            raise ValueError("cex_batch 必须给出 high / mid / low 三个优先级")
        if set(self.hl_smart.by_tag) != {"smart", "weak", "mm", "neutral"}:
            raise ValueError("hl_smart.by_tag 必须给出四个标签的优先级")
        return self


class ChainLadderRules(RuleDoc):
    """`chain_ladder_v1.json`。"""

    bucket_usd: Pos
    view_pct: Pos
    strength_high_min: Priority = Field(description="优先级不小于它为 high，否则 med")
    past_window_h: PosInt = Field(description="已发生条目的回看窗口")
    categories: tuple[LadderCatRules, ...]
    priority: LadderPriorityRules

    @model_validator(mode="after")
    def _categories(self) -> Self:
        if tuple(cat.id for cat in self.categories) != CHAIN_LADDER_CATS:
            raise ValueError(f"categories 必须依次为 {list(CHAIN_LADDER_CATS)}")
        return self


def parse_chain_ladder(raw: str | bytes) -> ChainLadderRules:
    """解析并校验；失败抛 `RuleFileError`。"""
    return parse_rule_doc(raw, ChainLadderRules, CHAIN_LADDER_FILE)


def load_chain_ladder(path: Path | None = None) -> ChainLadderRules:
    """读取；`path` 为 None 用包内默认。失败抛 `RuleFileError`。"""
    return load_rule_doc(ChainLadderRules, CHAIN_LADDER_FILE, path)
