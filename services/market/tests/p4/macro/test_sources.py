"""来源装配：按配置启用、彼此隔离；没有联系方式就绝不碰要求它的官方源。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
import respx
from pydantic import SecretStr

from common.clock import FixedClock
from market.config import Settings
from market.domain import BarHtf, HtfInterval, MarketKind
from market.p4.macro import MacroOptions, MacroSources, build_macro_sources
from market.p4.macro.calendar import CalendarEntry, build_calendar
from market.p4.macro.ruleset import MacroV2Rules
from market.p4.macro.transport import MacroHttp
from netkit import CollectorError

BEA_URL = "https://apps.bea.gov/API/signup/release_dates.json"
FED = "https://www.federalreserve.gov"
CONTACT = "ops@example.test"


class DeadKlines:
    async def fetch_klines_htf(
        self, market: MarketKind, symbol: str, interval: HtfInterval, limit: int
    ) -> list[BarHtf]:
        raise CollectorError("不该被用到")


def _build(
    settings: Settings, clock: FixedClock, sleep: Any, rules: MacroV2Rules, **options: Any
) -> MacroSources:
    return build_macro_sources(
        MacroHttp(settings, clock, sleep), MacroOptions(**options), rules, DeadKlines()
    )


@pytest.fixture
def build(settings: Settings, clock: FixedClock, fake_sleep: Any, rules: MacroV2Rules) -> Any:
    return lambda **options: _build(settings, clock, fake_sleep, rules, **options)


def _mock_official(load_text: Any, router: respx.MockRouter = respx.mock) -> None:
    router.get(BEA_URL).respond(
        content=load_text("bea", "release_dates.json").encode(), content_type="application/json"
    )
    router.get(f"{FED}/monetarypolicy/fomccalendars.htm").respond(
        html=load_text("fed", "fomccalendars.htm")
    )
    router.get(f"{FED}/json/calendar.json").respond(
        content=load_text("fed", "calendar.json").encode(), content_type="application/json"
    )


async def test_defaults(build: Any) -> None:
    sources: MacroSources = build()
    assert sources.qqq is not None
    assert sources.bitview is not None
    assert list(sources.calendars) == ["bea", "fed"]
    assert [h.source for h in sources.health()] == [
        "qqq.rest", "bitview.rest", "bea.rest", "fed.web",
    ]  # fmt: skip
    await sources.aclose()
    await sources.aclose()  # 可重复关闭


async def test_only_enabled_sources_are_built(build: Any) -> None:
    sources: MacroSources = build(sources=("fed",))
    assert (sources.qqq, sources.bitview, list(sources.calendars)) == (None, None, ["fed"])
    await sources.aclose()


def test_unknown_source_is_a_config_error() -> None:
    with pytest.raises(ValueError, match="kalshi"):
        MacroOptions(sources=("qqq", "kalshi"))
    with pytest.raises(ValueError, match="重复"):
        MacroOptions(sources=("qqq", "qqq"))
    with pytest.raises(ValueError, match="calendar_interval_s"):
        MacroOptions(calendar_interval_s=0)


def test_options_come_from_the_environment_settings(settings: Settings) -> None:
    assert MacroOptions.from_settings(settings) == MacroOptions()
    changed = settings.model_copy(
        update={
            "macro_sources": ("fed", "bls"),
            "http_contact": SecretStr(f" {CONTACT} "),
            "macro_interval_s": 1800,
            "calendar_interval_s": 43_200,
        }
    )
    options = MacroOptions.from_settings(changed)
    assert (options.sources, options.contact) == (("fed", "bls"), CONTACT)
    assert (options.interval_s, options.calendar_interval_s) == (1800, 43_200)


async def test_no_sources_enabled(build: Any) -> None:
    sources: MacroSources = build(sources=())
    assert sources.health() == ()
    assert (await sources.fetch_calendars((), sources.rules.calendar)).feeds == ()


def test_contact_is_never_shown() -> None:
    assert CONTACT not in repr(MacroOptions(http_contact=CONTACT))


@pytest.mark.parametrize("contact", [None, "", "   "])
async def test_no_contact_means_no_request_to_the_statistics_bureau(
    build: Any,
    load_text: Any,
    fallback: Sequence[CalendarEntry],
    rules: MacroV2Rules,
    now_ms: int,
    caplog: pytest.LogCaptureFixture,
    contact: str | None,
) -> None:
    sources: MacroSources = build(sources=("bea", "fed", "bls"), http_contact=contact)
    assert "bls" not in sources.calendars
    assert "macro_source_skipped" in caplog.messages
    with respx.mock(assert_all_called=False) as router:
        bureau = router.route(host__regex=r".*bls\.gov").respond(200, html="")
        _mock_official(load_text, router)
        fetched = await sources.fetch_calendars(fallback, rules.calendar)
    assert bureau.call_count == 0
    assert (len(fetched.feeds), fetched.errors) == (2, {})
    view = build_calendar(fetched.feeds, fallback, now_ms, rules.calendar)
    # 劳工统计局的三类照样有日程，但不能说成本轮在线核对过。
    assert (view.unverified, set(view.table_only)) == ((), {"cpi", "nfp", "ppi"})
    assert {e.kind: e.verified for e in view.events} == {
        "gdp": True, "pce": True, "fomc": True, "cpi": False, "nfp": False,
        "ppi": False,
    }  # fmt: skip
    await sources.aclose()


@respx.mock
async def test_contact_enables_the_statistics_bureau(build: Any, load_text: Any) -> None:
    route = respx.get(url__startswith="https://www.bls.gov/schedule/news_release/").respond(
        html=load_text("bls", "cpi.htm")
    )
    sources: MacroSources = build(sources=("bls",), http_contact=CONTACT)
    fetched = await sources.fetch_calendars((), sources.rules.calendar)
    assert route.call_count == 3
    assert [f.source for f in fetched.feeds] == ["bls"]
    await sources.aclose()


async def test_contact_without_the_switch_changes_nothing(build: Any) -> None:
    sources: MacroSources = build(http_contact=CONTACT)
    assert "bls" not in sources.calendars
    await sources.aclose()


def test_unusable_contact_is_a_startup_error(build: Any) -> None:
    with pytest.raises(ValueError, match="MARKET_HTTP_CONTACT"):
        build(sources=("bls",), http_contact="CHANGE_ME")


@respx.mock
async def test_one_source_failing_does_not_touch_the_others(
    build: Any, load_text: Any, rules: MacroV2Rules
) -> None:
    _mock_official(load_text)
    respx.get(BEA_URL).respond(503)
    sources: MacroSources = build()
    fetched = await sources.fetch_calendars((), rules.calendar)
    assert [f.source for f in fetched.feeds] == ["fed"]
    assert "503" in fetched.errors["bea"]
    await sources.aclose()


async def test_a_bug_in_one_parser_is_contained(
    build: Any, rules: MacroV2Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources: MacroSources = build(sources=("bea",))

    async def boom() -> Any:
        raise KeyError("解析器写错了")

    monkeypatch.setattr(sources.calendars["bea"], "fetch", boom)
    fetched = await sources.fetch_calendars((), rules.calendar)
    assert (fetched.feeds, list(fetched.errors)) == ((), ["bea"])
    await sources.aclose()


@respx.mock
async def test_mismatch_with_the_fallback_is_logged(
    build: Any, load_text: Any, rules: MacroV2Rules, now_ms: int, caplog: Any
) -> None:
    _mock_official(load_text)
    sources: MacroSources = build(sources=("fed",))
    stale_table = [CalendarEntry("fomc", now_ms + 351 * 86_400_000)]
    await sources.fetch_calendars(stale_table, rules.calendar)
    assert "calendar_fallback_mismatch" in caplog.messages
    await sources.aclose()


@respx.mock
async def test_packaged_fallback_matches_the_recorded_official_dates(
    build: Any, load_text: Any, fallback: Sequence[CalendarEntry], rules: MacroV2Rules, caplog: Any
) -> None:
    """兜底表里能对照官方原文的部分，和录制的官方响应逐条一致。"""
    _mock_official(load_text)
    sources: MacroSources = build()
    fetched = await sources.fetch_calendars(fallback, rules.calendar)
    assert len(fetched.feeds) == 2
    assert "calendar_fallback_mismatch" not in caplog.messages
    await sources.aclose()
