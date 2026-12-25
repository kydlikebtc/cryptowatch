"""把八份规则文件一次读齐，并校验跨文件的约束。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

from chain.errors import RuleFileError
from chain.rules.cex import CEX_FILE, CexRules, load_cex_rules
from chain.rules.chain_sentinels import DEFAULT_CHAIN_SENTINELS_FILE, load_chain_sentinels
from chain.rules.hl_calc import HL_CALC_FILE, HlCalcRules, load_hl_calc
from chain.rules.hl_universe import HL_UNIVERSE_FILE, HlUniverseRules, load_hl_universe
from chain.rules.ladder import CHAIN_LADDER_FILE, ChainLadderRules, load_chain_ladder
from chain.rules.liq_est import LIQ_EST_FILE, LiqEstRules, load_liq_est_rules
from chain.rules.panorama import PANORAMA_FILE, PanoramaRules, load_panorama_rules
from chain.rules.profiles import PROFILES_FILE, ProfileRules, load_profiles
from common.logging import get_logger
from sentinelkit import EngineCfg

__all__ = ["RULE_FILES", "ChainRules", "load_chain_rules"]

_log = get_logger(__name__)

RULE_FILES: Final[tuple[str, ...]] = (
    HL_UNIVERSE_FILE,
    HL_CALC_FILE,
    PROFILES_FILE,
    CEX_FILE,
    LIQ_EST_FILE,
    PANORAMA_FILE,
    CHAIN_LADDER_FILE,
    DEFAULT_CHAIN_SENTINELS_FILE,
)
"""本服务自己的规则文件名。`CHAIN_RULES_DIR` 里除了这些，只再认一份 `outcomes_v1.json`
（哨兵事后表现，默认值在 `quant` 包里，见 `chain.rules.outcomes`）；其余名字一律不看。"""


@dataclass(frozen=True, slots=True)
class ChainRules:
    """八份规则。计算器只接收自己那一份，不接收整包。"""

    universe: HlUniverseRules
    hl_calc: HlCalcRules
    profiles: ProfileRules
    cex: CexRules
    liq_est: LiqEstRules
    panorama: PanoramaRules
    ladder: ChainLadderRules
    sentinels: EngineCfg


def _cross_problems(rules: ChainRules) -> list[str]:
    problems: list[str] = []
    if rules.profiles.moves.merge_window_s != rules.universe.event.debounce_s:
        problems.append("profiles.moves.merge_window_s 必须等于 hl_universe.event.debounce_s")
    if rules.universe.retention_days.fills < rules.profiles.window_days:
        problems.append("hl_universe.retention_days.fills 不能短于 profiles.window_days")
    detail_days = rules.universe.retention_days.fills_mm_detail
    if not rules.profiles.short_window_days <= detail_days <= rules.universe.retention_days.fills:
        problems.append(
            "hl_universe.retention_days.fills_mm_detail 要在 profiles.short_window_days 与 "
            "retention_days.fills 之间"
        )
    if rules.universe.retention_days.tracked_trades * 24 < rules.hl_calc.events.window_h:
        problems.append("hl_universe.retention_days.tracked_trades 短于 hl_calc.events.window_h")
    longest_min = max(view.col_min * (view.cols + 1) for view in rules.panorama.views)
    if rules.universe.retention_days.tracked_trades * 24 * 60 < longest_min:
        problems.append("hl_universe.retention_days.tracked_trades 短于 panorama 最长的视图")
    return problems


def load_chain_rules(rules_dir: Path | None = None) -> ChainRules:
    """读取全部规则。

    Args:
        rules_dir: 覆盖目录（`CHAIN_RULES_DIR`）；目录里**有同名文件的用它，没有的用包内默认**。
            None 表示全部用包内默认。

    Raises:
        RuleFileError: 目录不存在、任一文件有误、或跨文件约束不满足。
    """
    if rules_dir is not None and not rules_dir.is_dir():
        _log.error("chain_rules_dir_missing", rules_dir=str(rules_dir))
        raise RuleFileError(f"CHAIN_RULES_DIR 不是目录: {rules_dir}")

    def pick(name: str) -> Path | None:
        if rules_dir is None:
            return None
        candidate = rules_dir / name
        return candidate if candidate.is_file() else None

    rules = ChainRules(
        universe=load_hl_universe(pick(HL_UNIVERSE_FILE)),
        hl_calc=load_hl_calc(pick(HL_CALC_FILE)),
        profiles=load_profiles(pick(PROFILES_FILE)),
        cex=load_cex_rules(pick(CEX_FILE)),
        liq_est=load_liq_est_rules(pick(LIQ_EST_FILE)),
        panorama=load_panorama_rules(pick(PANORAMA_FILE)),
        ladder=load_chain_ladder(pick(CHAIN_LADDER_FILE)),
        sentinels=load_chain_sentinels(pick(DEFAULT_CHAIN_SENTINELS_FILE)),
    )
    problems = _cross_problems(rules)
    if problems:
        _log.error("chain_rules_inconsistent", problems=problems)
        raise RuleFileError(f"规则文件之间不一致: {'; '.join(problems)}")
    overridden = [name for name in RULE_FILES if pick(name) is not None]
    _log.info("chain_rules_ready", rules_dir=str(rules_dir or ""), overridden=overridden)
    return rules
