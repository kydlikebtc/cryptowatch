"""四所 REST 采集器测试的共享夹具：录制响应加载、不等待的配置。单测一律不连网。"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from market.config import Settings, VenueLimit

FIXTURES = Path(__file__).resolve().parents[6] / "tests" / "fixtures" / "market"
VENUES = ("binance", "binance_coinm", "bybit", "okx", "coinbase")

LoadFixture = Callable[[str, str], Any]


@pytest.fixture
def load() -> LoadFixture:
    """读取 `tests/fixtures/market/<venue>/rest/<name>.json`（每次返回新对象，可放心改）。"""

    def _load(venue: str, name: str) -> Any:
        path = FIXTURES / venue / "rest" / f"{name}.json"
        return json.loads(path.read_text(encoding="utf-8"))

    return _load


@pytest.fixture
def settings() -> Settings:
    """限流放得很宽、退避为 0 的配置，保证单测不等待；不需要中继密钥。"""
    wide = VenueLimit(rps=1e6, burst=1e6, max_concurrency=4)
    return Settings.model_construct(
        http_proxy=None,
        http_max_retries=2,
        http_backoff_base_s=0.0,
        http_backoff_max_s=0.0,
        venue_limits=dict.fromkeys(VENUES, wide),
    )
