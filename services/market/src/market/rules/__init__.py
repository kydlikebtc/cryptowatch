"""自定基线规则表的加载与校验。

默认读包内的 `v1.json`；`MARKET_RULES_PATH` 可指向外部文件。除模型的类型校验外，这里再做
语义校验（费率水位顺序、9 种方向组合齐全、梯度图类别齐全），配置写错时启动即报错。
"""

from __future__ import annotations

from importlib import resources
from itertools import pairwise
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from common.logging import get_logger
from market.rules.model import MarketRules

__all__ = ["DEFAULT_RULES_FILE", "MarketRules", "RulesError", "load_rules", "parse_rules"]

_log = get_logger(__name__)

DEFAULT_RULES_FILE: Final = "v1.json"
_DIRECTIONS: Final = ("up", "down", "flat")
_LADDER_CATEGORIES: Final = frozenset({"structure", "naked_poc", "options", "orderbook"})
_FLOW_KEYS: Final = frozenset(
    {"open_long", "close_long", "open_short", "close_short", "unknown", "mixed"}
)
_MAX_ERRORS_SHOWN: Final = 5


class RulesError(Exception):
    """规则文件读不到、不是合法 JSON、或不符合规则模型 / 语义约束。"""


def _funding_problems(rules: MarketRules) -> list[str]:
    problems: list[str] = []
    levels = rules.funding.levels
    floors = [level.min_rate_8h_pct for level in levels]
    if not levels or floors[-1] is not None or any(f is None for f in floors[:-1]):
        problems.append("funding.levels 只有最后一档的 min_rate_8h_pct 可以（且必须）为 null")
    else:
        bounded = [f for f in floors[:-1] if f is not None]
        if any(b >= a for a, b in pairwise(bounded)):
            problems.append("funding.levels 必须按 min_rate_8h_pct 严格降序")
    combos = [(m.oi, m.px) for m in rules.funding.motions]
    expected = {(oi, px) for oi in _DIRECTIONS for px in _DIRECTIONS}
    if set(combos) != expected or len(combos) != len(expected):
        problems.append("funding.motions 必须恰好覆盖 oi × px 的 9 种组合")
    return problems


def _other_problems(rules: MarketRules) -> list[str]:
    problems: list[str] = []
    if set(rules.ladder.categories) != _LADDER_CATEGORIES:
        problems.append(f"ladder.categories 的键必须是 {sorted(_LADDER_CATEGORIES)}")
    if set(rules.oi.verdict_labels) != _FLOW_KEYS:
        problems.append(f"oi.verdict_labels 的键必须是 {sorted(_FLOW_KEYS)}")
    if rules.spot.base_short_days >= rules.spot.base_long_days:
        problems.append("spot.base_short_days 必须小于 base_long_days")
    if rules.basis.regular.abs_val_pct > rules.basis.super_.abs_val_pct:
        problems.append("basis.regular 的阈值不能高于 basis.super")
    ids = [item.id for item in rules.macro.unavailable]
    if len(ids) != len(set(ids)):
        problems.append("macro.unavailable 的 id 重复")
    return problems


def parse_rules(raw: str | bytes) -> MarketRules:
    """解析并校验规则 JSON。

    Raises:
        RulesError: JSON 非法、字段不符合模型、或语义约束不满足。
    """
    try:
        rules = MarketRules.model_validate_json(raw)
    except ValidationError as exc:
        errors = [
            f"{'.'.join(str(part) for part in e['loc'])}: {e['msg']}"
            for e in exc.errors(include_input=False, include_url=False, include_context=False)
        ]
        _log.error("rules_invalid", error_count=len(errors), errors=errors[:_MAX_ERRORS_SHOWN])
        shown = "; ".join(errors[:_MAX_ERRORS_SHOWN])
        raise RulesError(f"规则文件不符合模型（共 {len(errors)} 处）: {shown}") from exc
    problems = _funding_problems(rules) + _other_problems(rules)
    if problems:
        _log.error("rules_inconsistent", rule_version=rules.rule_version, problems=problems)
        raise RulesError(f"规则文件语义有误: {'; '.join(problems)}")
    return rules


def load_rules(path: Path | None = None) -> MarketRules:
    """读取规则文件；`path` 为 None 时用包内默认的 `v1.json`。

    Raises:
        RulesError: 文件读不到或内容有误。
    """
    try:
        if path is None:
            raw = resources.files(__package__).joinpath(DEFAULT_RULES_FILE).read_bytes()
        else:
            raw = path.read_bytes()
    except OSError as exc:
        _log.error("rules_unreadable", path=str(path or DEFAULT_RULES_FILE), error=str(exc))
        raise RulesError(f"读不到规则文件 {path or DEFAULT_RULES_FILE}: {exc}") from exc
    rules = parse_rules(raw)
    _log.info("rules_loaded", rule_version=rules.rule_version, path=str(path or DEFAULT_RULES_FILE))
    return rules
