"""评分规则的加载与校验。

规则文件就是 `contract.SqueezeRules` 的 JSON；除模型自身的类型校验外，这里再做语义校验
（分档顺序、阶段与标签是否齐全、回填窗口是否被契约支持），配置写错时启动即报错。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from importlib import resources
from itertools import pairwise
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from common.logging import get_logger
from contract import ScoreTier, SqueezeRules

__all__ = ["DEFAULT_RULES_FILE", "SUPPORTED_WINDOWS_H", "RulesError", "load_rules", "parse_rules"]

_log = get_logger(__name__)

DEFAULT_RULES_FILE: Final = "v0_3.json"
"""内置的现行规则。各版的评分、阶段、文案都相同，分数可以直接比：

- v0.2 起信号只在「进入阶段」时记；
- v0.3 起两所价格差得太多就不配对（`dual.max_price_diff_pct`）。

旧文件保留在包里，要回到旧行为时用 `SQUEEZE_RULES_PATH` 指过去。"""
SUPPORTED_WINDOWS_H: Final = (4, 24, 48, 72)
"""契约 `SignalOutcomes` 固定的四个窗口；规则里的 windows_h 只能从中取。"""
_STAGE_CODES: Final = frozenset({"PUMPING", "IGNITE", "STEALTH", "WASHOUT", "WATCH"})
_DUAL_PRIOS: Final = frozenset({1, 2, 3, 4})


class RulesError(Exception):
    """规则文件读不到、不是合法 JSON、或不符合规则模型 / 语义约束。"""


def _strictly(order: Callable[[float, float], bool], tiers: Sequence[ScoreTier]) -> bool:
    values = [t.threshold for t in tiers]
    return all(order(a, b) for a, b in pairwise(values))


def _tier_problems(rules: SqueezeRules) -> list[str]:
    """分档必须「从严到宽」：_gte 阈值递减，_lt / _lte 阈值递增，否则先命中的不是最高档。"""
    f = rules.factors
    descending = {"f3.doi_gte": f.f3.doi_gte, "f5.ls_div_gte": f.f5.ls_div_gte}
    descending["f6.max_3d_gte"] = f.f6.max_3d_gte
    ascending = {"f2.ratio_lt": f.f2.ratio_lt, "f4.funding_lte": f.f4.funding_lte}
    problems = [
        f"{name} 的阈值必须严格递减"
        for name, tiers in descending.items()
        if not _strictly(lambda a, b: a > b, tiers)
    ]
    problems += [
        f"{name} 的阈值必须严格递增"
        for name, tiers in ascending.items()
        if not _strictly(lambda a, b: a < b, tiers)
    ]
    return problems


def _semantic_problems(rules: SqueezeRules) -> list[str]:
    problems = _tier_problems(rules)
    f1, f6, t = rules.factors.f1, rules.factors.f6, rules.stage_thresholds
    intervals = [s.interval_h for s in f1.interval_scores]
    if len(set(intervals)) != len(intervals):
        problems.append("f1.interval_scores 的 interval_h 不能重复")
    if f6.dd_7d_min_pct > f6.dd_7d_max_pct:
        problems.append("f6.dd_7d_min_pct 不能大于 dd_7d_max_pct")
    if t.ignite_chg_24h_gte >= t.ignite_chg_24h_lt:
        problems.append("stage_thresholds 的 ignite 区间为空")
    if t.stealth_chg_24h_gte >= t.stealth_chg_24h_lt:
        problems.append("stage_thresholds 的 stealth 区间为空")
    if {s.code for s in rules.stages} != _STAGE_CODES:
        problems.append("stages 必须恰好包含 5 个阶段各一条")
    if {tag.prio for tag in rules.dual.tags} != _DUAL_PRIOS:
        problems.append("dual.tags 必须恰好包含优先级 1-4 各一条")
    windows = rules.signals.windows_h
    if len(set(windows)) != len(windows) or not set(windows) <= set(SUPPORTED_WINDOWS_H):
        problems.append(f"signals.windows_h 只能取 {SUPPORTED_WINDOWS_H} 且不重复")
    return problems


def parse_rules(raw: str | bytes, *, source: str) -> SqueezeRules:
    """把规则 JSON 解析并校验成 `SqueezeRules`。

    Raises:
        RulesError: JSON 非法、字段不符合模型，或违反语义约束。
    """
    try:
        rules = SqueezeRules.model_validate_json(raw)
    except ValidationError as exc:
        _log.error("rules_invalid", source=source, error_count=exc.error_count())
        raise RulesError(f"规则文件 {source} 不符合 SqueezeRules: {exc}") from exc
    problems = _semantic_problems(rules)
    if problems:
        _log.error("rules_semantic_invalid", source=source, problems=problems)
        raise RulesError(f"规则文件 {source} 语义错误: {'; '.join(problems)}")
    return rules


def load_rules(path: Path | None = None) -> SqueezeRules:
    """加载规则；`path` 为空时用包内置的 `DEFAULT_RULES_FILE`。

    Raises:
        RulesError: 文件读不到或内容非法。
    """
    source = str(path) if path is not None else f"squeeze.rules/{DEFAULT_RULES_FILE}"
    try:
        if path is not None:
            raw = path.read_text(encoding="utf-8")
        else:
            raw = resources.files(__package__).joinpath(DEFAULT_RULES_FILE).read_text("utf-8")
    except OSError as exc:
        _log.error("rules_unreadable", source=source, error=str(exc))
        raise RulesError(f"读不到规则文件 {source}: {exc}") from exc
    rules = parse_rules(raw, source=source)
    max_diff = rules.dual.max_price_diff_pct
    _log.info(
        "rules_loaded",
        source=source,
        rule_version=rules.rule_version,
        max_price_diff_pct=max_diff,
    )
    if max_diff is None:
        # 旧规则文件的行为，允许；但同名不同币、一侧脱节都会被当成同一个标的，要看得见。
        _log.warning("dual_price_check_off", source=source, rule_version=rules.rule_version)
    return rules
