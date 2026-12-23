"""冒烟脚本：用录制响应回放跑通整条路径，并确认失败被收进摘要而不是抛出。"""

from __future__ import annotations

from typing import Any

import pytest
import respx

from common.clock import FixedClock
from market.config import Settings
from market.p4.macro import smoke

BINANCE = "https://fapi.binance.com/fapi/v1/klines"
BYBIT = "https://api.bybit.com/v5/market/kline"
BITVIEW = "https://bitview.space/api/series/bulk"
BEA = "https://apps.bea.gov/API/signup/release_dates.json"
FED = "https://www.federalreserve.gov"


def _mock_all(load_json: Any, load_text: Any) -> None:
    for interval, name in (("1h", "1h"), ("1d", "1d")):
        respx.get(BINANCE, params__contains={"interval": interval}).respond(
            json=load_json("qqq", f"binance_klines_{name}.json")
        )
    for interval in ("60", "D"):
        respx.get(BYBIT, params__contains={"interval": interval}).respond(
            json=load_json("qqq", f"bybit_kline_{interval}.json")
        )
    respx.get(BITVIEW).respond(json=load_json("bitview", "bulk_day1_9d.json"))
    respx.get(BEA).respond(json=load_json("bea", "release_dates.json"))
    respx.get(f"{FED}/monetarypolicy/fomccalendars.htm").respond(
        html=load_text("fed", "fomccalendars.htm")
    )
    respx.get(f"{FED}/json/calendar.json").respond(json=load_json("fed", "calendar.json"))


@respx.mock
async def test_every_probe_succeeds(
    settings: Settings, clock: FixedClock, fake_sleep: Any, load_json: Any, load_text: Any
) -> None:
    _mock_all(load_json, load_text)
    results = await smoke.run_all(settings, clock=clock, sleep=fake_sleep)
    by_probe = {summary["probe"]: summary for summary in results}
    assert list(by_probe) == ["qqq", "qqq_bybit", "bitview", "calendar", "health"]
    assert all(summary["ok"] for summary in results)
    assert (by_probe["qqq"]["venue"], by_probe["qqq"]["item"]["value"]) == ("binance", 670.02)
    assert by_probe["qqq_bybit"]["venue"] == "bybit"
    assert by_probe["qqq_bybit"]["bars_1h"]["close"] == 669.76
    assert by_probe["bitview"]["points"] == 9
    assert by_probe["calendar"]["feeds"].keys() == {"bea", "fed"}
    assert by_probe["health"]["sources"] == {
        "qqq.rest": True, "bitview.rest": True, "bea.rest": True, "fed.web": True,
    }  # fmt: skip


@respx.mock
async def test_failures_are_reported_not_raised(
    settings: Settings, clock: FixedClock, fake_sleep: Any
) -> None:
    respx.route().respond(503)
    results = await smoke.run_all(settings, clock=clock, sleep=fake_sleep)
    assert {summary["probe"]: summary["ok"] for summary in results} == dict.fromkeys(
        ("qqq", "qqq_bybit", "bitview", "calendar", "health"), False
    )
    calendar = results[3]
    assert calendar["errors"].keys() == {"bea", "fed"}
    assert calendar["item"]["available"] is True  # 兜底表照样给出日程


@respx.mock
async def test_disabled_sources_are_not_requested(
    settings: Settings, clock: FixedClock, fake_sleep: Any, load_json: Any, load_text: Any
) -> None:
    bybit = respx.get(BYBIT).respond(json=load_json("qqq", "bybit_kline_60.json"))
    disabled = settings.model_copy(update={"macro_sources": ()})
    results = await smoke.run_all(disabled, clock=clock, sleep=fake_sleep)
    assert [summary.get("skipped", False) for summary in results[:3]] == [True, False, True]
    assert respx.calls.call_count == bybit.call_count


def test_missing_configuration_exits_with_2(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    monkeypatch.chdir(tmp_path)  # 不读到仓库里的 .env
    monkeypatch.delenv("RELAY_INGEST_SECRET", raising=False)
    assert smoke.main() == 2
