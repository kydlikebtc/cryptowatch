"""netkit 测试的共享夹具。单测一律不连网。"""

from __future__ import annotations

import pytest


class FakeSleep:
    """记录每次睡眠时长但不真的等待。"""

    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
def fake_sleep() -> FakeSleep:
    return FakeSleep()
