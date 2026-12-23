"""采集器测试的共享夹具：录制响应加载、假睡眠、测试用配置。单测一律不连网。"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from squeeze.collectors.config import CollectorSettings

# 夹具录制完成后的一个时刻（UTC 毫秒）；所有「是否已收盘」的判断都以它为准。
NOW_MS = 1_797_650_200_000
FIXTURES = Path(__file__).resolve().parents[4] / "tests" / "fixtures" / "exchanges"

LoadFixture = Callable[[str, str], Any]


class FakeSleep:
    """记录每次睡眠时长但不真的等待。"""

    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
def now_ms() -> int:
    return NOW_MS


@pytest.fixture
def load_fixture() -> LoadFixture:
    def _load(exchange: str, name: str) -> Any:
        return json.loads((FIXTURES / exchange / f"{name}.json").read_text(encoding="utf-8"))

    return _load


@pytest.fixture
def fake_sleep() -> FakeSleep:
    return FakeSleep()


@pytest.fixture
def settings() -> CollectorSettings:
    """限流放得很宽、退避为 0 的配置，保证单测不等待。"""
    return CollectorSettings(
        http_proxy=None,
        http_max_retries=2,
        http_backoff_base_s=0.0,
        http_backoff_max_s=0.0,
        binance_weight_per_s=1e6,
        binance_weight_burst=1e6,
        binance_data_rps=1e6,
        binance_data_burst=1e6,
        binance_spot_weight_per_s=1e6,
        binance_spot_weight_burst=1e6,
        okx_public_rps=1e6,
        okx_public_burst=1e6,
        okx_rubik_rps=1e6,
        okx_rubik_burst=1e6,
    )
