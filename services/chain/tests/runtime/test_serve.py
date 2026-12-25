"""`run` / `once` 的生命周期：真的运行器与库、假的数据源，中继由 respx 拦截。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from chain.collectors import cex as cex_sources
from chain.domain import HlLeaderRow, HlTrade, StreamGap
from chain.errors import RuleFileError
from chain.runtime import states, wiring
from chain.runtime.notify_ops import NotifyRunner, undelivered_events
from chain.runtime.parts import Sources
from chain.runtime.prune_watch import PRUNE_OK_KEY
from chain.runtime.serve import serve
from chain.runtime.service import Service
from chain.runtime.tuning import Tuning
from chain.storage import open_store
from chain.testing import (
    FakeHlInfo,
    FakeHlStream,
    FakeLeaderboard,
    ManualClock,
    MemoryChainStore,
    make_account,
    make_ctx,
    make_leader_row,
    make_position,
    make_settings,
    make_trade,
    synthetic_address,
)
from common.clock import SystemClock
from contract import SentinelEvent
from contract.samples.chain_sentinels_sample import build_chain_sentinels_block

from .harness import FAST, clock_at, make_sources
from .test_cex_pipeline import cell

RELAY = "http://relay.test:8081"


def now_clock() -> ManualClock:
    """`run` 用真时钟睡眠，假数据源的时刻取现在就行。"""
    return ManualClock(SystemClock().now_ms())


class LateTradeStream(FakeHlStream):
    """同一笔成交反复来：普查认识那个地址之前的都不记，认识之后按 tid 去重只剩一笔。"""

    async def trades(self, symbol: str) -> AsyncIterator[HlTrade | StreamGap]:
        trade = make_trade(1, 1, 9, 5.0, ts_ms=self.clock.now_ms() + 1_300)
        while True:
            await asyncio.sleep(0.2)
            yield trade


def hl_sources(clock: ManualClock, big: Sequence[Any] = ()) -> Sources:
    """排行榜两个地址，其中一个有仓位；成交流里来一笔它的加仓。"""
    sources = make_sources(clock, big=big)
    assert sources.hl is not None
    stream = LateTradeStream(clock)
    sources = replace(sources, hl=replace(sources.hl, stream=stream))
    assert sources.hl is not None
    info, board = sources.hl.info, sources.hl.leaderboard
    assert isinstance(info, FakeHlInfo)
    assert isinstance(board, FakeLeaderboard)
    rows: tuple[HlLeaderRow, ...] = (make_leader_row(1), make_leader_row(2))
    board.rows = rows
    held = make_position(1, 150, ts_ms=clock.now_ms())
    info.accounts[synthetic_address(1)] = make_account(1, held, ts_ms=clock.now_ms())
    stream.ctx_items = (make_ctx(oi_base=160, ts_ms=clock.now_ms()),)
    return sources


def settings_for(tmp_path: Path, **overrides: Any) -> Any:
    fields = {
        "db_url": f"sqlite:///{tmp_path / 'chain.db'}", "status_path": tmp_path / "status.json",
        "relay_ingest_url": RELAY, "publish_retries": 0, "interval_s": 1, **overrides,
    }  # fmt: skip
    return make_settings(**fields)


def names() -> set[str]:
    """中继收到过哪些块。"""
    return {call.request.url.path.rsplit("/", 1)[-1] for call in respx.calls}


@respx.mock
async def test_once_publishes_every_block_and_leaves_state(tmp_path: Path) -> None:
    respx.post(url__startswith=f"{RELAY}/ingest/blocks/").mock(httpx.Response(200))
    clock = now_clock()
    settings = settings_for(tmp_path)
    tuning = Tuning(once_budget_weight=24)
    ok = await serve(settings, forever=False, clock=clock, sources=hl_sources(clock), tuning=tuning)
    assert ok
    assert names() == {
        "hl_positions", "cex_positions", "liq_est", "panorama", "chain_ladder", "chain_sentinels",
        "chain_sentinel_stats",
    }  # fmt: skip
    store = open_store(settings.db_url)
    assert store.positions("BTC")[0].size_base == 150
    assert store.load_calc_state(states.KEY_MOVES) is not None
    assert store.get_meta(PRUNE_OK_KEY) is None, "只跑一轮的不清理，不给它设起点"
    store.close()
    assert json.loads((tmp_path / "status.json").read_text())["published_ms"] == clock.now_ms()


@respx.mock
async def test_once_fails_when_only_the_stats_block_is_refused(tmp_path: Path) -> None:
    respx.post(f"{RELAY}/ingest/blocks/chain_sentinel_stats").mock(httpx.Response(404))
    respx.post(url__startswith=f"{RELAY}/ingest/blocks/").mock(httpx.Response(200))
    clock = now_clock()
    settings = settings_for(tmp_path, hl_enabled=False)
    sources = make_sources(clock, hl=False)
    assert not await serve(settings, forever=False, clock=clock, sources=sources, tuning=FAST)


async def test_bad_outcome_rules_stop_the_service_before_the_database_is_touched(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "rules"
    folder.mkdir()
    (folder / "outcomes_v1.json").write_text("{}", encoding="utf-8")
    settings, clock = settings_for(tmp_path, rules_dir=folder), now_clock()
    with pytest.raises(RuleFileError):
        await serve(settings, forever=False, clock=clock, sources=make_sources(clock))
    assert not (tmp_path / "chain.db").exists()


@respx.mock
async def test_once_reports_failure_when_the_relay_is_down(tmp_path: Path) -> None:
    respx.post(url__startswith=RELAY).mock(side_effect=httpx.ConnectError("拒绝连接"))
    clock = now_clock()
    sources = make_sources(clock, hl=False)
    settings = settings_for(tmp_path, hl_enabled=False)
    assert not await serve(settings, forever=False, clock=clock, sources=sources, tuning=FAST)
    assert all(source.base.closed for source in sources.cex)  # type: ignore[attr-defined]


@respx.mock
async def test_run_collects_publishes_and_stops_cleanly(tmp_path: Path) -> None:
    respx.post(url__startswith=f"{RELAY}/ingest/blocks/").mock(httpx.Response(200))
    clock, stop = now_clock(), asyncio.Event()
    sources = hl_sources(clock, big=(cell(clock.now_ms() // 60_000 - 1),))
    settings = settings_for(tmp_path)
    task = asyncio.create_task(
        serve(settings, forever=True, clock=clock, stop=stop, sources=sources, tuning=FAST)
    )
    store = open_store(settings.db_url)

    def all_in() -> bool:
        """块都发过，后台几条采集线也都落了库。"""
        return bool(
            len(names()) == 7 and len(respx.calls) > 12
            and store.tracked_trades("BTC", 0, 2**60) and store.positions("BTC")
            and store.big_trades("BTC", 0, 2**60)
            and len(store.oi_points("binance", "BTC", "5m", 0, 2**60)) > 8_000
        )  # fmt: skip

    deadline = time.monotonic() + 60
    while not all_in() and not task.done() and time.monotonic() < deadline:  # noqa: ASYNC110 状态在库里，没有事件可等
        await asyncio.sleep(0.05)
    stop.set()
    assert await asyncio.wait_for(task, 30)
    assert len(names()) == 7
    sent = [call.request.url.path.rsplit("/", 1)[-1] for call in respx.calls]
    assert sent.count("chain_sentinels") > sent.count("chain_sentinel_stats") == 1, "15 分钟一轮"
    assert [t.tid for t in store.tracked_trades("BTC", 0, 2**60)] == [1]
    assert store.positions("BTC")
    assert len(store.big_trades("BTC", 0, 2**60)) == 1
    assert len(store.oi_points("binance", "BTC", "5m", 0, 2**60)) > 8_000
    assert store.get_meta(PRUNE_OK_KEY) == str(clock.now_ms()), "从没记过的，启动时设为起点"
    store.close()
    assert sources.hl is not None
    assert sources.hl.stream.base.closed == 1  # type: ignore[attr-defined]


@respx.mock
async def test_stop_waits_for_the_round_in_flight(tmp_path: Path) -> None:
    """停机信号来时正在发布：那一轮要发完，而不是被砍断。"""
    started, finished = asyncio.Event(), []

    async def slow(request: httpx.Request) -> httpx.Response:
        started.set()
        await asyncio.sleep(0.1)
        finished.append(request.url.path)
        return httpx.Response(200)

    respx.post(url__startswith=f"{RELAY}/ingest/blocks/").mock(side_effect=slow)
    clock, stop = now_clock(), asyncio.Event()
    settings = settings_for(tmp_path, hl_enabled=False, interval_s=30)
    sources = make_sources(clock, hl=False)
    task = asyncio.create_task(
        serve(settings, forever=True, clock=clock, stop=stop, sources=sources, tuning=FAST)
    )
    await asyncio.wait_for(started.wait(), 60)
    stop.set()
    assert await asyncio.wait_for(task, 10)
    assert "/ingest/blocks/chain_sentinels" in finished


@pytest.mark.parametrize("lane", ["fast_round", "stats_round"])
@respx.mock
async def test_stuck_round_is_abandoned_after_the_drain_limit(
    lane: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = asyncio.Event()

    async def stuck(_self: Any) -> bool:
        entered.set()
        await asyncio.Event().wait()
        return True

    monkeypatch.setattr(Service, lane, stuck)
    clock, stop = now_clock(), asyncio.Event()
    respx.post(url__startswith=RELAY).mock(httpx.Response(200))
    task = asyncio.create_task(
        serve(
            settings_for(tmp_path, hl_enabled=False), forever=True, clock=clock, stop=stop,
            sources=make_sources(clock, hl=False),
            tuning=Tuning(drain_s=0.05, close_step_s=1.0),
        )
    )  # fmt: skip
    await asyncio.wait_for(entered.wait(), 5)
    stop.set()
    assert await asyncio.wait_for(task, 5)


# ---------------------------------------------------------------- 推送的外壳
class FakeDispatcher:
    def __init__(self, crash: bool = False) -> None:
        self.submitted: list[SentinelEvent] = []
        self.crash, self.runs, self.closed = crash, 0, 0
        self.running = asyncio.Event()

    def submit(self, events: Sequence[SentinelEvent]) -> int:
        self.submitted.extend(events)
        return len(events)

    async def run(self) -> None:
        self.runs += 1
        if self.crash and self.runs == 1:
            raise RuntimeError("推送崩了")
        self.running.set()
        await asyncio.Event().wait()

    async def aclose(self) -> None:
        self.closed += 1
        if self.crash:
            await asyncio.Event().wait()

    def health(self) -> Any:
        raise RuntimeError("取不到")


async def test_notify_runner_recovers_restarts_and_closes() -> None:
    events = build_chain_sentinels_block().events[:2]
    dispatcher = FakeDispatcher(crash=True)
    runner = NotifyRunner(dispatcher, restart_s=0.001, close_s=0.01, recover=lambda: events)
    task = asyncio.create_task(runner.run())
    await asyncio.wait_for(dispatcher.running.wait(), 2)
    assert dispatcher.submitted == list(events)
    assert dispatcher.runs == 2
    assert runner.health() == ()
    await runner.aclose()
    assert dispatcher.closed == 1
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_failed_recovery_does_not_block_pushing() -> None:
    def broken() -> Sequence[SentinelEvent]:
        raise RuntimeError("读库失败")

    dispatcher = FakeDispatcher()
    runner = NotifyRunner(dispatcher, restart_s=0.001, close_s=1, recover=broken)
    task = asyncio.create_task(runner.run())
    await asyncio.wait_for(dispatcher.running.wait(), 2)
    await runner.aclose()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def test_undelivered_scan_finds_events_without_records() -> None:
    from chain.domain import Delivery

    store = MemoryChainStore()
    events = build_chain_sentinels_block().events[:2]
    store.insert_sentinel_events(events)
    now_ms = max(e.ts_ms for e in events) + 1
    window = now_ms - min(e.ts_ms for e in events) + 1
    store.record_delivery(Delivery(events[0].id, "telegram", "sent", 1, now_ms, None))
    left = undelivered_events(store, ("telegram",), now_ms=now_ms, window_ms=window)
    assert [e.id for e in left] == [events[1].id]
    both = undelivered_events(store, ("telegram", "feishu"), now_ms=now_ms, window_ms=window)
    assert len(both) == 2


def test_undelivered_scan_leaves_out_late_events(caplog: pytest.LogCaptureFixture) -> None:
    """落了库、还没来得及记「不推」就崩了：重启后的补发扫描也不能把几小时前的成交推出去。"""
    from chain.domain import Delivery

    store = MemoryChainStore()
    fresh, old, known = build_chain_sentinels_block().events[:3]
    old = old.model_copy(update={"dedup_key": f"{old.dedup_key}:late"})
    known = known.model_copy(update={"dedup_key": f"{known.dedup_key}:late"})
    store.insert_sentinel_events([fresh, old, known])
    now_ms = max(e.ts_ms for e in (fresh, old, known)) + 1
    store.record_delivery(Delivery(known.id, "telegram", "skipped", 0, now_ms, "迟到"))
    caplog.set_level("INFO")
    left = undelivered_events(store, ("telegram",), now_ms=now_ms, window_ms=now_ms)
    assert [e.id for e in left] == [fresh.id]
    (skipped,) = [r.ctx for r in caplog.records  # type: ignore[attr-defined]
                  if r.getMessage() == "notify_recover_late_skipped"]  # fmt: skip
    assert skipped == {"now_ms": now_ms, "window_ms": now_ms, "event_ids": [old.id]}


# ---------------------------------------------------------------- 装配
async def test_real_sources_build_without_network_and_isolate_failures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from chain.testing import default_rules

    real = cex_sources.build_cex_collectors

    def flaky(settings: Any, rules: Any, clock: Any) -> Any:
        if settings.cex_venues == ("bybit",):
            raise RuntimeError("构造失败")
        return real(settings, rules, clock)

    monkeypatch.setattr(cex_sources, "build_cex_collectors", flaky)
    sources = wiring.build_sources(settings_for(tmp_path), default_rules(), clock_at())
    assert sources.hl is not None
    assert [c.venue for c in sources.cex] == ["binance", "okx"]
    assert len(sources.big) == 3
    await wiring.close_sources(sources, step_s=1)


async def test_notify_is_off_without_channels_and_on_with_one(tmp_path: Path) -> None:
    from pydantic import SecretStr

    from chain.testing import default_rules

    rules, store, clock = default_rules(), MemoryChainStore(), clock_at()
    assert wiring.build_notify(settings_for(tmp_path), rules, store, clock, FAST) is None
    settings = settings_for(
        tmp_path, notify_wecom_webhook=SecretStr("https://example.invalid/hook")
    )
    built = wiring.build_notify(settings, rules, store, clock, FAST)
    assert built is not None
    assert built[1] == ("wecom",)
    await built[0].aclose()  # 渠道开着时会在 httpx 的日志器上挂密钥过滤器
