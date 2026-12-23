"""推送通道协议与发送结果：协议可用 isinstance 判断；结果默认值；端口协议同理。"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator

import pytest

from contract import SentinelEvent
from market.domain import DvolPoint, SourceHealth, Venue
from market.domain_p2 import LiqBucket
from market.notify.types import Channel, SendResult
from market.ports import DvolHistorySource, LiqStream
from market.sentinel.types import ChannelName


class _FakeChannel:
    def __init__(self) -> None:
        self.sent: list[str] = []

    @property
    def name(self) -> ChannelName:
        return "telegram"

    async def send(self, event: SentinelEvent) -> SendResult:
        self.sent.append(event.id)
        return SendResult(ok=True, status=200)

    async def aclose(self) -> None:
        return None


class _FakeLiq:
    venue: Venue = "bybit"

    async def buckets(self, symbol: str) -> AsyncIterator[LiqBucket]:
        yield LiqBucket("bybit", symbol, 0, 1.0, 2.0, 3, True, False)

    def health(self) -> SourceHealth:
        return SourceHealth("bybit.liq", ok=True)

    async def aclose(self) -> None:
        return None


class _FakeDvol:
    async def fetch_dvol_history(self, symbol: str, start_ms: int, end_ms: int) -> list[DvolPoint]:
        return [DvolPoint(symbol, start_ms, 55.0)]


def test_send_result_defaults() -> None:
    assert SendResult(ok=True) == SendResult(True, False, None, None, None)
    failed = SendResult(ok=False, retryable=True, status=429, error="HTTP 429", retry_after_s=3.0)
    assert (failed.retryable, failed.retry_after_s) == (True, 3.0)
    with pytest.raises(dataclasses.FrozenInstanceError):
        failed.ok = True  # type: ignore[misc]


def test_protocols_are_runtime_checkable() -> None:
    assert isinstance(_FakeChannel(), Channel)
    assert not isinstance(object(), Channel)
    assert isinstance(_FakeLiq(), LiqStream)
    assert not isinstance(_FakeDvol(), LiqStream)
    assert isinstance(_FakeDvol(), DvolHistorySource)
    assert not isinstance(_FakeChannel(), DvolHistorySource)
