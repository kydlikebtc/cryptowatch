"""启动装配（P4 规格 1.5 的 R2）：按配置接上归档与管理后台、挂回放路由、停机时收尾。

这里不占端口：直接对装配出来的各个应用发请求。真实进程与信号见 `test_serve_process.py`。
"""

from __future__ import annotations

import asyncio
import io
import os
import signal
import sqlite3
import threading
from collections.abc import Callable, Sequence
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
import uvicorn
from fastapi import APIRouter, FastAPI
from pydantic import SecretStr

from contract import build_envelope, dump_envelope, parse_core_envelope
from relay import cli, serve
from relay.archive import writer as archive_writer
from relay.blocks import StoredBlock
from relay.config import ConfigError, Settings
from relay.ingest import create_ingest_app
from relay.public import create_public_app
from relay.runtime import Runtime, build_runtime
from relay.testing import (
    BASE_URL,
    INGEST_SECRET,
    PEPPER,
    MutableClock,
    SettingsFactory,
    fixture_bytes,
    issue_code,
    login,
    push_block,
)

ADMIN_TOKEN = "unit-test-admin-token-not-a-real-one"
INDEX_HTML = "<html>desk</html>"
ADMIN_PATHS = ("/admin", "/admin/", "/admin/api/login", "/admin/api/codes", "/admin/api/health")

RuntimeFactory = Callable[..., Runtime]


@pytest.fixture
def archive_file(tmp_path: Path) -> Path:
    return tmp_path / "archive.db"


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    """最小的主站产物：托管了它，公开应用才有 `/api/{rest:path}` 兜底。"""
    directory = tmp_path / "dist"
    directory.mkdir()
    (directory / "index.html").write_text(INDEX_HTML)
    return directory


@pytest.fixture
def settings(make_settings: SettingsFactory, archive_file: Path) -> Settings:
    """覆盖上一级的 `settings`：归档库指到临时目录，其余保持默认（归档开、管理后台关）。"""
    return make_settings(archive_db_url=f"sqlite:///{archive_file}")


@pytest.fixture
def runtime_with(
    settings: Settings, clock: MutableClock, request: pytest.FixtureRequest
) -> RuntimeFactory:
    def factory(**overrides: Any) -> Runtime:
        built = build_runtime(settings.model_copy(update=overrides), clock)
        request.addfinalizer(built.close)
        return built

    return factory


def _app(server: uvicorn.Server) -> FastAPI:
    return cast(FastAPI, server.config.app)


def _client(app: Any, base_url: str = BASE_URL, ip: str = "127.0.0.1") -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=(ip, 50000))
    return httpx.AsyncClient(transport=transport, base_url=base_url)


def _route_table(app: FastAPI) -> list[tuple[str, tuple[str, ...]]]:
    return [
        (str(getattr(r, "path", r)), tuple(sorted(getattr(r, "methods", None) or ())))
        for r in app.routes
    ]


def _thread_names() -> set[str]:
    return {t.name for t in threading.enumerate()}


def _archived(path: Path) -> list[tuple[str, int]]:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(
            "SELECT block, generated_ms FROM block_history ORDER BY generated_ms"
        ).fetchall()


def _core_body(at_ms: int, note: str) -> bytes:
    env = parse_core_envelope(fixture_bytes("core"))
    payload = env.payload.model_copy(update={"notices": (note,)})
    return dump_envelope(
        build_envelope("core", payload, generated_ms=at_ms, cadence_s=env.cadence_s)
    )


# ---------------------------------------------------------------- 关闭时与现在相同


