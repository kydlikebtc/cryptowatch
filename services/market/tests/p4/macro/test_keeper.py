"""日历的持有者：什么时候重算、`cal.next_high_ms` 什么时候写、重启后接着算。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from market.config import Settings
from market.p4.macro.calendar import CalendarEntry
from market.p4.macro.keeper import CalendarKeeper
from market.p4.macro.setup import load_setup
from market.p4.storage import P4Store
from market.storage import StorageError
from market.storage.repo import MarketRepo
from quant.series import HOUR_MS, Point

from .job_rig import NOW, World

METRIC = "cal.next_high_ms"


@pytest.fixture
def world(repo: MarketRepo, store: P4Store, settings: Settings) -> World:
    return World(repo, store, settings)


def _keeper(world: World) -> CalendarKeeper:
    return CalendarKeeper(load_setup(world.settings), world.store)


def _points(world: World) -> tuple[Point, ...]:
    return world.store.points(METRIC, 0, NOW * 2)


def test_next_high_event_is_written_once_then_refreshed(world: World) -> None:
    event = NOW + 40 * HOUR_MS
    world.add_agenda(CalendarEntry("pce", event))
    keeper = _keeper(world)
    assert keeper.view(NOW).next_high_ms == event
    keeper.view(NOW + 60_000, fresh=True)
    assert _points(world) == (Point(NOW, NOW, float(event), None),)
    keeper.view(NOW + 12 * HOUR_MS)  # 没变也要隔一段重写，因子只看近 48 小时的点
    assert [p.ts_ms for p in _points(world)] == [NOW, NOW + 12 * HOUR_MS]


def test_a_restart_does_not_write_the_same_thing_again(world: World) -> None:
    world.add_agenda(CalendarEntry("pce", NOW + 40 * HOUR_MS))
    _keeper(world).view(NOW)
    _keeper(world).view(NOW + HOUR_MS)
    assert len(_points(world)) == 1


def test_the_next_event_takes_over_as_soon_as_one_passes(world: World) -> None:
    first, second = NOW + 60_000, NOW + 30 * HOUR_MS
    world.add_agenda(CalendarEntry("pce", first), CalendarEntry("pce", second))
    keeper = _keeper(world)
    keeper.view(NOW)
    assert keeper.view(first - 1).next_high_ms == first
    assert keeper.view(first).next_high_ms == second
    assert [p.value for p in _points(world)] == [first, second]


def test_view_is_reused_within_the_hour(world: World) -> None:
    keeper = _keeper(world)
    view = keeper.view(NOW)
    assert keeper.view(NOW + HOUR_MS - 1) is view
    assert keeper.view(NOW + HOUR_MS) is not view
    assert keeper.view(NOW + HOUR_MS, fresh=True) is not None


def test_online_schedule_survives_a_restart_until_it_is_too_old(world: World) -> None:
    world.add_agenda(CalendarEntry("pce", NOW + 100 * HOUR_MS), age_h=36)
    assert next(e for e in _keeper(world).view(NOW).events if e.kind == "pce").verified
    later = _keeper(world).view(NOW + 1)
    assert not any(e.verified for e in later.events)


def test_schedules_of_a_disabled_source_are_not_used(
    repo: MarketRepo, store: P4Store, settings: Settings
) -> None:
    world = World(repo, store, settings.model_copy(update={"macro_sources": ("fed",)}))
    world.add_agenda(CalendarEntry("pce", NOW + HOUR_MS))
    assert not any(e.verified for e in _keeper(world).view(NOW).events)


def test_storage_trouble_does_not_lose_the_calendar(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    keeper = _keeper(world)

    def broken(*_: object) -> int:
        raise StorageError("磁盘满")

    monkeypatch.setattr(world.store, "insert_points", broken)
    assert keeper.view(NOW).events
    assert "calendar_next_high_not_saved" in caplog.messages


def test_unknown_next_event_writes_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    setup = replace(load_setup(world.settings), fallback=())
    assert CalendarKeeper(setup, world.store).view(NOW).next_high_ms is None
    assert _points(world) == ()
    assert "calendar_next_high_unknown" in caplog.messages
