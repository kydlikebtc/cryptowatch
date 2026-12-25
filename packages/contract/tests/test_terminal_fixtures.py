"""P1 六个块的共享夹具：与生成脚本一致、哈希正确、块内与块间数值自洽。"""

import json
import math
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from contract import (
    BLOCK_SPECS,
    BlockEnvelope,
    DerivativesBlock,
    LadderBlock,
    MacroBlock,
    MarketBlock,
    OptionsBlock,
    PriceTick,
    StructureBlock,
    content_hash,
    parse_envelope,
)
from contract.samples import TERMINAL_BLOCKS, build_price_tick, build_terminal_envelopes

GENERATED_MS = 1_797_674_400_000
HOUR_MS = 3_600_000


@pytest.fixture(scope="module")
def envelopes(fixtures_dir: Path) -> dict[str, BlockEnvelope[Any]]:
    return {
        block: parse_envelope(block, (fixtures_dir / f"{block}.envelope.json").read_bytes())
        for block in TERMINAL_BLOCKS
    }


@pytest.fixture(scope="module")
def market(envelopes: dict[str, BlockEnvelope[Any]]) -> MarketBlock:
    payload = envelopes["market"].payload
    assert isinstance(payload, MarketBlock)
    return payload


@pytest.fixture(scope="module")
def derivatives(envelopes: dict[str, BlockEnvelope[Any]]) -> DerivativesBlock:
    payload = envelopes["derivatives"].payload
    assert isinstance(payload, DerivativesBlock)
    return payload


@pytest.fixture(scope="module")
def structure(envelopes: dict[str, BlockEnvelope[Any]]) -> StructureBlock:
    payload = envelopes["structure"].payload
    assert isinstance(payload, StructureBlock)
    return payload


@pytest.fixture(scope="module")
def options(envelopes: dict[str, BlockEnvelope[Any]]) -> OptionsBlock:
    payload = envelopes["options"].payload
    assert isinstance(payload, OptionsBlock)
    return payload


@pytest.fixture(scope="module")
def ladder(envelopes: dict[str, BlockEnvelope[Any]]) -> LadderBlock:
    payload = envelopes["ladder"].payload
    assert isinstance(payload, LadderBlock)
    return payload


def test_fixtures_match_generator_and_hash(
    fixtures_dir: Path, envelopes: dict[str, BlockEnvelope[Any]]
) -> None:
    built = {e.block: e for e in build_terminal_envelopes()}
    assert tuple(built) == TERMINAL_BLOCKS
    for block in TERMINAL_BLOCKS:
        assert envelopes[block] == built[block], (
            "夹具过期，请运行 uv run python -m contract.samples"
        )
        raw = json.loads((fixtures_dir / f"{block}.envelope.json").read_text(encoding="utf-8"))
        assert raw["content_hash"] == content_hash(raw["payload"])
        assert raw["cadence_s"] == BLOCK_SPECS[block].default_cadence_s
        assert raw["generated_ms"] == GENERATED_MS
    assert build_terminal_envelopes() == build_terminal_envelopes()


def test_price_tick_fixture(fixtures_dir: Path, market: MarketBlock) -> None:
    raw = json.loads((fixtures_dir / "price.tick.json").read_text(encoding="utf-8"))
    tick = PriceTick.model_validate(raw)
    assert tick == build_price_tick()
    assert (tick.symbol, tick.price) == (market.symbol, market.price)


def test_market_derived_fields(market: MarketBlock, options: OptionsBlock) -> None:
    assert market.price is not None
    assert market.ma55_daily is not None
    assert market.atr_4h is not None
    assert market.atr_1h is not None
    assert market.atr_1h < market.atr_4h
    assert market.ma55_dist_pct == pytest.approx(
        (market.price / market.ma55_daily - 1) * 100, abs=0.005
    )
    assert market.ma55_bias == ("long_only" if market.price >= market.ma55_daily else "short_only")
    assert market.cb_premium_usd is not None
    assert market.cb_premium_pct is not None
    assert math.copysign(1, market.cb_premium_usd) == math.copysign(1, market.cb_premium_pct)
    kpi = market.options_kpi
    assert (kpi.dvol, kpi.skew_25d_7d, kpi.pc_ratio_oi, kpi.gex_m, kpi.gamma_flip) == (
        options.dvol, options.skew_25d_7d, options.pc_ratio_oi, options.gex_total_m,
        options.gamma_flip,
    )  # fmt: skip
    sources = {h.source: h for h in market.data_health}
    assert {"binance.rest", "binance.ws", "deribit.rest"} <= set(sources)
    assert any(not h.ok and h.error for h in sources.values())
    assert all(h.error is None for h in sources.values() if h.ok)


