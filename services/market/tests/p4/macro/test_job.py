"""宏观任务：每轮打补丁、块不在就不碰、两半互不影响、经运行时整套跑通。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from contract import MacroBlock, RangeBlock, samples
from market.config import Settings
from market.p4.api import CycleCtx, P4Job
from market.p4.hooks import P4Runtime
from market.p4.macro.calendar import CalendarEntry
from market.p4.scheduler import SourceScheduler, Timing
from market.p4.storage import P4Store
from market.storage import StorageError
from market.storage.repo import MarketRepo
from quant.series import HOUR_MS

from .job_rig import NOW, World, both_blocks, qqq_week

BOOSTER = "E_btc_qqq"


@pytest.fixture
def world(repo: MarketRepo, store: P4Store, settings: Settings) -> World:
    world = World(repo, store, settings)
    world.add_onchain()
    world.add_qqq()
    world.add_btc()
    world.add_agenda(CalendarEntry("pce", NOW + 2 * HOUR_MS))
    return world


def _booster(block: object) -> tuple[bool, float | None]:
    assert isinstance(block, RangeBlock)
    found = next(b for b in block.wave.boosters if b.id == BOOSTER)
    return found.available, found.value


def _reading(block: object) -> str:
    assert isinstance(block, RangeBlock)
    return next(b.reading for b in block.wave.boosters if b.id == BOOSTER)


def test_runs_every_cycle_and_patches_again(world: World) -> None:
    job = world.job()
    assert isinstance(job, P4Job)
    assert (job.name, job.due(0), job.due(NOW)) == ("macro", True, True)
    results = [world.run(NOW + i * 60_000, job=job) for i in range(2)]
    assert [set(r.patched) for r in results] == [{"macro", "range"}] * 2
    assert _booster(results[0].patched["range"]) == _booster(results[1].patched["range"])
    assert _booster(results[0].patched["range"])[0] is True


def test_only_blocks_being_published_are_patched(world: World) -> None:
    assert dict(world.run(blocks={}).patched) == {}
    assert set(world.run(blocks={"range": samples.build_range_block()}).patched) == {"range"}


def test_next_high_event_is_kept_even_when_no_block_is_due(world: World) -> None:
    world.run(blocks={})
    assert world.store.latest_ts("cal.next_high_ms") == NOW


def _boom(*_: object, **__: object) -> None:
    raise StorageError("读不出来")


def test_booster_trouble_is_said_plainly_and_spares_the_macro_items(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("market.p4.macro.booster.QqqBooster.compute", _boom)
    patched = world.run().patched
    assert _booster(patched["range"]) == (False, None)
    assert "内部错误" in _reading(patched["range"])
    assert "macro" in patched
    assert "btc_qqq_failed" in caplog.messages


def test_a_failed_macro_block_does_not_cost_the_booster(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("market.p4.macro.assemble.MacroAssembler.assemble", _boom)
    patched = world.run().patched
    assert set(patched) == {"range"}  # 宏观块保留运行时原来的那份
    assert _booster(patched["range"])[0] is True
    assert "macro_job_part_failed" in caplog.messages


def test_calendar_trouble_only_costs_the_calendar_item(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = world.job()
    monkeypatch.setattr("market.p4.macro.keeper.CalendarKeeper.view", _boom)
    block = world.run(job=job).patched["macro"]
    assert isinstance(block, MacroBlock)
    items = {item.id: item for item in block.items}
    assert (items["econ_calendar"].available, block.events) == (False, ())
    assert items["nasdaq"].available
    assert items["onchain_cdd"].available


def test_without_the_booster_the_range_block_is_untouched(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("market.p4.macro.build.build_booster", lambda *_: None)
    assert set(world.run().patched) == {"macro"}


def test_whole_run_through_the_runtime(world: World) -> None:
    """运行时会按契约重新校验补丁；校验不过整份作废，这里确认不会。"""
    runtime = P4Runtime(
        scheduler=SourceScheduler((), Timing(1.0, 60, 0)), feeds=(), jobs=(world.job(),),
        make_deps=world.deps,
    )  # fmt: skip
    out = runtime.on_cycle(CycleCtx(NOW, both_blocks()))
    assert out.failed == ()
    assert set(out.patched) == {"macro", "range"}
    quiet = runtime.on_cycle(CycleCtx(NOW + 60_000, {"range": samples.build_range_block()}))
    assert (set(quiet.patched), quiet.failed) == ({"range"}, ())


def test_same_database_same_moment_same_block(world: World) -> None:
    first, second = (world.run(job=world.job()).patched for _ in range(2))
    assert dict(first) == dict(second)


def test_later_rows_do_not_leak_into_an_earlier_moment(world: World) -> None:
    """截断重算：之后才进库的数据，不改变同一时刻拼出来的条目。"""
    before = world.macro()
    world.add_onchain(days=1, seen_ms=NOW + 1)
    later = [replace(bar, open_ms=bar.open_ms + HOUR_MS * 200) for bar in qqq_week()]
    world.add_qqq(*later)
    assert world.macro().items == before.items
