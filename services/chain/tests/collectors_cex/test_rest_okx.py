"""OKX：周期时刻换算、开区间翻页、进行中的周期、强平单翻页去重、面值与档位。"""

from __future__ import annotations

from typing import Any

import pytest

from chain.collectors.cex import okx, okx_parse
from chain.collectors.cex.okx import OkxRest
from chain.ports import (
    LiqOrderSource,
    MmrTierSource,
    OiHistorySource,
    RatioSource,
    TakerVolumeSource,
)
from chain.testing import ManualClock
from netkit import CollectorError, ExchangeApiError, ResponseFormatError

from .rest_support import (
    DAY_MS,
    HOUR_MS,
    NOW_MS,
    STEP_5M,
    FakeServer,
    Query,
    Reply,
    collector,
    newest,
    ticks,
)

P_OI = "/api/v5/rubik/stat/contracts/open-interest-history"
P_RATIO = "/api/v5/rubik/stat/contracts/long-short-account-ratio-contract"
P_TAKER = "/api/v5/rubik/stat/taker-volume-contract"
P_LIQ = "/api/v5/public/liquidation-orders"
P_INST = "/api/v5/public/instruments"
P_TIERS = "/api/v5/public/position-tiers"
P_MARK = "/api/v5/public/mark-price"
INST = "BTC-USDT-SWAP"
FACE_ROW = {
    "instId": INST,
    "ctType": "linear",
    "ctValCcy": "BTC",
    "ctVal": "0.01",
    "ctMult": "1",
}


def _ok(rows: list[Any]) -> Reply:
    return 200, {"code": "0", "msg": "", "data": rows}


def _face(_q: Query) -> Reply:
    return _ok([FACE_ROW])


def _starts(q: Query) -> list[int]:
    """文档语义：begin / end 都是开区间；含进行中的周期；最多回看 1,440 行；降序、只留较新一端。"""
    step = STEP_5M if q["period"] == "5m" else HOUR_MS
    running = NOW_MS // step * step
    oldest = running - 1_439 * step
    grid = ticks(max(int(q["begin"]) + 1, oldest), min(int(q["end"]) - 1, running), step)
    return newest(grid, int(q["limit"]))[::-1]


def _end_value(ts: int, step: int) -> int:
    """该周期**末**的 OI。"""
    return 30_000 + (ts + step) // STEP_5M % 5_000


def _oi(q: Query) -> Reply:
    step = STEP_5M if q["period"] == "5m" else HOUR_MS
    rows = [(ts, _end_value(ts, step)) for ts in _starts(q)]
    return _ok([[str(ts), str(v * 100), str(v), str(v * 47_000)] for ts, v in rows])


def _source(server: FakeServer) -> OkxRest:
    source = collector("okx", server, ManualClock(NOW_MS))
    assert isinstance(source, OkxRest)
    return source


def test_capabilities() -> None:
    source = _source(FakeServer({}))
    for capability in (
        OiHistorySource,
        RatioSource,
        TakerVolumeSource,
        LiqOrderSource,
        MmrTierSource,
    ):
        assert isinstance(source, capability)
    assert source.ratio_kinds == {"top_position", "top_account", "all_account"}


