"""`cex_positions` 块的组装（规格 9.2）与回放统计。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from chain.calc.cex._replay import replay_stats
from chain.calc.cex.batches import venue_batches
from chain.calc.cex.tilt import live_tilt
from chain.calc.cex.types import CexBlockInputs, CexHour, VenueReplay
from chain.calc.venues import BATCHES_STALE, VENUE_NAMES, stale_item
from chain.rules import CexRules
from common.logging import get_logger
from contract import CEX_VENUES, CexPositionsBlock, CexVenue, UnavailableItem, VenueBatches

__all__ = ["build_cex_block", "replay_venue"]

_log = get_logger(__name__)
_HOUR_MS: Final = 3_600_000


def build_cex_block(inputs: CexBlockInputs, rules: CexRules) -> CexPositionsBlock:
    """组装整个块（纯函数）。行数固定，不随 `inputs.venues` 变化。

    `unavailable` = 规则文件里的 `unavailable`，加每个被剔除场所一条 `venue_disabled:<venue>`
    （原因用 `venue_disabled_reason`），再加每个断更场所一条 `venue_stale:<venue>`。

    断更 = 批次停在当前整点 `inputs.max_lag_h` 小时之前。它的批次照列（判定停在断更之前），在场 lot
    汇总给 null：那是「现在还在场多少」，不能拿几小时前的数充当。
    """
    disabled = [venue for venue in CEX_VENUES if venue not in inputs.venues]
    stale = [venue for venue in CEX_VENUES if _is_stale(venue, inputs)]
    batches = tuple(_venue(venue, inputs, rules) for venue in CEX_VENUES)
    _log.debug(
        "cex_block_built", symbol=inputs.symbol, now_ms=inputs.now_ms, disabled=disabled,
        stale=stale,
        states={b.venue: b.state for b in batches}, items={b.venue: len(b.items) for b in batches},
        has_price=inputs.price is not None, has_hl=inputs.hl_cost_bands is not None,
    )  # fmt: skip
    return CexPositionsBlock(
        symbol=inputs.symbol,
        price=inputs.price,
        as_of_ms=inputs.now_ms,
        rule_version=rules.rule_version,
        tilt=live_tilt(
            inputs.ratios,
            venues=inputs.venues,
            now_ms=inputs.now_ms,
            rules=rules,
            max_periods=inputs.tilt_max_periods,
        ),
        batches=batches,
        unavailable=(
            *(UnavailableItem(id=u.id, title=u.title, reason=u.reason) for u in rules.unavailable),
            *(
                UnavailableItem(
                    id=f"venue_disabled:{venue}",
                    title=f"{VENUE_NAMES[venue]} 数据",
                    reason=rules.venue_disabled_reason,
                )
                for venue in disabled
            ),
            *(stale_item(venue, BATCHES_STALE) for venue in stale),
        ),
    )


def _is_stale(venue: CexVenue, inputs: CexBlockInputs) -> bool:
    state = inputs.states.get(venue)
    if inputs.max_lag_h is None or venue not in inputs.venues:
        return False
    if state is None or not state.cursor_ms:
        return False  # 停用或还没开始推进的，另有各自的说法
    hour_ms = inputs.now_ms - inputs.now_ms % _HOUR_MS
    return hour_ms - state.cursor_ms > inputs.max_lag_h * _HOUR_MS


def _venue(venue: CexVenue, inputs: CexBlockInputs, rules: CexRules) -> VenueBatches:
    """一所的批次：停用的为 disabled，还没有状态的按积累中处理。"""
    state = inputs.states.get(venue)
    if venue not in inputs.venues or state is None:
        return VenueBatches(
            venue=venue, state="warming" if venue in inputs.venues else "disabled",
            baseline_btc=None, valid_hours=0, items=(), lots=None,
        )  # fmt: skip
    peers = {name: peer for name, peer in inputs.states.items() if name in inputs.venues}
    view = venue_batches(
        state, inputs.price, hl_cost_bands=inputs.hl_cost_bands, peers=peers, rules=rules
    )
    return view.model_copy(update={"lots": None}) if _is_stale(venue, inputs) else view


def replay_venue(hours: Sequence[CexHour], rules: CexRules) -> VenueReplay:
    """从空状态逐小时回放一段历史，给出基线、批次数量、方向不明占比、留存衰减（`cex-replay` 用）。

    Args:
        hours: 同一场所，升序，非空。

    Raises:
        ValueError: `hours` 为空。
    """
    if not hours:
        raise ValueError("hours 不能为空")
    result = replay_stats(hours, rules)
    _log.info(
        "cex_replay_done", venue=result.venue, hours=result.hours_n, valid=result.valid_hours_n,
        baseline=result.baseline_base, baseline_oi_pct=result.baseline_oi_pct,
        batches=result.batches_n, concurrent_median=result.concurrent_median,
        unknown_pct=result.unknown_hours_pct, retention=result.retention,
    )  # fmt: skip
    return result