async def test_everything_off_is_the_plain_two_servers(
    runtime_with: RuntimeFactory, clock: MutableClock, tmp_path: Path, static_dir: Path
) -> None:
    rt = runtime_with(archive_enabled=False, static_dir=static_dir)
    with serve.assemble(rt) as servers:
        assert len(servers) == 2
        public, ingest = (_app(s) for s in servers)
        assert _route_table(public) == _route_table(create_public_app(rt))
        assert _route_table(ingest) == _route_table(create_ingest_app(rt))
        assert public.state.runtime.observers == ()
        assert archive_writer.THREAD_NAME not in _thread_names()
        async with _client(public) as reader, _client(ingest) as pusher:
            await login(reader, issue_code(rt).plaintext)
            assert (await push_block(pusher, clock, "core")).status_code == 200
            assert (await reader.get("/api/blocks/core")).status_code == 200
            for path in ("/api/history/index", f"/api/history/core?at={clock.now_ms()}"):
                missing = await reader.get(path)
                assert (missing.status_code, missing.json()) == (404, {"error": "not_found"})
    assert "archive.db" not in os.listdir(tmp_path)


# ---------------------------------------------------------------- 归档与回放


async def test_pushed_blocks_are_archived_and_replayable(
    runtime_with: RuntimeFactory, clock: MutableClock, archive_file: Path, static_dir: Path
) -> None:
    rt = runtime_with(static_dir=static_dir)
    first_ms, second_ms = clock.now_ms() - 60_000, clock.now_ms()
    first, second = _core_body(first_ms, "旧的一份"), _core_body(second_ms, "新的一份")
    with serve.assemble(rt) as servers:
        assert len(servers) == 2
        public, ingest = (_app(s) for s in servers)
        async with _client(public) as reader, _client(ingest) as pusher:
            for body in (first, second):
                assert (await push_block(pusher, clock, "core", body)).status_code == 200
            anonymous = await reader.get("/api/history/index")
            assert anonymous.status_code == 401
            await login(reader, issue_code(rt).plaintext)

            # 托管了前端时有 /api/{rest:path} 兜底：回放路由必须排在它前面，index 也不能被当成块名。
            assert await _index_when_archived(reader, 2) == {
                "range": {"first_ms": first_ms, "last_ms": second_ms},
                "blocks": [
                    {"name": "core", "first_ms": first_ms, "last_ms": second_ms, "count": 2}
                ],
            }
            snapshot = await reader.get(f"/api/history/core?at={second_ms - 1}")
            assert snapshot.status_code == 200
            assert snapshot.content == first
            assert snapshot.headers["x-snapshot-generated-ms"] == str(first_ms)
            unknown = await reader.get("/api/nope")
            assert (unknown.status_code, unknown.json()) == (404, {"error": "not_found"})
    assert _archived(archive_file) == [("core", first_ms), ("core", second_ms)]
    assert archive_writer.THREAD_NAME not in _thread_names()


async def test_history_switch_only_hides_the_routes(
    runtime_with: RuntimeFactory, clock: MutableClock, archive_file: Path
) -> None:
    rt = runtime_with(history_enabled=False)
    with serve.assemble(rt) as servers:
        public, ingest = (_app(s) for s in servers)
        async with _client(public) as reader, _client(ingest) as pusher:
            await login(reader, issue_code(rt).plaintext)
            assert (await push_block(pusher, clock, "core")).status_code == 200
            assert (await reader.get("/api/history/index")).status_code == 404
    assert [name for name, _ in _archived(archive_file)] == ["core"]


async def test_unwritable_archive_never_affects_ingest(
    runtime_with: RuntimeFactory, clock: MutableClock, tmp_path: Path
) -> None:
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("x")
    rt = runtime_with(archive_db_url=f"sqlite:///{blocker / 'archive.db'}")
    with serve.assemble(rt) as servers:
        public, ingest = (_app(s) for s in servers)
        async with _client(public) as reader, _client(ingest) as pusher:
            await login(reader, issue_code(rt).plaintext)
            assert (await push_block(pusher, clock, "core")).status_code == 200
            assert (await reader.get("/api/blocks/core")).status_code == 200
            broken = await reader.get("/api/history/index")
            assert (broken.status_code, broken.json()) == (503, {"error": "archive_unavailable"})


