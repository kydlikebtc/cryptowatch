"""哨兵事后表现的规则：与行情侧共用 `quant` 包里的同一份，两张成绩单的口径才对得上。

`CHAIN_RULES_DIR` 里有同名文件时用它的；没有就用包内默认。要改口径时两边的目录都要放。
"""

from __future__ import annotations

from pathlib import Path

from chain.errors import RuleFileError
from common.logging import get_logger
from contract import MAX_STATS_ROWS, SAMPLE_MIN_N, SAMPLE_OK_N
from quant.outcomes import DEFAULT_OUTCOMES_FILE, OutcomeRules, load_outcome_rules
from quant.rules import RulesError, ensure

__all__ = ["load_chain_outcome_rules"]

_log = get_logger(__name__)


def _contract_problems(rules: OutcomeRules) -> list[str]:
    """展示门槛写死在契约里（前后端共用），规则文件不能自己定一套。"""
    problems: list[str] = []
    if rules.min_n != SAMPLE_MIN_N:
        problems.append(f"min_n 必须等于契约的 {SAMPLE_MIN_N}")
    if rules.ok_n != SAMPLE_OK_N:
        problems.append(f"ok_n 必须等于契约的 {SAMPLE_OK_N}")
    if rules.max_rows > MAX_STATS_ROWS:
        problems.append(f"max_rows 不能超过契约的 {MAX_STATS_ROWS}")
    return problems


def load_chain_outcome_rules(rules_dir: Path | None = None) -> OutcomeRules:
    """读取规则并核对契约；启动时调用一次。

    Args:
        rules_dir: 覆盖目录（`CHAIN_RULES_DIR`）；None、或目录里没有 `outcomes_v1.json` 时用
            包内默认。

    Raises:
        RuleFileError: 文件读不到、内容有误，或与契约的展示门槛不符（每轮出块都会被拒）。
    """
    override = None if rules_dir is None else rules_dir / DEFAULT_OUTCOMES_FILE
    path = override if override is not None and override.is_file() else None
    try:
        rules = load_outcome_rules(path)
        ensure(_contract_problems(rules), name=DEFAULT_OUTCOMES_FILE)
    except RulesError as exc:
        _log.error("outcome_rules_rejected", path=str(path or ""), error=str(exc))
        raise RuleFileError(str(exc)) from exc
    return rules
