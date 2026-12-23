"""/api/stream：block 事件、ping、断开清理、慢消费者、会话失效后断流。"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from contract import parse_envelope
from relay import admin_ops
from relay.broadcast import BlockEvent
from relay.public import create_public_app
from relay.runtime import Runtime, build_runtime
from relay.sse import format_event
from relay.testing import (
    AsgiStream,
    MutableClock,
    SettingsFactory,
    fixture_bytes,
    issue_code,
    login,
    push_block,
)


async def _cookie(runtime: Runtime) -> dict[str, str]:
    transport = httpx.ASGITransport(app=create_public_app(runtime))
    async with httpx.AsyncClient(transport=transport, base_url="https://relay.test") as c:
        assert (await login(c, issue_code(runtime).plaintext)).status_code == 204
        return {"cookie": f"sid={c.cookies['sid']}"}


def test_format_event() -> None:
    raw = format_event("block", {"name": "core", "n": 1})
    assert raw == b'event: block\ndata: {"name":"core","n":1}\n\n'


async def test_stream_requires_login(runtime: Runtime) -> None:
    async with AsgiStream(create_public_app(runtime), "/api/stream") as stream:
        assert stream.status == 401


async def test_stream_receives_block_event_after_push(
    runtime: Runtime, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    app = create_public_app(runtime)
    async with AsgiStream(app, "/api/stream", await _cookie(runtime)) as stream:
        assert stream.status == 200
        assert stream.headers["content-type"].startswith("text/event-stream")
        assert stream.headers["cache-control"] == "no-store"
        assert stream.headers["x-accel-buffering"] == "no"
        assert (await stream.next_chunk()) == b": connected\n\n"
        assert runtime.broadcaster.subscriber_count == 1

        assert (await push_block(ingest_client, clock, "core")).status_code == 200
        event = await stream.next_event()
        expected = parse_envelope("core", fixture_bytes("core"))
        assert event["event"] == "block"
        assert json.loads(event["data"]) == {
            "name": "core",
            "content_hash": expected.content_hash,
            "generated_ms": expected.generated_ms,
        }

        assert (await push_block(ingest_client, clock, "squeeze")).status_code == 200
        assert json.loads((await stream.next_event())["data"])["name"] == "squeeze"
    assert runtime.broadcaster.subscriber_count == 0  # 断开后清理


async def test_new_subscriber_gets_current_blocks_first(
    runtime: Runtime, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    await push_block(ingest_client, clock, "core")
    async with AsgiStream(create_public_app(runtime), "/api/stream", await _cookie(runtime)) as s:
        event = await s.next_event()
        assert event["event"] == "block"
        assert json.loads(event["data"])["name"] == "core"


async def test_identical_repush_is_not_rebroadcast(
    runtime: Runtime, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    async with AsgiStream(create_public_app(runtime), "/api/stream", await _cookie(runtime)) as s:
        await s.next_chunk()
        await push_block(ingest_client, clock, "core")
        await s.next_event()
        repeat = await push_block(ingest_client, clock, "core")  # 发布器重试导致的重复推送
        assert repeat.status_code == 200
        with pytest.raises(TimeoutError):
            await s.next_event(wait_s=0.2)


async def test_two_subscribers_and_one_disconnects(
    runtime: Runtime, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    app = create_public_app(runtime)
    headers = await _cookie(runtime)
    first = await AsgiStream(app, "/api/stream", headers).__aenter__()
    second = await AsgiStream(app, "/api/stream", headers).__aenter__()
    await first.next_chunk()
    await second.next_chunk()
    assert runtime.broadcaster.subscriber_count == 2
    await first.disconnect()
    assert runtime.broadcaster.subscriber_count == 1
    await push_block(ingest_client, clock, "core")
    assert (await second.next_event())["event"] == "block"
    await second.disconnect()
    assert runtime.broadcaster.subscriber_count == 0


async def test_ping_and_session_recheck(
    make_settings: SettingsFactory, clock: MutableClock
) -> None:
    rt = build_runtime(make_settings(sse_ping_s=0.05), clock)
    try:
        headers = await _cookie(rt)
        async with AsgiStream(create_public_app(rt), "/api/stream", headers) as stream:
            await stream.next_chunk()
            ping = await stream.next_event()
            assert ping["event"] == "ping"
            assert json.loads(ping["data"]) == {"ts_ms": clock.now_ms()}

            # 会话被踢后，下一次心跳时服务端主动结束这条流
            with rt.db.read() as repo:
                (session,) = repo.list_sessions()
            admin_ops.kick_session(rt.db, session.id)
            for _ in range(50):
                if await stream.next_chunk() is None:
                    break
            else:
                pytest.fail("会话失效后流没有结束")
        assert rt.broadcaster.subscriber_count == 0
    finally:
        rt.close()


async def test_slow_stream_is_closed_and_does_not_block_ingest(
    make_settings: SettingsFactory, clock: MutableClock
) -> None:
    rt = build_runtime(make_settings(sse_queue_size=1), clock)
    try:
        app = create_public_app(rt)
        async with AsgiStream(app, "/api/stream", await _cookie(rt)) as stream:
            await stream.next_chunk()
            # 不让出事件循环连续广播：订阅者来不及消费，队列（容量 1）溢出
            for n in range(3):
                rt.broadcaster.publish(BlockEvent("core", f"{n:064x}", n))
            assert rt.broadcaster.subscriber_count == 0
            assert await stream.next_chunk() is None  # 服务端关流，客户端重连后会拿到最新状态
    finally:
        rt.close()


async def test_stream_rejected_when_subscriber_cap_reached(
    make_settings: SettingsFactory, clock: MutableClock
) -> None:
    rt = build_runtime(make_settings(sse_max_subscribers=1), clock)
    try:
        app = create_public_app(rt)
        headers = await _cookie(rt)
        async with AsgiStream(app, "/api/stream", headers) as first:
            await first.next_chunk()
            async with AsgiStream(app, "/api/stream", headers) as second:
                assert second.status == 503
                body = await second.next_chunk()
                assert body is not None
                assert json.loads(body) == {"error": "stream_busy"}
            await asyncio.sleep(0)
            assert rt.broadcaster.subscriber_count == 1
    finally:
        rt.close()