@pytest.mark.parametrize(("res", "step"), [("5m", STEP_5M), ("1h", HOUR_MS)])
async def test_oi_point_is_the_period_end(res: str, step: int) -> None:
    server = FakeServer({P_OI: _oi})
    last = NOW_MS // step * step
    points = await _source(server).fetch_oi_history("BTC", last - 250 * step, NOW_MS, res)
    assert [p.ts_ms for p in points] == ticks(last - 250 * step, last, step)
    assert len(server.calls) == 3
    assert all(p.oi_base == 30_000 + p.ts_ms // STEP_5M % 5_000 for p in points)


async def test_oi_reaches_back_to_retention_only() -> None:
    server = FakeServer({P_OI: _oi})
    points = await _source(server).fetch_oi_history("BTC", NOW_MS - 30 * DAY_MS, NOW_MS, "5m")
    assert NOW_MS - 5 * DAY_MS <= points[0].ts_ms <= NOW_MS - 5 * DAY_MS + 3 * STEP_5M
    assert len(server.calls) == 15


async def test_taker_keeps_period_start_and_column_order() -> None:
    server = FakeServer({P_TAKER: lambda q: _ok([[str(ts), "40", "60"] for ts in _starts(q)])})
    points = await _source(server).fetch_taker("BTC", NOW_MS - HOUR_MS, NOW_MS, "5m")
    last = NOW_MS // STEP_5M * STEP_5M
    assert points[-1].ts_ms == last - 2 * STEP_5M  # last 还在进行，再前一档 90 秒前才结束
    assert {(p.buy_base, p.sell_base) for p in points} == {(60.0, 40.0)}
    assert server.calls[0][1]["unit"] == "0"


@pytest.mark.parametrize(("after_end_s", "returned"), [(60, False), (149, False), (150, True)])
async def test_taker_waits_until_period_settles(after_end_s: int, returned: bool) -> None:
    """周期刚结束时数值还会涨（实测 60 秒时最多少三分之一），没定稿就不能当成完整的一档。"""
    end = NOW_MS // STEP_5M * STEP_5M
    row = [str(end - STEP_5M), "40", "60"]
    server = FakeServer({P_TAKER: lambda _q: _ok([row])})
    source = collector("okx", server, ManualClock(end + after_end_s * 1_000))
    assert isinstance(source, OkxRest)
    points = await source.fetch_taker("BTC", end - HOUR_MS, end, "5m")
    assert bool(points) is returned


async def test_ratio_converts_to_share() -> None:
    server = FakeServer({P_RATIO: lambda q: _ok([[str(ts), "3"] for ts in _starts(q)])})
    source = _source(server)
    points = await source.fetch_ratios("BTC", "all_account", NOW_MS - HOUR_MS, NOW_MS, "5m")
    assert {p.long_share for p in points} == {0.75}
    assert points[-1].ts_ms == NOW_MS // STEP_5M * STEP_5M


def _liq(ts: int, side: str = "sell", sz: str = "10", **extra: str) -> dict[str, str]:
    pos = "long" if side == "sell" else "short"
    return {"ts": str(ts), "side": side, "posSide": pos, "sz": sz, "bkPx": "47000.5", **extra}


def _liq_server(details: list[dict[str, str]]) -> FakeServer:
    """`after` 严格小于、按 ts 降序、每页 100。"""

    def handler(q: Query) -> Reply:
        older = [d for d in details if "after" not in q or int(d["ts"]) < int(q["after"])]
        page = sorted(older, key=lambda d: -int(d["ts"]))[: int(q["limit"])]
        return _ok([{"instId": INST, "details": page}] if page else [])

    return FakeServer({P_LIQ: handler, P_INST: _face})


async def test_liq_orders_do_not_lose_rows_at_page_edges() -> None:
    """第 100、101 行恰好同一毫秒：直接用最老时刻当 `after` 会漏掉第 101 行。"""
    details = [_liq(NOW_MS - 1_000 * i, sz=str(i + 1)) for i in range(99)]
    twin = NOW_MS - 1_000 * 99
    details += [_liq(twin, sz="500"), _liq(twin, "buy", sz="501"), _liq(twin - 5_000, sz="502")]
    source = _source(_liq_server(details))
    orders = await source.fetch_liq_orders("BTC", NOW_MS - HOUR_MS)
    assert len(orders) == 102
    assert [o.ts_ms for o in orders] == sorted(o.ts_ms for o in orders)
    assert {o.side for o in orders if o.ts_ms == twin} == {"long", "short"}
    assert orders[-1].size_base == pytest.approx(0.01)


async def test_liq_orders_stop_at_since() -> None:
    server = _liq_server([_liq(NOW_MS - 60_000 * i, sz=str(i + 1)) for i in range(400)])
    orders = await _source(server).fetch_liq_orders("BTC", NOW_MS - 2 * HOUR_MS)
    assert len(orders) == 121
    assert len(server.queries(P_LIQ)) == 2


async def test_liq_orders_survive_a_full_page_of_one_millisecond() -> None:
    same = [_liq(NOW_MS, sz=str(i + 1)) for i in range(100)]
    orders = await _source(_liq_server([*same, _liq(NOW_MS - 9)])).fetch_liq_orders("BTC", 0)
    assert len(orders) == 101


async def test_liq_orders_empty_and_runaway(monkeypatch: pytest.MonkeyPatch) -> None:
    assert await _source(_liq_server([])).fetch_liq_orders("BTC", 0) == []
    monkeypatch.setattr(okx, "_MAX_LIQ_PAGES", 2)
    endless = FakeServer(
        {
            P_LIQ: lambda q: _ok(
                [{"instId": INST, "details": [_liq(int(q.get("after", NOW_MS)) - 1)]}]
            ),
            P_INST: _face,
        }
    )
    with pytest.raises(CollectorError, match="分页可能失效"):
        await _source(endless).fetch_liq_orders("BTC", 0)


def test_liq_side_rules() -> None:
    def parse(row: dict[str, str], inst: str = INST) -> list[Any]:
        groups = [{"instId": inst, "details": [row]}]
        return okx_parse.parse_liq_orders(groups, "BTC", INST, face_base=0.01)

    assert parse(_liq(1, "sell"))[0].side == "long"
    assert parse(_liq(1, "buy", posSide="net"))[0].side == "short"
    assert parse(_liq(1), inst="BTC-USD-SWAP") == []
    for bad in (_liq(1, "sell", posSide="short"), _liq(1, "hold")):
        with pytest.raises(ResponseFormatError, match="方向非法"):
            parse(bad)


async def test_tiers_use_face_and_mark_price() -> None:
    rows = [
        {"tier": "2", "maxSz": "5000", "mmr": "0.005", "maxLever": "75"},
        {"tier": "1", "maxSz": "1000", "mmr": "0.004", "maxLever": "100"},
    ]
    server = FakeServer(
        {
            P_TIERS: lambda _q: _ok(rows),
            P_INST: _face,
            P_MARK: lambda _q: _ok([{"instId": INST, "markPx": "50000"}]),
        }
    )
    tiers = await _source(server).fetch_mmr_tiers("BTC")
    assert [(t.tier, t.notional_cap_usd) for t in tiers] == [(1, 500_000), (2, 2_500_000)]

    server.routes[P_MARK] = lambda _q: _ok([])
    with pytest.raises(ResponseFormatError, match="唯一的标记价"):
        await _source(server).fetch_mmr_tiers("BTC")
    with pytest.raises(ResponseFormatError, match="空的档位表"):
        okx_parse.parse_tiers([], "BTC", face_base=0.01, mark_price=1.0, as_of_ms=0)


@pytest.mark.parametrize(
    "rows",
    [[], [{**FACE_ROW, "ctType": "inverse"}], [{**FACE_ROW, "ctValCcy": "USD"}], [FACE_ROW] * 2],
)
async def test_unexpected_contract_spec_is_rejected(rows: list[Any]) -> None:
    server = FakeServer({P_INST: lambda _q: _ok(rows)})
    with pytest.raises(ResponseFormatError):
        await _source(server).fetch_liq_orders("BTC", 0)


async def test_business_codes() -> None:
    limited = [True]

    def flaky(q: Query) -> Reply:
        if limited:
            limited.pop()
            return 200, {"code": "50011", "msg": "Too Many Requests", "data": []}
        return _oi(q)

    server = FakeServer({P_OI: flaky})
    assert await _source(server).fetch_oi_history("BTC", NOW_MS - HOUR_MS, NOW_MS, "5m")
    bad = FakeServer({P_OI: lambda _q: (200, {"code": "51000", "msg": "Parameter error"})})
    with pytest.raises(ExchangeApiError, match="51000"):
        await _source(bad).fetch_oi_history("BTC", NOW_MS - HOUR_MS, NOW_MS, "5m")
