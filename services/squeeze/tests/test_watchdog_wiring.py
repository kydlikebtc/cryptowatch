"""看门狗接进常驻主循环：扫描卡死会退出，两所全断不会。

判断逻辑（休眠、门槛、次数上限）在 `common` 的测试里；这里只验证接线，所以门槛缩到一秒左右。
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from common.clock import SystemClock
from common.watchdog import EXIT_STALLED, Watchdog, WatchdogConfig
from squeeze import __main__ as cli
from squeeze import app as app_module
from squeeze.config import load_settings
from squeeze.domain import DeepRow
from squeeze.testing import FakeCollector, make_scenario

RELAY = "http://relay.test"
NOW = 1_800_000_000_000


@dataclass
class Kennel:
    """替换装配函数：记下传进来的参数，交出一只反应很快、不会真的结束进程的看门狗。"""

    stall_s: float
    left: list[int] = field(default_factory=list)
    asked: list[dict[str, Any]] = field(default_factory=list)
    dogs: list[Watchdog] = field(default_factory=list)

    def __call__(self, configured_s: float, *, cycle_s: float, status_path: Path) -> Watchdog:
        self.asked.append({"configured_s": configured_s, "cycle_s": cycle_s, "path": status_path})
        cfg = WatchdogConfig(
            stall_s=self.stall_s, startup_s=self.stall_s, poll_s=0.05,
            ledger=status_path.with_name("ledger"),
        )  # fmt: skip
        self.dogs.append(Watchdog(cfg, leave=self.left.append))
        return self.dogs[-1]


@pytest.fixture
def status(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "squeeze.status.json"
    monkeypatch.setenv("RELAY_INGEST_SECRET", "cli-test-secret")
    monkeypatch.setenv("RELAY_INGEST_URL", RELAY)
    monkeypatch.setenv("SQUEEZE_DB_URL", f"sqlite:///{tmp_path / 'squeeze.db'}")
    monkeypatch.setenv("SQUEEZE_STATUS_PATH", str(path))
    monkeypatch.setenv("SQUEEZE_PUBLISH_RETRIES", "0")
    monkeypatch.delenv("SQUEEZE_INTERVAL_S", raising=False)
    monkeypatch.chdir(tmp_path)
    return path


async def _until(condition: Callable[[], object], seconds: float = 10) -> None:
    async with asyncio.timeout(seconds):
        while not condition():  # noqa: ASYNC110 条件在别的线程里变，没有事件可等
            await asyncio.sleep(0.02)


@dataclass
class _HangingCollector(FakeCollector):
    on_hang: Callable[[], None] = lambda: None

    async def fetch_deep(self, inst_ids: Sequence[str]) -> list[DeepRow]:
        self.on_hang()
        await asyncio.Event().wait()
        return []


async def test_a_scan_that_never_returns_leaves(
    status: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    kennel, stop = Kennel(stall_s=600), asyncio.Event()
    healthy, okx = make_scenario(NOW)

    def tighten() -> None:
        """走到卡住的那一步才把门槛调低：机器再慢，也不会在前面几步就先触发。"""
        dog = kennel.dogs[0]
        dog.cfg = dataclasses.replace(dog.cfg, stall_s=0.2, startup_s=0.2)

    hanging = _HangingCollector(
        name="binance", universe=healthy.universe, spot_bases=healthy.spot_bases, on_hang=tighten
    )
    monkeypatch.setattr(cli, "build_collectors", lambda clock: (hanging, okx))
    monkeypatch.setattr(cli, "service_watchdog", kennel)
    caplog.set_level(logging.INFO)
    task = asyncio.create_task(
        cli.serve(load_settings(), forever=True, clock=SystemClock(), stop=stop)
    )
    await _until(lambda: kennel.left, seconds=60)
    stop.set()
    assert await asyncio.wait_for(task, timeout=5) == cli.EXIT_OK
    assert kennel.left == [EXIT_STALLED]
    assert kennel.asked == [{"configured_s": 3600, "cycle_s": 600, "path": status}]
    scene = next(r.__dict__["ctx"] for r in caplog.records if r.getMessage() == "main_loop_stalled")
    assert any("fetch_deep" in line for stack in scene["tasks"].values() for line in stack)


async def test_losing_both_exchanges_is_not_a_stall(
    status: Path, monkeypatch: pytest.MonkeyPatch, respx_mock: respx.MockRouter
) -> None:
    respx_mock.post(url__startswith=RELAY).mock(side_effect=httpx.ConnectError("断网"))
    kennel, stop = Kennel(stall_s=30.0), asyncio.Event()
    dead = tuple(
        dataclasses.replace(c, fail=frozenset({"fetch_universe"})) for c in make_scenario(NOW)
    )
    monkeypatch.setattr(cli, "build_collectors", lambda clock: dead)
    monkeypatch.setattr(cli, "service_watchdog", kennel)
    monkeypatch.setattr(app_module, "OUTAGE_RETRY_S", 0.2)
    task = asyncio.create_task(
        cli.serve(load_settings(), forever=True, clock=SystemClock(), stop=stop)
    )
    await _until(lambda: kennel.dogs and kennel.dogs[0].scene()["rounds"] >= 6, seconds=60)
    stop.set()
    assert await asyncio.wait_for(task, timeout=5) == cli.EXIT_OK
    assert kennel.left == []
    stages = [item["stage"] for item in kennel.dogs[0].scene()["last_stages"]]
    assert set(stages) == {"publish_core"}
