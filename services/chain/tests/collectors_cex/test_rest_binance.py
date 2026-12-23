"""币安统计接口：翻页、保留期、口径被拒、坏响应。"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from chain.collectors.cex.binance import BinanceRest
from chain.domain import CEX_REST_SOURCES
from chain.ports import (
    CexCollector,
    LiqOrderSource,
    MmrTierSource,
    OiHistorySource,
    RatioSource,
    TakerVolumeSource,
)
from chain.testing import ManualClock
from netkit import HttpRequestError, HttpStatusError, ResponseFormatError

from .rest_support import (
    DAY_MS,
    NOW_MS,
    STEP_5M,
    FakeServer,
    Query,
    Reply,
    collector,
    newest,
    ticks,
)

P_OI = "/futures/data/openInterestHist"
P_TOP = "/futures/data/topLongShortPositionRatio"
P_ALL = "/futures/data/globalLongShortAccountRatio"
LAST = NOW_MS // STEP_5M * STEP_5M


def _serve(row: Callable[[int], dict[str, object]]) -> Callable[[Query], Reply]:
    """文档语义：两端都含、升序、超过 limit 只留较新一端、早于 30 天整个拒绝。"""

    def handler(q: Query) -> Reply:
        start, end = int(q["startTime"]), min(int(q["endTime"]), NOW_MS)
        if start <= NOW_MS - 30 * DAY_MS:
            return 400, {"code": -1130, "msg": "parameter 'startTime' is invalid."}
        return 200, [row(ts) for ts in newest(ticks(start, end, STEP_5M), int(q["limit"]))]

    return handler


def _oi_row(ts: int) -> dict[str, object]:
    base = 100_000 + ts // STEP_5M % 1_000
    return {
        "symbol": "BTCUSDT",
        "sumOpenInterest": str(base),
        "sumOpenInterestValue": str(base * 47_000),
        "timestamp": ts,
    }


def _ratio_row(ts: int) -> dict[str, object]:
    return {"symbol": "BTCUSDT", "longAccount": "0.61", "longShortRatio": "1.56", "timestamp": ts}


def _source(server: FakeServer) -> BinanceRest:
    source = collector("binance", server, ManualClock(NOW_MS))
    assert isinstance(source, BinanceRest)
    return source


def test_capabilities() -> None:
    source = _source(FakeServer({}))
    assert isinstance(source, CexCollector)
    assert isinstance(source, OiHistorySource)
    assert isinstance(source, RatioSource)
    assert not isinstance(source, (TakerVolumeSource, LiqOrderSource, MmrTierSource))
    assert source.ratio_kinds == {"top_position", "top_account", "all_account"}


async def test_oi_pages_are_continuous() -> None:
    server = FakeServer({P_OI: _serve(_oi_row)})
    points = await _source(server).fetch_oi_history("BTC", LAST - 5 * DAY_MS, NOW_MS, "5m")
    assert [p.ts_ms for p in points] == ticks(LAST - 5 * DAY_MS, LAST, STEP_5M)
    assert len(server.queries(P_OI)) == 3
    assert {(q["symbol"], q["period"]) for q in server.queries(P_OI)} == {("BTCUSDT", "5m")}
    assert points[0].oi_usd == points[0].oi_base * 47_000


async def test_window_is_left_closed_right_open() -> None:
    server = FakeServer({P_OI: _serve(_oi_row)})
    points = await _source(server).fetch_oi_history("BTC", LAST - 3 * STEP_5M, LAST, "5m")
    assert [p.ts_ms for p in points] == [LAST - 3 * STEP_5M, LAST - 2 * STEP_5M, LAST - STEP_5M]


async def test_start_beyond_retention_is_clipped() -> None:
    server = FakeServer({P_OI: _serve(_oi_row)})
    points = await _source(server).fetch_oi_history("BTC", NOW_MS - 90 * DAY_MS, NOW_MS, "5m")
    assert NOW_MS - 30 * DAY_MS < points[0].ts_ms <= NOW_MS - 30 * DAY_MS + 4 * STEP_5M
    assert points[-1].ts_ms == LAST


async def test_window_entirely_beyond_retention_sends_nothing() -> None:
    server = FakeServer({P_OI: _serve(_oi_row)})
    old = NOW_MS - 60 * DAY_MS
    assert await _source(server).fetch_oi_history("BTC", old, old + DAY_MS, "5m") == []
    assert server.calls == []


async def test_denied_ratio_does_not_hide_behind_other_kinds() -> None:
    """大户口径要 key 时：该口径报错、健康立即不可用；全体账户与 OI 照常；恢复后转好。"""
    denied: list[int] = [401]
    ratios = _serve(_ratio_row)
    server = FakeServer(
        {
            P_OI: _serve(_oi_row),
            P_ALL: ratios,
            P_TOP: lambda q: (denied[0], {"code": -2014}) if denied else ratios(q),
        }
    )
    source = _source(server)
    window = (LAST - STEP_5M, NOW_MS)
    with pytest.raises(HttpStatusError):
        await source.fetch_ratios("BTC", "top_position", *window, "5m")
    assert len(await source.fetch_ratios("BTC", "all_account", *window, "5m")) == 2
    assert len(await source.fetch_oi_history("BTC", *window, "5m")) == 2
    health = source.health()
    assert (health.source, health.ok) == (CEX_REST_SOURCES["binance"], False)
    assert health.error is not None
    assert "top_ratio HTTP 401" in health.error

    denied.clear()
    await source.fetch_ratios("BTC", "top_position", *window, "5m")
    assert source.health().ok


async def test_other_4xx_is_not_treated_as_denied() -> None:
    server = FakeServer({P_OI: lambda _q: (400, {"code": -1121, "msg": "Invalid symbol."})})
    source = _source(server)
    with pytest.raises(HttpStatusError):
        await source.fetch_oi_history("BTC", LAST - STEP_5M, NOW_MS, "5m")
    assert "拒绝匿名访问" not in (source.health().error or "")


async def test_server_errors_are_retried_then_raised() -> None:
    server = FakeServer({P_OI: lambda _q: (502, {})})
    with pytest.raises(HttpRequestError):
        await _source(server).fetch_oi_history("BTC", LAST - STEP_5M, NOW_MS, "5m")
    assert len(server.calls) == 3


@pytest.mark.parametrize(
    "body",
    [
        {"code": 0},
        [["not", "an", "object"]],
        [{"timestamp": LAST, "sumOpenInterest": "0", "sumOpenInterestValue": "1"}],
        [{"timestamp": "soon", "sumOpenInterest": "1", "sumOpenInterestValue": "1"}],
    ],
)
async def test_malformed_body_is_rejected(body: object) -> None:
    server = FakeServer({P_OI: lambda _q: (200, body)})
    with pytest.raises(ResponseFormatError):
        await _source(server).fetch_oi_history("BTC", LAST - STEP_5M, NOW_MS, "5m")


async def test_bad_arguments() -> None:
    source = _source(FakeServer({}))
    with pytest.raises(ValueError, match="粒度"):
        await source.fetch_oi_history("BTC", 0, 1, "1m")
    with pytest.raises(ValueError, match="不支持口径"):
        await source.fetch_ratios("BTC", "whales", 0, 1, "5m")
