"""宏观哨兵规则文件 `macro_sentinels_v1.json` 的加载与校验（文件名不随规则版本变）。

它有自己的规则版本：改它不会让其余哨兵规则的事后统计从头积累，反过来也一样。文件里只有规则本身与
这一组自己的限额；事件表的保留期、事件流块、类别名、推送重试与渠道过滤都只有一份，沿用
`sentinels_v1.json`——两组事件进同一张表、同一个块、走同样的推送渠道。
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Final

from pydantic import Field, ValidationError

from common.logging import get_logger
from market.rules import RulesError
from market.sentinel.macro_registry import macro_registry
from market.sentinel.types import EngineCfg, RuleCfg
from sentinelkit.rulefile import engine_cfg_problems
from sentinelkit.rulemodel import PosInt, RuleModel

__all__ = [
    "DEFAULT_MACRO_SENTINEL_RULES_FILE",
    "MAX_LATE_MIN",
    "combined_cfg",
    "load_macro_sentinel_rules",
    "parse_macro_sentinel_rules",
]

_log = get_logger(__name__)

DEFAULT_MACRO_SENTINEL_RULES_FILE: Final = "macro_sentinels_v1.json"
MAX_LATE_MIN: Final = 1440
"""`max_late_min` 的上限：运行时只记住公布未满一天的事件（见 `market.p4.macro_watch`）。"""
_MAX_ERRORS_SHOWN: Final = 5
_S_PER_MIN: Final = 60
_S_PER_DAY: Final = 86_400
_H_PER_DAY: Final = 24
_PCT_MAX: Final = 100


class _Limits(RuleModel):
    """这一组自己的总量上限；与 `sentinels_v1.json` 那一组互不占用名额。"""

    max_per_round: PosInt
    max_per_hour: PosInt


class _MacroRuleFile(RuleModel):
    rule_version: str = Field(min_length=1)
    engine: _Limits
    rules: dict[str, RuleCfg]


def _upcoming_problems(rule: RuleCfg) -> list[str]:
    lead_min = rule.param("lead_min")
    if lead_min <= 0:
        return ["macro_upcoming.lead_min 必须大于 0"]
    if rule.dedup_s < lead_min * _S_PER_MIN:
        return ["macro_upcoming.dedup_s 不能短于 lead_min，否则一次公布会提醒多次"]
    return []


def _reaction_problems(rule: RuleCfg) -> list[str]:
    settle, late = rule.param("settle_min"), rule.param("max_late_min")
    problems: list[str] = []
    if settle < 1 or not float(settle).is_integer():
        problems.append("macro_reaction.settle_min 必须是正整数（按 1 分钟条算）")
    if not settle < late <= MAX_LATE_MIN:
        problems.append(f"macro_reaction 须满足 settle_min < max_late_min ≤ {MAX_LATE_MIN}")
    # 可报的那段时间两头都含，所以要严格更长：恰好相等时首尾两轮会各报一条
    if rule.dedup_s <= (late - settle) * _S_PER_MIN:
        problems.append("macro_reaction.dedup_s 必须长于可报的那段时间，否则一次公布会总结多次")
    if not 1 <= rule.param("min_base_days") <= rule.param("base_days"):
        problems.append("macro_reaction 须满足 1 ≤ min_base_days ≤ base_days")
    return problems


def _whole_days(value: float) -> bool:
    return value >= 1 and float(value).is_integer()


def _loss_problems(rule: RuleCfg) -> list[str]:
    base, least = rule.param("base_days"), rule.param("min_base_days")
    problems: list[str] = []
    if not (_whole_days(base) and _whole_days(least) and least <= base):
        problems.append("onchain_loss 须满足 1 ≤ min_base_days ≤ base_days，且都是整数天")
    if not 0 < rule.param("pctile") <= _PCT_MAX:
        problems.append("onchain_loss.pctile 必须在 (0, 100] 内")
    if rule.param("min_usd") <= 0:
        problems.append("onchain_loss.min_usd 必须大于 0")
    if (max_age := rule.param("max_age_days")) <= 0:
        problems.append("onchain_loss.max_age_days 必须大于 0")
    # 可报的那段时间两头都含，所以要严格更长
    if rule.dedup_s <= max_age * _S_PER_DAY:
        problems.append("onchain_loss.dedup_s 必须长于 max_age_days，否则一个数据日会报多次")
    return problems


def _shift_problems(rule: RuleCfg) -> list[str]:
    change_days = rule.param("change_days")
    problems: list[str] = []
    if not _whole_days(change_days):
        problems.append("stablecoin_shift.change_days 必须是正整数")
    if rule.param("abs_pct") <= 0:
        problems.append("stablecoin_shift.abs_pct 必须大于 0")
    if not 0 <= rule.param("publish_delay_h") < rule.param("max_age_days") * _H_PER_DAY:
        problems.append("stablecoin_shift 须满足 0 ≤ publish_delay_h < max_age_days 折成的小时数")
    if rule.dedup_s < change_days * _S_PER_DAY:
        problems.append("stablecoin_shift.dedup_s 不能短于 change_days，否则同一段变化会报多次")
    return problems


def _problems(cfg: EngineCfg, main: EngineCfg) -> list[str]:
    problems = engine_cfg_problems(cfg, macro_registry().required_params)
    if cfg.rule_version == main.rule_version:
        problems.append("rule_version 不能与 sentinels 规则文件相同（事后表现按版本区分两组规则）")
    if problems:  # 规则或阈值键不齐时，下面的取值会直接抛 KeyError
        return problems
    return [
        *_upcoming_problems(cfg.rule("macro_upcoming")),
        *_reaction_problems(cfg.rule("macro_reaction")),
        *_loss_problems(cfg.rule("onchain_loss")),
        *_shift_problems(cfg.rule("stablecoin_shift")),
    ]


def parse_macro_sentinel_rules(raw: str | bytes, main: EngineCfg) -> EngineCfg:
    """解析并校验宏观哨兵规则 JSON，补上与主规则文件共用的那些设置。

    Args:
        main: `sentinels_v1.json` 的内容（保留期、块、类别、推送设置取它的）。

    Raises:
        RulesError: JSON 非法、字段不符合模型、或语义约束不满足。
    """
    try:
        found = _MacroRuleFile.model_validate_json(raw)
    except ValidationError as exc:
        errors = [
            f"{'.'.join(str(part) for part in e['loc'])}: {e['msg']}"
            for e in exc.errors(include_input=False, include_url=False, include_context=False)
        ]
        shown = errors[:_MAX_ERRORS_SHOWN]
        _log.error("macro_sentinel_rules_invalid", error_count=len(errors), errors=shown)
        raise RulesError(
            f"宏观哨兵规则文件不符合模型（共 {len(errors)} 处）: {'; '.join(shown)}"
        ) from exc
    limits = {
        "max_per_round": found.engine.max_per_round,
        "max_per_hour": found.engine.max_per_hour,
    }
    cfg = main.model_copy(
        update={
            "rule_version": found.rule_version,
            "engine": main.engine.model_copy(update=limits),
            "rules": found.rules,
        }
    )
    problems = _problems(cfg, main)
    if problems:
        _log.error("macro_sentinel_rules_inconsistent", problems=problems)
        raise RulesError(f"宏观哨兵规则文件语义有误: {'; '.join(problems)}")
    return cfg


def load_macro_sentinel_rules(main: EngineCfg, path: Path | None = None) -> EngineCfg:
    """读取宏观哨兵规则；`path` 为 None 时用包内的 `macro_sentinels_v1.json`。

    Raises:
        RulesError: 文件读不到或内容有误。
    """
    where = str(path or DEFAULT_MACRO_SENTINEL_RULES_FILE)
    try:
        if path is None:
            package = resources.files("market.rules")
            raw = package.joinpath(DEFAULT_MACRO_SENTINEL_RULES_FILE).read_bytes()
        else:
            raw = path.read_bytes()
    except OSError as exc:
        _log.error("macro_sentinel_rules_unreadable", path=where, error=str(exc))
        raise RulesError(f"读不到规则文件 {where}: {exc}") from exc
    cfg = parse_macro_sentinel_rules(raw, main)
    enabled = sorted(rule_id for rule_id, rule in cfg.rules.items() if rule.enabled)
    _log.info(
        "macro_sentinel_rules_loaded", path=where, rule_version=cfg.rule_version, enabled=enabled
    )
    return cfg


def combined_cfg(main: EngineCfg, macro: EngineCfg | None) -> EngineCfg:
    """两组规则合在一起的配置：推送按规则标识查 `notify` 开关时用；其余设置本来就取自主规则文件。"""
    if macro is None:
        return main
    return main.model_copy(update={"rules": {**main.rules, **macro.rules}})