def test_bad_archive_url_is_a_config_error_without_the_value(
    runtime_with: RuntimeFactory,
) -> None:
    rt = runtime_with(archive_db_url="not a url with p4ssw0rd")
    with pytest.raises(ConfigError, match="RELAY_ARCHIVE_DB_URL") as caught, serve.assemble(rt):
        pass
    assert "p4ssw0rd" not in str(caught.value)


def test_serve_command_with_bad_archive_url_exits_2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _serve_env(monkeypatch, tmp_path)
    monkeypatch.setenv("RELAY_ARCHIVE_DB_URL", "not a url")
    assert cli.main(["serve"], out=io.StringIO()) == 2


# ---------------------------------------------------------------- 管理后台


async def test_admin_app_gets_its_own_server_and_live_state(
    runtime_with: RuntimeFactory, clock: MutableClock
) -> None:
    rt = runtime_with(admin_token=SecretStr(ADMIN_TOKEN), admin_port=18082)
    with serve.assemble(rt) as servers:
        assert len(servers) == 3
        public, ingest, admin = servers
        assert (admin.config.host, admin.config.port) == ("127.0.0.1", 18082)
        assert admin.config.proxy_headers is False
        assert admin.config.server_header is False
        async with (
            _client(_app(ingest)) as pusher,
            _client(admin.config.app, "http://127.0.0.1:18082") as console,
        ):
            assert (await console.get("/admin/api/health")).status_code == 401
            entered = await console.post("/admin/api/login", json={"token": ADMIN_TOKEN})
            assert entered.status_code == 204
            assert (await push_block(pusher, clock, "core")).status_code == 200
            assert (await pusher.post("/ingest/blocks/nope", content=b"{}")).status_code == 404
            _drain(ingest)
            health = (await console.get("/admin/api/health")).text
            assert "unknown_block" in health  # 写入口的计数是同一份
            assert '"core"' in health
            versions = await console.get("/admin/api/versions")
            assert versions.status_code == 200
            assert "core" in versions.text
            # 管理端口上也没有用户接口与写入口
            for path in ("/api/blocks/core", "/api/me", "/ingest/blocks/core"):
                assert (await console.get(path)).status_code == 404
        assert len(_app(ingest).state.runtime.observers) == 2
        assert _app(public).state.runtime.blocks is rt.blocks


@pytest.mark.parametrize("with_static", [False, True])
async def test_public_and_ingest_ports_have_no_admin_routes(
    runtime_with: RuntimeFactory, static_dir: Path, with_static: bool
) -> None:
    rt = runtime_with(
        admin_token=SecretStr(ADMIN_TOKEN), static_dir=static_dir if with_static else None
    )
    with serve.assemble(rt) as (public, ingest, _admin):
        for server in (public, ingest):
            assert not [p for p, _ in _route_table(_app(server)) if "admin" in p]
        async with _client(_app(public)) as outside, _client(_app(ingest)) as pusher:
            for path in ADMIN_PATHS:
                got = await outside.get(path)
                # 托管前端时未知路径一律回退到主站首页，仍然不是管理后台。
                assert got.status_code == (200 if with_static else 404), path
                assert got.text == INDEX_HTML if with_static else "error" in got.json()
                posted = await outside.post(path, json={"token": ADMIN_TOKEN})
                assert posted.status_code in (404, 405), path
                assert "set-cookie" not in posted.headers
                assert (await pusher.get(path)).status_code == 404


def test_assembly_failure_releases_what_was_already_started(
    runtime_with: RuntimeFactory, tmp_path: Path
) -> None:
    rt = runtime_with(admin_token=SecretStr(ADMIN_TOKEN), admin_static_dir=tmp_path / "missing")
    with pytest.raises(RuntimeError, match="RELAY_ADMIN_STATIC_DIR"), serve.assemble(rt):
        pass
    assert archive_writer.THREAD_NAME not in _thread_names()


# ---------------------------------------------------------------- 收尾


