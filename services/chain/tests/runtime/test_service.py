"""整个服务（真的装配、假的数据源）：六个块、逐块隔离、开关、状态文件、不阻塞事件循环。"""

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
from chain.runtime import panorama_part, wiring
from chain.runtime.parts import Stamped, fresh
from chain.runtime.tuning import MINUTE_MS
from chain.storage import open_store
from chain.testing import MemoryChainStore, assert_no_full_address, make_settings

from .harness import FakePublisher, clock_at, make_app, make_sources

SIX = {
    "hl_positions", "cex_positions", "liq_est", "panorama", "chain_ladder", "chain_sentinels",
}  # fmt: skip


async def both(app: wiring.App) -> tuple[bool, bool]:
    await app.feed.poll(retry=False)
    return await app.service.slow_round(), await app.service.fast_round()


async def test_two_lanes_publish_six_blocks_with_their_cadence() -> None:
    clock, publisher = clock_at(130_000), FakePublisher()
    store = open_store("sqlite://")
    app = make_app(clock, store, publisher)
    assert await both(app) == (True, True)
    assert set(publisher.blocks()) == SIX
    cadence = {e.block: e.cadence_s for e in publisher.sent}
    assert {b for b, s in cadence.items() if s == 300} == {"cex_positions", "liq_est"}
    assert {b for b, s in cadence.items() if s == 60} == SIX - {"cex_positions", "liq_est"}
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
}


@pytest.mark.parametrize("block", sorted(BREAKERS))
async def test_one_broken_calculator_only_loses_its_own_block(
    block: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, publisher = clock_at(130_000), FakePublisher()
    app = make_app(clock, MemoryChainStore(), publisher)
    BREAKERS[block](monkeypatch)
    await both(app)
    assert set(publisher.blocks()) == SIX - {block}


async def test_broken_sentinels_keep_the_rest_and_the_new_trades(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock, publisher = clock_at(130_000), FakePublisher()
    app = make_app(clock, MemoryChainStore(), publisher)
    from chain.runtime import sentinel_part

    from .test_cex_pipeline import cell

    app.service.parts.big.give_back([cell(1)])
    monkeypatch.setattr(sentinel_part, "evaluate_rules", _raise)
    await both(app)
    assert set(publisher.blocks()) == SIX - {"chain_sentinels"}
    assert app.service.parts.big.take_new() == (cell(1),)


async def test_failing_source_only_marks_its_own_health() -> None:
    clock, publisher = clock_at(130_000), FakePublisher()
    sources = make_sources(clock)
    sources.cex[1].base.fail |= {"fetch_oi_history", "fetch_ratios", "fetch_mmr_tiers"}  # type: ignore[attr-defined]
    app = make_app(clock, MemoryChainStore(), publisher, sources=sources)
    await both(app)
    assert set(publisher.blocks()) == SIX
    health = {h.source: h for h in publisher.last("hl_positions").payload.data_health}
    assert not health["bybit.v5"].ok
    assert health["okx.v5"].ok


async def test_disabled_hl_publishes_no_hl_block() -> None:
    clock, publisher, store = clock_at(130_000), FakePublisher(), MemoryChainStore()
    settings = make_settings(hl_enabled=False, status_path=None)
    app = make_app(clock, store, publisher, settings=settings)
    await both(app)
    assert set(publisher.blocks()) == SIX - {"hl_positions"}
    assert all(view.hl is None for view in publisher.last("panorama").payload.views)
    assert len(store.metric_points("hl.coverage_pct", "BTC", 0, 2**60)) == 1


async def test_nothing_to_draw_means_no_ladder(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, publisher = clock_at(130_000), FakePublisher()
    app = make_app(clock, MemoryChainStore(), publisher,
                   settings=make_settings(hl_enabled=False, status_path=None))  # fmt: skip
    await app.service.fast_round()
    assert "chain_ladder" not in publisher.blocks()


async def test_slow_blocks_expire_from_the_board() -> None:
    clock, publisher = clock_at(130_000), FakePublisher()
    app = make_app(clock, MemoryChainStore(), publisher)
    await both(app)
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
    await both(app)
    await app.maintenance.prune()
    await app.maintenance.queue_profiles()
    assert store.calls > 20
    assert store._loop_calls == []
    assert set(publisher.blocks()) == SIX
