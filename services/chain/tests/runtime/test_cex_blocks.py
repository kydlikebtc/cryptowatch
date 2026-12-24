"""CEX 的三个计算部件：批次、清算带估算、全景图（状态续算、单所失败、降级）。"""

from __future__ import annotations

from typing import Any

import pytest

from chain.calc import cex as cex_calc
from chain.errors import MarketDbError
from chain.runtime import states
from chain.runtime.cex_part import CexPart, grace_ms
from chain.runtime.liq_part import LiqPart
from chain.runtime.metrics import cex_values
from chain.runtime.panorama_part import PanoramaPart, series_keys, window_ms
from chain.runtime.tuning import DAY_MS, HOUR_MS, MINUTE_MS, STEP5_MS
from chain.testing import (
    NOW_MS,
    FakeMarketReader,
    ManualClock,
    MemoryChainStore,
    make_oi_points,
)
from contract import CEX_VENUES, PanoramaBlock

from .harness import FAST, RULES, bars, clock_at

GRACE = grace_ms(RULES.cex, FAST)


# ---------------------------------------------------------------- cex_positions
def filled_store(clock: ManualClock) -> MemoryChainStore:
    store = MemoryChainStore()
    for venue in CEX_VENUES:
        values = [80_000.0 + 40 * (i % 7) for i in range(12 * 6 + 1)]
        store.upsert_oi(make_oi_points(venue, clock.now_ms() - 6 * HOUR_MS, values))
    return store


def cex_part(store: MemoryChainStore, market: FakeMarketReader) -> CexPart:
    return CexPart("BTC", CEX_VENUES, store, market, RULES.cex, FAST)


