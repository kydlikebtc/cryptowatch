"""P1 的六个新块：只靠契约注册表就能被写入口接受、落盘、广播、条件请求、重启恢复。"""

from __future__ import annotations

import json

import httpx
import pytest

from contract import BLOCK_SPECS, dump_envelope, parse_envelope
from relay.public import create_public_app
from relay.runtime import Runtime, build_runtime
from relay.testing import (
    AsgiStream,
    MutableClock,
    fixture_bytes,
    issue_code,
    login,
    push_block,
    signed_headers,
)

TERMINAL = ("market", "derivatives", "structure", "options", "ladder", "macro")


@pytest.fixture
async def authed(client: httpx.AsyncClient, runtime: Runtime) -> httpx.AsyncClient:
    assert (await login(client, issue_code(runtime).plaintext)).status_code == 204
    return client


def test_all_terminal_blocks_are_registered() -> None:
    assert set(TERMINAL) <= set(BLOCK_SPECS)


@pytest.mark.parametrize("name", TERMINAL)
async def test_push_persist_fetch_and_conditional_request(
    authed: httpx.AsyncClient,
    ingest_client: httpx.AsyncClient,
    clock: MutableClock,
    runtime: Runtime,
    name: str,
) -> None:
    expected = parse_envelope(name, fixture_bytes(name))
    assert (await authed.get(f"/api/blocks/{name}")).status_code == 503

    pushed = await push_block(ingest_client, clock, name)
    assert pushed.status_code == 200, pushed.text
    assert pushed.json() == {"ok": True, "block": name, "content_hash": expected.content_hash}

    resp = await authed.get(f"/api/blocks/{name}")
    assert resp.status_code == 200
    assert resp.headers["etag"] == f'"{expected.content_hash}"'
    assert resp.headers["x-generated-ms"] == str(expected.generated_ms)
    assert resp.json() == json.loads(fixture_bytes(name))
    assert parse_envelope(name, resp.content) == expected

    cached = await authed.get(
        f"/api/blocks/{name}", headers={"If-None-Match": resp.headers["etag"]}
    )
    assert cached.status_code == 304
    assert cached.content == b""
    assert cached.headers["x-generated-ms"] == str(expected.generated_ms)

    on_disk = runtime.settings.data_dir / "blocks" / f"{name}.json"
    assert on_disk.read_bytes() == dump_envelope(expected)


@pytest.mark.parametrize("name", TERMINAL)
async def test_fixture_for_another_block_is_rejected(
    ingest_client: httpx.AsyncClient, clock: MutableClock, runtime: Runtime, name: str
) -> None:
    wrong = fixture_bytes("core")
    resp = await push_block(ingest_client, clock, name, wrong)
    assert resp.status_code == 422
    assert resp.json() == {"error": "invalid_envelope"}
    assert runtime.blocks.get(name) is None


async def test_signature_for_one_terminal_block_cannot_push_another(
    ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    body = fixture_bytes("market")
    headers = signed_headers("options", body, clock.now_ms())
    resp = await ingest_client.post("/ingest/blocks/market", content=body, headers=headers)
    assert resp.status_code == 401


async def test_all_terminal_blocks_are_broadcast_and_survive_restart(
    ingest_client: httpx.AsyncClient, clock: MutableClock, runtime: Runtime
) -> None:
    issued = issue_code(runtime)
    app = create_public_app(runtime)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://relay.test") as c:
        assert (await login(c, issued.plaintext)).status_code == 204
        cookie = {"cookie": f"sid={c.cookies['sid']}"}

    async with AsgiStream(app, "/api/stream", cookie) as stream:
        await stream.next_chunk()
        for name in TERMINAL:
            expected = parse_envelope(name, fixture_bytes(name))
            assert (await push_block(ingest_client, clock, name)).status_code == 200
            event = await stream.next_event()
            assert event["event"] == "block"
            assert json.loads(event["data"]) == {
                "name": name,
                "content_hash": expected.content_hash,
                "generated_ms": expected.generated_ms,
            }

    # 新连接先收到当前全部块（按块名排序）
    async with AsgiStream(app, "/api/stream", cookie) as again:
        names = [json.loads((await again.next_event())["data"])["name"] for _ in TERMINAL]
        assert names == sorted(TERMINAL)

    restarted = build_runtime(runtime.settings, clock)  # 模拟进程重启
    try:
        for name in TERMINAL:
            stored = restarted.blocks.get(name)
            assert stored is not None
            assert stored.content_hash == parse_envelope(name, fixture_bytes(name)).content_hash
        assert len(restarted.prices) == 0  # 价格不落盘，重启后为空
    finally:
        restarted.close()
