"""看门狗接进常驻主循环：快车道卡死会退出，数据源全断不会；状态文件带上内存与发布次数。

判断逻辑（休眠、门槛、次数上限）在 `common` 的测试里；这里只验证接线，所以门槛缩到一两秒。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from chain.runtime import serve as serve_module
from chain.runtime.serve import serve
from chain.runtime.service import Service
from chain.runtime.wiring import build_app
from chain.testing import make_settings
from common.watchdog import EXIT_STALLED, Watchdog, WatchdogConfig

from .harness import FAST, clock_at, make_sources

RELAY = "http://relay.test:8081"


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


def settings_for(folder: Path) -> Any:
    return make_settings(
        db_url=f"sqlite:///{folder / 'chain.db'}", status_path=folder / "status.json",
        relay_ingest_url=RELAY, publish_retries=0, interval_s=1, hl_enabled=False,
    )  # fmt: skip


async def _until(condition: Callable[[], object], seconds: float = 10) -> None:
    async with asyncio.timeout(seconds):
        while not condition():  # noqa: ASYNC110 条件在别的线程里变，没有事件可等
            await asyncio.sleep(0.02)


@respx.mock
async def test_a_fast_lane_that_never_returns_leaves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """快车道等一个永远不来的结果；别的车道还在走，不能替它报平安。"""
    respx.post(url__startswith=RELAY).mock(httpx.Response(200))
    kennel, stop = Kennel(stall_s=600), asyncio.Event()
    monkeypatch.setattr(serve_module, "service_watchdog", kennel)

    def with_busy_stats(*args: Any, **kwargs: Any) -> Any:
        """统计车道每秒走一轮，比门槛短：它若也能报平安，这里就等不到退出。"""
        app = build_app(*args, **kwargs)
        app.service.cadence = replace(app.service.cadence, stats_s=1)
        return app

    monkeypatch.setattr(serve_module, "build_app", with_busy_stats)

    async def stuck_panorama(_self: Any, _now_ms: int) -> None:
        # 走到卡住的这一步才把门槛调低：机器再慢，也不会在前面几步就先触发
        dog = kennel.dogs[0]
        dog.cfg = replace(dog.cfg, stall_s=1.5, startup_s=1.5)
        await asyncio.Event().wait()

    monkeypatch.setattr(Service, "_panorama", stuck_panorama)
    caplog.set_level(logging.INFO)
    clock, settings = clock_at(), settings_for(tmp_path)
    task = asyncio.create_task(
        serve(settings, forever=True, clock=clock, stop=stop,
              sources=make_sources(clock, hl=False), tuning=FAST)
    )  # fmt: skip
    await _until(lambda: kennel.left, seconds=60)
    stop.set()
    assert await asyncio.wait_for(task, 10)
    assert kennel.left == [EXIT_STALLED]
    assert kennel.asked == [{"configured_s": 900, "cycle_s": 1, "path": settings.status_path}]
    scene = next(r.__dict__["ctx"] for r in caplog.records if r.getMessage() == "main_loop_stalled")
    assert any("stuck_panorama" in line for line in scene["tasks"]["fast"])


@respx.mock
async def test_losing_the_network_is_not_a_stall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """中继连不上、没有任何数据源可用：每一轮都没发出去，但一轮轮还在走。"""
    respx.post(url__startswith=RELAY).mock(side_effect=httpx.ConnectError("断网"))
    kennel, stop = Kennel(stall_s=30.0), asyncio.Event()
    monkeypatch.setattr(serve_module, "service_watchdog", kennel)
    clock, settings = clock_at(), settings_for(tmp_path)
    task = asyncio.create_task(
        serve(settings, forever=True, clock=clock, stop=stop,
              sources=make_sources(clock, hl=False), tuning=FAST)
    )  # fmt: skip
    await _until(lambda: kennel.dogs and kennel.dogs[0].scene()["rounds"] >= 5, seconds=60)
    stop.set()
    assert await asyncio.wait_for(task, 10)
    assert kennel.left == []
    data = json.loads(settings.status_path.read_text(encoding="utf-8"))
    assert data["published_ms"] is None
    assert data["publish_gave_up_1h"] >= 3
    assert data["publish_ok_1h"] == 0
    assert data["rss_mb"] > 10
