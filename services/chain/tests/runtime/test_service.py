"""整个服务（真的装配、假的数据源）：七个块、逐块隔离、开关、状态文件、不阻塞事件循环。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from chain.calc import cex as cex_calc
from chain.calc import hl as hl_calc
from chain.calc import ladder as ladder_calc
from chain.calc import liq_est as liq_calc
from chain.domain import BigTradeCell
from chain.runtime import outcomes_part, panorama_part, sentinel_round, wiring
from chain.runtime.parts import Stamped, fresh
from chain.runtime.tuning import HOUR_MS, MINUTE_MS, S_MS
from chain.storage import open_store
from chain.testing import (
    NOW_MS,
    ManualClock,
    MemoryChainStore,
    assert_no_full_address,
    make_settings,
)
from contract import CEX_VENUES
from contract.samples import build_chain_sentinel_events

from .harness import FakePublisher, bars, clock_at, make_app, make_sources

SEVEN = {
    "hl_positions", "cex_positions", "liq_est", "panorama", "chain_ladder", "chain_sentinels",
    "chain_sentinel_stats",
}  # fmt: skip
SLOW, STATS = {"cex_positions", "liq_est"}, {"chain_sentinel_stats"}


async def lanes(app: wiring.App) -> tuple[bool, bool, bool]:
    """慢、快、事后表现三条车道各跑一轮。"""
    await app.feed.poll(retry=False)
    service = app.service
    return await service.slow_round(), await service.fast_round(), await service.stats_round()


async def test_three_lanes_publish_seven_blocks_with_their_cadence() -> None:
    clock, publisher = clock_at(130_000), FakePublisher()
    store = open_store("sqlite://")
    app = make_app(clock, store, publisher)
    assert await lanes(app) == (True, True, True)
    assert set(publisher.blocks()) == SEVEN
    cadence = {e.block: e.cadence_s for e in publisher.sent}
    assert {b for b, s in cadence.items() if s == 300} == SLOW
    assert {b for b, s in cadence.items() if s == 900} == STATS
    assert {b for b, s in cadence.items() if s == 60} == SEVEN - SLOW - STATS
    for envelope in publisher.sent:
        assert_no_full_address(envelope.payload)
    rows = store.metric_points("hl.coverage_pct", "BTC", 0, 2**60)
    assert len(rows) == 1
    store.close()


def _raise(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError("计算器坏了")


BREAKERS: dict[str, Callable[[pytest.MonkeyPatch], None]] = {
    "hl_positions": lambda m: m.setattr(hl_calc, "build_hl_block", _raise),
    "cex_positions": lambda m: m.setattr(cex_calc, "build_cex_block", _raise),
    "liq_est": lambda m: m.setattr(liq_calc, "build_liq_est_block", _raise),
    "panorama": lambda m: m.setattr(panorama_part, "build_panorama_block", _raise),
    "chain_ladder": lambda m: m.setattr(ladder_calc, "build_chain_ladder", _raise),
    "chain_sentinel_stats": lambda m: m.setattr(outcomes_part, "aggregate", _raise),
}


@pytest.mark.parametrize("block", sorted(BREAKERS))
async def test_one_broken_calculator_only_loses_its_own_block(
    block: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, publisher = clock_at(130_000), FakePublisher()
    app = make_app(clock, MemoryChainStore(), publisher)
    BREAKERS[block](monkeypatch)
    await lanes(app)
    assert set(publisher.blocks()) == SEVEN - {block}


async def test_broken_sentinels_keep_the_rest_and_the_window_is_judged_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock, publisher, store = clock_at(130_000), FakePublisher(), MemoryChainStore()
    app = make_app(clock, store, publisher)
    trade = BigTradeCell("binance", "BTC", NOW_MS - MINUTE_MS, 97_000.0, 3, 60.0, 0.0, 1)
    store.upsert_big_trades([trade])
    with monkeypatch.context() as patch:
        patch.setattr(sentinel_round, "evaluate_rules", _raise)
        await lanes(app)
    assert set(publisher.blocks()) == SEVEN - {"chain_sentinels"}
    assert store.latest_sentinel_events(9) == ()
    clock.advance(MINUTE_MS)
    await app.service.fast_round()
    events = publisher.last("chain_sentinels").payload.events
    assert "big_taker_trade" in {event.rule_id for event in events}


async def test_stats_cover_the_events_the_sentinels_recorded() -> None:
    """真的装配：哨兵写进事件表 → 登记 → 到期用只读行情库回填 → 事件表清空后统计不变。"""
    clock, publisher = clock_at(130_000), FakePublisher()
    store = open_store("sqlite://")
    app = make_app(clock, store, publisher)
    trade = BigTradeCell("binance", "BTC", NOW_MS - MINUTE_MS, 97_000.0, 3, 60.0, 0.0, 1)
    store.upsert_big_trades([trade])
    await lanes(app)
    first = publisher.last("chain_sentinel_stats").payload
    counted = {row.rule_id: row for row in first.rows if row.period == "all"}
    assert counted["big_taker_trade"].n == 1
    assert "chain_data_health" not in counted, "系统类事件不统计"
    clock.advance(2 * HOUR_MS)
    app.sources.market.bars = bars(clock.now_ms(), 300)  # type: ignore[attr-defined]
    store.prune_sentinel_events(2**60)
    assert await app.service.stats_round()
    later = publisher.last("chain_sentinel_stats").payload
    row = next(r for r in later.rows if (r.rule_id, r.period) == ("big_taker_trade", "all"))
    assert (row.rule_version, row.n) == (app.rules.sentinels.rule_version, 1)
    assert [window.filled for window in row.by_window] == [1, 0, 0, 0]
    store.close()


async def test_big_trade_windows_wait_a_minute_in_the_real_wiring() -> None:
    clock, publisher, store = clock_at(45_000), FakePublisher(), MemoryChainStore()
    app = make_app(clock, store, publisher)
    trade = BigTradeCell("binance", "BTC", NOW_MS - MINUTE_MS, 97_000.0, 3, 60.0, 0.0, 1)
    store.upsert_big_trades([trade])

    def reported() -> list[str]:
        events = publisher.last("chain_sentinels").payload.events
        return [e.dedup_key for e in events if e.rule_id == "big_taker_trade"]

    await app.service.fast_round()
    assert reported() == []
    clock.advance(15_000)
    await app.service.fast_round()
    assert reported() == [f"big_taker_trade:buy:{NOW_MS - 15 * MINUTE_MS}"]


async def test_overdue_outcomes_are_given_up_only_after_two_hours_of_good_market_data() -> None:
    clock, store = clock_at(130_000), MemoryChainStore()
    app = make_app(clock, store, FakePublisher())
    old = build_chain_sentinel_events()[0].model_copy(update={"ts_ms": NOW_MS - 20 * 24 * HOUR_MS})
    store.insert_sentinel_events([old])
    for minutes, windows in ((0, 0), (60, 0), (59, 0), (1, 4)):
        clock.advance(minutes * MINUTE_MS)
        app.sources.market.bars = bars(clock.now_ms())  # type: ignore[attr-defined]
        await app.service.stats_round()
        assert len(store.outcome_giveups()) == windows


async def test_failing_source_only_marks_its_own_health() -> None:
    clock, publisher = clock_at(130_000), FakePublisher()
    sources = make_sources(clock)
    sources.cex[1].base.fail |= {"fetch_oi_history", "fetch_ratios", "fetch_mmr_tiers"}  # type: ignore[attr-defined]
    app = make_app(clock, MemoryChainStore(), publisher, sources=sources)
    await lanes(app)
    assert set(publisher.blocks()) == SEVEN
    health = {h.source: h for h in publisher.last("hl_positions").payload.data_health}
    assert not health["bybit.v5"].ok
    assert health["okx.v5"].ok


async def test_disabled_hl_publishes_no_hl_block() -> None:
    clock, publisher, store = clock_at(130_000), FakePublisher(), MemoryChainStore()
    settings = make_settings(hl_enabled=False, status_path=None)
    app = make_app(clock, store, publisher, settings=settings)
    await lanes(app)
    assert set(publisher.blocks()) == SEVEN - {"hl_positions"}
    assert all(view.hl is None for view in publisher.last("panorama").payload.views)
    assert len(store.metric_points("hl.coverage_pct", "BTC", 0, 2**60)) == 1


async def test_lots_readings_follow_the_slow_lane() -> None:
    """整点后快车道先跑：倾向当场写，批次等慢车道推进到这个整点才写。"""
    clock, store = clock_at(130_000), MemoryChainStore()
    app = make_app(clock, store, FakePublisher())
    await lanes(app)
    later = NOW_MS + HOUR_MS
    clock.advance(later + 7_000 - clock.now_ms())
    app.sources.market.bars = bars(clock.now_ms())  # type: ignore[attr-defined]

    def hours(metric: str) -> list[int]:
        return [row.ts_ms for row in store.metric_points(metric, "BTC", 0, 2**60)]

    await app.service.fast_round()
    assert app.service.board.cex_cursors == dict.fromkeys(CEX_VENUES, NOW_MS)
    assert hours("cex.lots_long_btc:okx") == [NOW_MS]
    clock.advance(123_000)
    await lanes(app)
    assert app.service.board.cex_cursors == dict.fromkeys(CEX_VENUES, later)
    assert hours("cex.lots_long_btc:okx") == [NOW_MS, later]


@pytest.mark.parametrize(("cex_interval_s", "expected_s"), [(300, 900), (1_200, 2_400)])
def test_lots_grace_covers_two_slow_rounds(cex_interval_s: int, expected_s: int) -> None:
    """批次读数用自己的宽限；慢车道周期调长时，宽限跟着放到两轮。"""
    settings = make_settings(status_path=None, cex_interval_s=cex_interval_s)
    app = make_app(clock_at(), MemoryChainStore(), FakePublisher(), settings=settings)
    assert app.service.parts.metrics.lots_grace_ms == expected_s * 1_000


async def test_nothing_to_draw_means_no_ladder(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, publisher = clock_at(130_000), FakePublisher()
    app = make_app(clock, MemoryChainStore(), publisher,
                   settings=make_settings(hl_enabled=False, status_path=None))  # fmt: skip
    await app.service.fast_round()
    assert "chain_ladder" not in publisher.blocks()


async def test_slow_blocks_expire_from_the_board() -> None:
    clock, publisher = clock_at(130_000), FakePublisher()
    app = make_app(clock, MemoryChainStore(), publisher)
    await lanes(app)
    limit = round(app.tuning.block_stale_cycles * 300_000)
    assert app.service._latest(clock.now_ms() + limit)[1] is not None
    assert app.service._latest(clock.now_ms() + limit + 1)[1] is None
    assert fresh(Stamped("x", 0), 5, 10) == "x"
    assert fresh(None, 5, 10) is None


async def test_status_file_tracks_collection_and_publishing(tmp_path: Path) -> None:
    clock, publisher = clock_at(130_000), FakePublisher()
    path = tmp_path / "chain.status.json"
    app = make_app(clock, MemoryChainStore(), publisher, settings=make_settings(status_path=path))
    await app.service.fast_round()
    first = json.loads(path.read_text())
    assert first["collected_ms"] == first["published_ms"] == clock.now_ms()
    assert "hl_positions" in first["blocks"]
    clock.advance(MINUTE_MS)
    publisher.fail = {"panorama"}
    assert not await app.service.fast_round()
    second = json.loads(path.read_text())
    assert second["cycle_ms"] == clock.now_ms()
    assert second["published_ms"] == first["published_ms"]


async def test_relay_rejection_shows_up_as_health() -> None:
    clock, publisher = clock_at(130_000), FakePublisher(fail={"panorama"})
    app = make_app(clock, MemoryChainStore(), publisher)
    await app.service.fast_round()
    await app.service.fast_round()
    names = [h.source for h in publisher.last("hl_positions").payload.data_health]
    assert "relay.ingest" in names


# ---------------------------------------------------------------- 算到一半机器睡着了
class _Awake:
    """单调钟：只在醒着时走，睡着的时间它不知道。"""

    def __init__(self) -> None:
        self.s = 700.0

    def __call__(self) -> float:
        return self.s

    def spend(self, clock: ManualClock, seconds: float) -> None:
        """醒着过了这么久：两只钟一起走。"""
        self.s += seconds
        clock.advance(round(seconds * S_MS))


def _asleep_after(clock: ManualClock, stage: str, asleep_ms: list[int]) -> Callable[[str], None]:
    """每次算完 `stage`、还没发布时墙钟往前跳一段（从后往前用，用完就不跳了）。"""

    def mark(done: str) -> None:
        if done == stage and asleep_ms:
            clock.advance(asleep_ms.pop())

    return mark


def _late_logs(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [r.ctx for r in caplog.records  # type: ignore[attr-defined]
            if r.getMessage() == "block_published_late"]  # fmt: skip


SLEPT = ["cex_positions", "liq_est", "chain_sentinel_stats"]


@pytest.mark.parametrize("frozen", SLEPT)
async def test_a_block_frozen_by_sleep_is_published_with_the_time_it_started(
    frozen: str, caplog: pytest.LogCaptureFixture
) -> None:
    """内容是睡前取的：不能标成醒来的时刻，否则页面会把一小时前的数当成刚算的。"""
    clock, publisher, awake = clock_at(130_000), FakePublisher(), _Awake()
    app = make_app(clock, MemoryChainStore(), publisher)
    service, sleep = app.service, _asleep_after(clock, frozen, [56 * MINUTE_MS])
    started: dict[str, int] = {}

    def mark(done: str) -> None:
        awake.spend(clock, 1.5)  # 每一块醒着算 1.5 秒
        started[done] = clock.now_ms() - 1_500
        sleep(done)

    service.mark, service.monotonic = mark, awake
    assert await service.slow_round()  # 不作废：照常算、照常发
    assert await service.stats_round()

    assert publisher.blocks() == SLEPT
    ages = {e.block: e.generated_ms - started[e.block] for e in publisher.sent}
    assert ages == {name: 0 if name == frozen else 1_500 for name in SLEPT}
    (late,) = _late_logs(caplog)
    assert late == {"block": frozen, "started_ms": started[frozen],
                    "now_ms": started[frozen] + 3_361_500, "gap_s": 3361.5,
                    "awake_s": 1.5, "limit_s": 120.0}  # fmt: skip


@pytest.mark.parametrize(
    ("took_ms", "late"),
    [(18_650, False), (120_000, False), (120_001, True)],  # 第一个是实测最慢的一次从零重建
)
@pytest.mark.parametrize("slow", SLEPT)
async def test_a_merely_slow_block_keeps_the_publish_time(
    slow: str, took_ms: int, late: bool, caplog: pytest.LogCaptureFixture
) -> None:
    clock, publisher = clock_at(130_000), FakePublisher()
    app = make_app(clock, MemoryChainStore(), publisher)
    app.service.mark = _asleep_after(clock, slow, [took_ms])
    started_ms = clock.now_ms()
    await app.service.slow_round()
    if slow == "chain_sentinel_stats":
        await app.service.stats_round()
    assert publisher.last(slow).generated_ms == (started_ms if late else started_ms + took_ms)
    assert bool(_late_logs(caplog)) is late


async def test_generated_time_never_goes_backwards_across_a_sleep() -> None:
    """合着盖子时会短暂醒几次，接连几轮都可能被冻住；同一个块标的时刻只许往前走。"""
    clock, publisher = clock_at(130_000), FakePublisher()
    app = make_app(clock, MemoryChainStore(), publisher)
    sleeps = [0, 30 * MINUTE_MS, 56 * MINUTE_MS, 90_000]  # 从后往前用：先慢一轮，再连睡两轮
    app.service.mark = _asleep_after(clock, "liq_est", sleeps)
    starts: list[int] = []
    for _ in range(4):
        starts.append(clock.now_ms())
        assert await app.service.slow_round()
        clock.advance(1_000)
    for name in SLOW:
        times = [e.generated_ms for e in publisher.sent if e.block == name]
        assert times == sorted(set(times))
    times = [e.generated_ms for e in publisher.sent if e.block == "liq_est"]
    assert times == [starts[0] + 90_000, *starts[1:]]


async def test_a_block_that_failed_is_not_reported_as_late(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clock = clock_at(130_000)
    app = make_app(clock, MemoryChainStore(), FakePublisher())

    def slept(*_args: Any, **_kwargs: Any) -> Any:
        clock.advance(HOUR_MS)
        raise RuntimeError("醒来时库读不了")

    monkeypatch.setattr(outcomes_part, "aggregate", slept)
    assert not await app.service.stats_round()
    assert _late_logs(caplog) == []


async def test_database_work_does_not_block_the_event_loop() -> None:
    """每次读写库都睡 5 毫秒：在事件循环里做的话，心跳会出现几十毫秒的断档。"""

    class SlowStore:
        def __init__(self) -> None:
            self._inner, self._loop_calls = MemoryChainStore(), list[str]()
            self.calls = 0

        def __getattr__(self, name: str) -> Any:
            target = getattr(self._inner, name)

            def call(*args: Any, **kwargs: Any) -> Any:
                self.calls += 1
                try:
                    asyncio.get_running_loop()
                except RuntimeError:
                    time.sleep(0.005)
                else:
                    self._loop_calls.append(name)
                return target(*args, **kwargs)

            return call

    clock, publisher, store = clock_at(130_000), FakePublisher(), SlowStore()
    app = make_app(clock, store, publisher)
    assert app.service.parts.hl is not None
    await app.service.parts.hl.restore(clock.now_ms())
    await lanes(app)
    await app.maintenance.prune()
    await app.maintenance.queue_profiles()
    assert store.calls > 20
    assert store._loop_calls == []
    assert set(publisher.blocks()) == SEVEN
