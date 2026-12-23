"""domain_p2：聚合条 / 强平桶的派生属性与不可变性。"""

from __future__ import annotations

import dataclasses

import pytest

from market.domain_p2 import (
    TIMEFRAME_MS,
    TIMEFRAMES,
    BarAgg,
    CalcStateRecord,
    Delivery,
    ExpiryStat,
    LiqBucket,
)

T0 = 1_797_638_400_000


def test_timeframes_table() -> None:
    assert TIMEFRAMES == ("15m", "1h", "4h", "1d", "1w")
    assert [TIMEFRAME_MS[tf] // 60_000 for tf in TIMEFRAMES] == [15, 60, 240, 1440, 10080]


def test_bar_agg_derived_properties() -> None:
    bar = BarAgg("binance", "perp", "BTC", "4h", T0, 1.0, 3.0, 0.5, 2.0, 10.0, 6.5, 3.5, 238)
    assert bar.close_ms == T0 + 4 * 3_600_000
    assert bar.net_base == pytest.approx(3.0)
    assert bar.expected_minutes == 240


def test_bar_agg_without_flow_has_no_net() -> None:
    bar = BarAgg("okx", "perp", "BTC", "1h", T0, 1.0, 3.0, 0.5, 2.0, 10.0)
    assert bar.net_base is None
    assert BarAgg("okx", "perp", "BTC", "1h", T0, 1, 3, 0.5, 2, 10, 4.0, None).net_base is None


def test_liq_bucket_total() -> None:
    bucket = LiqBucket("bybit", "BTC", T0, 1.5e6, 2.5e5, 12, True, False)
    assert bucket.total_usd == pytest.approx(1.75e6)


@pytest.mark.parametrize(
    "value",
    [
        LiqBucket("bybit", "BTC", T0, 1.0, 2.0, 1, True, True),
        ExpiryStat("BTC", T0, "2026-12-25", None, 12.5),
        CalcStateRecord("wave", "structure-rules-v1", T0, "{}", T0),
        Delivery("abc", "telegram", "failed", 3, T0, "timeout"),
    ],
)
def test_p2_records_are_frozen(value: object) -> None:
    field = dataclasses.fields(value)[0].name  # type: ignore[arg-type]
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(value, field, "x")
