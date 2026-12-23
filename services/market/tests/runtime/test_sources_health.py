"""采集器归类、关闭与健康汇总。"""

from __future__ import annotations

import logging

import pytest

from market.domain import SourceHealth
from market.runtime.health import gather_health
from market.runtime.sources import Sources, classify, close_sources
from market.runtime.testing import FakePriceStream, FakeTradeStream, ManualClock

from .conftest import Venues


def test_classify_sorts_objects_by_the_protocols_they_implement(venues: Venues) -> None:
    trades = FakeTradeStream("bybit", "perp", ())
    prices = FakePriceStream()
    sources = classify(
        [venues.defillama, prices, venues.bybit, venues.hl, trades, venues.deribit,
         venues.coinm, object()]
    )  # fmt: skip
    assert sources.rest == (venues.bybit, venues.coinm)
    assert sources.trade_streams == (trades,)
    assert sources.price_stream is prices
    assert (sources.hl, sources.options, sources.macro) == (
        venues.hl, venues.deribit, venues.defillama,
    )  # fmt: skip
    assert classify([]) == Sources()


async def test_close_sources_closes_each_object_once_and_survives_failures(
    venues: Venues, caplog: pytest.LogCaptureFixture
) -> None:
    class Broken:
        async def aclose(self) -> None:
            raise RuntimeError("关不掉")

    trades = FakeTradeStream("okx", "perp", ())
    sources = Sources(
        rest=(venues.binance, Broken(), venues.binance),  # type: ignore[arg-type]
        trade_streams=(trades,),
        hl=venues.hl,
    )
    with caplog.at_level(logging.ERROR):
        await close_sources(sources)
    assert (venues.binance.closed, venues.hl.closed, trades.closed) == (1, 1, 1)
    assert "source_close_failed" in caplog.text


def test_health_keeps_self_reported_state_in_a_stable_order(venues: Venues) -> None:
    trades = FakeTradeStream("bybit", "perp", ())
    sources = Sources(
        rest=(venues.binance, venues.bybit), trade_streams=(trades,),
        price_stream=FakePriceStream(), hl=venues.hl, options=venues.deribit,
        macro=venues.defillama,
    )  # fmt: skip
    health = gather_health(sources, {})
    assert [h.source for h in health] == [
        "binance.rest", "bybit.rest", "hyperliquid.rest", "deribit.rest", "defillama.rest",
        "bybit.ws", "binance.ws",
    ]  # fmt: skip
    assert all(h.ok for h in health)


def test_round_failures_override_a_collector_that_still_reports_ok(venues: Venues) -> None:
    venues.okx.ok = False  # 自报不可用：保留它自己的原因
    sources = Sources(rest=(venues.bybit, venues.okx))
    health = {h.source: h for h in gather_health(
        sources, {"bybit": "oi: 超时" + "x" * 500, "okx": "别的原因"}, error_chars=20
    )}  # fmt: skip
    assert health["bybit.rest"].ok is False
    assert health["bybit.rest"].error is not None
    assert health["bybit.rest"].error.startswith("oi: 超时")
    assert len(health["bybit.rest"].error) == 20
    assert health["bybit.rest"].last_ok_ms is not None  # 其余字段保留
    assert health["okx.rest"].error == "连续失败"


def test_extra_entries_replace_same_named_ones(venues: Venues) -> None:
    sources = Sources(rest=(venues.binance,), price_stream=FakePriceStream())
    extra = (SourceHealth("binance.ws", ok=False, error="行情流中断，已退回 REST 轮询"),)
    health = {h.source: h for h in gather_health(sources, {}, extra)}
    assert health["binance.ws"].ok is False
    assert health["binance.rest"].ok is True


def test_broken_health_method_counts_as_unavailable(
    clock: ManualClock, caplog: pytest.LogCaptureFixture
) -> None:
    class Raises:
        venue = "okx"

        def health(self) -> SourceHealth:
            raise RuntimeError("boom")

    class WrongType:
        venue = "bybit"

        def health(self) -> str:
            return "ok"

    sources = Sources(rest=(Raises(), WrongType()))  # type: ignore[arg-type]
    health = {h.source: h for h in gather_health(sources, {})}
    assert health["okx.rest"] == SourceHealth(
        "okx.rest", ok=False, error="读取健康状态失败: RuntimeError"
    )
    assert health["bybit.rest"].ok is False
