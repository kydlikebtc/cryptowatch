"""工厂组装与冒烟脚本的编排逻辑（不连网）。"""

from __future__ import annotations

from typing import Any

import respx

from common.clock import FixedClock
from market.collectors.cex import smoke_rest
from market.collectors.cex.factory_rest import build_cex_rest_collectors, build_coinbase_rest
from market.collectors.cex.options_rest import DEFAULT_REST_OPTIONS
from market.config import Settings
from market.domain import (
    Bar1m,
    BarHtf,
    BookLevel,
    BookSnap,
    FundingSnap,
    HtfInterval,
    MarketKind,
    OiSnap,
    PriceSnap,
    SourceHealth,
    Venue,
)
from market.ports import Collector

MIN = 60_000
NOW = 1_797_658_840_000


async def test_builds_one_collector_per_venue(settings: Settings) -> None:
    collectors = build_cex_rest_collectors(settings, clock=FixedClock(NOW))
    assert [c.venue for c in collectors] == ["binance", "binance_coinm", "bybit", "okx", "coinbase"]
    assert all(isinstance(c, Collector) for c in collectors)
    assert [c.health().source for c in collectors] == [
        "binance.rest", "binance_coinm.rest", "bybit.rest", "okx.rest", "coinbase.rest",
    ]  # fmt: skip
    for collector in collectors:
        await collector.aclose()


def test_binance_bucket_fits_the_heaviest_request() -> None:
    # 默认限流（binance rps=10 / burst=20）下，现货订单簿一次 250 权重 = 50 个令牌，桶必须装得下。
    settings = Settings.model_construct()
    limit = settings.limit_for("binance")
    opts = DEFAULT_REST_OPTIONS
    assert limit.rps * 60 * opts.binance_spot_weight_per_token <= 6000 / 2
    assert limit.rps * 60 * opts.binance_fapi_weight_per_token <= 2400 / 2
    coinm = settings.limit_for("binance_coinm")
    assert coinm.rps * 60 * opts.binance_dapi_weight_per_token <= 2400 / 2


class _Stub:
    """实现全部能力的桩采集器；`fail` 里列出的方法会抛异常。"""

    venue: Venue = "binance"
    kline_markets: frozenset[MarketKind] = frozenset({"spot", "perp"})
    book_markets: frozenset[MarketKind] = frozenset({"spot"})

    def __init__(self, fail: frozenset[str] = frozenset()) -> None:
        self.fail = fail
        self.kline_calls: list[tuple[str, int, int]] = []

    def _maybe_fail(self, name: str) -> None:
        if name in self.fail:
            raise RuntimeError(f"{name} boom")

    async def fetch_klines_1m(
        self, market: MarketKind, symbol: str, start_ms: int, end_ms: int
    ) -> list[Bar1m]:
        self._maybe_fail("klines")
        self.kline_calls.append((market, start_ms, end_ms))
        return [Bar1m("binance", market, symbol, start_ms, 1.0, 2.0, 0.5, 1.5, 3.0, 2.0, 1.0)]

    async def fetch_klines_htf(
        self, market: MarketKind, symbol: str, interval: HtfInterval, limit: int
    ) -> list[BarHtf]:
        return [BarHtf("binance", market, symbol, interval, 0, 1.0, 2.0, 0.5, 1.5, 3.0)]

    async def fetch_oi(self, symbol: str) -> OiSnap:
        self._maybe_fail("oi")
        return OiSnap("binance", symbol, NOW, 10.0, 5e6)

    async def fetch_funding(self, symbol: str) -> FundingSnap:
        return FundingSnap("binance", symbol, NOW, 0.01, 4.0)

    async def fetch_prices(self, symbol: str) -> PriceSnap:
        return PriceSnap("binance", symbol, NOW, mark_price=1.0)

    async def fetch_book(self, market: MarketKind, symbol: str, depth_pct: float) -> BookSnap:
        levels = (BookLevel(1.0, 2.0), BookLevel(0.9, 5.0))
        return BookSnap("binance", market, symbol, NOW, levels, (BookLevel(1.1, 1.0),), 3.0, 2.5)

    def health(self) -> SourceHealth:
        return SourceHealth(source="binance.rest", ok=True, last_ok_ms=NOW, latency_ms=3)

    async def aclose(self) -> None:
        return None


