"""DefiLlama 采集器：用录制的 stablecoincharts/all 响应经 respx 回放。"""

from __future__ import annotations

import copy
from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from market.collectors.alt import DefiLlamaCollector, build_defillama_collector
from market.config import Settings
from market.ports import Collector, MacroCollector
from netkit import HttpRequestError, ResponseFormatError

URL = "https://stablecoins.llama.fi/stablecoincharts/all"
DAY_MS = 86_400_000
LAST_DAY_MS = 1_797_638_400_000  # 2026-12-19 00:00 UTC，夹具里最后一个点


@pytest.fixture
def body(load_fixture: Any) -> Any:
    return load_fixture("defillama", "stablecoincharts_all")


@pytest.fixture
async def collector(settings: Settings, clock: FixedClock, fake_sleep: Any) -> Any:
    built = build_defillama_collector(settings, clock=clock, sleep=fake_sleep)
    yield built
    await built.aclose()


def test_implements_ports(collector: DefiLlamaCollector) -> None:
    assert isinstance(collector, MacroCollector)
    assert isinstance(collector, Collector)
    assert str(collector.venue) == "defillama"  # 不在 Venue 字面量里，见采集器注释
    assert collector.health().source == "defillama.rest"


@respx.mock
async def test_fetch_last_days(collector: DefiLlamaCollector, body: Any) -> None:
    route = respx.get(URL).respond(json=body)
    caps = await collector.fetch_stablecoin_caps(14)

    assert route.calls.last.request.url.query == b""
    assert len(caps) == 14
    assert [c.ts_ms for c in caps] == [LAST_DAY_MS - DAY_MS * i for i in range(13, -1, -1)]
    # 合计 = totalCirculatingUSD 里所有锚定币种之和（不只是美元锚定）。
    expected = sum(body[-1]["totalCirculatingUSD"].values())
    assert caps[-1].total_usd == pytest.approx(expected)
    assert caps[-1].total_usd > body[-1]["totalCirculatingUSD"]["peggedUSD"]
    assert 2.5e11 < caps[-1].total_usd < 3.5e11
    assert collector.health().ok is True


@respx.mock
async def test_seven_day_change_is_computable(collector: DefiLlamaCollector, body: Any) -> None:
    respx.get(URL).respond(json=body)
    caps = await collector.fetch_stablecoin_caps(8)
    assert caps[-1].ts_ms - caps[0].ts_ms == 7 * DAY_MS
    change_pct = (caps[-1].total_usd / caps[0].total_usd - 1) * 100
    assert abs(change_pct) < 5


@respx.mock
async def test_days_larger_than_history(collector: DefiLlamaCollector, body: Any) -> None:
    respx.get(URL).respond(json=body)
    caps = await collector.fetch_stablecoin_caps(10_000)
    assert len(caps) == len(body)
    assert [c.ts_ms for c in caps] == sorted(c.ts_ms for c in caps)


@respx.mock
async def test_unsorted_and_duplicate_days(collector: DefiLlamaCollector, body: Any) -> None:
    shuffled = [body[-1], body[-3], body[-2], copy.deepcopy(body[-2])]
    respx.get(URL).respond(json=shuffled)
    caps = await collector.fetch_stablecoin_caps(5)
    assert [c.ts_ms for c in caps] == [LAST_DAY_MS - 2 * DAY_MS, LAST_DAY_MS - DAY_MS, LAST_DAY_MS]


@respx.mock
async def test_skips_rows_without_usable_total(collector: DefiLlamaCollector, body: Any) -> None:
    rows = copy.deepcopy(body[-4:])
    rows[0] = {"date": rows[0]["date"]}
    rows[1] = {**rows[1], "totalCirculatingUSD": {"peggedUSD": None}}
    rows[2] = {**rows[2], "date": "not-a-date"}
    respx.get(URL).respond(json=rows)
    caps = await collector.fetch_stablecoin_caps(14)
    assert [c.ts_ms for c in caps] == [LAST_DAY_MS]


@pytest.mark.parametrize("payload", [{"error": "x"}, [], [1, 2], [{"date": "1"}]])
@respx.mock
async def test_malformed_body(collector: DefiLlamaCollector, payload: Any) -> None:
    respx.get(URL).respond(json=payload)
    with pytest.raises(ResponseFormatError):
        await collector.fetch_stablecoin_caps(14)


@pytest.mark.parametrize("days", [0, -1])
async def test_rejects_non_positive_days(collector: DefiLlamaCollector, days: int) -> None:
    with pytest.raises(ValueError, match="days"):
        await collector.fetch_stablecoin_caps(days)


@respx.mock
async def test_server_error_exhausts_retries(
    collector: DefiLlamaCollector, fake_sleep: Any
) -> None:
    route = respx.get(URL).mock(return_value=httpx.Response(503))
    with pytest.raises(HttpRequestError):
        await collector.fetch_stablecoin_caps(14)
    assert route.call_count == 3
    assert collector.health().ok is False
