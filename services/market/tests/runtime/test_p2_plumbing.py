"""P2 的接线：强平流落库与归类、DVOL 历史与周线的采集、可选工厂、规则与推送的装配、夹具回放。"""

from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from contract import SentinelsBlock, build_envelope, samples, sentinel_event_id
from market.config import Settings
from market.domain import HtfInterval
from market.domain_p2 import LiqBucket
from market.runtime import wiring
from market.runtime.collect import DVOL_HISTORY, CollectPlan, collect_round
from market.runtime.health import gather_health
from market.runtime.p2.calcs import Calcs, default_calcs
from market.runtime.replay import restamp
from market.runtime.sources import Sources, classify, close_sources
from market.runtime.streams import LiqIngest
from market.runtime.testing import (
    FakeDvolOptions,
    FakeLiqStream,
    FakeTradeStream,
    ManualClock,
)
from market.runtime.tuning import DAY_MS, MINUTE_MS, Tuning
from market.storage.repo import MarketRepo

from .conftest import NOW_MS, RELAY, SECRET, Venues

MINUTE = NOW_MS - NOW_MS % MINUTE_MS
LIMITS: MappingProxyType[HtfInterval, int] = MappingProxyType(
    {"1h": 30, "4h": 30, "1d": 400, "1w": 200}
)


def liq(i: int, venue: str = "binance") -> LiqBucket:
    return LiqBucket(venue, "BTC", MINUTE + i * MINUTE_MS, 1e5 * (i + 1), 5e4, 3, True, False)  # type: ignore[arg-type]


@pytest.fixture
def settings(clean_env: pytest.MonkeyPatch) -> Settings:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("RELAY_INGEST_URL", RELAY)
    return Settings()


