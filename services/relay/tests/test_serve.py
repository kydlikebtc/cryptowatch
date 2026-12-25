"""`python -m relay serve`：两个应用同进程、共享块存储；模块级 app。"""

from __future__ import annotations

import asyncio
import io
import logging
import socket
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from common.clock import SystemClock
from relay import cli, serve
from relay import runtime as runtime_mod
from relay.runtime import Runtime, build_runtime
from relay.testing import (
    INGEST_SECRET,
    PEPPER,
    MutableClock,
    SettingsFactory,
    fixture_bytes,
    issue_code,
    signed_headers,
)


class FakeServer:
    """替身：`serve()` 一直跑到 `should_exit` 被置位（或按设定立刻结束 / 失败）。"""

    def __init__(self, *, finish_immediately: bool = False, fail: bool = False) -> None:
        self._exit = asyncio.Event()
        self.served = False
        self._finish = finish_immediately
        self._fail = fail

    @property
    def should_exit(self) -> bool:
        return self._exit.is_set()

    @should_exit.setter
    def should_exit(self, value: bool) -> None:
        if value:
            self._exit.set()

    async def serve(self) -> None:
        self.served = True
        if self._fail:
            raise OSError("address already in use")
        if not self._finish:
            await self._exit.wait()


def test_build_servers_binds_configured_hosts_and_ports(
    make_settings: SettingsFactory, clock: MutableClock
) -> None:
    rt = build_runtime(
        make_settings(public_host="0.0.0.0", public_port=18080, ingest_port=18081),  # noqa: S104
        clock,
    )
    try:
        public, ingest = serve.build_servers(rt)
        assert (public.config.host, public.config.port) == ("0.0.0.0", 18080)  # noqa: S104
        assert (ingest.config.host, ingest.config.port) == ("127.0.0.1", 18081)
        for server in (public, ingest):
            assert isinstance(server.config.app, FastAPI)
            assert (
                server.config.proxy_headers is False
            )  # 客户端 IP 由我们按 RELAY_TRUSTED_PROXIES 判定
            assert server.config.server_header is False
        assert public.config.app is not ingest.config.app
    finally:
        rt.close()


async def test_run_servers_stops_all_when_one_exits() -> None:
    quitter, stayer = FakeServer(finish_immediately=True), FakeServer()
    await asyncio.wait_for(serve.run_servers([quitter, stayer]), timeout=5)
    assert quitter.served
    assert stayer.served
    assert stayer.should_exit


async def test_run_servers_propagates_failure_after_stopping_others() -> None:
    broken, stayer = FakeServer(fail=True), FakeServer()
    with pytest.raises(OSError, match="address already in use"):
        await asyncio.wait_for(serve.run_servers([broken, stayer]), timeout=5)
    assert stayer.should_exit


def _free_port() -> int:
    try:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])
    except OSError as exc:  # 沙箱禁止绑定本地端口
        pytest.skip(f"本机不允许绑定端口: {exc}")


async def test_real_servers_share_one_block_store(make_settings: SettingsFactory) -> None:
    """真的起两个 uvicorn：从写入口推送，立刻能从公开端口读到。"""
    public_port, ingest_port = _free_port(), _free_port()
    clock = SystemClock()
    rt = build_runtime(
        make_settings(public_port=public_port, ingest_port=ingest_port, cookie_secure=False), clock
    )
    servers = serve.build_servers(rt)
    task = asyncio.create_task(serve.run_servers(servers))
    try:
        for _ in range(500):
            if all(s.started for s in servers) or task.done():
                break
            await asyncio.sleep(0.01)
        if task.done():
            exc = task.exception()
            if isinstance(exc, (OSError, SystemExit)):
                pytest.skip(f"本机不允许监听端口: {exc!r}")
        assert all(s.started for s in servers)

        body = fixture_bytes("core")
        async with httpx.AsyncClient(trust_env=False) as c:
            pushed = await c.post(
                f"http://127.0.0.1:{ingest_port}/ingest/blocks/core",
                content=body,
                headers=signed_headers("core", body, clock.now_ms()),
            )
            assert pushed.status_code == 200, pushed.text
            base = f"http://127.0.0.1:{public_port}"
            assert (await c.get(f"{base}/healthz")).json() == {"ok": True}
            login = await c.post(f"{base}/api/auth/login", json={"code": issue_code(rt).plaintext})
            assert login.status_code == 204
            block = await c.get(f"{base}/api/blocks/core")
            assert block.status_code == 200
            assert block.headers["etag"] == f'"{pushed.json()["content_hash"]}"'
            assert "server" not in block.headers
            # 写入口不在公开端口上
            assert (await c.post(f"{base}/ingest/blocks/core", content=body)).status_code == 404
    finally:
        for s in servers:
            s.should_exit = True
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=10)
        rt.close()