def test_maxpain_pull_formula(market: MarketBlock, options: OptionsBlock) -> None:
    pull = market.maxpain_pull
    assert pull is not None
    assert market.price is not None
    assert market.atr_4h is not None
    near = [e for e in options.expiries if e.rem_h <= 168]
    source = max(near, key=lambda e: e.oi_btc)
    assert (pull.expiry, pull.mp_px, pull.rem_h, pull.oi_share) == (
        source.expiry, source.max_pain, source.rem_h, source.oi_share,
    )  # fmt: skip
    assert pull.dist_atr == pytest.approx((pull.mp_px - market.price) / market.atr_4h, abs=1e-3)
    assert pull.decay_w == pytest.approx(1 - pull.rem_h / 168, abs=1e-3)
    assert pull.pull == pytest.approx(pull.dist_atr * pull.decay_w * pull.oi_share, abs=1e-3)


def test_funding_rows(derivatives: DerivativesBlock) -> None:
    by_venue = {r.venue: r for r in derivatives.funding}
    assert by_venue["hyperliquid"].interval_h == 1
    for row in derivatives.funding:
        assert row.rate_8h_pct is not None
        assert abs(row.rate_8h_pct) < 0.2
        assert row.state_code
        assert row.state_label
    assert len({r.tone for r in derivatives.funding}) >= 2


def test_oi_rows_add_up(derivatives: DerivativesBlock, market: MarketBlock) -> None:
    total, *venues = derivatives.oi
    assert market.price is not None
    for field in ("oi_btc", "oi_usd_m", "d4_btc", "d24_btc"):
        parts = [getattr(r, field) for r in venues]
        assert getattr(total, field) == pytest.approx(
            sum(p for p in parts if p is not None), abs=0.3
        ), field
    assert total.missing_venues == tuple(r.venue for r in venues if r.oi_btc is None)
    for row in (r for r in derivatives.oi if r.venue not in total.missing_venues):
        assert row.oi_btc is not None
        assert row.d24_btc is not None
        assert row.oi_usd_m == pytest.approx(row.oi_btc * market.price / 1e6, abs=0.06)
        assert row.d24_pct == pytest.approx(
            row.d24_btc / (row.oi_btc - row.d24_btc) * 100, abs=0.006
        )
        assert (row.flow_24h is None) == (row.verdict is None) or row.venue == "total"
    with_flow = [r for r in venues if r.flow_24h is not None]
    without = [r for r in venues if r.flow_24h is None]
    assert with_flow
    assert without
    assert total.flow_24h is not None
    assert total.flow_24h.open_long == pytest.approx(
        sum(r.flow_24h.open_long for r in with_flow if r.flow_24h), abs=0.1
    )
    for row in with_flow:
        assert row.flow_24h is not None
        assert row.d24_btc is not None
        flow = row.flow_24h
        gross = sum(flow.model_dump().values())
        assert gross >= abs(row.d24_btc), "逐小时 |ΔOI| 之和不可能小于 24h 净变化"


def test_spot_rows(derivatives: DerivativesBlock, market: MarketBlock) -> None:
    assert market.price is not None
    binance, coinbase = derivatives.spot
    assert coinbase.base_30d_btc is None, "Coinbase 的 30 日基线应演示「积累中」"
    assert coinbase.zones_72h == ()
    for row in derivatives.spot:
        assert row.buy_24h_btc is not None
        assert row.sell_24h_btc is not None
        assert row.net_24h_btc is not None
        assert row.net_24h_btc == pytest.approx(row.buy_24h_btc - row.sell_24h_btc, abs=0.06)
        assert row.rate_24h == pytest.approx(row.net_24h_btc / 24, abs=0.006)
        for zones in (row.zones_24h, row.zones_72h):
            sizes = [abs(z.net_btc) for z in zones]
            assert sizes == sorted(sizes, reverse=True)
            assert all(z.hi - z.lo == 500 and z.lo % 500 == 0 for z in zones)
        asks = [w for w in row.walls if w.side == "ask"]
        bids = [w for w in row.walls if w.side == "bid"]
        assert list(row.walls) == asks + bids
        assert 1 <= len(asks) <= 3
        assert 1 <= len(bids) <= 3
        for side, low, high in ((asks, market.price, market.price * 1.03),
                                (bids, market.price * 0.97, market.price)):  # fmt: skip
            assert [w.btc for w in side] == sorted((w.btc for w in side), reverse=True)
            for wall in side:
                assert low <= wall.price <= high
                assert wall.price % 50 == 0
                assert wall.usd_m == pytest.approx(wall.btc * wall.price / 1e6, abs=0.006)
    assert {w.persistence for w in binance.walls} == {"stable", "new"}


