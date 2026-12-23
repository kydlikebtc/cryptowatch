"""主机级封禁登记：取更晚到期的那条、到期自动清理。"""

from __future__ import annotations

import netkit
from common.clock import FixedClock
from netkit.breaker import HostBlock, HostBlocks

NOW = 1_797_650_200_000


def test_block_keeps_the_later_expiry() -> None:
    blocks = HostBlocks(FixedClock(NOW))
    first = blocks.block("a.test", seconds=10, status=429)
    assert first == HostBlock(NOW + 10_000, 429)
    assert blocks.block("a.test", seconds=3, status=418) == first
    longer = blocks.block("a.test", seconds=60, status=418)
    assert longer == HostBlock(NOW + 60_000, 418)
    assert blocks.active("b.test") is None


def test_active_reports_remaining_and_expires() -> None:
    class _Clock:
        ms = NOW

        def now_ms(self) -> int:
            return self.ms

    clock = _Clock()
    blocks = HostBlocks(clock)
    blocks.block("a.test", seconds=5, status=429)
    clock.ms = NOW + 2_000
    active = blocks.active("a.test")
    assert active is not None
    assert active[1] == 3.0
    clock.ms = NOW + 5_000
    assert blocks.active("a.test") is None
    assert blocks.active("a.test") is None


def test_package_exports_resolve() -> None:
    for name in netkit.__all__:
        assert getattr(netkit, name) is not None
