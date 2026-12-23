"""回放接口：鉴权、取「不晚于 at 的最近一份」原文、范围、限速、索引、路由顺序。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from contract import build_envelope, dump_envelope, parse_core_envelope
from relay.archive import ArchiveHandle, build
from relay.blocks import StoredBlock
from relay.public import create_public_app
from relay.runtime import Runtime
from relay.testing import BASE_URL, DAY_MS, START_MS, fixture_bytes, issue_code, login

from .archive_sample import MINUTE_MS, WAIT_S, db_path, make_block

NOW = START_MS


@dataclass
class Stand:
    app: FastAPI
    client: httpx.AsyncClient
    handle: ArchiveHandle
    runtime: Runtime

    def archive(self, *blocks: StoredBlock) -> None:
        for block in blocks:
            self.handle.observer.on_accepted(block)
        assert self.handle.wait_idle(WAIT_S)

    def new_client(self) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=self.app, client=("203.0.113.10", 50000))
        return httpx.AsyncClient(transport=transport, base_url=BASE_URL)


@pytest.fixture
def overrides() -> dict[str, object]:
    return {}


@pytest.fixture
async def stand(
    runtime: Runtime, tmp_path: Path, overrides: dict[str, object]
) -> AsyncIterator[Stand]:
    archive_url = f"sqlite:///{db_path(tmp_path)}"
    settings = runtime.settings.model_copy(update={"archive_db_url": archive_url, **overrides})
    handle = build(settings, clock=runtime.clock)
    app = create_public_app(runtime)
    app.include_router(handle.router)
    result = Stand(app, httpx.AsyncClient(), handle, runtime)
    await result.client.aclose()
    result.client = result.new_client()
    await login(result.client, issue_code(runtime).plaintext)
    yield result
    await result.client.aclose()
    handle.close()


def _core(at_ms: int, note: str) -> StoredBlock:
    env = parse_core_envelope(fixture_bytes("core"))
    payload = env.payload.model_copy(update={"notices": (note,)})
    built = build_envelope("core", payload, generated_ms=at_ms, cadence_s=env.cadence_s)
    return StoredBlock.from_envelope(built, at_ms + 300)


async def test_needs_login(stand: Stand) -> None:
    stand.archive(_core(NOW - 1000, "a"))
    async with stand.new_client() as anonymous:
        for path in (f"/api/history/core?at={NOW}", "/api/history/index"):
            response = await anonymous.get(path)
            assert response.status_code == 401
            assert response.json() == {"error": "unauthorized"}


async def test_returns_the_original_envelope_bytes(stand: Stand) -> None:
    first, second = _core(NOW - 10 * MINUTE_MS, "一"), _core(NOW - 5 * MINUTE_MS, "二")
    again = _core(NOW - 8 * MINUTE_MS, "一")
    stand.archive(first, again, second)
    response = await stand.client.get(f"/api/history/core?at={NOW - 6 * MINUTE_MS}")
    assert response.status_code == 200
    assert response.content == first.body == dump_envelope(parse_core_envelope(first.body))
    assert response.headers["content-type"] == "application/json"
    assert response.headers["x-snapshot-generated-ms"] == str(first.generated_ms)
    assert response.headers["x-snapshot-last-seen-ms"] == str(again.generated_ms)
    assert response.headers["cache-control"] == "no-store"
    exact = await stand.client.get(f"/api/history/core?at={second.generated_ms}")
    assert exact.content == second.body


async def test_no_snapshot(stand: Stand) -> None:
    stand.archive(_core(NOW - MINUTE_MS, "a"))
    for path in (f"core?at={NOW - 2 * MINUTE_MS}", f"market?at={NOW}"):
        response = await stand.client.get(f"/api/history/{path}")
        assert (response.status_code, response.json()) == (404, {"error": "no_snapshot"})


@pytest.mark.parametrize(
    "query", ["", "?at=", "?at=abc", "?at=-5", "?at=1.5", "?at=9999999999999999", "?at=٣٣"]
)
async def test_bad_at(stand: Stand, query: str) -> None:
    response = await stand.client.get(f"/api/history/core{query}")
    assert (response.status_code, response.json()) == (400, {"error": "bad_at"})


async def test_unknown_block(stand: Stand) -> None:
    response = await stand.client.get(f"/api/history/nope?at={NOW}")
    assert (response.status_code, response.json()) == (404, {"error": "unknown_block"})


async def test_only_the_allowed_range(stand: Stand) -> None:
    stand.archive(_core(NOW - 31 * DAY_MS, "old"))
    edge = NOW - 30 * DAY_MS
    allowed = await stand.client.get(f"/api/history/core?at={edge}")
    assert allowed.status_code == 200  # 那时页面上显示的就是这份更早生成的内容
    denied = await stand.client.get(f"/api/history/core?at={edge - 1}")
    assert (denied.status_code, denied.json()) == (403, {"error": "out_of_range"})


async def test_index_lists_what_can_be_replayed(stand: Stand) -> None:
    empty = await stand.client.get("/api/history/index")
    assert empty.json() == {"range": {"first_ms": None, "last_ms": None}, "blocks": []}
    stand.archive(
        make_block("market", NOW - 40 * DAY_MS, "ancient"),
        make_block("market", NOW - 2 * DAY_MS, "a"),
        make_block("market", NOW - DAY_MS, "b"),
        make_block("core", NOW - 3 * DAY_MS, "c"),
        make_block("retired_block", NOW - DAY_MS, "d"),  # 注册表里已经没有的块取不回来，不列
    )
    response = await stand.client.get("/api/history/index")
    assert response.status_code == 200
    assert response.json() == {
        "range": {"first_ms": NOW - 3 * DAY_MS, "last_ms": NOW - DAY_MS},
        "blocks": [
            {
                "name": "core",
                "first_ms": NOW - 3 * DAY_MS,
                "last_ms": NOW - 3 * DAY_MS,
                "count": 1,
            },
            {
                "name": "market",
                "first_ms": NOW - 2 * DAY_MS,
                "last_ms": NOW - DAY_MS,
                "count": 2,
            },
        ],
    }


async def test_index_start_stays_readable_for_a_while(stand: Stand) -> None:
    """允许回看的下限随时间前移；页面拿到范围之后隔几分钟才滑到最左端，不能因此被拒。"""
    unchanged = (_core(NOW - 40 * DAY_MS, "一"), _core(NOW - MINUTE_MS, "一"))
    stand.archive(*unchanged)
    body = (await stand.client.get("/api/history/index")).json()
    first_ms = body["range"]["first_ms"]
    assert first_ms == body["blocks"][0]["first_ms"]
    assert first_ms % MINUTE_MS == 0
    assert NOW - 30 * DAY_MS < first_ms <= NOW - 30 * DAY_MS + 11 * MINUTE_MS
    stand.runtime.clock.advance(s=9 * 60)  # type: ignore[attr-defined]
    response = await stand.client.get(f"/api/history/core?at={first_ms}")
    assert response.status_code == 200


@pytest.mark.parametrize("overrides", [{"history_rate_per_min": 3}])
async def test_rate_limit_is_per_session(stand: Stand) -> None:
    stand.archive(_core(NOW - 1000, "a"))
    path = f"/api/history/core?at={NOW}"
    assert (await stand.client.get("/api/history/index")).status_code == 200
    assert [(await stand.client.get(path)).status_code for _ in range(3)] == [200, 200, 429]
    limited = await stand.client.get(path)
    assert limited.json() == {"error": "rate_limited"}
    assert 1 <= int(limited.headers["retry-after"]) <= 60
    async with stand.new_client() as other:  # 同一 IP 的另一个会话不受影响
        await login(other, issue_code(stand.runtime).plaintext)
        assert (await other.get(path)).status_code == 200
    stand.runtime.clock.advance(s=61)  # type: ignore[attr-defined]
    assert (await stand.client.get(path)).status_code == 200


@pytest.mark.parametrize("overrides", [{"archive_db_url": "sqlite:////dev/null/archive.db"}])
async def test_unusable_archive_is_503_not_500(stand: Stand) -> None:
    for path in (f"core?at={NOW}", "index"):
        response = await stand.client.get(f"/api/history/{path}")
        assert (response.status_code, response.json()) == (503, {"error": "archive_unavailable"})
    assert (await stand.client.get("/api/me")).status_code == 200


async def test_index_route_comes_before_the_block_route(stand: Stand) -> None:
    paths = [getattr(route, "path", None) for route in stand.handle.router.routes]
    assert paths == ["/api/history/index", "/api/history/{name}"]
