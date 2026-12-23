"""评审后加固的回归测试：审计不被洪泛写爆、SSE 按会话限额、写入口防重放、条件请求带生成时刻。"""

from __future__ import annotations

import logging
from collections.abc import Iterator

import httpx
import pytest

from contract import build_envelope, dump_envelope, parse_core_envelope
from relay.ingest import create_ingest_app
from relay.public import create_public_app
from relay.runtime import Runtime, build_runtime
from relay.testing import (
    DAY_MS,
    AsgiStream,
    MutableClock,
    SettingsFactory,
    fixture_bytes,
    issue_code,
    login,
    push_block,
    signed_headers,
)


@pytest.fixture
def runtime_with(make_settings: SettingsFactory, clock: MutableClock) -> Iterator[object]:
    built: list[Runtime] = []

    def factory(**overrides: object) -> Runtime:
        rt = build_runtime(make_settings(**overrides), clock)
        built.append(rt)
        return rt

    yield factory
    for rt in built:
        rt.close()


def _device(rt: Runtime, ip: str = "203.0.113.10") -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=create_public_app(rt), client=(ip, 5000))
    return httpx.AsyncClient(transport=transport, base_url="https://relay.test")


def _ingest(rt: Runtime) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=create_ingest_app(rt), client=("127.0.0.1", 40000))
    return httpx.AsyncClient(transport=transport, base_url="http://ingest.test")


def _audit(rt: Runtime) -> list[tuple[str, str]]:
    with rt.db.read() as repo:
        return [(entry.ip, entry.result.value) for entry in repo.list_audit()]


def _core(note: str, generated_ms: int) -> bytes:
    env = parse_core_envelope(fixture_bytes("core"))
    payload = env.payload.model_copy(update={"notices": (note,)})
    return dump_envelope(
        build_envelope("core", payload, generated_ms=generated_ms, cadence_s=env.cadence_s)
    )


# ---------------------------------------------------------------- S-1 / R-06：审计


async def test_rate_limited_flood_writes_one_audit_row_per_ip_per_window(
    runtime_with: object, clock: MutableClock, caplog: pytest.LogCaptureFixture
) -> None:
    rt = runtime_with(login_ip_limit=3, login_window_s=600)  # type: ignore[operator]
    caplog.set_level(logging.WARNING)
    async with _device(rt, "198.51.100.1") as attacker, _device(rt, "198.51.100.2") as other:
        for _ in range(3):
            assert (await login(attacker, "TEST-AAAA-AAAA")).status_code == 401
        for _ in range(50):
            assert (await login(attacker, "TEST-AAAA-AAAA")).status_code == 429
        for _ in range(3):
            await login(other, "TEST-AAAA-AAAA")
        for _ in range(5):
            assert (await login(other, "TEST-AAAA-AAAA")).status_code == 429
        rows = _audit(rt)
        assert rows.count(("198.51.100.1", "rate_limited")) == 1
        assert rows.count(("198.51.100.2", "rate_limited")) == 1
        assert len(rows) == 8  # 6 条 invalid_code + 每个 IP 1 条 rate_limited
        # 被合并掉的尝试仍然每次都有日志
        limited = [r for r in caplog.records if r.getMessage() == "login_rate_limited"]
        assert len(limited) == 55
        assert limited[-1].ctx["audited"] is False  # type: ignore[attr-defined]

        clock.advance(s=600)  # 新窗口：再被限速时重新记一条
        for _ in range(3):
            await login(attacker, "TEST-AAAA-AAAA")
        await login(attacker, "TEST-AAAA-AAAA")
        assert _audit(rt).count(("198.51.100.1", "rate_limited")) == 2


async def test_rate_limited_audit_rows_are_capped_across_ips(runtime_with: object) -> None:
    rt = runtime_with(login_ip_limit=1, audit_rate_limited_max_ips=2)  # type: ignore[operator]
    for i in range(5):
        async with _device(rt, f"198.51.100.{i}") as device:
            assert (await login(device, "TEST-AAAA-AAAA")).status_code == 401
            assert (await login(device, "TEST-AAAA-AAAA")).status_code == 429
    assert [result for _, result in _audit(rt)].count("rate_limited") == 2