def test_basis(derivatives: DerivativesBlock, envelopes: dict[str, BlockEnvelope[Any]]) -> None:
    basis = derivatives.basis
    assert basis.val_pct is not None
    assert basis.mean30_pct is not None
    assert basis.std30_pct is not None
    assert [v.venue for v in basis.venues] == ["binance", "bybit", "okx"]
    assert basis.venues[0].val_pct == basis.val_pct
    assert basis.z30 == pytest.approx(
        (basis.val_pct - basis.mean30_pct) / basis.std30_pct, abs=0.01
    )
    series = basis.series_24h
    values = [p.val_pct for p in series]
    assert series[-1].ts_ms == envelopes["derivatives"].generated_ms
    assert series[-1].val_pct == basis.val_pct
    assert series[-1].ts_ms - series[0].ts_ms == 24 * HOUR_MS
    assert {b.ts_ms - a.ts_ms for a, b in pairwise(series)} == {300_000}
    assert (basis.min24_pct, basis.max24_pct) == (min(values), max(values))
    assert basis.d24 == pytest.approx(basis.val_pct - values[0], abs=1e-4)
    assert basis.d1 == pytest.approx(basis.val_pct - values[-13], abs=1e-4)
    assert basis.d4 == pytest.approx(basis.val_pct - values[-49], abs=1e-4)
    assert basis.alert == "none"
    assert abs(basis.val_pct) < 0.08


def test_structure(structure: StructureBlock, market: MarketBlock) -> None:
    assert market.price is not None
    bins = {"day": 10, "week": 25, "month": 50}
    for period, bin_usd in bins.items():
        pair = getattr(structure.vp, period)
        for levels in (pair.cur, pair.prev):
            assert levels is not None
            assert levels.bin_usd == bin_usd
            assert all(v % bin_usd == 0 for v in (levels.val, levels.poc, levels.vah))
            expected = (
                "above" if market.price > levels.vah
                else "below" if market.price < levels.val else "inside"
            )  # fmt: skip
            assert levels.va_rel == expected
    assert structure.vp.day.cur is not None
    assert structure.vp.week.cur is not None
    assert structure.vp.month.cur is not None
    assert (
        structure.vp.day.cur.volume_btc
        < structure.vp.week.cur.volume_btc
        < structure.vp.month.cur.volume_btc
    )
    order = {"month": 0, "week": 1, "day": 2}
    keys = [(order[p.period], p.age_periods) for p in structure.naked_pocs]
    assert keys == sorted(keys)
    limits = {"day": 30, "week": 12, "month": 6}
    for poc in structure.naked_pocs:
        assert poc.age_periods <= limits[poc.period]
        assert poc.period_start_ms < GENERATED_MS
    assert structure.venues_used == ("binance", "bybit", "okx")


def test_naked_poc_ages_match_period_starts(structure: StructureBlock) -> None:
    day_ms = 24 * HOUR_MS
    today = GENERATED_MS - GENERATED_MS % day_ms
    for poc in structure.naked_pocs:
        if poc.period == "day":
            assert (today - poc.period_start_ms) // day_ms == poc.age_periods
        if poc.period == "week":
            monday = today - 5 * day_ms  # 2026-12-19 是周六
            assert (monday - poc.period_start_ms) // (7 * day_ms) == poc.age_periods


def test_options(options: OptionsBlock, envelopes: dict[str, BlockEnvelope[Any]]) -> None:
    assert sum(e.oi_share for e in options.expiries) == pytest.approx(1.0, abs=1e-3)
    total = sum(e.oi_btc for e in options.expiries)
    spot = 97_385.2
    for row in options.expiries:
        assert row.oi_share == pytest.approx(row.oi_btc / total, abs=1e-4)
        expiry_ms = _expiry_ms(row.expiry)
        assert row.rem_h == pytest.approx((expiry_ms - GENERATED_MS) / HOUR_MS, abs=0.01)
        assert row.atm_iv is not None
        assert row.expected_move_up is not None
        assert row.expected_move_dn is not None
        assert row.put_wall is not None
        assert row.call_wall is not None
        assert row.max_pain is not None
        move = spot * row.atm_iv / 100 * math.sqrt(row.rem_h / 8760)
        assert row.expected_move_up - spot == pytest.approx(move, abs=0.2)
        assert spot - row.expected_move_dn == pytest.approx(move, abs=0.2)
        assert row.put_wall < row.max_pain < row.call_wall
    ivs = [e.atm_iv for e in options.expiries if e.atm_iv is not None]
    assert ivs == sorted(ivs), "样例取正向期限结构"
    assert options.gex_total_m == pytest.approx(sum(g.gex_m for g in options.gex_profile), abs=0.06)
    assert options.gamma_flip is not None
    assert options.gex_total_m is not None
    assert (options.gex_total_m > 0) == (spot > options.gamma_flip)
    assert envelopes["options"].cadence_s == 300


