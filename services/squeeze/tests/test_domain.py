"""squeeze.domain：采集器与引擎之间的边界类型。"""

import dataclasses
from collections.abc import Sequence

import pytest

import squeeze
from squeeze.domain import (
    DeepRow,
    ExchangeCollector,
    Kline,
    MarketRow,
    OiPoint,
    SourceHealth,
)

HOUR_MS = 3_600_000


def _kline(open_ms: int, close: float = 1.0) -> Kline:
    return Kline(open_ms=open_ms, open=1.0, high=1.2, low=0.9, close=close, vol_usd=1_000.0)


def _market_row() -> MarketRow:
    return MarketRow(
        exchange="binance",
        sym="ZEPH",
        inst_id="ZEPHUSDT",
        price=0.4821,
        chg_24h_pct=58.4,
        vol_24h_usd=412_500_000.0,
        funding_pct=-0.182,
        mark_price=0.4819,
        index_price=0.4844,
    )


def test_package_importable() -> None:
    assert squeeze.__doc__


def test_market_row_optional_fields_default_to_none() -> None:
    row = MarketRow(
        exchange="okx",
        sym="LUMO",
        inst_id="LUMO-USDT-SWAP",
        price=0.07309,
        chg_24h_pct=3.9,
        vol_24h_usd=17_200_000.0,
    )
    assert row.funding_pct is None
    assert row.mark_price is None
    assert row.index_price is None


def test_deep_row_holds_immutable_sequences() -> None:
    row = DeepRow(
        exchange="binance",
        inst_id="ZEPHUSDT",
        oi_usd=31_200_000.0,
        oi_hist=tuple(OiPoint(ts_ms=i * HOUR_MS, oi_usd=1e6 + i) for i in range(49)),
        fr_int_h=4,
        top_ls=1.92,
        glb_ls=0.88,
        taker_bs=1.21,
        klines_1d=tuple(_kline(i * 24 * HOUR_MS) for i in range(30)),
        klines_4h=(_kline(0), _kline(4 * HOUR_MS)),
    )
    assert isinstance(row.oi_hist, tuple)
    assert len(row.klines_1d) == 30
    assert row.klines_4h[-1].open_ms == 4 * HOUR_MS


def test_deep_row_minimal_has_empty_defaults() -> None:
    row = DeepRow(exchange="okx", inst_id="LUMO-USDT-SWAP")
    assert row.oi_usd is None
    assert row.oi_hist == ()
    assert row.klines_1d == ()
    assert row.klines_4h == ()
    assert (row.fr_int_h, row.top_ls, row.glb_ls, row.taker_bs) == (None, None, None, None)


@pytest.mark.parametrize(
    "instance",
    [
        _market_row(),
        DeepRow(exchange="okx", inst_id="X-USDT-SWAP"),
        OiPoint(ts_ms=0, oi_usd=1.0),
        _kline(0),
        SourceHealth(source="binance.rest", ok=True),
    ],
)
def test_domain_types_are_frozen_and_slotted(instance: object) -> None:
    assert dataclasses.is_dataclass(instance)
    field = dataclasses.fields(instance)[0].name
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(instance, field, "x")
    assert not hasattr(instance, "__dict__")


def test_source_health_defaults() -> None:
    health = SourceHealth(source="okx.rest", ok=False, error="HTTP 429")
    assert health.last_ok_ms is None
    assert health.latency_ms is None
    assert health.error == "HTTP 429"


def test_field_names_match_spec() -> None:
    def names(cls: type) -> list[str]:
        return [f.name for f in dataclasses.fields(cls)]

    assert names(MarketRow) == [
        "exchange", "sym", "inst_id", "price", "chg_24h_pct", "vol_24h_usd",
        "funding_pct", "mark_price", "index_price",
    ]  # fmt: skip
    assert names(DeepRow) == [
        "exchange", "inst_id", "oi_usd", "oi_hist", "fr_int_h", "top_ls", "glb_ls",
        "taker_bs", "klines_1d", "klines_4h",
    ]  # fmt: skip
    assert names(OiPoint) == ["ts_ms", "oi_usd"]
    assert names(Kline) == ["open_ms", "open", "high", "low", "close", "vol_usd"]
    assert names(SourceHealth) == ["source", "ok", "last_ok_ms", "latency_ms", "error"]


class _FakeCollector:
    name = "binance"

    async def fetch_universe(self) -> list[MarketRow]:
        return [_market_row()]

    async def fetch_spot_bases(self) -> frozenset[str]:
        return frozenset({"BTC"})

    async def fetch_deep(self, inst_ids: Sequence[str]) -> list[DeepRow]:
        return [DeepRow(exchange="binance", inst_id=i) for i in inst_ids]

    async def fetch_klines_15m(self, inst_id: str, start_ms: int, end_ms: int) -> list[Kline]:
        return [_kline(start_ms)]

    def health(self) -> SourceHealth:
        return SourceHealth(source="binance.rest", ok=True, last_ok_ms=1, latency_ms=20)


async def test_fake_collector_satisfies_protocol() -> None:
    collector: ExchangeCollector = _FakeCollector()
    assert isinstance(collector, ExchangeCollector)
    assert (await collector.fetch_universe())[0].sym == "ZEPH"
    assert await collector.fetch_spot_bases() == frozenset({"BTC"})
    assert [r.inst_id for r in await collector.fetch_deep(["A", "B"])] == ["A", "B"]
    assert (await collector.fetch_klines_15m("A", 900_000, 1_800_000))[0].open_ms == 900_000
    assert collector.health().ok


def test_incomplete_object_is_not_a_collector() -> None:
    class Partial:
        name = "okx"

    assert not isinstance(Partial(), ExchangeCollector)
