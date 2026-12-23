"""Deribit DVOL 日线历史（`DvolHistorySource`）：窗口、只取已收盘、翻页、坏数据。

样例是 2026-12-23 03:33 UTC 实录的 `get_volatility_index_data?resolution=1D` 响应的头尾几根
（原响应 401 根，这里只留用得到的）；当时最后一根（12-23）还没收盘。
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import respx

from common.clock import FixedClock
from market.collectors.alt import DeribitCollector, build_deribit_collector
from market.config import Settings
from market.domain import DvolPoint
from market.ports import DvolHistorySource
from netkit import ExchangeApiError, ResponseFormatError

DVOL = "https://www.deribit.com/api/v2/public/get_volatility_index_data"
DAY = 86_400_000
RECORDED_AT = 1_797_996_819_000  # 2026-12-23 03:33:39 UTC
D20, D21, D22, D23 = (1_797_724_800_000 + i * DAY for i in range(4))  # 12-20 … 12-23 的 00:00
CANDLES = [
    [D20, 66.92, 72.01, 66.92, 69.68],
    [D21, 69.68, 70.4, 65.55, 65.72],
    [D22, 65.72, 67.4, 63.5, 66.75],
    [D23, 66.75, 69.65, 66.75, 68.22],  # 录制时还在走的一根
]


def _body(candles: list[Any], continuation: int | None = None) -> dict[str, Any]:
    result = {"data": candles, "continuation": continuation}
    return {
        "jsonrpc": "2.0",
        "result": result,
        "usIn": 1,
        "usOut": 2,
        "usDiff": 1,
        "testnet": False,
    }


@pytest.fixture
async def collector(settings: Settings, fake_sleep: Any) -> Any:
    built = build_deribit_collector(settings, clock=FixedClock(RECORDED_AT), sleep=fake_sleep)
    yield built
    await built.aclose()


def test_collector_is_a_dvol_history_source(collector: DeribitCollector) -> None:
    assert isinstance(collector, DvolHistorySource)


@respx.mock
async def test_daily_points_are_stamped_at_the_close_and_skip_the_running_day(
    collector: DeribitCollector,
) -> None:
    route = respx.get(DVOL).respond(json=_body(CANDLES))

    points = await collector.fetch_dvol_history("BTC", D20, RECORDED_AT)

    assert dict(route.calls.last.request.url.params) == {
        "currency": "BTC",
        "start_timestamp": str(D20 - DAY),  # 收盘落在窗口里的第一根，开盘在窗口前一天
        "end_timestamp": str(RECORDED_AT),
        "resolution": "1D",
    }
    # 时间戳是收盘时刻（次日 00:00）：任何时刻都拿不到它之后才知道的值
    assert points == [
        DvolPoint("BTC", D21, 69.68),
        DvolPoint("BTC", D22, 65.72),
        DvolPoint("BTC", D23, 66.75),
    ]
    assert route.call_count == 1


@respx.mock
async def test_window_is_half_open_on_the_close_time(collector: DeribitCollector) -> None:
    respx.get(DVOL).respond(json=_body(CANDLES))
    points = await collector.fetch_dvol_history("BTC", D21 + 1, D23)
    assert [p.ts_ms for p in points] == [D22]  # D21 在窗口之前，D23 不含右端


@respx.mock
async def test_future_end_is_clamped_to_now(collector: DeribitCollector) -> None:
    route = respx.get(DVOL).respond(json=_body(CANDLES))
    points = await collector.fetch_dvol_history("BTC", D22, RECORDED_AT + 30 * DAY)
    assert route.calls.last.request.url.params["end_timestamp"] == str(RECORDED_AT)
    assert [p.ts_ms for p in points] == [D22, D23]


@respx.mock
async def test_continuation_is_followed_and_pages_are_merged_in_order(
    collector: DeribitCollector,
) -> None:
    older, newer = CANDLES[:2], CANDLES[1:]  # 两页有一根重叠
    route = respx.get(DVOL).mock(
        side_effect=[
            httpx.Response(200, json=_body(newer, continuation=D20)),
            httpx.Response(200, json=_body(older)),
        ]
    )

    points = await collector.fetch_dvol_history("BTC", D20, RECORDED_AT)

    assert route.call_count == 2
    assert route.calls[1].request.url.params["end_timestamp"] == str(D20)
    assert [p.ts_ms for p in points] == [D21, D22, D23]  # 升序、无重复


@respx.mock
async def test_paging_stops_when_the_server_keeps_handing_out_continuations(
    collector: DeribitCollector,
) -> None:
    calls = 0

    def endless(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        end = int(request.url.params["end_timestamp"])
        return httpx.Response(200, json=_body(CANDLES[:1], continuation=end - DAY))

    respx.get(DVOL).mock(side_effect=endless)

    points = await collector.fetch_dvol_history("BTC", D20 - 400 * DAY, RECORDED_AT)

    assert 1 < calls <= 8  # 有页数上限，不会无限翻
    assert [p.ts_ms for p in points] == [D21]


@respx.mock
async def test_continuation_that_does_not_move_back_ends_paging(
    collector: DeribitCollector,
) -> None:
    route = respx.get(DVOL).respond(json=_body(CANDLES, continuation=RECORDED_AT))
    await collector.fetch_dvol_history("BTC", D20, RECORDED_AT)
    assert route.call_count == 1


@respx.mock
async def test_empty_window_and_empty_response_give_no_points(
    collector: DeribitCollector,
) -> None:
    route = respx.get(DVOL).respond(json=_body([]))
    assert await collector.fetch_dvol_history("BTC", D20, RECORDED_AT) == []
    assert route.call_count == 1
    assert await collector.fetch_dvol_history("BTC", D22, D22) == []  # 空窗口不发请求
    assert (
        await collector.fetch_dvol_history("BTC", RECORDED_AT + 2 * DAY, RECORDED_AT + 9 * DAY)
        == []
    )
    assert route.call_count == 1


@respx.mock
async def test_bad_candles_are_skipped(collector: DeribitCollector) -> None:
    candles = [CANDLES[0], [D21, 1, 2], ["x", 1, 2, 3, 4], [D22, 1, 2, 3, 0], "oops", CANDLES[2]]
    respx.get(DVOL).respond(json=_body(candles))
    points = await collector.fetch_dvol_history("BTC", D20, RECORDED_AT)
    assert points == [DvolPoint("BTC", D21, 69.68), DvolPoint("BTC", D23, 66.75)]


@respx.mock
@pytest.mark.parametrize("result", [None, [], {"data": "oops"}], ids=["null", "list", "data"])
async def test_malformed_result_is_a_format_error(collector: DeribitCollector, result: Any) -> None:
    respx.get(DVOL).respond(json={"jsonrpc": "2.0", "result": result})
    with pytest.raises(ResponseFormatError):
        await collector.fetch_dvol_history("BTC", D20, RECORDED_AT)


@respx.mock
async def test_api_error_is_surfaced(collector: DeribitCollector) -> None:
    error = {"jsonrpc": "2.0", "error": {"code": -32602, "message": "Invalid params"}}
    respx.get(DVOL).respond(json=error)
    with pytest.raises(ExchangeApiError, match="Invalid params"):
        await collector.fetch_dvol_history("BTC", D20, RECORDED_AT)


async def test_invalid_symbol_is_a_programming_error(collector: DeribitCollector) -> None:
    with pytest.raises(ValueError, match="symbol"):
        await collector.fetch_dvol_history("btc-usd", D20, RECORDED_AT)