async def test_old_audit_rows_are_pruned_by_retention(
    runtime_with: object, clock: MutableClock
) -> None:
    rt = runtime_with(audit_retention_days=30, audit_prune_interval_s=3600)  # type: ignore[operator]
    async with _device(rt) as device:
        await login(device, "TEST-AAAA-AAAA")
        clock.advance(ms=29 * DAY_MS)
        await login(device, "TEST-BBBB-BBBB")
        assert len(_audit(rt)) == 2
        clock.advance(ms=2 * DAY_MS)  # 第一条已满 31 天
        await login(device, "TEST-CCCC-CCCC")
        assert len(_audit(rt)) == 2
        clock.advance(s=60)  # 距上次清理不足间隔：不重复清理（也没有新的过期行）
        await login(device, "TEST-DDDD-DDDD")
        assert len(_audit(rt)) == 3


async def test_audit_prune_failure_does_not_block_login(
    runtime_with: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    from relay.repository import Repository

    rt = runtime_with()  # type: ignore[operator]

    def boom(_self: object, _before_ms: int) -> int:
        raise RuntimeError("disk full")

    monkeypatch.setattr(Repository, "prune_audit", boom)
    async with _device(rt) as device:
        assert (await login(device, issue_code(rt).plaintext)).status_code == 204


# ---------------------------------------------------------------- S-2：SSE 按会话限额


async def test_one_session_cannot_take_every_stream_slot(runtime_with: object) -> None:
    rt = runtime_with(sse_max_per_session=2, sse_max_subscribers=3)  # type: ignore[operator]
    app = create_public_app(rt)
    async with _device(rt) as hog, _device(rt, "203.0.113.20") as victim:
        assert (await login(hog, issue_code(rt).plaintext)).status_code == 204
        assert (await login(victim, issue_code(rt).plaintext)).status_code == 204
        hog_cookie = {"cookie": f"sid={hog.cookies['sid']}"}
        victim_cookie = {"cookie": f"sid={victim.cookies['sid']}"}
        first = await AsgiStream(app, "/api/stream", hog_cookie).__aenter__()
        second = await AsgiStream(app, "/api/stream", hog_cookie).__aenter__()
        await first.next_chunk()
        await second.next_chunk()
        try:
            refused = await hog.get("/api/stream")
            assert refused.status_code == 429
            assert refused.json() == {"error": "too_many_streams"}
            assert int(refused.headers["retry-after"]) > 0
            async with AsgiStream(app, "/api/stream", victim_cookie) as stream:
                assert stream.status == 200  # 别人的名额没有被占掉
                await stream.next_chunk()
                assert rt.broadcaster.subscriber_count == 3
        finally:
            await first.disconnect()
            await second.disconnect()
        # 断开后名额归还
        async with AsgiStream(app, "/api/stream", hog_cookie) as again:
            assert again.status == 200


# ---------------------------------------------------------------- S-3：写入口防重放


async def test_replayed_old_push_cannot_roll_the_block_back(
    runtime: Runtime, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    old_body = _core("旧", clock.now_ms())
    old_headers = signed_headers("core", old_body, clock.now_ms())
    first = await ingest_client.post("/ingest/blocks/core", content=old_body, headers=old_headers)
    assert first.status_code == 200
    clock.advance(s=30)
    assert (
        await push_block(ingest_client, clock, "core", _core("新", clock.now_ms()))
    ).status_code == 200
    clock.advance(s=25)  # 仍在旧请求的 ±60s 签名窗口内

    replay = await ingest_client.post("/ingest/blocks/core", content=old_body, headers=old_headers)
    assert replay.status_code == 409
    assert replay.json() == {"error": "replayed"}
    stored = runtime.blocks.get("core")
    assert stored is not None
    assert "新".encode() in stored.body


async def test_identical_retry_of_the_current_block_is_still_a_noop(
    ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    body = _core("同一份", clock.now_ms())
    headers = signed_headers("core", body, clock.now_ms())
    for _ in range(3):  # 发布器在同一秒内重试：同样的时间戳与签名
        resp = await ingest_client.post("/ingest/blocks/core", content=body, headers=headers)
        assert resp.status_code == 200


async def test_backdated_block_with_a_fresh_signature_is_accepted(
    runtime: Runtime, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    """运维回放（`squeeze replay --age-s`）用新签名推更旧的 generated_ms：这是有意的，不算重放。"""
    await push_block(ingest_client, clock, "core", _core("现在", clock.now_ms()))
    clock.advance(s=5)
    aged = _core("回放", clock.now_ms() - 3_600_000)
    assert (await push_block(ingest_client, clock, "core", aged)).status_code == 200
    stored = runtime.blocks.get("core")
    assert stored is not None
    assert "回放".encode() in stored.body


async def test_failed_store_does_not_burn_the_signature(
    runtime: Runtime,
    ingest_client: httpx.AsyncClient,
    clock: MutableClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from relay.blocks import BlockStore, BlockStoreError

    body = _core("重试", clock.now_ms())
    headers = signed_headers("core", body, clock.now_ms())
    real_put = BlockStore.put
    calls = {"n": 0}

    def flaky(self: BlockStore, block: object) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise BlockStoreError("落盘失败")
        real_put(self, block)  # type: ignore[arg-type]

    monkeypatch.setattr(BlockStore, "put", flaky)
    failed = await ingest_client.post("/ingest/blocks/core", content=body, headers=headers)
    assert failed.status_code == 500
    retried = await ingest_client.post("/ingest/blocks/core", content=body, headers=headers)
    assert retried.status_code == 200


# ------------------------------------------------ C-02 / R-07：生成时刻随条件请求下发


async def test_304_carries_the_latest_generated_ms(
    runtime: Runtime,
    client: httpx.AsyncClient,
    ingest_client: httpx.AsyncClient,
    clock: MutableClock,
) -> None:
    assert (await login(client, issue_code(runtime).plaintext)).status_code == 204
    env = parse_core_envelope(fixture_bytes("core"))
    first_ms = clock.now_ms()
    await push_block(
        ingest_client,
        clock,
        "core",
        dump_envelope(
            build_envelope("core", env.payload, generated_ms=first_ms, cadence_s=env.cadence_s)
        ),
    )
    fresh = await client.get("/api/blocks/core")
    assert fresh.status_code == 200
    assert fresh.headers["x-generated-ms"] == str(first_ms)

    # payload 完全相同、只有生成时刻更新（数据源持续失败时 core 块就是这样）
    clock.advance(s=600)
    second_ms = clock.now_ms()
    await push_block(
        ingest_client,
        clock,
        "core",
        dump_envelope(
            build_envelope("core", env.payload, generated_ms=second_ms, cadence_s=env.cadence_s)
        ),
    )
    cached = await client.get("/api/blocks/core", headers={"If-None-Match": fresh.headers["etag"]})
    assert cached.status_code == 304
    assert cached.headers["etag"] == fresh.headers["etag"]  # ETag 仍是 content_hash（规格 5.1）
    assert cached.headers["x-generated-ms"] == str(second_ms)


# ---------------------------------------------------------------- S-6：代理没有透传真实 IP


async def test_internal_client_ip_behind_trusted_proxy_is_flagged(
    runtime_with: object, caplog: pytest.LogCaptureFixture
) -> None:
    rt = runtime_with(trusted_proxies=("172.30.10.2",))  # type: ignore[operator]
    caplog.set_level(logging.WARNING)
    async with _device(rt, "172.30.10.2") as via_proxy:
        gateway = {"X-Forwarded-For": "172.30.10.1"}  # Docker 网桥网关：真实来源地址已丢失
        await via_proxy.post("/api/auth/login", json={"code": "x"}, headers=gateway)
        await via_proxy.post("/api/auth/login", json={"code": "x"}, headers=gateway)
        public = {"X-Forwarded-For": "198.51.100.7"}
        await via_proxy.post("/api/auth/login", json={"code": "x"}, headers=public)
    flagged = [r for r in caplog.records if r.getMessage() == "client_ip_not_preserved"]
    assert len(flagged) == 1  # 节流：不随每次登录重复告警
    assert flagged[0].ctx["client_ip"] == "172.30.10.1"  # type: ignore[attr-defined]


async def test_direct_private_peer_is_not_flagged(
    runtime_with: object, caplog: pytest.LogCaptureFixture
) -> None:
    rt = runtime_with()  # type: ignore[operator]
    caplog.set_level(logging.WARNING)
    async with _device(rt, "127.0.0.1") as local:  # 本地开发：没有配可信代理
        await local.post("/api/auth/login", json={"code": "x"})
    assert [r for r in caplog.records if r.getMessage() == "client_ip_not_preserved"] == []
