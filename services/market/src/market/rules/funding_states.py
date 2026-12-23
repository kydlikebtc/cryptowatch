"""资金费率状态规则表（自定基线，规格 3.2）：`funding_states_v1.json` 的加载、校验与判定。

状态 = 费率水位 × 4h OI 变化方向 × 4h 价格方向。规则文件分两部分给出：

- `levels`：水位，按下限降序排列、最低一档下限为 null —— 任何费率恰好命中一档；
- `motions`：OI 方向 × 价格方向的全部 9 种组合 —— 任何一对变化恰好命中一种。

两者相乘得到互斥且完备的状态表（默认 4 × 9 = 36 个）：
`state_code = "{level.code}_{motion.code}"`，`state_label = "{level.label}·{motion.label}"`，
`tone = level.tone or motion.tone`（水位自带色调时覆盖方向组合的色调）。

`market/rules/v1.json` 的 `funding` 段与本文件内容必须一致（有测试核对）；计算器
`market.calc.funding.funding_rows` 只认 `FundingRules`，两处任取其一传入结果相同。
换规则 = 换文件并改 `rule_version`。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import resources
from itertools import pairwise
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from common.logging import get_logger
from contract import Tone
from market.rules import RulesError
from market.rules.model import Direction, FundingLevel, FundingMotion, FundingRules

__all__ = [
    "DEFAULT_FUNDING_STATES_FILE",
    "FundingState",
    "FundingStateTable",
    "classify_direction",
    "classify_level",
    "expand_states",
    "funding_problems",
    "load_funding_states",
    "parse_funding_states",
    "resolve_state",
]

_log = get_logger(__name__)

DEFAULT_FUNDING_STATES_FILE: Final = "funding_states_v1.json"
_VERSION_KEY: Final = "rule_version"
_DIRECTIONS: Final[tuple[Direction, ...]] = ("up", "down", "flat")
_MAX_ERRORS_SHOWN: Final = 5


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


@dataclass(frozen=True, slots=True)
class FundingStateTable:
    """一份已校验的费率状态规则表。

    Attributes:
        rule_version: 规则版本号。
        rules: 可直接传给 `funding_rows` 的规则。
        states: 展开后的全部状态（水位顺序 × 方向组合顺序）。
    """

    rule_version: str
    rules: FundingRules
    states: tuple[FundingState, ...]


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


def _split_version(raw: str | bytes) -> tuple[str, dict[str, object]]:
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise RulesError(f"费率状态规则表不是合法 JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise RulesError("费率状态规则表必须是一个 JSON 对象")
    version = data.get(_VERSION_KEY)
    if not isinstance(version, str) or not version:
        raise RulesError(f"费率状态规则表缺少非空的 {_VERSION_KEY}")
    return version, {key: value for key, value in data.items() if key != _VERSION_KEY}


def parse_funding_states(raw: str | bytes) -> FundingStateTable:
    """解析并校验费率状态规则表。

    Raises:
        RulesError: JSON 非法、缺版本号、字段不符合模型、或状态表不互斥 / 不完备。
    """
    version, body = _split_version(raw)
    try:
        rules = FundingRules.model_validate(body)
    except ValidationError as exc:
        errors = [
            f"{'.'.join(str(part) for part in e['loc'])}: {e['msg']}"
            for e in exc.errors(include_input=False, include_url=False, include_context=False)
        ]
        _log.error("funding_states_invalid", rule_version=version, error_count=len(errors),
                   errors=errors[:_MAX_ERRORS_SHOWN])  # fmt: skip
        shown = "; ".join(errors[:_MAX_ERRORS_SHOWN])
        raise RulesError(f"费率状态规则表不符合模型（共 {len(errors)} 处）: {shown}") from exc
    problems = funding_problems(rules)
    if problems:
        _log.error("funding_states_inconsistent", rule_version=version, problems=problems)
        raise RulesError(f"费率状态规则表语义有误: {'; '.join(problems)}")
    return FundingStateTable(rule_version=version, rules=rules, states=expand_states(rules))


def load_funding_states(path: Path | None = None) -> FundingStateTable:
    """读取费率状态规则表；`path` 为 None 时用包内默认的 `funding_states_v1.json`。

    Raises:
        RulesError: 文件读不到或内容有误。
    """
    shown = str(path or DEFAULT_FUNDING_STATES_FILE)
    try:
        if path is None:
            raw = resources.files(__package__).joinpath(DEFAULT_FUNDING_STATES_FILE).read_bytes()
        else:
            raw = path.read_bytes()
    except OSError as exc:
        _log.error("funding_states_unreadable", path=shown, error=str(exc))
        raise RulesError(f"读不到费率状态规则表 {shown}: {exc}") from exc
    table = parse_funding_states(raw)
    _log.info("funding_states_loaded", rule_version=table.rule_version, path=shown,
              states=len(table.states))  # fmt: skip
    return table
