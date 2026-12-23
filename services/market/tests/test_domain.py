"""领域类型：不可变、派生属性、HL 上下文换算。"""

from __future__ import annotations

import dataclasses

import pytest

import market.domain as domain
from contract import OI_VENUES
from market.domain import (
    OI_VENUE_NAMES,
    Bar1m,
    FundingSnap,
    HlAssetCtx,
    OptionQuote,
    SourceHealth,
)
from netkit import SourceHealth as NetkitSourceHealth

TS = 1_797_674_400_000


def _dataclasses() -> list[type]:
    return [
        obj
        for name in domain.__all__
        if dataclasses.is_dataclass(obj := getattr(domain, name)) and isinstance(obj, type)
    ]


def test_every_domain_type_is_frozen_with_slots() -> None:
    types = _dataclasses()
    assert len(types) >= 14
    for cls in types:
        params = cls.__dataclass_params__  # type: ignore[attr-defined]
        assert params.frozen, cls.__name__
        assert hasattr(cls, "__slots__"), cls.__name__


def test_required_types_exist() -> None:
    for name in ("Bar1m", "OiSnap", "FundingSnap", "PriceSnap", "BookLevel", "BookSnap",
                 "TradeBucket", "OptionQuote", "StablecoinCap", "SourceHealth"):  # fmt: skip
        assert name in domain.__all__
    assert SourceHealth is NetkitSourceHealth


def test_bar_net_flow_is_none_without_taker_volume() -> None:
    bar = Bar1m("bybit", "perp", "BTC", TS, 97_400.0, 97_450.0, 97_380.0, 97_412.5, 31.2)
    assert bar.net_base is None
    with_flow = dataclasses.replace(bar, venue="binance", buy_base=18.0, sell_base=13.2)
    assert with_flow.net_base == pytest.approx(4.8)
    with pytest.raises(dataclasses.FrozenInstanceError):
        bar.close = 1.0  # type: ignore[misc]


@pytest.mark.parametrize(
    ("rate_pct", "interval_h", "expected"),
    [(0.01, 8.0, 0.01), (0.005, 4.0, 0.01), (0.0039, 1.0, 0.0312)],
)
def test_funding_is_normalised_to_8h(rate_pct: float, interval_h: float, expected: float) -> None:
    snap = FundingSnap("okx", "BTC", TS, rate_pct, interval_h)
    assert snap.rate_8h_pct == pytest.approx(expected)
    assert snap.next_funding_ms is None


def test_option_quote_oi_uses_contract_size() -> None:
    quote = OptionQuote(
        instrument="BTC-25DEC26-100000-C", expiry_ms=TS + 1, strike=100_000.0, kind="call",
        oi_contracts=1_250.0, contract_size=0.1, mark_iv=49.2, underlying_price=97_600.0,
    )  # fmt: skip
    assert quote.oi_base == pytest.approx(125.0)


def test_hl_context_converts_to_generic_snapshots() -> None:
    ctx = HlAssetCtx(
        symbol="BTC", ts_ms=TS, mark_price=97_410.0, oracle_price=97_395.0, oi_base=29_640.0,
        funding_rate_pct=0.0039, mid_price=97_411.5,
    )  # fmt: skip
    oi, funding, prices = ctx.to_oi(), ctx.to_funding(), ctx.to_prices()
    # 接口原值是多空两侧之和，通用快照折成单边：币数量与美元都是一半
    assert (oi.venue, oi.oi_base) == ("hyperliquid", 14_820.0)
    assert oi.oi_usd == pytest.approx(14_820.0 * 97_410.0)
    assert ctx.oi_base == 29_640.0
    assert funding.interval_h == 1.0
    assert funding.rate_8h_pct == pytest.approx(0.0312)
    assert (prices.mark_price, prices.index_price, prices.last_price, prices.spot_price) == (
        97_410.0, 97_395.0, 97_411.5, None,
    )  # fmt: skip


def test_oi_venue_names_cover_every_contract_row_except_total() -> None:
    assert set(OI_VENUE_NAMES.values()) == set(OI_VENUES) - {"total"}
