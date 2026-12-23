"""评分规则文件的读写：写之前按线上同一套校验过一遍，过不了的不落盘。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from common.logging import get_logger
from quant.factors.spec import FactorSet
from quant.rules import RulesError, read_rules
from quant.scorer.model import LoadedScorer, ScorerRules, parse_scorer
from research._exchange_io import write_text
from research.errors import StudyError

__all__ = ["dump_rules", "read_scorer", "write_scorer"]

_log = get_logger(__name__)


def dump_rules(rules: ScorerRules) -> dict[str, Any]:
    """规则对象 → 文件内容；数值因子不写空的 `cat_map`，写法与包内文件一致。"""
    data = rules.model_dump(mode="json")
    weights = [
        {k: v for k, v in item.items() if k != "cat_map" or v is not None}
        for item in data["weights"]
    ]
    return {**data, "weights": weights}


def read_scorer(path: Path, factors: FactorSet) -> tuple[dict[str, Any], LoadedScorer]:
    """读一份规则文件，返回（原文字典，校验后的规则）。

    Raises:
        StudyError: 读不到、内容有误，或引用的不是当前因子集。
    """
    try:
        data = read_rules(path.name, path)
        return data, parse_scorer(data, factors, name=str(path))
    except RulesError as exc:
        raise StudyError(f"评分规则文件用不了: {exc}") from exc


def write_scorer(path: Path, data: Mapping[str, Any], factors: FactorSet) -> LoadedScorer:
    """校验并原子地写一份规则文件，返回线上加载它时会得到的对象。

    Raises:
        StudyError: 内容过不了线上的校验（权重合计、上限、核心层只放 A 级等）。
        ResearchError: 写盘失败。
    """
    try:
        loaded = parse_scorer(data, factors, name=path.name)
    except RulesError as exc:
        raise StudyError(f"生成的评分规则不合规: {exc}") from exc
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))
    _log.info("scorer_file_written", path=str(path), scorer_version=loaded.rules.scorer_version,
              config_hash=loaded.config_hash, status=loaded.rules.status)  # fmt: skip
    return loaded
