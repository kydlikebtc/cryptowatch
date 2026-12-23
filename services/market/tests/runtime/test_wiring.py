"""装配：按约定发现采集器工厂、容忍缺失 / 出错的工厂、接上实时价泵。"""

from __future__ import annotations

import importlib
import sys
import types
from typing import Any

import httpx
import pytest

from market.config import Settings
from market.rules import MarketRules
from market.runtime import wiring
from market.runtime.sources import Sources
from market.runtime.testing import (
    FakeFullVenue,
    FakeHl,
    FakePerpVenue,
    FakePriceStream,
    FakeTradeStream,
    ManualClock,
)
from market.runtime.tuning import Tuning
from market.storage.repo import MarketRepo

from .conftest import RELAY, SECRET


@pytest.fixture
def settings(clean_env: pytest.MonkeyPatch) -> Settings:
    clean_env.setenv("RELAY_INGEST_SECRET", SECRET)
    clean_env.setenv("RELAY_INGEST_URL", RELAY)
    return Settings()


def fake_module(name: str, monkeypatch: pytest.MonkeyPatch, **members: Any) -> None:
    module = types.ModuleType(name)
    for key, value in members.items():
        setattr(module, key, value)
    monkeypatch.setitem(sys.modules, name, module)


def test_build_sources_calls_each_factory_and_tolerates_broken_ones(
    settings: Settings,
    clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    seen: list[tuple[Settings, object]] = []

    def build_rest(s: Settings, *, clock: ManualClock) -> tuple[object, ...]:
        seen.append((s, clock))
        return (FakeFullVenue("binance", clock), FakePerpVenue("bybit", clock))

    def price_stream(s: Settings, clock: ManualClock) -> object:
        seen.append((s, clock))
        return FakePriceStream()

    def broken(s: Settings, clock: ManualClock) -> object:
        raise RuntimeError("缺少配置")

    def trade_stream(s: Settings, clock: ManualClock) -> list[object]:
        return [FakeTradeStream("bybit", "perp", ())]

    fake_module("fake_cex", monkeypatch, build_rest=build_rest, price_stream=price_stream,
                trade_stream=trade_stream, broken=broken)  # fmt: skip
    fake_module("fake_alt", monkeypatch, build_hl=lambda s, *, clock: FakeHl("hyperliquid", clock))
    factories = (
        wiring.Factory("fake_cex", "build_rest", True),
        wiring.Factory("fake_cex", "price_stream", False),
        wiring.Factory("fake_cex", "trade_stream", False),
        wiring.Factory("fake_cex", "broken", False),
        wiring.Factory("fake_cex", "renamed_away", False),
        wiring.Factory("fake_missing", "build", True),
        wiring.Factory("fake_alt", "build_hl", True),
    )

    sources = wiring.build_sources(settings, clock, factories)

    assert [c.venue for c in sources.rest] == ["binance", "bybit"]
    assert sources.price_stream is not None
    assert len(sources.trade_streams) == 1
    assert sources.hl is not None
    assert sources.options is None
    assert sources.macro is None
    assert seen == [(settings, clock), (settings, clock)]
    failed = [r.__dict__["ctx"]["factory"] for r in caplog.records
              if r.getMessage() == "collector_build_failed"]  # fmt: skip
    assert failed == ["broken", "renamed_away", "build"]  # 坏的 / 找不到的工厂只记日志


def test_default_factory_table_points_at_importable_modules() -> None:
    """真实工厂表只做静态核对（能导入、名字存在、可调用），不在单测里建真实连接。"""
    for factory in wiring.COLLECTOR_FACTORIES:
        function = getattr(importlib.import_module(factory.module), factory.name)
        assert callable(function), factory


async def test_publisher_pump_and_service_are_wired_from_settings(
    settings: Settings, clock: ManualClock, rules: MarketRules, repo: MarketRepo
) -> None:
    binance = FakeFullVenue("binance", clock)
    sources = Sources(rest=(FakePerpVenue("bybit", clock), binance))
    tuning = Tuning()
    async with wiring.build_http_client(settings) as client:
        assert isinstance(client, httpx.AsyncClient)
        assert client.trust_env is False
        publisher = wiring.build_publisher(settings, client, clock)
        pump = wiring.build_price_pump(settings, sources, publisher, clock, tuning)
        assert pump._fallback is binance
        assert pump._stream is None
        assert (
            wiring.build_price_pump(settings, Sources(), publisher, clock, tuning)._fallback is None
        )

        service = wiring.build_service(
            settings, rules, sources, repo, publisher, clock, tuning, pump
        )
        assert service.live_price() is None
        assert service.extra_health() == ()
        assert (service.cadences.main_s, service.cadences.options_s, service.cadences.macro_s) == (
            60, 300, 3600,
        )  # fmt: skip
        assert service.retention_ms is not None
        assert service.symbol == "BTC"

        bare = wiring.build_service(settings, rules, sources, repo, publisher, clock, tuning)
        assert bare.live_price() is None