def _serve_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("RELAY_DB_URL", f"sqlite:///{tmp_path / 'relay.db'}")
    monkeypatch.setenv("RELAY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("RELAY_CODE_PEPPER", PEPPER)
    monkeypatch.setenv("RELAY_INGEST_SECRET", INGEST_SECRET)


def test_serve_command_runs_both_servers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _serve_env(monkeypatch, tmp_path)
    seen: list[int] = []

    async def fake_run(servers: list[object]) -> None:
        seen.append(len(servers))

    monkeypatch.setattr(serve, "run_servers", fake_run)
    assert cli.main(["serve"], out=io.StringIO()) == 0
    assert seen == [2]


@pytest.mark.parametrize(
    ("value", "printed"),
    [(None, False), ("false", False), ("true", True)],
    ids=["不设", "关", "开"],
)
@pytest.mark.parametrize(
    ("switch", "method", "path"),
    [
        ("RELAY_INGEST_ACCESS_LOG", "POST", "/ingest/price"),
        ("RELAY_BLOCKS_ACCESS_LOG", "GET", "/api/blocks/core"),
    ],
    ids=["写入", "读块"],
)
def test_the_switches_bring_successful_requests_back_to_the_access_log(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    switch: str,
    method: str,
    path: str,
    value: str | None,
    printed: bool,
) -> None:
    _serve_env(monkeypatch, tmp_path)
    if value is None:
        monkeypatch.delenv(switch, raising=False)
    else:
        monkeypatch.setenv(switch, value)
    access = logging.getLogger("uvicorn.access")
    kept: list[bool] = []

    async def fake_run(_servers: list[object]) -> None:
        for status in (200, 401):
            args = ("127.0.0.1:5", method, path, "1.1", status)
            record = access.makeRecord(
                access.name, logging.INFO, "", 0, "%s %s %s %s %d", args, None
            )
            kept.append(bool(access.filter(record)))

    monkeypatch.setattr(serve, "run_servers", fake_run)
    assert cli.main(["serve"], out=io.StringIO()) == 0
    assert kept == [printed, True], "失败的不受开关影响"


def test_serve_command_without_secrets_exits_2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RELAY_CODE_PEPPER", raising=False)
    monkeypatch.delenv("RELAY_INGEST_SECRET", raising=False)
    assert cli.main(["serve"], out=io.StringIO()) == 2


def test_serve_command_reports_bind_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _serve_env(monkeypatch, tmp_path)

    async def failing(servers: list[object]) -> None:
        raise OSError("address already in use")

    monkeypatch.setattr(serve, "run_servers", failing)
    assert cli.main(["serve"], out=io.StringIO()) == 1


def test_serve_command_handles_ctrl_c(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _serve_env(monkeypatch, tmp_path)

    async def interrupted(servers: list[object]) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(serve, "run_servers", interrupted)
    assert cli.main(["serve"], out=io.StringIO()) == 0


def test_module_level_apps_share_default_runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _serve_env(monkeypatch, tmp_path)
    runtime_mod.reset_default_runtime()
    try:
        import relay.ingest
        import relay.public

        public_app = relay.public.app
        ingest_app = relay.ingest.app
        assert isinstance(public_app, FastAPI)
        assert isinstance(ingest_app, FastAPI)
        assert relay.public.app is public_app  # 惰性创建且只创建一次
        default: Runtime = runtime_mod.get_default_runtime()
        assert public_app.state.runtime is default
        assert ingest_app.state.runtime is default
        with pytest.raises(AttributeError):
            _ = relay.public.nope
        with pytest.raises(AttributeError):
            _ = relay.ingest.nope
    finally:
        runtime_mod.reset_default_runtime()
