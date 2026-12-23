"""P4 样例信封：score / sentinel_stats 两个新块，以及 pivots / macro 的 1.1 可用态。

主夹具里的 pivots 与 macro 保持「疑似拐点未启用、宏观只有一项」的样子（既有页面与测试都按它写）；
P4 的可用态另存 `p4/` 子目录，前端与接线模块按需取用。
"""

from __future__ import annotations

from typing import Any, Final

from contract.envelope import BLOCK_SPECS, BlockEnvelope, build_envelope
from contract.macro import MacroBlock
from contract.pivots import PivotsBlock
from contract.samples.data import GENERATED_MS
from contract.samples.macro_p4_sample import build_macro_p4_block
from contract.samples.score_sample import build_score_block
from contract.samples.sentinel_stats_sample import build_sentinel_stats_block
from contract.samples.suspect_sample import build_pivots_p4_block
from contract.score import ScoreBlock
from contract.sentinel_stats import SentinelStatsBlock

P4_BLOCKS: Final = ("score", "sentinel_stats")
"""P4 新增的两个块。"""
P4_VARIANTS: Final = ("pivots", "macro")
"""另有 P4 可用态样例的既有块（夹具在 `p4/` 子目录）。"""


def _cadence(block: str) -> int:
    return BLOCK_SPECS[block].default_cadence_s


def build_score_envelope() -> BlockEnvelope[ScoreBlock]:
    """样例 score 信封。"""
    return build_envelope(
        "score", build_score_block(), generated_ms=GENERATED_MS, cadence_s=_cadence("score")
    )


def build_sentinel_stats_envelope() -> BlockEnvelope[SentinelStatsBlock]:
    """样例 sentinel_stats 信封。"""
    return build_envelope(
        "sentinel_stats",
        build_sentinel_stats_block(),
        generated_ms=GENERATED_MS,
        cadence_s=_cadence("sentinel_stats"),
    )


def build_pivots_p4_envelope() -> BlockEnvelope[PivotsBlock]:
    """样例 pivots 信封（疑似拐点可用态）。"""
    return build_envelope(
        "pivots", build_pivots_p4_block(), generated_ms=GENERATED_MS, cadence_s=_cadence("pivots")
    )


def build_macro_p4_envelope() -> BlockEnvelope[MacroBlock]:
    """样例 macro 信封（P4 已接入态）。"""
    return build_envelope(
        "macro", build_macro_p4_block(), generated_ms=GENERATED_MS, cadence_s=_cadence("macro")
    )


def build_p4_envelopes() -> tuple[BlockEnvelope[Any], ...]:
    """两个新块的样例信封，顺序同 `P4_BLOCKS`。"""
    return (build_score_envelope(), build_sentinel_stats_envelope())


def build_p4_variants() -> tuple[BlockEnvelope[Any], ...]:
    """pivots / macro 的 P4 可用态信封，顺序同 `P4_VARIANTS`。"""
    return (build_pivots_p4_envelope(), build_macro_p4_envelope())