async def _run(stub: Collector) -> dict[str, Any]:
    return await smoke_rest.run_smoke(
        stub, symbol="BTC", clock=FixedClock(NOW + 5_000), depth_pct=3.0, backfill_days=35
    )


async def test_smoke_runs_every_capability() -> None:
    stub = _Stub()
    summary = await _run(stub)
    assert summary["ok"] is True
    assert summary["errors"] == {}
    assert summary["venue"] == "binance"
    assert set(summary["results"]) == {
        "klines_1m_perp", "klines_1m_perp_35d_ago", "klines_1m_spot", "klines_1m_spot_35d_ago",
        "klines_1d_perp", "oi", "funding", "prices", "book_spot",
    }  # fmt: skip
    last_closed = NOW // MIN * MIN
    assert ("perp", last_closed - 5 * MIN, last_closed) in stub.kline_calls
    old = last_closed - 35 * 86_400_000
    assert ("spot", old, old + 5 * MIN) in stub.kline_calls
    assert summary["results"]["oi"] == {"oi_base": 10.0, "oi_usd_m": 5.0}
    assert summary["results"]["funding"]["rate_8h_pct"] == 0.02
    assert summary["results"]["klines_1m_spot"]["with_taker_buy"] == 1
    book = summary["results"]["book_spot"]
    assert (book["best_bid"], book["best_ask"], book["covered_pct"]) == (1.0, 1.1, 2.5)
    assert book["bids"]["largest"][0] == (0.9, 5.0)
    assert summary["health"]["ok"] is True


async def test_smoke_collects_failures_without_raising() -> None:
    summary = await _run(_Stub(fail=frozenset({"oi", "klines"})))
    assert summary["ok"] is False
    assert set(summary["errors"]) == {
        "oi", "klines_1m_perp", "klines_1m_perp_35d_ago", "klines_1m_spot",
        "klines_1m_spot_35d_ago",
    }  # fmt: skip
    assert "RuntimeError" in summary["errors"]["oi"]
    assert "funding" in summary["results"]


@respx.mock
async def test_smoke_against_a_real_collector_with_only_some_capabilities(
    settings: Settings, load: Any
) -> None:
    product = "https://api.exchange.coinbase.com/products/BTC-USD"
    respx.get(f"{product}/candles").respond(json=load("coinbase", "candles_1m_latest"))
    respx.get(f"{product}/ticker").respond(json=load("coinbase", "ticker"))
    respx.get(f"{product}/book").respond(json=load("coinbase", "book_level2_trimmed"))
    collector = build_coinbase_rest(settings, clock=FixedClock(NOW))
    summary = await _run(collector)
    await collector.aclose()
    assert summary["ok"] is True
    assert set(summary["results"]) == {
        "klines_1m_spot", "klines_1m_spot_35d_ago", "prices", "book_spot",
    }  # fmt: skip


def test_smoke_settings_only_read_the_proxy() -> None:
    plain = smoke_rest._smoke_settings({})
    assert plain.http_proxy is None
    assert plain.symbol == "BTC"
    assert plain.backfill_days == 63
    proxied = smoke_rest._smoke_settings({"MARKET_HTTP_PROXY": "socks5://127.0.0.1:1080"})
    assert proxied.http_proxy == "socks5://127.0.0.1:1080"


async def test_smoke_main_reports_exit_code(monkeypatch: Any) -> None:
    built: list[_Stub] = []

    def fake_build(*_: Any, **__: Any) -> tuple[_Stub, ...]:
        built.append(_Stub(fail=frozenset({"oi"})))
        return tuple(built)

    monkeypatch.setattr(smoke_rest, "build_cex_rest_collectors", fake_build)
    assert await smoke_rest._main_async() == 1
