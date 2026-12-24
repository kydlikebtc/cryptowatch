"""后台线程：整条链路走通、渠道坏了不影响别的、停机有上限、任何异常都关在里面。"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from relay.config import Settings
from relay.db import DatabaseError
from relay.opsalert import runner as runner_module
from relay.opsalert.monitor import OpsMonitor
from relay.opsalert.runner import THREAD_NAME, ClientFactory, OpsRunner, OpsTiming, build
from relay.opsalert.store import OpsStore
from relay.runtime import Runtime
from relay.testing import MutableClock
from sentinelkit.notify.types import SendResult

from .ops_kit import FakeChannel, logged, until
from .test_ops_facts import put_block

FAST = OpsTiming(
    round_s=0.01,
    asleep_s=float("inf"),  # 假时钟一次跳很远，不是睡眠
    heartbeat_s=0.01,
    heartbeat_timeout_s=1.0,
    close_s=3.0,
)
REFUSED = SendResult(ok=False, retryable=False, status=403, error="无权限")
Starter = Callable[..., OpsRunner]


@pytest.fixture
def start(runtime: Runtime, roomy_disk: None) -> Iterator[Starter]:
    """按生产的装配起一个后台线程，只把渠道、心跳的网络与节奏换掉。"""
    running: list[OpsRunner] = []

    def starter(*channels: FakeChannel, **kwargs: Any) -> OpsRunner:
        timing = kwargs.pop("timing", FAST)
        used = kwargs.pop("runtime", runtime)
        handle = build(used, timing=timing, channels=lambda _s, _c: channels, **kwargs)
        assert handle is not None
        running.append(handle)
        return handle

    yield starter
    for handle in running:
        handle.close()


def _open_keys(runtime: Runtime) -> list[str]:
    return [alert.key for alert in runtime.ops_status.get().open_alerts or ()]


async def _next_round(runtime: Runtime, clock: MutableClock) -> None:
    """等到此刻之后开始的一轮跑完。"""
    clock.advance(s=1)
    now_ms = clock.now_ms()
    await until(lambda: (runtime.ops_status.get().round_ms or 0) >= now_ms)


async def test_outage_and_recovery_reach_the_channel(
    runtime: Runtime, clock: MutableClock, start: Starter
) -> None:
    channel = FakeChannel()
    start(channel)
    clock.advance(s=600)
    put_block(runtime, "range", clock.now_ms())
    await _next_round(runtime, clock)
    clock.advance(s=600)
    await until(lambda: channel.titles == ["数据块停更：行情服务"])
    assert _open_keys(runtime) == ["ops_block_stale:market"]
    put_block(runtime, "range", clock.now_ms())
    await _next_round(runtime, clock)
    clock.advance(s=90)
    await until(lambda: len(channel.sent) == 2)
    assert channel.titles[-1] == "数据块恢复更新：行情服务"
    assert runtime.ops_status.get().open_alerts == ()


async def test_one_broken_channel_does_not_stop_the_other(
    runtime: Runtime, clock: MutableClock, start: Starter
) -> None:
    broken = FakeChannel("feishu", [RuntimeError("boom"), REFUSED, REFUSED])
    working = FakeChannel("telegram")
    put_block(runtime, "range", clock.now_ms())
    start(broken, working)
    clock.advance(s=600)
    await until(lambda: len(working.sent) == 1 and len(broken.tried) == 1)
    await until(lambda: runtime.ops_status.get().failing == ("feishu",))
    put_block(runtime, "range", clock.now_ms())
    await _next_round(runtime, clock)
    clock.advance(s=90)
    await until(lambda: len(working.sent) == 2)


async def test_channels_that_cannot_be_built_leave_the_log(
    runtime: Runtime, clock: MutableClock, roomy_disk: None, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(_settings: Settings, _cfg: object) -> tuple[FakeChannel, ...]:
        raise ValueError("https://hooks.example/secret-part")

    put_block(runtime, "range", clock.now_ms())
    handle = build(runtime, timing=FAST, channels=refuse)
    assert handle is not None
    clock.advance(s=600)
    await until(lambda: len(_open_keys(runtime)) == 1)
    handle.close()
    text = logged(caplog)
    assert "ops_channels_unavailable" in text
    assert "ops_alert_opened" in text
    assert "secret-part" not in text


async def test_failing_rounds_are_logged_once_and_recover(
    runtime: Runtime,
    clock: MutableClock,
    start: Starter,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    tries: list[int] = []

    def broken(_self: OpsStore, _since_ms: int) -> object:
        tries.append(1)
        raise DatabaseError("database is locked")

    put_block(runtime, "range", clock.now_ms())
    clock.advance(s=600)
    with monkeypatch.context() as patch:
        patch.setattr(OpsStore, "load", broken)
        channel = FakeChannel()
        start(channel, timing=replace(FAST, grace_s=0))
        await until(lambda: len(tries) >= 5)
        assert runtime.ops_status.get().round_ms is None
    clock.advance(s=600)
    await until(lambda: len(channel.sent) == 1)
    assert logged(caplog).count("ops_round_failed") == 1
    assert "ops_round_back" in logged(caplog)


# ---------------------------------------------------------------- 心跳


def _answering(handler: Callable[[httpx.Request], httpx.Response]) -> ClientFactory:
    return lambda _s, _t: httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _beating(settings: Settings) -> Settings:
    url = SecretStr("https://beat.example/ping/5f0c6e2a-heartbeat-key")
    return settings.model_copy(update={"ops_heartbeat_url": url})


async def test_heartbeat_runs_and_its_result_is_visible(runtime: Runtime, start: Starter) -> None:
    beats: list[str] = []
    failing = False

    def receive(request: httpx.Request) -> httpx.Response:
        beats.append(request.method)
        return httpx.Response(503 if failing else 200)

    used = replace(runtime, settings=_beating(runtime.settings))
    start(runtime=used, heartbeat_client=_answering(receive))
    await until(lambda: len(beats) >= 3)
    await until(lambda: runtime.ops_status.get().heartbeat_ok is True)
    failing = True
    await until(lambda: runtime.ops_status.get().heartbeat_ok is False)


async def test_no_heartbeat_when_rounds_keep_failing(
    runtime: Runtime, start: Starter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """判断一直跑不起来时，外面的监控应该收不到心跳，而不是以为一切正常。"""
    beats: list[int] = []

    def receive(_request: httpx.Request) -> httpx.Response:
        beats.append(1)
        return httpx.Response(200)

    def broken(_self: object) -> object:
        raise RuntimeError("bug")

    monkeypatch.setattr(OpsMonitor, "tick", broken)
    used = replace(runtime, settings=_beating(runtime.settings))
    start(runtime=used, heartbeat_client=_answering(receive))
    await until(lambda: THREAD_NAME in {t.name for t in threading.enumerate()})
    await asyncio.sleep(0.2)
    assert beats == []


# ---------------------------------------------------------------- 开关与停机


def test_disabled_starts_nothing(runtime: Runtime) -> None:
    off = replace(runtime, settings=runtime.settings.model_copy(update={"ops_enabled": False}))
    assert build(off, timing=FAST) is None
    assert THREAD_NAME not in {t.name for t in threading.enumerate()}


def test_build_failure_is_logged_not_raised(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(*_args: object) -> object:
        raise DatabaseError("disk I/O error")

    monkeypatch.setattr(runner_module, "OpsStore", refuse)
    assert build(runtime, timing=FAST) is None
    assert "ops_alerts_unavailable" in logged(caplog)
    assert runtime.ops_status.get().running is False


async def test_close_delivers_what_is_queued(
    runtime: Runtime, clock: MutableClock, start: Starter
) -> None:
    channel = FakeChannel()
    put_block(runtime, "range", clock.now_ms())
    handle = start(channel)
    clock.advance(s=600)
    await until(lambda: bool(_open_keys(runtime)))
    handle.request_stop()
    handle.close()
    handle.close()
    assert channel.closed == 1
    assert channel.titles == ["数据块停更：行情服务"]
    assert runtime.ops_status.get().running is False
    assert THREAD_NAME not in {t.name for t in threading.enumerate()}


def test_close_gives_up_on_a_stuck_round(
    runtime: Runtime,
    start: Starter,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    release, entered = threading.Event(), threading.Event()

    def stuck(_self: object) -> tuple[()]:
        entered.set()
        release.wait(10)
        return ()

    monkeypatch.setattr(OpsMonitor, "tick", stuck)
    handle = start(FakeChannel(), timing=replace(FAST, close_s=0.1))
    assert entered.wait(5)
    began = time.monotonic()
    handle.close()
    took_s = time.monotonic() - began
    release.set()
    assert took_s < 2
    assert "ops_alerts_stop_timeout" in logged(caplog)


def test_no_secret_in_startup_logs(
    runtime: Runtime, start: Starter, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    used = replace(runtime, settings=_beating(runtime.settings))
    client = _answering(lambda _r: httpx.Response(200))
    start(FakeChannel(), runtime=used, heartbeat_client=client).close()
    text = logged(caplog)
    assert "ops_alerts_started" in text
    assert "5f0c6e2a" not in text
