"""真实响应回放：正式采集器用录制时的时刻与参数重放，逐项核对口径。"""

from __future__ import annotations

import itertools

import pytest

from chain.domain import CexVenue, LiqOrder, OiPoint, TakerPoint

from .rest_support import HOUR_MS, STEP_5M, recorded, replay

_VENUES: tuple[CexVenue, ...] = ("binance", "bybit", "okx")


@pytest.mark.parametrize("venue", _VENUES)
async def test_oi_hourly_equals_five_minute_at_same_instant(venue: CexVenue) -> None:
    """两种粒度在同一时刻必须是同一个值——OKX 的行标的是周期起点，不换算就会错开。"""
    fine: list[OiPoint] = await replay(venue, "oi_5m")
    coarse: list[OiPoint] = await replay(venue, "oi_1h")
    by_ts = {p.ts_ms: p for p in fine}
    assert (len(fine), len(coarse)) == (72, 6)
    assert all(b.ts_ms - a.ts_ms == STEP_5M for a, b in itertools.pairwise(fine))
    exact = sum(p.oi_base == pytest.approx(by_ts[p.ts_ms].oi_base, rel=1e-9) for p in coarse)
    assert exact >= 5  # OKX 两种粒度偶尔有一行相差万分之二以内（各自独立快照）

    def gap(shift_ms: int) -> float:
        known = [(p, by_ts.get(p.ts_ms + shift_ms)) for p in coarse]
        return max(abs(p.oi_base / other.oi_base - 1) for p, other in known if other)

    assert gap(0) < 2e-4
    assert min(gap(-STEP_5M), gap(STEP_5M)) > 5 * gap(0)


@pytest.mark.parametrize("venue", _VENUES)
async def test_oi_usd_is_base_times_price(venue: CexVenue) -> None:
    points: list[OiPoint] = await replay(venue, "oi_5m")
    assert all(46_000 < p.oi_usd / p.oi_base < 49_000 for p in points)
    assert {(p.venue, p.symbol, p.res) for p in points} == {(venue, "BTC", "5m")}


async def test_bybit_uses_single_sided_field() -> None:
    rows = recorded("bybit", "oi_5m").body("/open-interest")["result"]["list"]
    raw = {int(r["timestamp"]): r for r in rows}
    for point in await replay("bybit", "oi_5m"):
        row = raw[point.ts_ms]
        assert point.oi_base == float(row["singleOpenInterest"])
        assert point.oi_base * 2 == pytest.approx(float(row["openInterest"]))


@pytest.mark.parametrize(
    ("venue", "kind"),
    [("bybit", "all_account")]
    + [(v, k) for v in ("binance", "okx") for k in ("top_position", "top_account", "all_account")],
)
async def test_ratios(venue: CexVenue, kind: str) -> None:
    points = await replay(venue, f"ratio_{kind}_5m")
    assert len(points) == 12
    assert {(p.venue, p.kind, p.period) for p in points} == {(venue, kind, "5m")}
    assert all(0.4 < p.long_share < 0.8 for p in points)


async def test_okx_ratio_hourly_matches_five_minute() -> None:
    fine = {p.ts_ms: p.long_share for p in await replay("okx", "ratio_all_account_5m_past")}
    coarse = await replay("okx", "ratio_all_account_1h")
    assert len(coarse) == 6
    assert all(p.long_share == pytest.approx(fine[p.ts_ms], abs=1e-9) for p in coarse)


async def test_okx_taker_hour_is_sum_of_twelve() -> None:
    fine: list[TakerPoint] = await replay("okx", "taker_5m")
    coarse: list[TakerPoint] = await replay("okx", "taker_1h")
    assert len(coarse) == 6
    for hour in coarse:
        inside = [p for p in fine if hour.ts_ms <= p.ts_ms < hour.ts_ms + HOUR_MS]
        assert len(inside) == 12
        assert hour.buy_base == pytest.approx(sum(p.buy_base for p in inside))
        assert hour.sell_base == pytest.approx(sum(p.sell_base for p in inside))


async def test_okx_taker_drops_running_period() -> None:
    record = recorded("okx", "taker_5m_latest")
    running = record.now_ms - record.now_ms % STEP_5M
    assert any(int(row[0]) == running for row in record.exchanges[0]["body"]["data"])
    points: list[TakerPoint] = await replay("okx", "taker_5m_latest")
    assert points[-1].ts_ms == running - STEP_5M


async def test_okx_liq_orders() -> None:
    orders: list[LiqOrder] = await replay("okx", "liq_orders")
    since_ms = recorded("okx", "liq_orders").call[2]
    assert orders
    assert all(o.ts_ms >= since_ms and o.price_kind == "bankruptcy" for o in orders)
    details = [
        row
        for group in recorded("okx", "liq_orders").body("/liquidation-orders")["data"]
        for row in group["details"]
    ]
    raw = {(int(r["ts"]), float(r["bkPx"])): r for r in details}
    for order in orders:
        row = raw[(order.ts_ms, order.price)]
        assert order.side == row["posSide"]
        assert order.size_base == pytest.approx(float(row["sz"]) * 0.01)


async def test_mmr_tiers() -> None:
    bybit = await replay("bybit", "mmr_tiers")
    okx = await replay("okx", "mmr_tiers", "liq_orders")
    for tiers, count, first_mmr in ((bybit, 35, 0.0033), (okx, 99, 0.004)):
        assert [t.tier for t in tiers] == list(range(1, count + 1))
        assert tiers[0].mmr == first_mmr
        assert all(a.notional_cap_usd < b.notional_cap_usd for a, b in itertools.pairwise(tiers))
        assert {t.source for t in tiers} == {"api"}
    assert bybit[0].notional_cap_usd == 300_000
    assert okx[0].notional_cap_usd == pytest.approx(1_000 * 0.01 * 47_400, rel=0.01)
