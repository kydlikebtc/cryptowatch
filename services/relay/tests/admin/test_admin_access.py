"""来源白名单、静态产物托管、公开端口与写入口上没有管理路由。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from starlette.types import Message

from relay.admin import AdminHandle, build
from relay.ingest import create_ingest_app
from relay.public import create_public_app
from relay.runtime import Runtime, build_runtime
from relay.testing import MutableClock, SettingsFactory

RuntimeFactory = Callable[..., Runtime]
AppFactory = Callable[[Runtime], FastAPI]
PROBES = (
    ("GET", "/admin"),
    ("GET", "/admin/"),
    ("POST", "/admin/api/login"),
    ("GET", "/admin/api/codes"),
    ("POST", "/admin/api/codes"),
    ("POST", "/admin/api/codes/1/revoke"),
    ("POST", "/admin/api/codes/1/extend"),
    ("POST", "/admin/api/codes/1/edit"),
    ("POST", "/admin/api/codes/1/restore"),
    ("GET", "/admin/api/sessions"),
    ("POST", "/admin/api/sessions/1/kick"),
    ("GET", "/admin/api/audit/logins"),
    ("GET", "/admin/api/audit/admin"),
    ("GET", "/admin/api/health"),
    ("GET", "/admin/api/versions"),
)


def _client(app: object, ip: str = "127.0.0.1") -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=(ip, 50000))  # type: ignore[arg-type]
    return httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8082")


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "dist-admin"
    (directory / "assets").mkdir(parents=True)
    (directory / "index.html").write_text("<title>管理后台</title>", encoding="utf-8")
    (directory / "assets" / "app.js").write_text("export {};", encoding="utf-8")
    return directory


@pytest.fixture
def runtime_with(
    make_settings: SettingsFactory, clock: MutableClock, admin_token: str
) -> Iterator[RuntimeFactory]:
    built: list[Runtime] = []

    def factory(**overrides: Any) -> Runtime:
        settings = make_settings(admin_token=SecretStr(admin_token), **overrides)
        runtime = build_runtime(settings, clock)
        built.append(runtime)
        return runtime

    yield factory
    for runtime in built:
        runtime.close()


# ---------------------------------------------------------------- 白名单


@pytest.mark.parametrize("ip", ["127.0.0.1", "127.9.9.9", "::1"])
async def test_empty_allowlist_accepts_loopback_only(
    handle: AdminHandle, admin_token: str, ip: str
) -> None:
    app = handle.app
    async with _client(app, ip) as client:
        response = await client.post("/admin/api/login", json={"token": admin_token})
        assert response.status_code == 204


@pytest.mark.parametrize("ip", ["203.0.113.9", "10.0.0.2", "172.18.0.1", "not-an-ip"])
@pytest.mark.parametrize(("method", "path"), PROBES)
async def test_other_sources_are_rejected_before_login(
    handle: AdminHandle, ip: str, method: str, path: str, admin_token: str
) -> None:
    app = handle.app
    async with _client(app, ip) as client:
        response = await client.request(
            method,
            path,
            json={"token": admin_token} if method == "POST" else None,
            headers={"X-Forwarded-For": "127.0.0.1"},  # 伪造的转发头不算数
        )
    assert (response.status_code, response.json()) == (403, {"error": "ip_not_allowed"})
    assert response.headers["x-frame-options"] == "DENY"
    assert "set-cookie" not in response.headers


async def test_a_valid_cookie_does_not_help_a_blocked_source(
    admin: httpx.AsyncClient, handle: AdminHandle
) -> None:
    app = handle.app
    async with _client(app, "203.0.113.9") as thief:
        thief.cookies = admin.cookies
        assert (await thief.get("/admin/api/codes")).status_code == 403


async def test_configured_allowlist_replaces_the_loopback_default(
    runtime_with: RuntimeFactory, admin_token: str
) -> None:
    runtime = runtime_with(admin_allow_ips=("172.18.0.0/16",))
    handle = build(runtime, runtime.settings)
    try:
        for ip, expected in (("172.18.0.1", 204), ("172.19.0.1", 403), ("127.0.0.1", 403)):
            async with _client(handle.app, ip) as client:
                response = await client.post("/admin/api/login", json={"token": admin_token})
                assert response.status_code == expected, ip
    finally:
        handle.close()


async def test_websocket_upgrades_are_closed(handle: AdminHandle) -> None:
    """后台没有 WebSocket 接口：升级请求不进路由，直接关掉。"""
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "websocket.connect"}

    async def send(message: Message) -> None:
        sent.append(message)

    scope = {"type": "websocket", "path": "/admin/", "headers": [], "client": ("127.0.0.1", 1)}
    await handle.app(scope, receive, send)
    assert sent == [{"type": "websocket.close", "code": 1008}]


def test_wide_bind_without_allowlist_is_flagged(
    runtime_with: RuntimeFactory, caplog: pytest.LogCaptureFixture
) -> None:
    runtime = runtime_with(admin_host="0.0.0.0")  # noqa: S104
    build(runtime, runtime.settings).close()
    assert "admin_allowlist_empty_on_wide_bind" in {r.getMessage() for r in caplog.records}


# ---------------------------------------------------------------- 静态产物


async def test_static_pages_are_served_under_admin(
    runtime_with: RuntimeFactory, static_dir: Path
) -> None:
    runtime = runtime_with(admin_static_dir=static_dir)
    handle = build(runtime, runtime.settings)
    try:
        async with _client(handle.app) as client:
            for path in ("/admin/", "/admin/sessions", "/admin/versions"):
                page = await client.get(path)
                assert page.status_code == 200, path
                assert "管理后台" in page.text
                assert page.headers["cache-control"] == "no-cache"
                assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
            assert (await client.get("/admin/assets/app.js")).status_code == 200
            assert (await client.get("/admin/assets/missing.js")).status_code == 404
            missing = await client.get("/admin/api/nope")
            assert (missing.status_code, missing.json()) == (404, {"error": "not_found"})
            for start in ("/", "/admin"):
                hop = await client.get(start)
                assert hop.status_code in {302, 307}
                assert httpx.URL(hop.headers["location"]).path == "/admin/"
    finally:
        handle.close()


async def test_without_static_dir_only_the_api_exists(anon: httpx.AsyncClient) -> None:
    assert (await anon.get("/admin/")).status_code == 404
    assert (await anon.get("/admin/api/codes")).status_code == 401


def test_bad_static_dir_fails_at_startup(runtime_with: RuntimeFactory, tmp_path: Path) -> None:
    runtime = runtime_with(admin_static_dir=tmp_path / "nope")
    with pytest.raises(RuntimeError, match="RELAY_ADMIN_STATIC_DIR"):
        build(runtime, runtime.settings)


# ---------------------------------------------------------------- 与另外两个应用隔离


def test_build_needs_a_token(make_settings: SettingsFactory, clock: MutableClock) -> None:
    runtime = build_runtime(make_settings(), clock)
    try:
        with pytest.raises(ValueError, match="RELAY_ADMIN_TOKEN"):
            build(runtime, runtime.settings)
    finally:
        runtime.close()


@pytest.mark.parametrize("factory", [create_public_app, create_ingest_app])
@pytest.mark.parametrize(("method", "path"), PROBES)
async def test_admin_routes_do_not_exist_elsewhere(
    runtime: Runtime,
    handle: AdminHandle,
    admin_token: str,
    factory: AppFactory,
    method: str,
    path: str,
) -> None:
    """管理应用已经启用时，公开端口与写入口仍然不认识任何管理路径。"""
    app = factory(runtime)
    async with _client(app) as client:
        body = {"token": admin_token} if method == "POST" else None
        response = await client.request(method, path, json=body)
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    assert "set-cookie" not in response.headers


async def test_public_spa_fallback_never_serves_admin_data(
    runtime_with: RuntimeFactory, static_dir: Path, tmp_path: Path, admin_token: str
) -> None:
    """公开应用托管前端时，未知路径回退到它自己的首页；POST 到管理路径不会被处理。"""
    public_dir = tmp_path / "dist"
    public_dir.mkdir()
    (public_dir / "index.html").write_text("<title>公开页面</title>", encoding="utf-8")
    runtime = runtime_with(static_dir=public_dir, admin_static_dir=static_dir)
    handle = build(runtime, runtime.settings)
    try:
        async with _client(create_public_app(runtime)) as client:
            for path in ("/admin/", "/admin/api/codes", "/admin/api/health"):
                page = await client.get(path)
                assert "公开页面" in page.text
                assert "管理后台" not in page.text
            login = await client.post("/admin/api/login", json={"token": admin_token})
            assert login.status_code == 405
            assert "set-cookie" not in login.headers
    finally:
        handle.close()