def _expiry_ms(expiry: str) -> int:
    return int(datetime.fromisoformat(expiry).replace(hour=8, tzinfo=UTC).timestamp() * 1000)


def test_option_levels(options: OptionsBlock) -> None:
    prices = [lv.price for lv in options.levels]
    assert prices == sorted(prices, reverse=True)
    kinds = {lv.kind for lv in options.levels}
    assert kinds == {
        "call_wall", "put_wall", "gamma_flip", "max_pain", "exp_move_up", "exp_move_dn",
        "pos_gamma_peak", "neg_gamma_peak",
    }  # fmt: skip
    by_expiry = {e.expiry: e for e in options.expiries}
    profile = {g.strike: g.gex_m for g in options.gex_profile}
    for level in options.levels:
        if level.kind == "gamma_flip":
            assert (level.price, level.expiry) == (options.gamma_flip, None)
        elif level.kind == "pos_gamma_peak":
            assert profile[level.price] == max(profile.values())
        elif level.kind == "neg_gamma_peak":
            assert profile[level.price] == min(profile.values())
        else:
            assert level.expiry is not None
            row = by_expiry[level.expiry]
            field = {"exp_move_up": "expected_move_up", "exp_move_dn": "expected_move_dn"}.get(
                level.kind, level.kind
            )
            assert level.price == getattr(row, field)
            assert row.rem_h <= 168


def test_ladder_is_built_from_the_other_blocks(
    ladder: LadderBlock,
    structure: StructureBlock,
    options: OptionsBlock,
    derivatives: DerivativesBlock,
    market: MarketBlock,
) -> None:
    assert ladder.price == market.price
    assert [(c.id, c.side) for c in ladder.categories] == [
        ("structure", "upcoming"), ("naked_poc", "upcoming"), ("options", "upcoming"),
        ("orderbook", "upcoming"), ("range", "upcoming"), ("div_trap", "past"),
        ("pivot", "past"), ("breakout", "past"),
    ]  # fmt: skip
    by_cat: dict[str, list[float]] = {}
    for item in ladder.upcoming:
        by_cat.setdefault(item.cat, []).append(item.price)
    vp_prices = [
        price
        for period in ("month", "week", "day")
        for levels in (getattr(structure.vp, period).cur, getattr(structure.vp, period).prev)
        for price in (levels.vah, levels.poc, levels.val)
    ]
    assert sorted(by_cat["structure"]) == sorted(vp_prices)
    assert sorted(by_cat["naked_poc"]) == sorted(p.price for p in structure.naked_pocs)
    assert sorted(by_cat["options"]) == sorted(lv.price for lv in options.levels)
    assert sorted(by_cat["orderbook"]) == sorted(
        w.price for venue in derivatives.spot for w in venue.walls
    ), "两家现货场所的墙都列，靠标签里的场所名区分"


def test_ladder_items(ladder: LadderBlock) -> None:
    assert ladder.price is not None
    keys = [(-i.price, -i.priority) for i in ladder.upcoming]
    assert keys == sorted(keys)
    for item in ladder.upcoming:
        expected = (
            "resistance" if item.price > ladder.price
            else "support" if item.price < ladder.price else "neutral"
        )  # fmt: skip
        assert item.side == expected
        assert item.strength == ("high" if item.priority >= 70 else "med")
        assert item.kv
        assert (item.amount_m is not None) == (item.cat == "orderbook")
    prio = {i.label: i.priority for i in ladder.upcoming}
    assert prio["月 POC"] > prio["周 POC"] > prio["日 POC"]
    assert prio["月 POC"] > prio["月 VAH"] == prio["月 VAL"]
    assert prio["看涨墙 12-25"] > prio["看涨墙 12-20"], "OI 占比高的交割日更优先"
    assert {i.strength for i in ladder.upcoming} == {"high", "med"}
    assert {i.side for i in ladder.upcoming} == {"support", "resistance"}


def test_macro(envelopes: dict[str, BlockEnvelope[Any]]) -> None:
    payload = envelopes["macro"].payload
    assert isinstance(payload, MacroBlock)
    available = [i for i in payload.items if i.available]
    assert [i.id for i in available] == ["stablecoin_cap"]
    (cap,) = available
    assert (cap.unit, cap.source) == ("usd_bn", "DefiLlama")
    assert cap.as_of_ms is not None
    assert cap.as_of_ms <= GENERATED_MS
    missing = [i for i in payload.items if not i.available]
    assert len(missing) >= 5
    assert all(i.reason and i.value is None for i in missing)
    assert envelopes["macro"].cadence_s == 3600
