"""哨兵规则文件的解析与语义校验：配置写错时启动即报错，不留到规则求值时才发现。

各服务自己读文件（包内默认或外部覆盖）、自己给出「规则标识 → 必需阈值键」的清单，
再调用 `parse_engine_cfg`；服务特有的约束用 `extra_checks` 追加。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Final

from pydantic import ValidationError

from common.logging import get_logger
from contract import SENTINEL_CATS
from sentinelkit.config import CHANNEL_NAMES, EngineCfg, RuleCfg

__all__ = ["RuleFileError", "engine_cfg_problems", "parse_engine_cfg"]

_log = get_logger(__name__)
_MAX_ERRORS_SHOWN: Final = 5
_DAY_S: Final = 86_400


class RuleFileError(Exception):
    """哨兵规则文件不是合法 JSON、不符合模型、或不满足语义约束。"""


def _param_problems(rule_id: str, rule_cfg: RuleCfg, needed: frozenset[str]) -> list[str]:
    """阈值键必须恰好是登记的那几个：多出来的键没有规则会读，多半是写错了名字。"""
    given = set(rule_cfg.params)
    problems: list[str] = []
    if lacking := sorted(needed - given):
        problems.append(f"rules.{rule_id}.params 缺少 {lacking}")
    if unknown := sorted(given - needed):
        problems.append(f"rules.{rule_id}.params 有不认识的键 {unknown}")
    return problems


def _rule_problems(cfg: EngineCfg, required: Mapping[str, frozenset[str]]) -> list[str]:
    problems: list[str] = []
    if set(cfg.rules) != set(required):
        missing = sorted(set(required) - set(cfg.rules))
        extra = sorted(set(cfg.rules) - set(required))
        problems.append(f"rules 必须恰好覆盖已登记的规则: 缺 {missing}，多 {extra}")
    retention_s = cfg.engine.retention_days * _DAY_S
    for rule_id, needed in required.items():
        rule_cfg = cfg.rules.get(rule_id)
        if rule_cfg is None:
            continue
        problems.extend(_param_problems(rule_id, rule_cfg, needed))
        if rule_cfg.dedup_s > retention_s:
            problems.append(
                f"rules.{rule_id}.dedup_s 不能长于 engine.retention_days（依据会先被删）"
            )
    return problems


def engine_cfg_problems(cfg: EngineCfg, required: Mapping[str, frozenset[str]]) -> list[str]:
    """规则文件的语义问题（纯函数），没有问题为空列表。

    Args:
        required: 规则标识 → 必需的阈值键，规则文件必须恰好覆盖它
            （有注册表时取 `Registry.required_params`）。
    """
    problems = _rule_problems(cfg, required)
    if set(cfg.categories) != set(SENTINEL_CATS):
        problems.append(f"categories 的键必须是 {list(SENTINEL_CATS)}")
    if set(cfg.notify.channels) != set(CHANNEL_NAMES):
        problems.append(f"notify.channels 的键必须是 {list(CHANNEL_NAMES)}")
    if cfg.notify.backoff_base_s > cfg.notify.backoff_max_s:
        problems.append("notify.backoff_base_s 不能大于 backoff_max_s")
    if cfg.engine.max_per_round > cfg.engine.max_per_hour:
        problems.append("engine.max_per_round 不能大于 max_per_hour")
    if cfg.engine.counts_window_h > cfg.engine.recent_window_h:
        problems.append("engine.counts_window_h 不能大于 recent_window_h")
    return problems


def _model_errors(exc: ValidationError) -> list[str]:
    return [
        f"{'.'.join(str(part) for part in e['loc'])}: {e['msg']}"
        for e in exc.errors(include_input=False, include_url=False, include_context=False)
    ]


def parse_engine_cfg(
    raw: str | bytes,
    required: Mapping[str, frozenset[str]],
    *,
    extra_checks: Callable[[EngineCfg], list[str]] | None = None,
) -> EngineCfg:
    """解析并校验一份哨兵规则 JSON。

    Args:
        required: 见 `engine_cfg_problems`。
        extra_checks: 服务特有的语义约束，返回问题列表；只在通用约束都满足后才调用
            （这样它可以放心取用每条规则的每个阈值）。

    Raises:
        RuleFileError: JSON 非法、字段不符合模型、或语义约束不满足。
    """
    try:
        cfg = EngineCfg.model_validate_json(raw)
    except ValidationError as exc:
        errors = _model_errors(exc)
        shown = errors[:_MAX_ERRORS_SHOWN]
        _log.error("sentinel_rules_invalid", error_count=len(errors), errors=shown)
        raise RuleFileError(
            f"哨兵规则文件不符合模型（共 {len(errors)} 处）: {'; '.join(shown)}"
        ) from exc
    problems = engine_cfg_problems(cfg, required)
    if not problems and extra_checks is not None:
        problems = extra_checks(cfg)
    if problems:
        _log.error("sentinel_rules_inconsistent", rule_version=cfg.rule_version, problems=problems)
        raise RuleFileError(f"哨兵规则文件语义有误: {'; '.join(problems)}")
    return cfg