class _Recorder:
    """替身句柄：记下被调用的先后；观察者很慢，用来看收尾等不等它。"""

    def __init__(self, name: str, calls: list[str], *, fail: bool = False) -> None:
        self._name = name
        self._calls = calls
        self._fail = fail
        self.release = threading.Event()
        self.observer = self
        self.router = APIRouter()
        self.app = FastAPI()

    def on_accepted(self, block: StoredBlock) -> None:
        self.release.wait(5)
        self._calls.append(f"{self._name}:{block.name}")

    def close(self) -> None:
        self._calls.append(f"{self._name}:close")
        if self._fail:
            raise OSError("disk gone")


async def test_shutdown_drains_notifications_before_closing_handles(
    runtime_with: RuntimeFactory, clock: MutableClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    archive, admin = _Recorder("archive", calls), _Recorder("admin", calls, fail=True)
    monkeypatch.setattr(serve, "build_archive", lambda _settings, *, clock: archive)
    monkeypatch.setattr(serve, "build_admin", lambda _runtime, _settings: admin)
    rt = runtime_with(admin_token=SecretStr(ADMIN_TOKEN))

    async def run_until_stopped() -> None:
        with serve.assemble(rt) as servers:
            async with _client(_app(servers[1])) as pusher:
                assert (await push_block(pusher, clock, "core")).status_code == 200
            assert calls == []
            for handle in (archive, admin):
                threading.Timer(0.1, handle.release.set).start()

    with pytest.raises(OSError, match="disk gone"):
        await run_until_stopped()
    # 通知先送完，两个句柄才关；一个关闭失败不影响另一个。
    assert calls == ["archive:core", "admin:core", "admin:close", "archive:close"]


def test_stuck_observer_only_delays_shutdown_up_to_the_limit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    asked: list[float] = []

    def wait_idle(timeout_s: float) -> bool:
        asked.append(timeout_s)
        return False

    notifier = SimpleNamespace(wait_idle=wait_idle)
    server = SimpleNamespace(
        config=SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(block_notifier=notifier)))
    )
    serve._drain_notifications(cast(uvicorn.Server, server))
    assert asked == [serve.NOTIFY_DRAIN_S]
    assert "block_notify_drain_timeout" in caplog.text


# ---------------------------------------------------------------- 信号


class _Signalled:
    """代替 `run_servers`：依次给自己发信号，等到服务被要求退出。"""

    def __init__(self, *signums: int) -> None:
        self._signums = signums

    async def __call__(self, servers: Sequence[uvicorn.Server]) -> None:
        for signum in self._signums:
            signal.raise_signal(signum)
            await asyncio.sleep(0)
            assert all(s.should_exit for s in servers)


