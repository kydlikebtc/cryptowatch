"""宏观采集器测试的共享夹具：录制响应、假睡眠、不等待的配置。单测一律不连网。"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from common.clock import FixedClock
from market.config import Settings
from market.p4.macro.calendar import CalendarEntry, fallback_entries
from market.p4.macro.ruleset import MacroV2Rules, load_calendar_fallback, load_macro_rules

# 录制时刻（2026-12-23 09:03:20 UTC），见 market/p4/macro/README.md 的夹具说明。
NOW_MS = 1_798_016_600_000
FIXTURES = Path(__file__).resolve().parents[5] / "tests" / "fixtures" / "p4"
_WIDE = {"rps": 1e6, "burst": 1e6, "max_concurrency": 4}

LoadJson = Callable[[str, str], Any]
LoadText = Callable[[str, str], str]


class FakeSleep:
    """记录每次睡眠时长但不真的等待。"""

    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
def load_text() -> LoadText:
    def _load(source: str, name: str) -> str:
        return (FIXTURES / source / name).read_text(encoding="utf-8")

    return _load


@pytest.fixture
def load_json(load_text: LoadText) -> LoadJson:
    def _load(source: str, name: str) -> Any:
        return json.loads(load_text(source, name).lstrip("\ufeff"))

    return _load


@pytest.fixture
def fake_sleep() -> FakeSleep:
    return FakeSleep()


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(NOW_MS)


@pytest.fixture
def now_ms() -> int:
    return NOW_MS


@pytest.fixture
def settings() -> Settings:
    """限流放得很宽、退避为 0 的配置，保证单测不等待；不读环境变量。"""
    sources = ("bitview", "bea", "fed", "bls", "bybit", "binance")
    return Settings.model_validate(
        {
            "RELAY_INGEST_SECRET": "macro-collector-test",
            "MARKET_HTTP_MAX_RETRIES": 1,
            "MARKET_HTTP_BACKOFF_BASE_S": 0.0,
            "MARKET_HTTP_BACKOFF_MAX_S": 0.0,
            "MARKET_VENUE_LIMITS": dict.fromkeys(sources, _WIDE),
        }
    )


@pytest.fixture(scope="session")
def rules() -> MacroV2Rules:
    return load_macro_rules()


@pytest.fixture(scope="session")
def fallback() -> Sequence[CalendarEntry]:
    """包内兜底表换算成的日历条目。"""
    return fallback_entries(load_calendar_fallback())
