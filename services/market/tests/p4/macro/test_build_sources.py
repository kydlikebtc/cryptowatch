"""采集源的装配与整链：逐个隔离、没有联系方式不请求、备用场所、从请求到条目走一遍。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import respx
from pydantic import SecretStr

from market.config import Settings
from market.p4.api import P4Source, SourceDeps
from market.p4.macro import build
from market.p4.macro.build import build_sources
from market.p4.macro.state import MacroState
from market.p4.storage import P4Store
from market.ports import KlinesHtfSource
from market.rules import RulesError
from market.runtime.testing import ManualClock
from market.storage.repo import MarketRepo
from netkit import HttpRequestError
from quant.series import HOUR_MS

from .job_rig import TOP, World
from .wiring_rig import Klines, hourly

BITVIEW = "https://bitview.space/api/series/bulk"
BYBIT = "https://api.bybit.com/v5/market/kline"
BEA = "https://apps.bea.gov/API/signup/release_dates.json"
FED = "https://www.federalreserve.gov"
START = TOP + 200_000
CONTACT = "ops@example.test"


@dataclass
class Rig:
    """建源、逐个采集、最后关掉。"""

    repo: MarketRepo
    store: P4Store
    settings: Settings
    clock: ManualClock = field(default_factory=lambda: ManualClock(START))

    def build(self, binance: KlinesHtfSource | None = None, **env: object) -> tuple[P4Source, ...]:
        self.settings = self.settings.model_copy(update=env)
        return build_sources(SourceDeps(self.settings, self.clock, self.store, self.repo, binance))

    async def collect(self, sources: Sequence[P4Source]) -> dict[str, int | str]:
        """逐个采集一次：名字 → 写入行数，或异常类型名。"""
        out: dict[str, int | str] = {}
        for source in sources:
            try:
                out[source.name] = await source.collect(self.clock.now_ms())
            except Exception as exc:
                out[source.name] = type(exc).__name__
        return out

    @property
    def world(self) -> World:
        return World(self.repo, self.store, self.settings)


@pytest.fixture
def rig(repo: MarketRepo, store: P4Store, settings: Settings) -> Rig:
    return Rig(repo, store, settings)


def _binance() -> Klines:
    daily = hourly(TOP, [600.0], interval="1d")
    return Klines({"1h": hourly(TOP, [600.0] * 168 + [612.0]), "1d": daily})


def _mock_all(router: respx.MockRouter, load_json: Any, load_text: Any) -> None:
    router.get(BITVIEW).respond(json=load_json("bitview", "bulk_day1_100d.json"))
    router.get(BEA).respond(
        content=load_text("bea", "release_dates.json").encode(), content_type="application/json"
    )
    router.get(f"{FED}/monetarypolicy/fomccalendars.htm").respond(
        html=load_text("fed", "fomccalendars.htm")
    )
    router.get(f"{FED}/json/calendar.json").respond(
        content=load_text("fed", "calendar.json").encode(), content_type="application/json"
    )


async def _close(sources: Sequence[P4Source]) -> None:
    for source in sources:
        await source.aclose()


async def test_one_source_per_origin(rig: Rig) -> None:
    sources = rig.build(_binance())
    assert [s.name for s in sources] == ["macro.qqq", "macro.bitview", "macro.bea", "macro.fed"]
    assert all(isinstance(s, P4Source) for s in sources)
    assert [h.source for s in sources for h in s.health()] == [
        "qqq.rest", "bitview.rest", "bea.rest", "fed.web",
    ]  # fmt: skip
    await _close(sources)


def test_nothing_enabled_builds_nothing(rig: Rig) -> None:
    assert rig.build(macro_sources=()) == ()


@respx.mock
async def test_from_requests_to_items(rig: Rig, load_json: Any, load_text: Any) -> None:
    _mock_all(respx.mock, load_json, load_text)
    sources = rig.build(_binance())
    assert await rig.collect(sources) == {
        "macro.qqq": 170, "macro.bitview": 300, "macro.bea": 1, "macro.fed": 1,
    }  # fmt: skip
    items = {item.id: item for item in rig.world.macro(START).items}
    assert {i for i, item in items.items() if item.available} == {
        "stablecoin_cap", "onchain_pnl", "onchain_cdd", "nasdaq", "econ_calendar",
    }  # fmt: skip
    assert items["onchain_pnl"].value == pytest.approx(0.10713612024)
    calls = respx.calls.call_count
    assert set((await rig.collect(sources)).values()) == {0}  # 没到时刻：一个请求都不发
    assert respx.calls.call_count == calls
    await _close(sources)


@respx.mock
async def test_each_origin_can_fail_alone(rig: Rig, load_json: Any, load_text: Any) -> None:
    _mock_all(respx.mock, load_json, load_text)
    respx.get(BITVIEW).respond(503)
    sources = rig.build(_binance())
    out = await rig.collect(sources)
    assert out["macro.bitview"] == HttpRequestError.__name__
    assert (out["macro.qqq"], out["macro.fed"]) == (170, 1)
    items = {item.id: item for item in rig.world.macro(START).items}
    assert items["onchain_pnl"].reason == "网络请求失败"
    assert items["nasdaq"].available
    assert items["econ_calendar"].available
    await _close(sources)


@respx.mock
async def test_without_binance_the_other_venue_is_used(rig: Rig, load_json: Any) -> None:
    respx.get(BYBIT, params__contains={"interval": "60"}).respond(
        json=load_json("qqq", "bybit_kline_60.json")
    )
    respx.get(BYBIT, params__contains={"interval": "D"}).respond(
        json=load_json("qqq", "bybit_kline_D.json")
    )
    sources = rig.build(None, macro_sources=("qqq",))
    assert (await rig.collect(sources))["macro.qqq"] == 230
    assert rig.world.item("nasdaq", START).source == "Bybit"
    await _close(sources)


@pytest.mark.parametrize("contact", [None, SecretStr("  ")])
async def test_no_contact_never_touches_the_statistics_bureau(
    rig: Rig, load_json: Any, load_text: Any, contact: SecretStr | None
) -> None:
    with respx.mock(assert_all_called=False) as router:
        bureau = router.route(host__regex=r".*bls\.gov").respond(200, html="")
        _mock_all(router, load_json, load_text)
        names = ("qqq", "bitview", "bea", "fed", "bls")
        sources = rig.build(_binance(), macro_sources=names, http_contact=contact)
        await rig.collect(sources)
    assert "macro.bls" not in {s.name for s in sources}
    assert bureau.call_count == 0
    note = rig.world.item("econ_calendar", START).note or ""
    assert note.startswith("按内置年度日程")
    assert note.endswith("：CPI、非农、PPI")
    await _close(sources)


@respx.mock
async def test_contact_turns_the_statistics_bureau_on(rig: Rig, load_text: Any) -> None:
    route = respx.get(url__startswith="https://www.bls.gov/schedule/news_release/").respond(
        html=load_text("bls", "cpi.htm")
    )
    sources = rig.build(macro_sources=("bls",), http_contact=SecretStr(CONTACT))
    assert (await rig.collect(sources))["macro.bls"] == 1
    assert route.call_count == 3
    await _close(sources)


async def test_a_bad_contact_only_disables_its_own_source(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    bad = "不是邮箱也不是网址"
    sources = rig.build(_binance(), macro_sources=("qqq", "bls"), http_contact=SecretStr(bad))
    assert [s.name for s in sources] == ["macro.qqq"]
    assert "macro_source_disabled" in caplog.messages
    assert bad not in caplog.text
    status = MacroState(rig.store).status("bls")
    assert status is not None
    assert status.reason == "采集器没有启动成功，请检查配置"
    await _close(sources)


def test_unreadable_rules_are_reported_to_the_runtime(rig: Rig, tmp_path: Path) -> None:
    with pytest.raises(RulesError, match=r"macro_v2\.json"):
        rig.build(p4_rules_dir=tmp_path)


async def test_the_hourly_bar_is_there_before_the_panel_runs(rig: Rig) -> None:
    """主循环 60 秒一轮、任意相位：整点后面板开跑（120 秒）之前，新收盘的那根已经在库里。"""
    for phase_s in (0, 1, 4, 5, 29, 59):
        kline = _binance()
        rig.clock.ms = TOP + 600_000 + phase_s * 1000
        source = rig.build(kline, macro_sources=("qqq",))[0]
        await source.collect(rig.clock.ms)
        kline.bars["1h"] = hourly(TOP + HOUR_MS, [600.0] * 168 + [700.0 + phase_s])
        panel_ms = TOP + HOUR_MS + rig.settings.p4_panel_settle_s * 1000
        while rig.clock.ms + 60_000 < panel_ms:
            rig.clock.ms += 60_000
            await source.collect(rig.clock.ms)
        newest = rig.repo.bars_htf("binance", "perp", "QQQ", "1h", 1)[-1]
        assert (newest.open_ms, newest.close) == (TOP, 700.0 + phase_s), phase_s
        assert len([c for c in kline.calls if c[0] == "1h"]) == 2  # 一小时只请求一次
        await source.aclose()


def test_module_exports_are_the_locked_ones() -> None:
    assert build.__all__ == ["MacroJob", "build_job", "build_sources"]
