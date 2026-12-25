"""样例里的规则版本必须是各服务现行规则文件的版本：规则升版而样例没跟上，在这里就会失败。

契约包不依赖服务，所以直接读规则文件，不导入服务代码。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final

import pytest

from contract.samples import (
    SAMPLE_RULES,
    build_chain_sentinel_events,
    build_chain_sentinel_stats_block,
    build_ladder_block,
    build_panorama_block,
    build_sentinel_events,
    build_sentinel_stats_block,
)
from contract.samples import chain_data as cd
from contract.samples import score_data as score
from contract.samples import structure_data as sd
from contract.samples import terminal_data as td

ROOT: Final = Path(__file__).resolve().parents[3]
CHAIN: Final = "services/chain/src/chain/rules"
MARKET: Final = "services/market/src/market/rules"
QUANT: Final = "packages/quant/src/quant/rules"


def _field(path: str, field: str = "rule_version") -> str:
    value = json.loads((ROOT / path).read_text(encoding="utf-8"))[field]
    assert isinstance(value, str)
    return value


@pytest.mark.parametrize(
    ("sample", "path"),
    [
        (td.RULE_VERSION, f"{MARKET}/v1.json"),
        (sd.STRUCTURE_RULE_VERSION, f"{MARKET}/structure_v1.json"),
        (sd.SENTINEL_RULE_VERSION, f"{MARKET}/sentinels_v1.json"),
        (sd.MACRO_SENTINEL_RULE_VERSION, f"{MARKET}/macro_sentinels_v1.json"),
        (cd.HL_CALC_VERSION, f"{CHAIN}/hl_calc_v1.json"),
        (cd.PROFILE_VERSION, f"{CHAIN}/profiles_v1.json"),
        (cd.CEX_VERSION, f"{CHAIN}/cex_v1.json"),
        (cd.LIQ_EST_VERSION, f"{CHAIN}/liq_est_v1.json"),
        (cd.PANORAMA_VERSION, f"{CHAIN}/panorama_v1.json"),
        (cd.CHAIN_LADDER_VERSION, f"{CHAIN}/chain_ladder_v1.json"),
        (cd.CHAIN_SENTINEL_VERSION, f"{CHAIN}/chain_sentinels_v1.json"),
        (SAMPLE_RULES.rule_version, "services/squeeze/src/squeeze/rules/v0_3.json"),
    ],
)
def test_sample_versions_match_the_rule_files(sample: str, path: str) -> None:
    assert sample == _field(path)


def test_the_newest_squeeze_rules_are_the_ones_sampled() -> None:
    """妖币规则一版一个文件：出了更新的一版，上一条的路径也要跟着换。"""
    files = sorted((ROOT / "services/squeeze/src/squeeze/rules").glob("v*.json"))
    versions = {_field(str(path.relative_to(ROOT))) for path in files}
    newest = max(versions, key=lambda v: tuple(int(part) for part in v.lstrip("v").split(".")))
    assert SAMPLE_RULES.rule_version == newest


def test_score_sample_factor_sets_match_the_bound_rule_files() -> None:
    assert _field(f"{QUANT}/factors_v1.json", "factor_set_version") == score.LIVE_FACTOR_SET
    assert _field(f"{QUANT}/factors_v2.json", "factor_set_version") == score.SHADOW_FACTOR_SET


def test_blocks_carry_those_versions() -> None:
    assert build_panorama_block().rule_version == cd.PANORAMA_VERSION
    assert build_ladder_block().rule_version == f"{td.RULE_VERSION}+{sd.STRUCTURE_RULE_VERSION}"
    market = {e.rule_version for e in build_sentinel_events()}
    assert market == {sd.SENTINEL_RULE_VERSION, sd.MACRO_SENTINEL_RULE_VERSION}
    assert {e.rule_version for e in build_chain_sentinel_events()} == {cd.CHAIN_SENTINEL_VERSION}
    assert {r.rule_version for r in build_sentinel_stats_block().rows} == {sd.SENTINEL_RULE_VERSION}


def test_the_split_out_chain_rule_is_in_both_samples() -> None:
    """加仓、减仓在链上哨兵 v3 里独立成条：事件与事后表现两个样例都要有它。"""
    assert "hl_smart_adjust" in {e.rule_id for e in build_chain_sentinel_events()}
    rows = build_chain_sentinel_stats_block().rows
    assert "hl_smart_adjust" in {r.rule_id for r in rows}
