"""管理后台测试的公共夹具：带口令的配置、装配好的句柄、按来源 IP 造客户端、已登录的客户端。"""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from relay.admin import AdminHandle, build
from relay.config import Settings
from relay.runtime import Runtime
from relay.testing import SettingsFactory

ADMIN_BASE_URL = "http://127.0.0.1:8082"
AdminClientFactory = Callable[..., httpx.AsyncClient]


@pytest.fixture
def admin_token() -> str:
    return "unit-test-admin-token-not-a-real-one"


@pytest.fixture
def settings(make_settings: SettingsFactory, admin_token: str, tmp_path: Path) -> Settings:
    """覆盖上一级的 `settings`：多了口令，归档库指到临时目录。"""
    return make_settings(
        admin_token=SecretStr(admin_token),
        archive_db_url=f"sqlite:///{tmp_path / 'archive.db'}",
    )


@pytest.fixture
def handle(runtime: Runtime) -> Iterator[AdminHandle]:
    built = build(runtime, runtime.settings)
    yield built
    built.close()


@pytest.fixture
async def new_admin_client(handle: AdminHandle) -> AsyncIterator[AdminClientFactory]:
    """每次调用得到一个独立 Cookie 罐的客户端；默认来自回环地址。"""
    opened: list[httpx.AsyncClient] = []

    def factory(*, ip: str = "127.0.0.1", app: object = None) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(
            app=handle.app if app is None else app,  # type: ignore[arg-type]
            client=(ip, 50000),
        )
        client = httpx.AsyncClient(transport=transport, base_url=ADMIN_BASE_URL)
        opened.append(client)
        return client

    yield factory
    for client in opened:
        await client.aclose()


@pytest.fixture
def anon(new_admin_client: AdminClientFactory) -> httpx.AsyncClient:
    return new_admin_client()


@pytest.fixture
async def admin(new_admin_client: AdminClientFactory, admin_token: str) -> httpx.AsyncClient:
    client = new_admin_client()
    response = await client.post("/admin/api/login", json={"token": admin_token})
    assert response.status_code == 204, response.text
    return client


@pytest.fixture
def dump_db(runtime: Runtime) -> Callable[[], str]:
    """整个登录库的 SQL 文本：用来断言某段明文从没落过库。"""
    path = runtime.settings.db_url.removeprefix("sqlite:///")

    def dump() -> str:
        connection = sqlite3.connect(path)
        try:
            return "\n".join(connection.iterdump())
        finally:
            connection.close()

    return dump
