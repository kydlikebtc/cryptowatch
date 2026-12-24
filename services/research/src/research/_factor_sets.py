"""研究侧用哪一版因子集。

新建的面板用 `RESEARCH_FACTOR_SET`；读已有的面板时按它自己登记的版本加载，这样第 1 版算的面板、
从线上导回来的面板（线上默认仍是第 1 版）照旧能用，不会因为研究侧换了版本就读不了。
"""

from __future__ import annotations

from typing import Final

from common.logging import get_logger
from quant.factors.spec import FactorSet, load_factor_set_version
from quant.rules import RulesError
from research.errors import StudyError
from research.storage.panels import PanelMeta

__all__ = ["RESEARCH_FACTOR_SET", "factors_of_panel", "research_factor_set"]

_log = get_logger(__name__)
RESEARCH_FACTOR_SET: Final = "factors-v2"


def research_factor_set() -> FactorSet:
    """新建面板用的因子集。

    Raises:
        StudyError: 包内没有这一版，或规则文件有误。
    """
    try:
        return load_factor_set_version(RESEARCH_FACTOR_SET)
    except RulesError as exc:
        raise StudyError(f"因子集 {RESEARCH_FACTOR_SET} 用不了: {exc}") from exc


def factors_of_panel(meta: PanelMeta) -> FactorSet:
    """面板当初用的那一版因子集。

    Raises:
        StudyError: 包内没有这一版：不能拿别的版本去解释它的取值。
    """
    version = meta.factor_set_version
    try:
        return load_factor_set_version(version)
    except RulesError as exc:
        _log.error("panel_factor_set_unknown", panel_id=meta.panel_id, version=version)
        raise StudyError(
            f"面板 {meta.panel_id} 是 {version} 算的，读不到这版因子集；请重建面板"
        ) from exc
