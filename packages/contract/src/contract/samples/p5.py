"""P5 样例信封：chain_sentinel_stats（链上哨兵的事后表现，由 chain 服务发布）。

既有块在 P5 新增的字段直接写在各自的主样例里；旧版本的样子留在 `tests/fixtures/contract/legacy/`。
"""

from __future__ import annotations

from typing import Any, Final

from contract.envelope import BLOCK_SPECS, BlockEnvelope, build_envelope
from contract.samples import chain_data as cd
from contract.samples.data import GENERATED_MS
from contract.samples.sentinel_stats_sample import StatsSeed, stats_block
from contract.sentinel_stats import SentinelStatsBlock

P5_BLOCKS: Final = ("chain_sentinel_stats",)
"""P5 新增的块。"""

_SEEDS: Final = (
    StatsSeed("big_taker_trade", 1, "info", "live", "all", 342, (342, 342, 336, 318),
              (50.6, 51.2, 49.4, 50.9), (38.0, 62.0, 88.0, 95.0)),
    StatsSeed("big_taker_trade", -1, "info", "live", "all", 298, (298, 298, 291, 274),
              (49.7, 50.3, 52.2, 51.1), (36.0, 60.0, 87.0, 94.0)),
    StatsSeed("cex_batch_new", 1, "info", "live", "all", 74, (74, 74, 72, 66),
              (51.4, 52.7, 48.6, 53.0), (2.0, 11.0, 40.0, 68.0)),
    StatsSeed("hl_smart_move", -1, "warn", "live", "all", 58, (58, 58, 56, 47),
              (55.2, 53.4, 51.8, 48.9), (9.0, 20.0, 46.0, 71.0)),
    StatsSeed("hl_smart_adjust", 1, "info", "live", "all", 46, (46, 46, 44, 38),
              (47.8, 52.2, 50.0, 47.4), (13.0, 26.0, 52.0, 74.0)),
    StatsSeed("hl_smart_move", -1, "warn", "live", "30d", 41, (41, 41, 39, 28),
              (56.1, 53.7, 51.3, 50.0), (9.0, 21.0, 47.0, 72.0)),
    StatsSeed("hl_whale_liq", -1, "warn", "live", "all", 19, (19, 19, 18, 15)),
    StatsSeed("hl_whale_liq", -1, "alert", "live", "all", 4, (4, 4, 4, 3)),
)  # fmt: skip


def build_chain_sentinel_stats_block() -> SentinelStatsBlock:
    """样例 chain_sentinel_stats 块 payload：只有线上样本，规则与 chain_sentinels 样例同版本。"""
    return stats_block(_SEEDS, cd.CHAIN_SENTINEL_VERSION)


def build_chain_sentinel_stats_envelope() -> BlockEnvelope[SentinelStatsBlock]:
    """样例 chain_sentinel_stats 信封。"""
    block = P5_BLOCKS[0]
    return build_envelope(
        block,
        build_chain_sentinel_stats_block(),
        generated_ms=GENERATED_MS,
        cadence_s=BLOCK_SPECS[block].default_cadence_s,
    )


def build_p5_envelopes() -> tuple[BlockEnvelope[Any], ...]:
    """P5 新块的样例信封，顺序同 `P5_BLOCKS`。"""
    return (build_chain_sentinel_stats_envelope(),)
