"""资金费率状态的判定与语义校验（自定基线，规格 3.2）。规则在 `v1.json` 的 `funding` 段。

状态 = 费率水位 × 4h OI 变化方向 × 4h 价格方向。规则分两部分给出：

- `levels`：水位，按下限降序排列、最低一档下限为 null —— 任何费率恰好命中一档；
- `motions`：OI 方向 × 价格方向的全部 9 种组合 —— 任何一对变化恰好命中一种。

两者相乘得到互斥且完备的状态表（默认 4 × 9 = 36 个）：
`state_code = "{level.code}_{motion.code}"`，`state_label = "{level.label}·{motion.label}"`，
`tone = level.tone or motion.tone`（水位自带色调时覆盖方向组合的色调）。

互斥、完备、代码唯一由 `funding_problems` 检查，`market.rules.parse_rules` 加载规则文件时执行。
换规则 = 换 `v1.json`（或 `MARKET_RULES_PATH` 指向的文件）并改它的 `rule_version`。
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from typing import Final

from contract import Tone
from market.rules.model import Direction, FundingLevel, FundingMotion, FundingRules

__all__ = [
    "FundingState",
    "classify_direction",
    "classify_level",
    "expand_states",
    "funding_problems",
    "resolve_state",
]

_DIRECTIONS: Final[tuple[Direction, ...]] = ("up", "down", "flat")


@dataclass(frozen=True, slots=True)
class FundingState:
    """状态表的一行。

    Attributes:
        level: 水位代码（`FundingLevel.code`）。
        oi / px: 4h OI 变化方向、4h 价格方向。
        code / label / tone: 写进 `FundingRow.state_code / state_label / tone` 的值。
    """

    level: str
    oi: Direction
    px: Direction
    code: str
    label: str
    tone: Tone


def classify_level(rate_8h_pct: float, rules: FundingRules) -> FundingLevel:
    """第一个满足 `rate_8h_pct ≥ min_rate_8h_pct` 的水位（下限为 null 的末档兜底）。

    Raises:
        ValueError: 没有任何水位命中（规则没经过校验、缺兜底档）。
    """
    for level in rules.levels:
        if level.min_rate_8h_pct is None or rate_8h_pct >= level.min_rate_8h_pct:
            return level
    raise ValueError(f"费率 {rate_8h_pct} 没有命中任何水位：规则缺少下限为 null 的兜底档")


def classify_direction(change_pct: float, flat_pct: float) -> Direction:
    """`|change_pct| < flat_pct`（或恰为 0）记 flat，否则按符号记 up / down。"""
    if change_pct == 0 or abs(change_pct) < flat_pct:
        return "flat"
    return "up" if change_pct > 0 else "down"


def _compose(level: FundingLevel, motion: FundingMotion) -> FundingState:
    return FundingState(
        level=level.code,
        oi=motion.oi,
        px=motion.px,
        code=f"{level.code}_{motion.code}",
        label=f"{level.label}·{motion.label}",
        tone=level.tone or motion.tone,
    )


def _state(level: FundingLevel, oi: Direction, px: Direction, rules: FundingRules) -> FundingState:
    for motion in rules.motions:
        if (motion.oi, motion.px) == (oi, px):
            return _compose(level, motion)
    raise ValueError(f"规则缺少方向组合 oi={oi}, px={px}")


def resolve_state(
    rules: FundingRules, rate_8h_pct: float, oi_d4_pct: float, px_d4_pct: float
) -> FundingState:
    """由三个数值判定唯一的状态。

    Raises:
        ValueError: 规则不完备（缺兜底水位或缺方向组合）。
    """
    level = classify_level(rate_8h_pct, rules)
    oi = classify_direction(oi_d4_pct, rules.oi_flat_pct)
    px = classify_direction(px_d4_pct, rules.px_flat_pct)
    return _state(level, oi, px, rules)


def expand_states(rules: FundingRules) -> tuple[FundingState, ...]:
    """展开全部「水位 × OI 方向 × 价格方向」状态，顺序为水位顺序 × 方向组合顺序。"""
    return tuple(_compose(level, motion) for level in rules.levels for motion in rules.motions)


def _level_problems(rules: FundingRules) -> list[str]:
    floors = [level.min_rate_8h_pct for level in rules.levels]
    if not floors or floors[-1] is not None or any(f is None for f in floors[:-1]):
        return ["levels 只有最后一档的 min_rate_8h_pct 可以（且必须）为 null"]
    bounded = [f for f in floors[:-1] if f is not None]
    if any(later >= earlier for earlier, later in pairwise(bounded)):
        return ["levels 必须按 min_rate_8h_pct 严格降序"]
    return []


def funding_problems(rules: FundingRules) -> list[str]:
    """语义校验：水位互斥完备、9 种方向组合恰好各一、代码不重复。没问题返回空列表。"""
    problems = _level_problems(rules)
    combos = [(m.oi, m.px) for m in rules.motions]
    expected = {(oi, px) for oi in _DIRECTIONS for px in _DIRECTIONS}
    if set(combos) != expected or len(combos) != len(expected):
        problems.append("motions 必须恰好覆盖 oi × px 的 9 种组合")
    level_codes = [level.code for level in rules.levels]
    if len(set(level_codes)) != len(level_codes):
        problems.append("levels 的 code 重复")
    motion_codes = [m.code for m in rules.motions]
    if len(set(motion_codes)) != len(motion_codes):
        problems.append("motions 的 code 重复")
    state_codes = [f"{lc}_{mc}" for lc in level_codes for mc in motion_codes]
    if not problems and len(set(state_codes)) != len(state_codes):
        problems.append("拼出的 state_code 重复（水位代码与方向代码的组合有歧义）")
    return problems
