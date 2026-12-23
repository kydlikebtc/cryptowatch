"""契约样例数据：确定性地生成各块的样例信封。

`tests/fixtures/contract/*.envelope.json` 由 `python -m contract.samples` 产出；
其他模块的测试也可以直接调用这里的 `build_*` 得到带类型的样例对象。
P1 六个块的样例数值互相自洽（ladder 由 structure / options / derivatives 样例汇成，
market 的期权 KPI 与痛点磁吸取自 options 样例）。
P2 的 range / pivots / sentinels 样例与它们同一时刻、同一现价；ladder（1.1）的箱体、破位、拐点、
背离与套单条目由这三个样例汇成。
P3 的 hl_positions / cex_positions / liq_est / panorama 样例沿用同一时刻与同一现价；chain_ladder 与
chain_sentinels 由前三个样例推出。样例里的地址都是合成地址，块里只有截断形式。
"""

from contract.samples.builder import (
    build_core_block,
    build_core_envelope,
    build_squeeze_block,
    build_squeeze_envelope,
)
from contract.samples.cex_sample import build_cex_positions_block
from contract.samples.chain import (
    P3_BLOCKS,
    build_cex_positions_envelope,
    build_chain_ladder_envelope,
    build_chain_sentinels_envelope,
    build_hl_positions_envelope,
    build_liq_est_envelope,
    build_p3_envelopes,
    build_panorama_envelope,
)
from contract.samples.chain_data import sample_address
from contract.samples.chain_ladder_sample import build_chain_ladder_block
from contract.samples.chain_sentinels_sample import (
    build_chain_sentinel_events,
    build_chain_sentinels_block,
)
from contract.samples.cli import DEFAULT_FIXTURES_DIR, build_all_envelopes, main, write_fixtures
from contract.samples.derivatives_sample import build_derivatives_block
from contract.samples.hl_sample import build_hl_positions_block
from contract.samples.liq_est_sample import build_liq_est_block
from contract.samples.options_sample import build_options_block
from contract.samples.panorama_sample import build_panorama_block
from contract.samples.rules_data import SAMPLE_RULES
from contract.samples.sentinels_sample import build_sentinel_events, build_sentinels_block
from contract.samples.structure_sample import (
    build_breakout_1h,
    build_pivots_block,
    build_range_1h,
    build_range_4h,
    build_range_block,
)
from contract.samples.terminal import (
    P2_BLOCKS,
    TERMINAL_BLOCKS,
    build_derivatives_envelope,
    build_ladder_block,
    build_ladder_envelope,
    build_macro_block,
    build_macro_envelope,
    build_market_block,
    build_market_envelope,
    build_options_envelope,
    build_p2_envelopes,
    build_pivots_envelope,
    build_price_tick,
    build_range_envelope,
    build_sentinels_envelope,
    build_structure_block,
    build_structure_envelope,
    build_terminal_envelopes,
)

__all__ = [
    "DEFAULT_FIXTURES_DIR",
    "P2_BLOCKS",
    "P3_BLOCKS",
    "SAMPLE_RULES",
    "TERMINAL_BLOCKS",
    "build_all_envelopes",
    "build_breakout_1h",
    "build_cex_positions_block",
    "build_cex_positions_envelope",
    "build_chain_ladder_block",
    "build_chain_ladder_envelope",
    "build_chain_sentinel_events",
    "build_chain_sentinels_block",
    "build_chain_sentinels_envelope",
    "build_core_block",
    "build_core_envelope",
    "build_derivatives_block",
    "build_derivatives_envelope",
    "build_hl_positions_block",
    "build_hl_positions_envelope",
    "build_ladder_block",
    "build_ladder_envelope",
    "build_liq_est_block",
    "build_liq_est_envelope",
    "build_macro_block",
    "build_macro_envelope",
    "build_market_block",
    "build_market_envelope",
    "build_options_block",
    "build_options_envelope",
    "build_p2_envelopes",
    "build_p3_envelopes",
    "build_panorama_block",
    "build_panorama_envelope",
    "build_pivots_block",
    "build_pivots_envelope",
    "build_price_tick",
    "build_range_1h",
    "build_range_4h",
    "build_range_block",
    "build_range_envelope",
    "build_sentinel_events",
    "build_sentinels_block",
    "build_sentinels_envelope",
    "build_squeeze_block",
    "build_squeeze_envelope",
    "build_structure_block",
    "build_structure_envelope",
    "build_terminal_envelopes",
    "main",
    "sample_address",
    "write_fixtures",
]
