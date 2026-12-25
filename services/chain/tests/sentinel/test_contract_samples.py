"""契约样例里的链上哨兵事件与真实规则对拍：把样例块喂给规则，产出必须逐字相同。

契约包不能依赖服务，样例的文案只能另写一份；这里保证它不会与线上走样。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

import pytest

from chain.domain import BigTradeCell
from chain.sentinel import BigTradeWindow, ChainSnapshot, default_registry
from contract import (
    BatchItem,
    CexPositionsBlock,
    HlPositionsBlock,
    LiqBand,
    LiqEstBlock,
    LiqProfile,
    SentinelEvent,
    SmartEvent,
    SweptBand,
)
from contract.samples import build_chain_sentinel_events, build_p3_envelopes
from contract.samples.chain_sentinels_cex import (
    TAKER_WINDOW_MIN,
    TAKER_WINDOWS,
    batch_at_birth,
    batch_before,
    taker_cells,
    taker_start_ms,
)
from contract.samples.chain_sentinels_sample import MAGNET_ROUNDS, RATE_LIMIT_COUNT, swept_strong
from sentinelkit import Candidate, EngineCfg

from .factories import small_trades, snap

SAMPLES: Final = {e.block: e.payload for e in build_p3_envelopes()}
HL: Final[HlPositionsBlock] = SAMPLES["hl_positions"]
CEX: Final[CexPositionsBlock] = SAMPLES["cex_positions"]
LIQ: Final[LiqEstBlock] = SAMPLES["liq_est"]
EVENTS: Final[tuple[SentinelEvent, ...]] = build_chain_sentinel_events()
RULES: Final = {spec.rule_id: spec for spec in default_registry().specs}
MINUTE: Final = 60_000

Rounds = tuple[ChainSnapshot, ChainSnapshot]
"""（上一轮，本轮）。"""


def _hl(event: SentinelEvent, **changes: object) -> HlPositionsBlock:
    empty = {"smart_events": (), "liq_events": (), "price": event.price}
    return HL.model_copy(update={**empty, **changes})


def _smart(event: SentinelEvent) -> Rounds:
    move = next(e for e in HL.smart_events if event.dedup_key.endswith(e.id))
    return (
        snap(event.ts_ms - MINUTE, hl=_hl(event)),
        snap(event.ts_ms, hl=_hl(event, smart_events=(move,))),
    )


def _whale_liq(event: SentinelEvent) -> Rounds:
    liq = next(e for e in HL.liq_events if event.dedup_key.endswith(e.id))
    return (
        snap(event.ts_ms - MINUTE, hl=_hl(event)),
        snap(event.ts_ms, hl=_hl(event, liq_events=(liq,))),
    )


def _cex(event: SentinelEvent, venue: str, *items: BatchItem) -> CexPositionsBlock:
    batches = tuple(
        group.model_copy(update={"items": items if group.venue == venue else ()})
        for group in CEX.batches
    )
    update = {"batches": batches, "price": event.price, "as_of_ms": event.ts_ms}
    return CEX.model_copy(update=update)


def _batch(event: SentinelEvent) -> tuple[str, BatchItem]:
    return next(
        (group.venue, item)
        for group in CEX.batches
        for item in group.items
        if item.id in event.dedup_key
    )


def _batch_new(event: SentinelEvent) -> Rounds:
    venue, item = _batch(event)
    assert event.price is not None
    born = batch_at_birth(item, event.price)
    return (
        snap(event.ts_ms - MINUTE, cex=_cex(event, venue)),
        snap(event.ts_ms, cex=_cex(event, venue, born)),
    )


def _batch_state(event: SentinelEvent) -> Rounds:
    venue, item = _batch(event)
    before = batch_before(item)
    assert before is not None
    assert event.price is not None
    pnl = batch_at_birth(item, event.price).pnl_pct
    now = item.model_copy(update={"pnl_pct": pnl})
    return (
        snap(event.ts_ms - MINUTE, cex=_cex(event, venue, before)),
        snap(event.ts_ms, cex=_cex(event, venue, now)),
    )


def _with_band(profile: LiqProfile, row: SweptBand) -> LiqProfile:
    """扫之前的那份块里，被扫价位还是一条强带。"""
    if profile.id != row.profile:
        return profile
    strong = LiqBand(
        px_lo=row.px - 150, px_hi=row.px + 150, side=row.side, rel=row.rel, strength="high",
        amount_m=None, resonance=False,
    )  # fmt: skip
    return profile.model_copy(update={"bands": (strong,)})


def _sweep(event: SentinelEvent) -> Rounds:
    row = next(r for r in LIQ.swept if event.dedup_key.endswith(f"{r.side}:{r.ts_ms}"))
    profiles = tuple(_with_band(profile, row) for profile in LIQ.profiles)
    before = LIQ.model_copy(update={"swept": (), "profiles": profiles})
    now = LIQ.model_copy(update={"swept": (row,), "price": event.price})
    return snap(event.ts_ms - MINUTE, liq_est=before), snap(event.ts_ms, liq_est=now)


def _taker(event: SentinelEvent) -> Rounds:
    start_ms = int(event.dedup_key.rsplit(":", 1)[1])
    ago = next(row[0] for row in TAKER_WINDOWS if taker_start_ms(row[0]) == start_ms)
    cells = tuple(
        BigTradeCell(
            c.venue, "BTC", c.open_ms, c.price_bin, 3,
            c.base if c.side == "buy" else 0.0, c.base if c.side == "sell" else 0.0, c.n,
        )
        for c in taker_cells(ago)
    )  # fmt: skip
    end_ms = start_ms + TAKER_WINDOW_MIN * MINUTE
    window = BigTradeWindow(start_ms, end_ms, (*small_trades(start_ms, end_ms), *cells))
    now = snap(event.ts_ms, hl=_hl(event), big_trades_window=window)
    return snap(event.ts_ms - MINUTE), now


def _magnet(event: SentinelEvent) -> Rounds:
    hl = _hl(event)
    return (
        snap(event.ts_ms - MINUTE, hl=hl, magnet_label_rounds=MAGNET_ROUNDS - 1),
        snap(event.ts_ms, hl=hl, magnet_label_rounds=MAGNET_ROUNDS),
    )


def _health(event: SentinelEvent) -> Rounds:
    return snap(event.ts_ms - MINUTE), snap(event.ts_ms, hl_429_10m=RATE_LIMIT_COUNT)


BUILDERS: Final[dict[str, Callable[[SentinelEvent], Rounds]]] = {
    "hl_smart_move": _smart,
    "hl_smart_adjust": _smart,
    "hl_whale_liq": _whale_liq,
    "cex_batch_new": _batch_new,
    "cex_batch_state": _batch_state,
    "liq_est_sweep": _sweep,
    "big_taker_trade": _taker,
    "hl_liq_magnet": _magnet,
    "chain_data_health": _health,
}


def _as_candidate(event: SentinelEvent) -> Candidate:
    return Candidate(
        rule_id=event.rule_id,
        dir=event.dir,
        severity=event.severity,
        title=event.title,
        lines=event.lines,
        kv=event.kv,
        dedup_key=event.dedup_key,
        price=event.price,
    )


@pytest.mark.parametrize("event", EVENTS, ids=lambda e: e.dedup_key)
def test_a_sample_event_is_what_the_rule_really_says(event: SentinelEvent, cfg: EngineCfg) -> None:
    spec = RULES[event.rule_id]
    prev, now = BUILDERS[event.rule_id](event)
    found = {c.dedup_key: c for c in spec.evaluate(now, prev, cfg.rule(event.rule_id))}
    assert found[event.dedup_key] == _as_candidate(event)
    assert (event.cat, event.rule_version) == (spec.cat, cfg.rule_version)


def test_the_sample_reports_exactly_the_qualifying_moves(cfg: EngineCfg) -> None:
    """动向列表里哪几笔会报、由哪条规则报，与规则文件的门槛一致；逐笔喂，不受同轮合并影响。"""

    def reported(move: SmartEvent) -> set[str]:
        now = snap(move.ts_ms, hl=HL.model_copy(update={"smart_events": (move,)}))
        prev = snap(move.ts_ms - MINUTE)
        rules = ("hl_smart_move", "hl_smart_adjust")
        return {c.dedup_key for r in rules for c in RULES[r].evaluate(now, prev, cfg.rule(r))}

    expected = {key for move in HL.smart_events for key in reported(move)}
    assert expected == {e.dedup_key for e in EVENTS if e.rule_id.startswith("hl_smart")}
    assert {e.rule_id for e in EVENTS} >= {"hl_smart_move", "hl_smart_adjust"}


def test_only_strong_swept_bands_are_in_the_sample() -> None:
    strong = [row for row in LIQ.swept if swept_strong(row)]
    weakest = min(b.rel for p in LIQ.profiles for b in p.bands if b.strength == "high")
    assert strong
    assert all(row.rel >= weakest for row in strong)
    assert all(row.rel < weakest for row in LIQ.swept if not swept_strong(row))
    assert len([e for e in EVENTS if e.rule_id == "liq_est_sweep"]) == len(strong)