def test_sigterm_is_replayed_only_after_cleanup(
    runtime_with: RuntimeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    archive = _Recorder("archive", calls)
    monkeypatch.setattr(serve, "build_archive", lambda _settings, *, clock: archive)
    monkeypatch.setattr(serve, "run_servers", _Signalled(signal.SIGTERM))
    monkeypatch.setattr(Runtime, "close", lambda _self: calls.append("runtime:close"))
    previous = signal.signal(signal.SIGTERM, lambda *_: calls.append("replayed"))
    try:
        serve.serve(runtime_with())
        restored = signal.getsignal(signal.SIGTERM)
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert calls == ["archive:close", "runtime:close", "replayed"]
    assert callable(restored)
    restored(signal.SIGTERM, None)
    assert calls[-1] == "replayed"  # 原来的处理函数已经装回去


def test_ctrl_c_stops_gracefully_and_exits_0(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _serve_env(monkeypatch, tmp_path)
    monkeypatch.setattr(serve, "run_servers", _Signalled(signal.SIGINT))
    assert cli.main(["serve"], out=io.StringIO()) == 0
    assert archive_writer.THREAD_NAME not in _thread_names()


def test_repeated_signals_neither_abort_nor_replay_twice(
    runtime_with: RuntimeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """进程管理器与父进程常会各发一次 SIGTERM：收尾照样做完，也只重放一次。"""
    replayed: list[int] = []
    monkeypatch.setattr(serve, "run_servers", _Signalled(signal.SIGTERM, signal.SIGTERM))
    previous = signal.signal(signal.SIGTERM, lambda signum, _frame: replayed.append(signum))
    try:
        serve.serve(runtime_with())
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert replayed == [signal.SIGTERM]
    assert archive_writer.THREAD_NAME not in _thread_names()


def test_serve_works_off_the_main_thread(
    runtime_with: RuntimeFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """信号只能在主线程接管；别的线程里照常运行与收尾。"""
    finished: list[int] = []

    async def fake_run(servers: Sequence[uvicorn.Server]) -> None:
        finished.append(len(servers))

    monkeypatch.setattr(serve, "run_servers", fake_run)
    rt = runtime_with()
    thread = threading.Thread(target=serve.serve, args=(rt,))
    thread.start()
    thread.join(10)
    assert finished == [2]


def test_servers_bound_how_long_they_wait_for_open_streams(runtime_with: RuntimeFactory) -> None:
    with serve.assemble(runtime_with(admin_token=SecretStr(ADMIN_TOKEN))) as servers:
        for server in servers:
            assert server.config.timeout_graceful_shutdown == serve.SHUTDOWN_GRACE_S


async def _cut(app: Any) -> list[dict[str, Any]]:
    """像 uvicorn 到点停机那样取消一个正在处理的请求，返回它发出的 ASGI 消息。"""
    sent: list[dict[str, Any]] = []

    async def send(message: Any) -> None:
        sent.append(message)

    async def receive() -> Any:
        await asyncio.Event().wait()

    task = asyncio.create_task(serve.CutAtShutdown(app)({"path": "/x"}, receive, send))
    await asyncio.sleep(0.01)
    task.cancel()
    await task
    return sent


async def test_open_stream_is_ended_cleanly_when_cut() -> None:
    start = {"type": "http.response.start", "status": 200, "headers": []}
    chunk = {"type": "http.response.body", "body": b"x", "more_body": True}

    async def streaming(_scope: Any, _receive: Any, send: Any) -> None:
        await send(start)
        await send(chunk)
        await asyncio.Event().wait()

    end = {"type": "http.response.body", "body": b"", "more_body": False}
    assert await _cut(streaming) == [start, chunk, end]


async def test_request_without_a_response_yet_stays_cancelled() -> None:
    """还没开始响应的请求不能假装成功：取消照常传出去，由 uvicorn 断开连接。"""

    async def pending(_scope: Any, _receive: Any, _send: Any) -> None:
        await asyncio.Event().wait()

    with pytest.raises(asyncio.CancelledError):
        await _cut(pending)


def _drain(ingest: uvicorn.Server) -> None:
    assert _app(ingest).state.block_notifier.wait_idle(5)


async def _index_when_archived(reader: httpx.AsyncClient, rows: int) -> dict[str, Any]:
    """归档在后台落库：轮询索引，等到攒够 `rows` 份。"""
    for _ in range(200):
        response = await reader.get("/api/history/index")
        assert response.status_code == 200
        index: dict[str, Any] = response.json()
        if sum(b["count"] for b in index["blocks"]) >= rows:
            return index
        await asyncio.sleep(0.02)
    raise AssertionError("等待归档落库超时")


def _serve_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("RELAY_DB_URL", f"sqlite:///{tmp_path / 'relay.db'}")
    monkeypatch.setenv("RELAY_ARCHIVE_DB_URL", f"sqlite:///{tmp_path / 'archive.db'}")
    monkeypatch.setenv("RELAY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("RELAY_CODE_PEPPER", PEPPER)
    monkeypatch.setenv("RELAY_INGEST_SECRET", INGEST_SECRET)
    monkeypatch.delenv("RELAY_ADMIN_TOKEN", raising=False)
