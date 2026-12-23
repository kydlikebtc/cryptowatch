"""P3 六个块的样例信封：与 P1 / P2 样例同一时刻、同一现价，相互之间数值自洽。"""

from __future__ import annotations

from typing import Any, Final

from pydantic import BaseModel

from contract.cex_positions import CexPositionsBlock
from contract.envelope import BLOCK_SPECS, BlockEnvelope, build_envelope
from contract.hl_positions import HlPositionsBlock
from contract.ladder import LadderBlock
from contract.liq_est import LiqEstBlock
from contract.panorama import PanoramaBlock
from contract.samples.cex_sample import build_cex_positions_block
from contract.samples.chain_ladder_sample import build_chain_ladder_block
from contract.samples.chain_sentinels_sample import build_chain_sentinels_block
from contract.samples.data import GENERATED_MS
from contract.samples.hl_sample import build_hl_positions_block
from contract.samples.liq_est_sample import build_liq_est_block
from contract.samples.panorama_sample import build_panorama_block
from contract.sentinels import SentinelsBlock

P3_BLOCKS: Final = (
    "hl_positions", "cex_positions", "liq_est", "panorama", "chain_ladder", "chain_sentinels",
)  # fmt: skip
"""P3 新增的六个块，按规格 9.1–9.6 的顺序。"""


def _envelope[PayloadT: BaseModel](block: str, payload: PayloadT) -> BlockEnvelope[PayloadT]:
    cadence_s = BLOCK_SPECS[block].default_cadence_s
    return build_envelope(block, payload, generated_ms=GENERATED_MS, cadence_s=cadence_s)


def build_hl_positions_envelope() -> BlockEnvelope[HlPositionsBlock]:
    """样例 hl_positions 信封。"""
    return _envelope("hl_positions", build_hl_positions_block())


def build_cex_positions_envelope() -> BlockEnvelope[CexPositionsBlock]:
    """样例 cex_positions 信封。"""
    return _envelope("cex_positions", build_cex_positions_block())


def build_liq_est_envelope() -> BlockEnvelope[LiqEstBlock]:
    """样例 liq_est 信封。"""
    return _envelope("liq_est", build_liq_est_block())


def build_panorama_envelope() -> BlockEnvelope[PanoramaBlock]:
    """样例 panorama 信封。"""
    return _envelope("panorama", build_panorama_block())


def build_chain_ladder_envelope() -> BlockEnvelope[LadderBlock]:
    """样例 chain_ladder 信封。"""
    return _envelope("chain_ladder", build_chain_ladder_block())


def build_chain_sentinels_envelope() -> BlockEnvelope[SentinelsBlock]:
    """样例 chain_sentinels 信封。"""
    return _envelope("chain_sentinels", build_chain_sentinels_block())


def build_p3_envelopes() -> tuple[BlockEnvelope[Any], ...]:
    """六个 P3 样例信封，顺序同 `P3_BLOCKS`。"""
    return (
        build_hl_positions_envelope(),
        build_cex_positions_envelope(),
        build_liq_est_envelope(),
        build_panorama_envelope(),
        build_chain_ladder_envelope(),
        build_chain_sentinels_envelope(),
    )
