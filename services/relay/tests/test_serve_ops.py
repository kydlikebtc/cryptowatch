"""启动装配里的运维告警：随服务启停；它再慢、再坏，公开口与写入口都不受影响。"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import APIRouter, FastAPI

from relay import serve
from relay.config import Settings
from relay.db import DatabaseError
from relay.opsalert import runner as ops_runner
from relay.opsalert.monitor import OpsMonitor
from relay.opsalert.runner import THREAD_NAME
from relay.runtime import Runtime, build_runtime
from relay.testing import BASE_URL, MutableClock, SettingsFactory, issue_code, login, push_block

RuntimeFactory = Callable[..., Runtime]
QUICK_S = 1.0


@pytest.fixture
def runtime_with(
    make_settings: SettingsFactory, clock: MutableClock, tmp_path: Path
) -> Iterator[RuntimeFactory]:
    opened: list[Runtime] = []

    def factory(**overrides: Any) -> Runtime:
        settings: Settings = make_settings(archive_enabled=False, **overrides)
        opened.append(build_runtime(settings, clock))
        return opened[-1]

    yield factory
    for runtime in opened:
        runtime.close()


def _ops_threads() -> int:
    return sum(thread.name == THREAD_NAME for thread in threading.enumerate())


async def _serves_quickly(servers: tuple[Any, ...], runtime: Runtime, clock: MutableClock) -> None:
    """登录、推一块、读回来都正常，而且没有被拖慢。"""
    public, ingest = (cast(FastAPI, server.config.app) for server in servers[:2])
    began = time.monotonic()
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=public), base_url=BASE_URL) as reader,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=ingest), base_url=BASE_URL) as pusher,
    ):
        await login(reader, issue_code(runtime).plaintext)
        assert (await push_block(pusher, clock, "core")).status_code == 200
        assert (await reader.get("/api/blocks/core")).status_code == 200
    assert time.monotonic() - began < QUICK_S


async def test_runs_with_the_servers_and_stops_with_them(
    runtime_with: RuntimeFactory, clock: MutableClock
) -> None:
    rt = runtime_with()
    with serve.assemble(rt) as servers:
        assert len(servers) == 2
        assert _ops_threads() == 1
        assert rt.ops_status.get().running
        await _serves_quickly(servers, rt, clock)
    assert _ops_threads() == 0
    assert not rt.ops_status.get().running


async def test_switched_off(runtime_with: RuntimeFactory, clock: MutableClock) -> None:
    rt = runtime_with(ops_enabled=False)
    with serve.assemble(rt) as servers:
        assert _ops_threads() == 0
        await _serves_quickly(servers, rt, clock)


async def test_failure_to_start_does_not_stop_the_relay(
    runtime_with: RuntimeFactory, clock: MutableClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object) -> object:
        raise DatabaseError("disk I/O error")

    monkeypatch.setattr(ops_runner, "OpsStore", refuse)
    rt = runtime_with()
    with serve.assemble(rt) as servers:
        assert _ops_threads() == 0
        await _serves_quickly(servers, rt, clock)


@pytest.mark.parametrize("problem", ["slow", "broken"])
async def test_trouble_in_the_evaluator_is_never_felt_outside(
    runtime_with: RuntimeFactory,
    clock: MutableClock,
    monkeypatch: pytest.MonkeyPatch,
    problem: str,
) -> None:
    release, entered = threading.Event(), threading.Event()

    def tick(_self: object) -> tuple[()]:
        entered.set()
        if problem == "broken":
            raise RuntimeError("bug")
        release.wait(10)
        return ()

    monkeypatch.setattr(OpsMonitor, "tick", tick)
    rt = runtime_with()
    with serve.assemble(rt) as servers:
        assert entered.wait(5)
        await _serves_quickly(servers, rt, clock)
        release.set()
    assert _ops_threads() == 0


def test_stops_first_and_closes_last(
    runtime_with: RuntimeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """先让它开始收尾，再停别的；等它发完积压的消息放在最后，两件事同时进行，停机才不会变慢。"""
    calls: list[str] = []

    class _Handle:
        def __init__(self, name: str) -> None:
            self._name = name
            self.router = APIRouter()
            self.observer = self

        def on_accepted(self, _block: object) -> None: ...

        def request_stop(self) -> None:
            calls.append(f"{self._name}:request_stop")

        def close(self) -> None:
            calls.append(f"{self._name}:close")

    monkeypatch.setattr(serve, "build_ops", lambda _runtime: _Handle("ops"))
    monkeypatch.setattr(serve, "_build_archive", lambda _runtime: _Handle("archive"))
    with serve.assemble(runtime_with()):
        pass
    assert calls == ["ops:request_stop", "archive:close", "ops:close"]
