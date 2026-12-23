"""alt 采集器测试的共享夹具：录制响应加载、假睡眠、不等待的配置。单测一律不连网。"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from common.clock import FixedClock
from market.config import Settings

# 夹具录制时刻（UTC 毫秒，2026-12-19 05:38:42）。19DEC26 交割日在其后 2.4 小时到期。
NOW_MS = 1_797_658_722_000
FIXTURES = Path(__file__).resolve().parents[5] / "tests" / "fixtures" / "market"
_WIDE = {"rps": 1e6, "burst": 1e6, "max_concurrency": 4}

LoadFixture = Callable[[str, str], Any]


class FakeSleep:
    """记录每次睡眠时长但不真的等待。"""

    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
def load_fixture() -> LoadFixture:
    def _load(venue: str, name: str) -> Any:
        return json.loads((FIXTURES / venue / f"{name}.json").read_text(encoding="utf-8"))

    return _load


@pytest.fixture
def fake_sleep() -> FakeSleep:
    return FakeSleep()


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(NOW_MS)


@pytest.fixture
def settings() -> Settings:
    """限流放得很宽、退避为 0 的配置，保证单测不等待；不读环境变量。"""
    return Settings.model_validate(
        {
            "RELAY_INGEST_SECRET": "alt-collector-test",
            "MARKET_HTTP_MAX_RETRIES": 2,
            "MARKET_HTTP_BACKOFF_BASE_S": 0.0,
            "MARKET_HTTP_BACKOFF_MAX_S": 0.0,
            "MARKET_VENUE_LIMITS": {"hyperliquid": _WIDE, "deribit": _WIDE, "defillama": _WIDE},
        }
    )


@pytest.fixture
def now_ms() -> int:
    return NOW_MS
