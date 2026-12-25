"""`run` / `once` 接上 P2 之后：重建、九个块、强平流任务、新事件交给推送、停机收尾。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from contract import samples
from market.config import Settings
from market.domain import Bar1m, MarketKind, OiSnap, Venue
from market.domain_p2 import LiqBucket
from market.rules.structure_model import StructureRules
from market.runtime import backfill, cli, compute, cycle, wiring
from market.runtime.p2.bootstrap import Bootstrap
from market.runtime.testing import (
    BASE_PRICE,
    FakeLiqStream,
    FakePerpVenue,
    FakePriceStream,
    FakeTradeStream,
    ManualClock,
)
from market.runtime.tuning import DAY_MS, Tuning, floor_minute
from market.storage.repo import open_repo

from .conftest import NOW_MS, RELAY, SECRET, CalcSpy, Relay, Venues
from .p2_fakes import LIQ_USD, MIN, T0, FakeCalcs, seed_bars
from .test_notify_ops import FakeDispatcher

TUNING = Tuning(catchup_max_min=30, stream_restart_s=0.01, notify_close_s=0.5)
NINE = ["options", "derivatives", "structure", "market", "range", "pivots", "sentinels",
        "ladder", "macro"]  # fmt: skip


@pytest.fixture
def settings(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> Settings:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("RELAY_INGEST_URL", RELAY)
    clean_env.setenv("MARKET_DB_URL", f"sqlite:///{tmp_path / 'market.db'}")
    clean_env.setenv("MARKET_STATUS_PATH", str(tmp_path / "market.status.json"))
    clean_env.setenv("MARKET_BACKFILL_DAYS", "1")
    clean_env.setenv("MARKET_INTERVAL_S", "1")
    clean_env.setenv("MARKET_PUBLISH_RETRIES", "0")
    clean_env.setenv("MARKET_PRICE_PUSH_INTERVAL_S", "0.02")
    # 这里只看 P2 的九个块；P4 接上之后多出来的块在 test_p4_cycle.py 里测。
    clean_env.setenv("MARKET_P4_ENABLED", "false")
    made = Settings()
    store = open_repo(made.db_url)
    seed_bars(store, (NOW_MS - T0) // MIN)
    store.close()
    return made


@pytest.fixture
def once_settings(settings: Settings) -> Settings:
    """只跑一轮时用：整轮的时间预算按主周期算，1 秒的周期在机器忙时不够，会有块按设计被跳过。"""
    return settings.model_copy(update={"interval_s": 60})


@pytest.fixture
def fake_p2(
    calcs: CalcSpy, monkeypatch: pytest.MonkeyPatch, structure_rules: StructureRules
) -> FakeCalcs:
    """把装配处延迟导入的真实计算器换成替身；梯度图替身能接 P2 的输入。"""
    fake = FakeCalcs(structure_rules)
    monkeypatch.setattr(wiring, "default_calcs", fake.calcs)

    def ladder(price: Any, structure: Any, options: Any, deriv: Any, rules: Any,
               version: str, extras: Any = None) -> Any:  # fmt: skip
        return samples.build_ladder_block()

    monkeypatch.setattr(compute, "build_ladder_block", ladder)

    def unhurried(reader: Any, request: Any) -> Any:
        """主周期只有 1 秒，机器忙时会有块因超出本轮预算按设计被跳过；这里不测预算。"""
        return compute.compute_blocks(reader, replace(request, over_budget=lambda: False))

    monkeypatch.setattr(cycle, "compute_blocks", unhurried)
    return fake


def burst() -> LiqBucket:
    return LiqBucket("binance", "BTC", floor_minute(NOW_MS), LIQ_USD * 3, 0.0, 9, True, False)


async def test_once_waits_for_the_rebuild_and_publishes_all_nine_blocks(
    once_settings: Settings, fake_p2: FakeCalcs, venues: Venues, clock: ManualClock, relay: Relay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    dispatcher = FakeDispatcher()
    monkeypatch.setattr(cli, "build_dispatcher", lambda *args: dispatcher)
    liq = FakeLiqStream("binance", [burst()])
    idle = FakeTradeStream("bybit", "perp", ())
    sources = replace(
        venues.sources(), trade_streams=(idle,), price_stream=FakePriceStream(),
        liq_streams=(liq,),
    )  # fmt: skip

    code = await cli.serve(
        once_settings, forever=False, clock=clock, sources=sources, tuning=TUNING
    )

    assert code == cli.EXIT_OK
    assert relay.names() == NINE
    assert (liq.iterations, liq.closed) == (0, 1)  # 只跑一轮：不启动强平流，但照常关闭
    health = [h["source"] for h in relay.last("market")["payload"]["data_health"]]
    assert not [source for source in health if source.endswith(".ws")]
    assert dispatcher.queued == []  # 重建出来的历史事件不外推
    assert (dispatcher.runs, dispatcher.closed) == (1, 1)  # 推送任务起过，也收尾了


async def test_run_ingests_liquidations_pushes_the_new_event_and_shuts_down_cleanly(
    settings: Settings, fake_p2: FakeCalcs, venues: Venues, clock: ManualClock, relay: Relay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    dispatcher = FakeDispatcher(close="hang")  # 推送卡住：`run()` 不消费，收尾也不返回
    monkeypatch.setattr(cli, "build_dispatcher", lambda *args: dispatcher)
    liq = FakeLiqStream("binance", [burst()])
    sources = replace(venues.sources(), liq_streams=(liq,))
    stop = asyncio.Event()
    task = asyncio.ensure_future(
        cli.serve(settings, forever=True, clock=clock, stop=stop, sources=sources, tuning=TUNING)
    )

    def pushed() -> bool:
        return any(e.rule_id == "liq_burst" for e in dispatcher.queued)

    # 第一轮只有 P1 的块（状态在后台重建），之后的轮次出 P2 的块；主循环不受卡住的推送影响
    await asyncio.wait_for(relay.until(lambda: "sentinels" in relay.names() and pushed()), 60)
    first_p2 = relay.names().index("range")
    assert set(relay.names()[:first_p2]) >= {"market", "ladder"}
    newest = relay.last("sentinels")["payload"]["events"][0]
    assert newest["rule_id"] == "liq_burst"
    health = [h["source"] for h in relay.last("market")["payload"]["data_health"]]
    assert "binance.liq.ws" in health
    seen = len(relay.blocks)
    await asyncio.wait_for(relay.until(lambda: len(relay.blocks) > seen), 10)  # 还在一轮轮地出

    stop.set()
    assert await asyncio.wait_for(task, timeout=10) == cli.EXIT_OK  # 收尾卡住也只等到点
    assert [e.rule_id for e in dispatcher.queued].count("liq_burst") == 1  # 之后的轮次不重发
    assert (dispatcher.runs, dispatcher.closed, liq.closed) == (1, 1, 1)
    reopened = open_repo(settings.db_url)
    try:
        assert reopened.liq_buckets("BTC", 0, NOW_MS + MIN)[0].long_usd == LIQ_USD * 3
        assert reopened.load_calc_state("runtime:meta") is not None  # 状态落库了，下次接着算
    finally:
        reopened.close()


async def test_run_holds_the_rebuild_until_the_first_backfill_pass_is_over(
    settings: Settings, fake_p2: FakeCalcs, venues: Venues, clock: ManualClock, relay: Relay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """重启时库里有个缺口（停机太久）：先让回补把它填上，再用完整的历史重建状态。"""
    monkeypatch.setattr(cli, "build_dispatcher", lambda *args: None)
    release = asyncio.Event()
    real_backfill = backfill.run_backfill

    async def slow_backfill(*args: Any, **kwargs: Any) -> Any:
        await release.wait()
        return await real_backfill(*args, **kwargs)

    monkeypatch.setattr(cli, "run_backfill", slow_backfill)
    stop = asyncio.Event()
    task = asyncio.ensure_future(
        cli.serve(
            settings, forever=True, clock=clock, stop=stop, sources=venues.sources(),
            tuning=TUNING,
        )
    )  # fmt: skip

    # 回补还没跑完：主循环照常一轮轮出 P1 的块，P2 的块一个都不出
    await asyncio.wait_for(relay.until(lambda: relay.names().count("market") >= 3), 60)
    assert not {"range", "pivots", "sentinels"} & set(relay.names())

    release.set()
    await asyncio.wait_for(relay.until(lambda: "range" in relay.names()), 60)
    stop.set()
    assert await asyncio.wait_for(task, timeout=60) == cli.EXIT_OK


async def test_older_history_does_not_hold_up_the_p2_blocks(
    settings: Settings, fake_p2: FakeCalcs, venues: Venues, clock: ManualClock, relay: Relay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """回补天数加长之后，多出来的那段怎么也拉不完：近段补齐就照常准备 P2 的状态、照常出块。"""
    monkeypatch.setattr(cli, "build_dispatcher", lambda *args: None)
    asked = asyncio.Event()

    class SlowOlder(FakePerpVenue):
        async def fetch_klines_1m(
            self, market: MarketKind, symbol: str, start_ms: int, end_ms: int
        ) -> list[Bar1m]:
            if start_ms < NOW_MS - 2 * DAY_MS:
                asked.set()
                await asyncio.Event().wait()
            return await super().fetch_klines_1m(market, symbol, start_ms, end_ms)

    bybit = SlowOlder("bybit", clock)
    rest = tuple(bybit if item.venue == "bybit" else item for item in venues.sources().rest)
    stop = asyncio.Event()
    task = asyncio.ensure_future(
        cli.serve(
            settings.model_copy(update={"backfill_days": 4}), forever=True, clock=clock, stop=stop,
            sources=replace(venues.sources(), rest=rest),
            tuning=replace(TUNING, backfill_gate_days=1),
        )
    )  # fmt: skip
    await asyncio.wait_for(relay.until(lambda: "range" in relay.names()), 60)
    await asyncio.wait_for(asked.wait(), 60)
    seen = relay.names().count("range")
    await asyncio.wait_for(relay.until(lambda: relay.names().count("range") > seen), 60)
    stop.set()
    assert await asyncio.wait_for(task, timeout=60) == cli.EXIT_OK


async def test_run_fills_oi_history_before_the_rebuild_and_remembers_exchange_gaps(
    settings: Settings, fake_p2: FakeCalcs, venues: Venues, clock: ManualClock, relay: Relay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """K 线、未平仓量历史都补完才准备 P2 的状态；每一遍都用同一份「源头就缺」的记忆。"""
    monkeypatch.setattr(cli, "build_dispatcher", lambda *args: None)
    release = asyncio.Event()
    twice = asyncio.Event()
    memories: list[object] = []
    real_backfill = backfill.run_backfill

    async def spy(*args: Any, **kwargs: Any) -> Any:
        memories.append(kwargs["gaps"])
        if len(memories) >= 2:
            twice.set()
        return await real_backfill(*args, **kwargs)

    class WithHistory(FakePerpVenue):
        async def fetch_oi_history(
            self, symbol: str, start_ms: int, end_ms: int, period: str
        ) -> list[OiSnap]:
            await release.wait()
            step = {"5m": 5 * MIN, "1h": 60 * MIN}[period]
            first = -(-start_ms // step) * step
            size = 1000.0
            return [
                OiSnap(self.venue, symbol, ts, size, size * BASE_PRICE)
                for ts in range(first, end_ms, step)
            ]

    monkeypatch.setattr(cli, "run_backfill", spy)
    bybit = WithHistory("bybit", clock)
    rest = tuple(bybit if item.venue == "bybit" else item for item in venues.sources().rest)
    stop = asyncio.Event()
    task = asyncio.ensure_future(
        cli.serve(
            settings, forever=True, clock=clock, stop=stop,
            sources=replace(venues.sources(), rest=rest),
            tuning=replace(TUNING, backfill_interval_s=0.05),
        )
    )  # fmt: skip
    await asyncio.wait_for(relay.until(lambda: relay.names().count("market") >= 3), 60)
    assert "range" not in relay.names()

    release.set()
    await asyncio.wait_for(relay.until(lambda: "range" in relay.names()), 60)
    await asyncio.wait_for(twice.wait(), 60)
    stop.set()
    assert await asyncio.wait_for(task, timeout=60) == cli.EXIT_OK
    assert len({id(memory) for memory in memories}) == 1
    reopened = open_repo(settings.db_url)
    try:
        seeded = [
            snap for snap in reopened.oi_snaps("bybit", "BTC", 0, NOW_MS)
            if snap.ts_ms % (5 * MIN) == 0
        ]  # fmt: skip
    finally:
        reopened.close()
    assert len(seeded) > 900


async def test_serve_without_p2_behaves_exactly_as_before(
    once_settings: Settings, calcs: CalcSpy, venues: Venues, clock: ManualClock, relay: Relay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    def forbidden(*args: Any) -> Any:
        raise AssertionError("关掉 P2 时不该碰推送")

    monkeypatch.setattr(cli, "build_dispatcher", forbidden)
    tuning = replace(TUNING, p2_enabled=False)
    code = await cli.serve(
        once_settings, forever=False, clock=clock, sources=venues.sources(), tuning=tuning
    )
    assert code == cli.EXIT_OK
    assert relay.names() == ["options", "derivatives", "structure", "market", "ladder", "macro"]


async def test_serve_runs_without_any_push_channel(
    once_settings: Settings, fake_p2: FakeCalcs, venues: Venues, clock: ManualClock, relay: Relay
) -> None:
    """一个渠道都没配（真实的装配入口返回 None）：P2 照常出块，只是不推。"""
    code = await cli.serve(
        once_settings, forever=False, clock=clock, sources=venues.sources(), tuning=TUNING
    )
    assert code == cli.EXIT_OK
    assert relay.names() == NINE


async def test_run_rebuilds_when_open_interest_arrives_late(
    settings: Settings, fake_p2: FakeCalcs, venues: Venues, clock: ManualClock, relay: Relay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """未平仓量回补与状态重建真的接上了：写进状态走过的 4H 边界，就从零重建一次。"""
    monkeypatch.setattr(cli, "build_dispatcher", lambda *args: None)
    told: list[Callable[[Venue, Sequence[int]], None]] = []
    restores: list[bool] = []
    real_restore = Bootstrap.restore

    class SilentSeeder:
        def __init__(self, *args: Any, filled: Callable[[Venue, Sequence[int]], None]) -> None:
            told.append(filled)

        async def run(self) -> tuple[Venue, ...]:
            return ()

    def spied_restore(self: Bootstrap, *args: Any, fresh: bool = False, **kwargs: Any) -> Any:
        restores.append(fresh)
        return real_restore(self, *args, fresh=fresh, **kwargs)

    monkeypatch.setattr(cli, "OiSeeder", SilentSeeder)
    monkeypatch.setattr(Bootstrap, "restore", spied_restore)
    stop = asyncio.Event()
    task = asyncio.ensure_future(
        cli.serve(
            settings, forever=True, clock=clock, stop=stop, sources=venues.sources(),
            tuning=TUNING,
        )
    )  # fmt: skip
    await asyncio.wait_for(relay.until(lambda: "range" in relay.names()), 60)
    (filled,) = told
    filled("bybit", [NOW_MS // (240 * MIN) * 240 * MIN])
    await asyncio.wait_for(relay.until(lambda: len(restores) == 2), 60)
    stop.set()
    assert await asyncio.wait_for(task, timeout=60) == cli.EXIT_OK
    assert restores == [False, True]


async def test_run_backfills_again_after_a_sleep_before_catching_up(
    settings: Settings, fake_p2: FakeCalcs, venues: Venues, clock: ManualClock, relay: Relay,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """睡了 3 小时，每轮增量只拉 30 分钟：剩下的由立刻补跑的那一遍填上，之后才补算状态。"""
    monkeypatch.setattr(cli, "build_dispatcher", lambda *args: None)
    steps: list[str] = []
    real_backfill, real_restore = backfill.run_backfill, Bootstrap.restore

    async def spied_backfill(*args: Any, **kwargs: Any) -> Any:
        report = await real_backfill(*args, **kwargs)
        steps.append("backfill")
        return report

    def spied_restore(self: Bootstrap, *args: Any, **kwargs: Any) -> Any:
        steps.append("restore")
        return real_restore(self, *args, **kwargs)

    monkeypatch.setattr(cli, "run_backfill", spied_backfill)
    monkeypatch.setattr(Bootstrap, "restore", spied_restore)
    stop = asyncio.Event()
    task = asyncio.ensure_future(
        cli.serve(
            settings, forever=True, clock=clock, stop=stop, sources=venues.sources(),
            tuning=TUNING,
        )
    )  # fmt: skip
    await asyncio.wait_for(relay.until(lambda: "range" in relay.names()), 60)
    clock.advance(180 * MIN)
    await asyncio.wait_for(relay.until(lambda: len(steps) >= 4), 60)
    seen = relay.names().count("range")
    await asyncio.wait_for(relay.until(lambda: relay.names().count("range") > seen), 60)
    stop.set()
    assert await asyncio.wait_for(task, timeout=60) == cli.EXIT_OK
    assert steps == ["backfill", "restore", "backfill", "restore"]
    with closing(open_repo(settings.db_url)) as store:
        slept_ms = floor_minute(NOW_MS)
        assert store.count_bars_1m("binance", "perp", "BTC", slept_ms, slept_ms + 180 * MIN) == 180