# ---------------------------------------------------------------- 强平流
async def test_liquidation_buckets_are_stored_and_survive_a_stream_crash(
    repo: MarketRepo,
) -> None:
    stream = FakeLiqStream("binance", [liq(0), liq(1)], crash_first=True)
    ingest = LiqIngest(stream, repo, "BTC", Tuning(stream_restart_s=0.0))
    task = asyncio.ensure_future(ingest.run())
    await asyncio.wait_for(stream.drained.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    stored = repo.liq_buckets("BTC", MINUTE, MINUTE + 10 * MINUTE_MS)
    assert [(b.venue, b.open_ms, b.long_usd) for b in stored] == [
        ("binance", MINUTE, 1e5), ("binance", MINUTE + MINUTE_MS, 2e5),
    ]  # fmt: skip
    assert stream.iterations == 2  # 第一次迭代崩了，重启后照常
    assert ingest.pending == 0


async def test_liquidation_streams_are_classified_closed_and_reported_in_health(
    venues: Venues,
) -> None:
    binance, bybit = FakeLiqStream("binance", ()), FakeLiqStream("bybit", ())
    trades = FakeTradeStream("bybit", "perp", ())  # 同样有 buckets()，但它带 market：是成交流
    sources = classify([binance, venues.bybit, trades, bybit])
    assert sources.liq_streams == (binance, bybit)
    assert sources.trade_streams == (trades,)
    assert sources.rest == (venues.bybit,)

    health = [h.source for h in gather_health(sources, {})]
    assert health == ["bybit.rest", "bybit.ws", "binance.liq.ws", "bybit.liq.ws"]
    await close_sources(sources)
    assert (binance.closed, bybit.closed, trades.closed) == (1, 1, 1)


# ---------------------------------------------------------------- 采集
def plan(**overrides: Any) -> CollectPlan:
    base: dict[str, Any] = {
        "symbol": "BTC", "budget_s": 5.0, "book_depth_pct": 3.0, "htf_limits": LIMITS,
        "with_options": True, "with_macro": False, "stablecoin_days": 14,
    }  # fmt: skip
    return CollectPlan(**{**base, **overrides})


async def test_dvol_history_is_an_optional_job_that_cannot_fail_the_options_round(
    venues: Venues, repo: MarketRepo, clock: ManualClock
) -> None:
    deribit = FakeDvolOptions("deribit", clock)
    sources = Sources(options=deribit)

    report = await collect_round(sources, repo, clock, plan(dvol_history_days=366.0), Tuning())
    assert report.errors == {}
    assert report.optional_done == {DVOL_HISTORY}
    (call,) = deribit.called("fetch_dvol_history")
    assert call[1:] == (NOW_MS - 366 * DAY_MS, NOW_MS)
    daily = [p for p in repo.dvol_points("BTC", 0, NOW_MS + 1) if p.ts_ms % DAY_MS == 0]
    assert len(daily) == 366
    assert repo.latest_dvol("BTC") is not None

    deribit.fail = {"fetch_dvol_history"}
    report = await collect_round(sources, repo, clock, plan(dvol_history_days=366.0), Tuning())
    assert report.errors == {}  # 历史拉不到：期权这一轮不算失败，下一轮再试
    assert report.optional_done == frozenset()

    quiet = await collect_round(sources, repo, clock, plan(), Tuning())  # 没到期就不拉
    assert quiet.optional_done == frozenset()
    assert len(deribit.called("fetch_dvol_history")) == 2

    plain = await collect_round(  # 采集器不支持历史接口：跳过
        Sources(options=venues.deribit), repo, clock, plan(dvol_history_days=366.0), Tuning()
    )
    assert (dict(plain.errors), plain.optional_done) == ({}, frozenset())


async def test_weekly_bars_are_collected_and_a_forced_round_refetches_longer_history(
    venues: Venues, repo: MarketRepo, clock: ManualClock
) -> None:
    sources = Sources(rest=(venues.binance,))
    await collect_round(sources, repo, clock, plan(with_options=False), Tuning())
    fetched = {call[1]: call[2] for call in venues.binance.called("fetch_klines_htf")}
    assert fetched == {"1h": 30, "4h": 30, "1d": 400, "1w": 200}
    assert len(repo.bars_htf("binance", "perp", "BTC", "1w", 500)) == 200

    await collect_round(sources, repo, clock, plan(with_options=False), Tuning())
    assert len(venues.binance.called("fetch_klines_htf")) == 4  # 没有新的一根就不重拉

    await collect_round(sources, repo, clock, plan(with_options=False, htf_force=True), Tuning())
    assert (
        len(venues.binance.called("fetch_klines_htf")) == 8
    )  # P2 首轮：库里的根数可能不够，强制拉


# ---------------------------------------------------------------- 装配
def test_optional_factories_are_skipped_with_a_warning_until_they_exist(
    settings: Settings, clock: ManualClock, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    module = types.ModuleType("fake_liq")
    module.liq_stream = lambda s, clock: FakeLiqStream("binance", ())  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fake_liq", module)
    optional = (
        wiring.Factory("fake_liq", "liq_stream", False),
        wiring.Factory("fake_liq", "not_written_yet", False),
        wiring.Factory("fake_liq_missing", "liq_stream", False),
    )
    sources = wiring.build_sources(settings, clock, factories=(), optional=optional)
    assert [s.venue for s in sources.liq_streams] == ["binance"]
    missing = [r.__dict__["ctx"]["factory"] for r in caplog.records
               if r.getMessage() == "optional_collector_missing"]  # fmt: skip
    assert missing == ["not_written_yet", "liq_stream"]
    assert "collector_build_failed" not in caplog.text  # 还没落地不算故障


def test_default_p2_factory_table_points_at_importable_callables() -> None:
    """强平流工厂表只做静态核对（能导入、可调用），不在单测里建真实连接。"""
    import importlib

    for factory in wiring.P2_COLLECTOR_FACTORIES:
        function = getattr(importlib.import_module(factory.module), factory.name)
        assert callable(function), factory
        assert factory.clock_keyword is False


def test_p2_rules_load_from_the_packaged_files(settings: Settings) -> None:
    rules = wiring.load_p2_rules(settings)
    assert rules.structure.rule_version
    assert rules.sentinels.rule_version
    assert rules.sentinels.engine.retention_days > 0
    assert rules.macro is not None
    assert rules.macro.rule_version != rules.sentinels.rule_version


def test_default_calcs_is_a_complete_assembly_of_the_real_entry_points() -> None:
    calcs = default_calcs()
    assert isinstance(calcs, Calcs)
    assert len(calcs.registry.specs) > 0
    assert all(callable(getattr(calcs, name)) for name in Calcs.__dataclass_fields__
               if not name.endswith("registry"))  # fmt: skip
    macro_ids = {spec.rule_id for spec in calcs.macro_registry.specs}
    assert macro_ids == {
        "macro_upcoming", "macro_reaction", "onchain_loss", "stablecoin_shift",
    }  # fmt: skip
    assert not macro_ids & {spec.rule_id for spec in calcs.registry.specs}


def test_dispatcher_is_only_built_when_a_channel_is_configured(
    settings: Settings, repo: MarketRepo, clock: ManualClock, sentinel_cfg: Any,
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    from market.notify import dispatcher as real

    assert wiring.build_dispatcher(settings, repo, sentinel_cfg, clock) is None  # 一个渠道都没配

    built: list[tuple[Any, ...]] = []

    class Channel:
        name = "telegram"

    class FakeDispatcher:
        def __init__(self, channels: Any, store: Any, cfg: Any, severity: Any, **kw: Any) -> None:
            built.append((channels, store, cfg, severity, sorted(kw)))

    monkeypatch.setattr(real, "build_channels", lambda s: (Channel(),))
    monkeypatch.setattr(real, "Dispatcher", FakeDispatcher)
    made: object = wiring.build_dispatcher(settings, repo, sentinel_cfg, clock)
    assert isinstance(made, FakeDispatcher)
    assert built[0][1:] == (repo, sentinel_cfg, settings.notify_min_severity, ["now_ms", "sleep"])

    def broken(s: Settings) -> Any:
        raise ValueError("渠道配置不完整")

    monkeypatch.setattr(real, "build_channels", broken)
    assert wiring.build_dispatcher(settings, repo, sentinel_cfg, clock) is None  # 装不起来就不推
    assert "notify_build_failed" in caplog.text


# ---------------------------------------------------------------- 夹具回放
def test_restamp_recomputes_event_ids_and_keeps_the_stream_ordered() -> None:
    block = samples.build_sentinels_block()
    assert len(block.events) >= 2
    envelope = build_envelope("sentinels", block, generated_ms=NOW_MS, cadence_s=60)
    delta = 7 * DAY_MS + 12_345

    moved = restamp(envelope, now_ms=NOW_MS + delta).payload

    assert isinstance(moved, SentinelsBlock)
    before = {e.dedup_key: e for e in block.events}
    for event in moved.events:
        assert event.ts_ms == before[event.dedup_key].ts_ms + delta
        assert event.id == sentinel_event_id(event.dedup_key, event.ts_ms)  # id 由键与时刻决定
    order = [(-e.ts_ms, e.id) for e in moved.events]
    assert order == sorted(order)
    kept = restamp(envelope, now_ms=NOW_MS + delta, keep_times=True).payload
    assert kept == block


def test_restamp_shifts_the_moments_inside_range_and_pivots_blocks() -> None:
    delta = 3 * DAY_MS
    ranges = samples.build_range_block()
    moved = restamp(
        build_envelope("range", ranges, generated_ms=NOW_MS, cadence_s=60), now_ms=NOW_MS + delta
    ).payload
    assert ranges.range_4h.start_ms is not None
    assert moved.range_4h.start_ms == ranges.range_4h.start_ms + delta
    pivots = samples.build_pivots_block()
    shifted = restamp(
        build_envelope("pivots", pivots, generated_ms=NOW_MS, cadence_s=900), now_ms=NOW_MS + delta
    ).payload
    first, again = pivots.levels[0].confirmed[0], shifted.levels[0].confirmed[0]
    assert (again.extreme_ms, again.confirmed_ms) == (
        first.extreme_ms + delta, first.confirmed_ms + delta,
    )  # fmt: skip


def test_fixture_directory_has_all_nine_blocks() -> None:
    from market.runtime.replay import REPLAY_BLOCKS, load_fixture_envelopes

    fixtures = Path(__file__).resolve().parents[4] / "tests" / "fixtures" / "contract"
    assert [e.block for e in load_fixture_envelopes(fixtures)] == list(REPLAY_BLOCKS)
