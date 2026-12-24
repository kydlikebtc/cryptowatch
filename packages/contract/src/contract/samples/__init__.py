"""契约样例数据：确定性地生成各块的样例信封。

`tests/fixtures/contract/*.envelope.json` 由 `python -m contract.samples` 产出；
其他模块的测试也可以直接调用这里的 `build_*` 得到带类型的样例对象。
P1 六个块的样例数值互相自洽（ladder 由 structure / options / derivatives 样例汇成，
market 的期权 KPI 与痛点磁吸取自 options 样例）。
P2 的 range / pivots / sentinels 样例与它们同一时刻、同一现价；ladder（1.1）的箱体、破位、拐点、
背离与套单条目由这三个样例汇成。
P3 的 hl_positions / cex_positions / liq_est / panorama 样例沿用同一时刻与同一现价；chain_ladder 与
chain_sentinels 由前三个样例推出。样例里的地址都是合成地址，块里只有截断形式。
P4 的 score / sentinel_stats 样例与 pivots / macro 的可用态见 `contract.samples.p4`。
P5 的 chain_sentinel_stats 见 `contract.samples.p5`；其余块在 P5 新增的字段写在各自的主样例里。
P6 新增的字段同样写在各自的主样例里；唯一放不进主故事线的「新箱体已成立、上次破位仍在跟踪」见
`contract.samples.p6`。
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
from contract.samples.macro_p4_sample import build_macro_p4_block
from contract.samples.options_sample import build_options_block
from contract.samples.p4 import (
    P4_BLOCKS,
    P4_VARIANTS,
    build_macro_p4_envelope,
    build_p4_envelopes,
    build_p4_variants,
    build_pivots_p4_envelope,
    build_score_envelope,
    build_sentinel_stats_envelope,
)
from contract.samples.p5 import (
    P5_BLOCKS,
    build_chain_sentinel_stats_block,
    build_chain_sentinel_stats_envelope,
    build_p5_envelopes,
)
from contract.samples.p6 import (
    P6_VARIANTS,
    build_p6_variants,
    build_range_p6_block,
    build_range_p6_envelope,
)
from contract.samples.panorama_sample import build_panorama_block
from contract.samples.rules_data import SAMPLE_RULES
from contract.samples.score_sample import build_score_block
from contract.samples.sentinel_stats_sample import build_sentinel_stats_block
from contract.samples.sentinels_sample import build_sentinel_events, build_sentinels_block
from contract.samples.structure_sample import (
    build_breakout_1h,
    build_pivots_block,
    build_range_1h,
    build_range_4h,
    build_range_block,
)
from contract.samples.suspect_sample import build_pivots_p4_block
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
    "P4_BLOCKS",
    "P4_VARIANTS",
    "P5_BLOCKS",
    "P6_VARIANTS",
    "SAMPLE_RULES",
    "TERMINAL_BLOCKS",
    "build_all_envelopes",
    "build_breakout_1h",
    "build_cex_positions_block",
    "build_cex_positions_envelope",
    "build_chain_ladder_block",
    "build_chain_ladder_envelope",
    "build_chain_sentinel_events",
    "build_chain_sentinel_stats_block",
    "build_chain_sentinel_stats_envelope",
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
    "build_macro_p4_block",
    "build_macro_p4_envelope",
    "build_market_block",
    "build_market_envelope",
    "build_options_block",
    "build_options_envelope",
    "build_p2_envelopes",
    "build_p3_envelopes",
    "build_p4_envelopes",
    "build_p4_variants",
    "build_p5_envelopes",
    "build_p6_variants",
    "build_panorama_block",
    "build_panorama_envelope",
    "build_pivots_block",
    "build_pivots_envelope",
    "build_pivots_p4_block",
    "build_pivots_p4_envelope",
    "build_price_tick",
    "build_range_1h",
    "build_range_4h",
    "build_range_block",
    "build_range_envelope",
    "build_range_p6_block",
    "build_range_p6_envelope",
    "build_score_block",
    "build_score_envelope",
    "build_sentinel_events",
    "build_sentinel_stats_block",
    "build_sentinel_stats_envelope",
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
