"""Bitview 采集器：批量端点的请求参数、日期索引核对、部分天剔除、结构变化时报错。"""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any

import pytest
import respx

from common.clock import FixedClock
from market.config import Settings
from market.p4.macro.bitview import BitviewCollector, OnchainDay, build_bitview, parse_bulk
from market.p4.macro.ruleset import MacroV2Rules
from market.p4.macro.transport import MacroHttp
from netkit import HttpStatusError, ResponseFormatError

URL = "https://bitview.space/api/series/bulk"
DAY_MS = 86_400_000
HOUR_MS = 3_600_000


def _day(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp() * 1000)


def _build(settings: Settings, rules: MacroV2Rules, sleep: Any, now_ms: int) -> BitviewCollector:
    deps = MacroHttp(settings, FixedClock(now_ms), sleep)
    return build_bitview(deps, rules.onchain, cycle_s=3600)


@pytest.fixture
async def collector(settings: Settings, rules: MacroV2Rules, fake_sleep: Any, now_ms: int) -> Any:
    built = _build(settings, rules, fake_sleep, now_ms)
    yield built
    await built.aclose()


@respx.mock
async def test_fetch_nine_complete_days(collector: BitviewCollector, load_json: Any) -> None:
    route = respx.get(URL).respond(json=load_json("bitview", "bulk_day1_9d.json"))
    days = await collector.fetch_daily()

    params = dict(route.calls.last.request.url.params)
    assert params == {
        "series": "net_realized_pnl,realized_profit,realized_loss,coindays_destroyed",
        "index": "day1",
        "start": "2026-12-14",
        "end": "2026-12-23",  # 不含：当天是部分值
    }
    assert [d.day_ms for d in days] == [_day("2026-12-14") + i * DAY_MS for i in range(9)]
    last = days[-1]
    assert last == OnchainDay(
        day_ms=_day("2026-12-22"),
        net_usd=107_136_120.24,
        profit_usd=816_009_649.27,
        loss_usd=708_873_529.03,
        cdd=43_619_589.30921936,
    )
    assert last.end_ms == _day("2026-12-23")
    assert last.avail_ms(3) == _day("2026-12-23") + 3 * HOUR_MS
    assert collector.health().source == "bitview.rest"
    assert collector.health().ok is True


@pytest.mark.parametrize(
    ("now", "end"),
    [
        ("2026-12-24T02:59", "2026-12-23"),  # 前一天还没过 3 小时，先不取
        ("2026-12-24T03:00", "2026-12-24"),
        ("2026-12-24T23:59", "2026-12-24"),
    ],
)
@respx.mock
async def test_a_day_is_requested_only_after_the_publish_delay(
    settings: Settings, rules: MacroV2Rules, fake_sleep: Any, now: str, end: str
) -> None:
    collector = _build(settings, rules, fake_sleep, _day(now))
    route = respx.get(URL).respond(500)
    with pytest.raises(Exception, match="500"):
        await collector.fetch_daily(400)
    params = route.calls.last.request.url.params
    assert params["end"] == end
    assert _day(params["end"]) - _day(params["start"]) == 400 * DAY_MS
    await collector.aclose()


@respx.mock
async def test_long_history(collector: BitviewCollector, load_json: Any) -> None:
    respx.get(URL).respond(json=load_json("bitview", "bulk_day1_100d.json"))
    days = await collector.fetch_daily(100)
    assert len(days) == 100
    assert days[0].day_ms == _day("2026-09-14")
    assert all(d.net_usd is not None and d.cdd is not None for d in days)


@pytest.mark.parametrize("days", [0, -1, 5000])
async def test_days_out_of_range(collector: BitviewCollector, days: int) -> None:
    with pytest.raises(ValueError, match="days"):
        await collector.fetch_daily(days)


@respx.mock
async def test_renamed_series_is_a_failure(collector: BitviewCollector) -> None:
    respx.get(URL).respond(404, json={"error": "unknown series"})
    with pytest.raises(HttpStatusError):
        await collector.fetch_daily()
    assert collector.health().error == "HTTP 404: 请求被拒绝"


@respx.mock
async def test_lagging_server_returns_fewer_days(
    collector: BitviewCollector, load_json: Any, caplog: pytest.LogCaptureFixture
) -> None:
    body = copy.deepcopy(load_json("bitview", "bulk_day1_9d.json"))
    for series in body:
        series["data"] = series["data"][:-2]
        series["end"] -= 2
    respx.get(URL).respond(json=body)
    days = await collector.fetch_daily()
    assert days[-1].day_ms == _day("2026-12-20")
    assert "onchain_lagging" in caplog.messages


START = _day("2026-12-14")


def _mutate(body: Any, position: int, /, **changes: Any) -> Any:
    changed = copy.deepcopy(body)
    changed[position] |= changes
    return changed


def test_nulls_stay_null(load_json: Any) -> None:
    body = copy.deepcopy(load_json("bitview", "bulk_day1_9d.json"))
    body[0]["data"][-1] = None
    body[3]["data"][-1] = None
    last = parse_bulk(body, START)[-1]
    assert (last.net_usd, last.cdd) == (None, None)
    assert last.profit_usd == 816_009_649.27


@pytest.mark.parametrize(
    ("index", "changes", "message"),
    [
        (0, {"start": 6557, "end": 6566}, "起点"),  # 日期索引的起算日变了
        (3, {"type": "Dollars"}, "coindays_destroyed"),  # 返回顺序或序列含义变了
        (1, {"index": "week1"}, "realized_profit"),
        (2, {"data": [1.0]}, "realized_loss"),
        (2, {"data": "x"}, "realized_loss"),
        (0, {"start": None}, "net_realized_pnl"),
    ],
)
def test_structure_changes_are_errors(
    load_json: Any, index: int, changes: dict[str, Any], message: str
) -> None:
    body = _mutate(load_json("bitview", "bulk_day1_9d.json"), index, **changes)
    with pytest.raises(ResponseFormatError, match=message):
        parse_bulk(body, START)


def test_net_must_equal_profit_minus_loss(load_json: Any) -> None:
    body = load_json("bitview", "bulk_day1_9d.json")
    swapped = [body[0], body[2], body[1], body[3]]
    with pytest.raises(ResponseFormatError, match="不等于"):
        parse_bulk(swapped, START)


def test_missing_series_or_empty_range(load_json: Any) -> None:
    body = load_json("bitview", "bulk_day1_9d.json")
    with pytest.raises(ResponseFormatError, match="4 条"):
        parse_bulk(body[:3], START)
    empty = [s | {"end": s["start"], "data": []} for s in body]
    with pytest.raises(ResponseFormatError, match="没有数据"):
        parse_bulk(empty, START)
