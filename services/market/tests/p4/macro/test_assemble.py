"""`macro` 块的拼装：逐项替换、两级过期、彼此隔离、不接的写明原因。"""

from __future__ import annotations

import math
from dataclasses import replace

import pytest

from contract import MacroBlock
from market.config import Settings
from market.p4.macro import assemble
from market.p4.macro.calendar import CalendarEntry
from market.p4.storage import P4Store
from market.storage.repo import MarketRepo
from quant.series import DAY_MS, HOUR_MS

from .job_rig import NOW, PLACEHOLDERS, TOP, World, p1_macro, placeholder, qqq_week


@pytest.fixture
def world(repo: MarketRepo, store: P4Store, settings: Settings) -> World:
    return World(repo, store, settings)


@pytest.fixture
def full(world: World) -> World:
    world.add_onchain()
    world.add_qqq()
    world.add_agenda(CalendarEntry("pce", NOW + 2 * HOUR_MS))
    return world


def test_connected_items_replace_the_placeholders_in_place(full: World) -> None:
    block = full.macro()
    assert tuple(item.id for item in block.items) == PLACEHOLDERS
    items = {item.id: item for item in block.items}
    assert items["stablecoin_cap"] == placeholder("stablecoin_cap")  # P1 接好的原样保留
    assert {i for i, item in items.items() if item.available} == {
        "stablecoin_cap", "onchain_pnl", "onchain_cdd", "nasdaq", "econ_calendar",
    }  # fmt: skip
    assert items["onchain_pnl"].value == pytest.approx(0.1)
    assert items["onchain_cdd"].value == pytest.approx(40.0)
    assert dict(items["onchain_cdd"].kv)["90 日分位"] == "50%"
    assert items["nasdaq"].value == 612.0
    assert items["nasdaq"].change_7d_pct == pytest.approx(2.0)
    assert items["econ_calendar"].value == pytest.approx(2.0)


def test_attribution_and_wording_are_carried(full: World) -> None:
    items = {item.id: item for item in full.macro().items}
    for item_id in ("onchain_pnl", "onchain_cdd"):
        assert "bitview.space" in (items[item_id].attribution or "")
        assert "CC BY 4.0" in (items[item_id].attribution or "")
        assert "完整 UTC 日" in (items[item_id].note or "")
    assert "非纳斯达克官方行情" in (items["nasdaq"].note or "")
    assert "美国经济分析局" in (items["econ_calendar"].attribution or "")


def test_items_that_cannot_be_licensed_say_why(full: World) -> None:
    for item_id in ("etf_flow", "kalshi_fed"):
        item = full.item(item_id)
        assert not item.available
        assert (item.reason or "").startswith("未接入：")
        assert item.reason != "未接入：占位"


def test_calendar_events_are_schedule_only_and_mark_the_yearly_table(full: World) -> None:
    block = full.macro()
    assert block.events[0].kind == "pce"
    assert block.events[0].verified is True
    others = {event.kind: event.verified for event in block.events if event.kind != "pce"}
    assert others  # 其余种类来自兜底表
    assert not any(others.values())
    assert "按内置年度日程" in (full.item("econ_calendar").note or "")


def test_empty_database_says_the_first_pull_is_pending(world: World) -> None:
    for item_id in ("onchain_pnl", "onchain_cdd", "nasdaq"):
        item = world.item(item_id)
        assert (item.available, item.value, item.reason) == (False, None, "首次采集尚未完成")
    assert world.item("econ_calendar").available  # 兜底表总在


def test_one_failing_source_leaves_the_rest_alone(world: World) -> None:
    world.add_onchain()
    world.fail("qqq", "HTTP 503")
    items = {item.id: item for item in world.macro().items}
    assert (items["nasdaq"].available, items["nasdaq"].reason) == (False, "HTTP 503")
    assert items["onchain_pnl"].available
    assert items["econ_calendar"].available


def test_onchain_goes_stale_then_unavailable_with_its_own_time(world: World) -> None:
    world.add_onchain()
    end = TOP // DAY_MS * DAY_MS
    world.fail("bitview", "请求超时")
    stale = world.item("onchain_pnl", end + 40 * HOUR_MS)
    assert (stale.available, stale.stale, stale.as_of_ms) == (True, True, end)
    gone = world.item("onchain_pnl", end + 73 * HOUR_MS)
    assert (gone.available, gone.value) == (False, None)
    assert "2026-12-22" in (gone.reason or "")
    assert "请求超时" in (gone.reason or "")


def test_the_newer_venue_wins_and_a_tie_goes_to_the_first(world: World) -> None:
    world.add_qqq(*qqq_week(TOP - HOUR_MS))
    world.add_qqq(*(replace(bar, venue="bybit") for bar in qqq_week(TOP)))
    assert world.item("nasdaq").source == "Bybit"
    world.add_qqq(*qqq_week(TOP))
    assert world.item("nasdaq").source == "币安"


def test_bars_that_are_not_closed_yet_are_ignored(world: World) -> None:
    world.add_qqq(*qqq_week(TOP + HOUR_MS))
    assert world.item("nasdaq").as_of_ms == TOP


def test_disabled_sources_say_so(repo: MarketRepo, store: P4Store, settings: Settings) -> None:
    off = settings.model_copy(update={"macro_sources": ()})
    world = World(repo, store, off)
    world.add_onchain()
    world.add_qqq()
    for item_id in ("onchain_pnl", "onchain_cdd", "nasdaq"):
        assert world.item(item_id).reason == "未接入：部署配置没有启用该来源"
    # 日历不靠在线来源也有兜底表，但必须写明是内置的年度日程
    calendar = world.item("econ_calendar")
    assert (calendar.available, (calendar.note or "")[:7]) == (True, "按内置年度日程")


def test_a_bug_in_one_part_is_contained(
    full: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(*_: object, **__: object) -> None:
        raise KeyError("拼装写错了")

    monkeypatch.setattr(assemble, "nasdaq_item", boom)
    items = {item.id: item for item in full.macro().items}
    assert items["nasdaq"].reason == "内部错误，本轮没有算出来"
    assert items["onchain_pnl"].available
    assert "macro_part_failed" in caplog.messages


def test_items_missing_from_the_block_are_not_invented(full: World) -> None:
    only = MacroBlock(items=(placeholder("stablecoin_cap"), placeholder("nasdaq")))
    block = full.run(blocks={"macro": only}).patched["macro"]
    assert isinstance(block, MacroBlock)
    assert [item.id for item in block.items] == ["stablecoin_cap", "nasdaq"]


def test_values_are_finite_and_the_block_passes_the_contract(full: World) -> None:
    block = full.macro()
    assert MacroBlock.model_validate(block.model_dump(mode="json")) == block
    assert all(math.isfinite(item.value) for item in block.items if item.value is not None)
    assert p1_macro().events == ()
