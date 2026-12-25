"""运维告警测试的公共夹具：临时库上的存储，以及「重启一次」的工厂。"""

from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest

from relay.opsalert import facts
from relay.opsalert.facts import FactsReader
from relay.opsalert.model import DiskState
from relay.opsalert.monitor import OpsMonitor
from relay.opsalert.rules import load_ops_rules
from relay.opsalert.runner import OpsTiming
from relay.opsalert.store import OpsStore
from relay.runtime import Runtime

from .ops_kit import GIB

GRACE_S = 180
MonitorFactory = Callable[..., OpsMonitor]


@pytest.fixture
def roomy_disk() -> Iterator[None]:
    """跑测试的机器磁盘可能真的快满了：换成一块宽裕的。"""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(facts, "read_disks", lambda _s: (DiskState("数据目录", 50 * GIB, 100 * GIB),))
        yield


@pytest.fixture
def ops_store(runtime: Runtime) -> Iterator[OpsStore]:
    opened = OpsStore(runtime.db, runtime.settings.db_url)
    yield opened
    opened.close()


@pytest.fixture
def new_monitor(runtime: Runtime, ops_store: OpsStore, roomy_disk: None) -> MonitorFactory:
    """每调用一次相当于中继重启一次：内存清空，库还在。"""

    def factory(*, has_channels: bool = True) -> OpsMonitor:
        cfg, started_ms = load_ops_rules(), runtime.clock.now_ms()
        return OpsMonitor(
            FactsReader(runtime, cfg, started_ms=started_ms),
            ops_store,
            cfg,
            runtime.clock,
            started_ms=started_ms,
            grace_s=GRACE_S,
            asleep_s=OpsTiming().asleep_s,
            has_channels=has_channels,
        )

    return factory