def test_cex_state_is_saved_and_resumed(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = clock_at()
    store, market = filled_store(clock), FakeMarketReader(clock, bars=bars(NOW_MS))
    block = cex_part(store, market).build(NOW_MS + 1_000, None)
    assert block.price is not None
    saved = store.load_calc_state(states.batch_key("binance"))
    assert saved is not None
    assert saved.cursor_ms == NOW_MS

    fed: list[int] = []
    real = cex_calc.step_batches

    def spy(state: Any, hours: Any, rules: Any) -> Any:
        fed.extend(h.open_ms for h in hours)
        return real(state, hours, rules)

    monkeypatch.setattr(cex_calc, "step_batches", spy)
    again = cex_part(store, market).build(NOW_MS + 2_000, None)
    assert fed == []
    assert again.batches == block.batches


def test_cursors_match_the_block_of_the_same_build() -> None:
    clock = clock_at()
    store, market = filled_store(clock), FakeMarketReader(clock, bars=bars(NOW_MS))
    part = cex_part(store, market)
    assert part.cursors == {}
    part.build(NOW_MS + 1_000, None)
    assert part.cursors == dict.fromkeys(CEX_VENUES, NOW_MS)
    part.build(NOW_MS + HOUR_MS + 1_000, None)  # 新的整点还没有 OI：停在原处
    assert part.cursors == dict.fromkeys(CEX_VENUES, NOW_MS)


def test_one_venue_failing_keeps_the_other_two(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = clock_at()
    store, market = filled_store(clock), FakeMarketReader(clock, bars=bars(NOW_MS))
    real = cex_calc.aggregate_hours

    def broken(venue: str, *args: Any, **kwargs: Any) -> Any:
        if venue == "bybit":
            raise RuntimeError("计算器坏了")
        return real(venue, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(cex_calc, "aggregate_hours", broken)
    part = cex_part(store, market)
    block = part.build(NOW_MS + 1_000, None)
    assert [b.venue for b in block.batches] == list(CEX_VENUES)
    assert store.load_calc_state(states.batch_key("bybit")) is None
    assert store.load_calc_state(states.batch_key("okx")) is not None
    assert set(part.cursors) == {"binance", "okx"}


def test_stale_batch_state_is_rebuilt() -> None:
    clock = clock_at()
    store, market = filled_store(clock), FakeMarketReader(clock, bars=bars(NOW_MS))
    cex_part(store, market).build(NOW_MS + 1_000, None)
    later = NOW_MS + round((RULES.cex.baseline.window_days + 5) * DAY_MS)
    market.bars = bars(later)
    cex_part(store, market).build(later + 1_000, None)
    saved = store.load_calc_state(states.batch_key("binance"))
    assert saved is not None
    assert saved.cursor_ms > NOW_MS


def test_halted_rebuild_stops_between_chunks() -> None:
    clock = clock_at()
    store, market = filled_store(clock), FakeMarketReader(clock, bars=bars(NOW_MS))
    part = CexPart("BTC", CEX_VENUES, store, market, RULES.cex, FAST, halted=lambda: True)
    part.build(NOW_MS + 1_000, None)
    assert store.load_calc_state(states.batch_key("binance")) is None


# ---------------------------------------------------------------- liq_est
def liq_part(store: MemoryChainStore, market: FakeMarketReader) -> LiqPart:
    return LiqPart("BTC", CEX_VENUES, store, market, RULES.liq_est, FAST, GRACE)


def test_liq_est_advances_five_minutes_at_a_time() -> None:
    clock = clock_at()
    store, market = filled_store(clock), FakeMarketReader(clock, bars=bars(NOW_MS))
    part = liq_part(store, market)
    part.build(NOW_MS + 1_000)
    saved = store.load_calc_state(states.KEY_LIQ_EST)
    assert saved is not None
    assert saved.cursor_ms == NOW_MS
    market.bars = bars(NOW_MS + STEP5_MS)
    store.upsert_oi(p for v in CEX_VENUES for p in make_oi_points(v, NOW_MS + STEP5_MS, [80_100.0]))  # type: ignore[arg-type]
    block = part.build(NOW_MS + STEP5_MS + 80_000)
    assert block.as_of_ms == NOW_MS + STEP5_MS


def test_liq_est_does_not_wait_for_a_dead_venue() -> None:
    clock = clock_at()
    store = filled_store(clock)
    alive = tuple(b for b in bars(NOW_MS) if b.venue != "okx")
    dead = tuple(b for b in bars(NOW_MS - 2 * HOUR_MS) if b.venue == "okx")
    liq_part(store, FakeMarketReader(clock, bars=(*alive, *dead))).build(NOW_MS + 1_000)
    saved = store.load_calc_state(states.KEY_LIQ_EST)
    assert saved is not None
    assert saved.cursor_ms == NOW_MS


def test_liq_est_without_market_db_reports_no_actuals() -> None:
    clock = clock_at()
    block = liq_part(MemoryChainStore(), FakeMarketReader(clock, available=False)).build(NOW_MS)
    assert all(not p.bands for p in block.profiles)


def test_liq_est_failure_keeps_the_last_state(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = clock_at()
    store, market = filled_store(clock), FakeMarketReader(clock, bars=bars(NOW_MS))
    part = liq_part(store, market)
    first = part.build(NOW_MS + 1_000)

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise MarketDbError("查询超时")

    monkeypatch.setattr(market.__class__, "latest_bar_ms", broken)
    assert part.build(NOW_MS + 60_000).as_of_ms == first.as_of_ms


# ---------------------------------------------------------------- panorama
def panorama(store: MemoryChainStore, market: FakeMarketReader, *, hl: bool = True) -> PanoramaPart:
    return PanoramaPart("BTC", CEX_VENUES, store, market, RULES.panorama, FAST, hl)


def test_panorama_reuses_cached_history() -> None:
    clock = clock_at()
    asked: list[int] = []

    class Counting(FakeMarketReader):
        def bars_1m(self, *args: Any) -> Any:
            if args[3]:  # 起点为 0 的是假实现里「最新一根」的查询
                asked.append(args[4] - args[3])
            return super().bars_1m(*args)

    store, market = filled_store(clock), Counting(clock, bars=bars(NOW_MS))
    part = panorama(store, market)
    first = part.build(NOW_MS + 1_000)
    assert isinstance(first, PanoramaBlock)
    keys = len(series_keys(RULES.panorama, CEX_VENUES))
    assert asked == [window_ms(RULES.panorama)] * keys
    asked.clear()
    part.build(NOW_MS + 61_000)
    assert max(asked) <= (FAST.cache_tail_min + 1) * MINUTE_MS


def test_panorama_layers_degrade_separately() -> None:
    clock = clock_at()
    store, market = filled_store(clock), FakeMarketReader(clock, bars=bars(NOW_MS))
    off = panorama(store, market, hl=False).build(NOW_MS + 1_000)
    assert all(view.hl is None for view in off.views)
    assert any(view.candles for view in off.views)
    market.broken = True
    blind = panorama(store, market).build(NOW_MS + 1_000)
    assert all(not view.candles for view in blind.views)


def test_unreadable_market_db_is_not_cached_as_an_empty_week() -> None:
    """只读行情库暂时打不开时读方法返回空：恢复后的第一轮就要整窗重读，不能等一小时。"""
    clock = clock_at()
    store, market = filled_store(clock), FakeMarketReader(clock, bars=bars(NOW_MS))
    part = panorama(store, market)
    market.available = False
    dark = part.build(NOW_MS + 1_000)
    assert all(not view.candles for view in dark.views)
    market.available = True
    lit = part.build(NOW_MS + 61_000)
    whole = panorama(store, market).build(NOW_MS + 61_000)
    assert [len(view.candles) for view in lit.views] == [len(v.candles) for v in whole.views]
    assert any(view.candles for view in lit.views)


def test_hourly_values_are_null_after_a_venue_goes_dark() -> None:
    """行情断更之后块照发，但小时读数不能继续写断更之前的数。"""
    clock = clock_at()
    store, market = filled_store(clock), FakeMarketReader(clock, bars=bars(NOW_MS))
    raw = RULES.cex.model_dump()
    raw["baseline"]["min_hours"] = 2
    part = CexPart("BTC", CEX_VENUES, store, market, type(RULES.cex).model_validate(raw), FAST)
    live = cex_values(part.build(NOW_MS + 80_000, None))
    assert live["cex.lots_long_btc:binance"] is not None
    dark = part.build(NOW_MS + 5 * HOUR_MS, None)
    assert {v.state for v in dark.batches} == {"ok"}
    assert all(cex_values(dark)[f"cex.lots_long_btc:{venue}"] is None for venue in CEX_VENUES)
