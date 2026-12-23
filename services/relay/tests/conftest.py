"""中继测试的公共夹具：临时目录里的 SQLite 与块目录、可推进的时钟、ASGI 客户端。"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from relay.config import Settings
from relay.ingest import create_ingest_app
from relay.public import create_public_app
from relay.runtime import Runtime, build_runtime
from relay.testing import (
    BASE_URL,
    INGEST_SECRET,
    PEPPER,
    ClientFactory,
    MutableClock,
    SettingsFactory,
)


@pytest.fixture
def clock() -> MutableClock:
    return MutableClock()


@pytest.fixture
def make_settings(tmp_path: Path) -> SettingsFactory:
    def factory(**overrides: Any) -> Settings:
        values: dict[str, Any] = {
            "db_url": f"sqlite:///{tmp_path / 'relay.db'}",
            "data_dir": tmp_path / "data",
            "code_pepper": SecretStr(PEPPER),
            "ingest_secret": SecretStr(INGEST_SECRET),
            "code_prefix": "TEST",
            **overrides,
        }
        return Settings(**values)

    return factory


@pytest.fixture
def settings(make_settings: SettingsFactory) -> Settings:
    return make_settings()


@pytest.fixture
def runtime(settings: Settings, clock: MutableClock) -> Iterator[Runtime]:
    rt = build_runtime(settings, clock)
    yield rt
    rt.close()


@pytest.fixture
async def new_client(runtime: Runtime) -> AsyncIterator[ClientFactory]:
    """每调用一次得到一个独立 Cookie 罐的客户端，相当于一台新设备。"""
    app = create_public_app(runtime)
    opened: list[httpx.AsyncClient] = []

    def factory(
        *, ip: str = "203.0.113.10", user_agent: str = "pytest-device"
    ) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=app, client=(ip, 50000))
        client = httpx.AsyncClient(
            transport=transport, base_url=BASE_URL, headers={"User-Agent": user_agent}
        )
        opened.append(client)
        return client

    yield factory
    for client in opened:
        await client.aclose()


@pytest.fixture
def client(new_client: ClientFactory) -> httpx.AsyncClient:
    return new_client()


@pytest.fixture
async def ingest_client(runtime: Runtime) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=create_ingest_app(runtime), client=("127.0.0.1", 40000))
    async with httpx.AsyncClient(transport=transport, base_url="http://ingest.test") as c:
        yield c
