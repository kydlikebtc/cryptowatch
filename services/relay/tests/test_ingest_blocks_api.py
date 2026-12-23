"""写入口校验、块接口 ETag / 304、落盘与重启恢复。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from contract import dump_envelope, parse_envelope
from relay.ingest import create_ingest_app
from relay.public import create_public_app
from relay.runtime import Runtime, build_runtime
from relay.testing import (
    MutableClock,
    SettingsFactory,
    fixture_bytes,
    issue_code,
    login,
    push_block,
    signed_headers,
)


@pytest.fixture
async def authed(client: httpx.AsyncClient, runtime: Runtime) -> httpx.AsyncClient:
    assert (await login(client, issue_code(runtime).plaintext)).status_code == 204
    return client


def _mutated_core(note: str) -> bytes:
    """基于样例造一份内容不同但自洽（哈希正确）的 core 信封。"""
    from contract import build_envelope, parse_core_envelope

    env = parse_core_envelope(fixture_bytes("core"))
    payload = env.payload.model_copy(update={"notices": (*env.payload.notices, note)})
    rebuilt = build_envelope(
        "core", payload, generated_ms=env.generated_ms + 600_000, cadence_s=env.cadence_s
    )
    return dump_envelope(rebuilt)


async def test_no_data_is_503(authed: httpx.AsyncClient) -> None:
    resp = await authed.get("/api/blocks/squeeze")
    assert resp.status_code == 503
    assert resp.json() == {"error": "no_data"}


async def test_unknown_block_is_404(authed: httpx.AsyncClient) -> None:
    resp = await authed.get("/api/blocks/nope")
    assert resp.status_code == 404
    assert resp.json() == {"error": "unknown_block"}


@pytest.mark.parametrize("name", ["squeeze", "core"])
async def test_push_then_fetch_with_etag_and_304(
    authed: httpx.AsyncClient,
    ingest_client: httpx.AsyncClient,
    clock: MutableClock,
    runtime: Runtime,
    name: str,
) -> None:
    pushed = await push_block(ingest_client, clock, name)
    assert pushed.status_code == 200, pushed.text
    expected = parse_envelope(name, fixture_bytes(name))
    assert pushed.json() == {"ok": True, "block": name, "content_hash": expected.content_hash}

    resp = await authed.get(f"/api/blocks/{name}")
    assert resp.status_code == 200
    assert resp.headers["etag"] == f'"{expected.content_hash}"'
    assert resp.headers["cache-control"] == "no-cache"
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == json.loads(fixture_bytes(name))
    assert parse_envelope(name, resp.content) == expected

    cached = await authed.get(
        f"/api/blocks/{name}", headers={"If-None-Match": resp.headers["etag"]}
    )
    assert cached.status_code == 304
    assert cached.content == b""
    assert cached.headers["etag"] == resp.headers["etag"]
    assert cached.headers["cache-control"] == "no-cache"

    stale = await authed.get(f"/api/blocks/{name}", headers={"If-None-Match": '"deadbeef"'})
    assert stale.status_code == 200

    on_disk = runtime.settings.data_dir / "blocks" / f"{name}.json"
    assert on_disk.read_bytes() == dump_envelope(expected)
    assert [p.name for p in on_disk.parent.iterdir()] == [f"{name}.json"]  # 没有残留临时文件


async def test_new_push_changes_etag(
    authed: httpx.AsyncClient, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    await push_block(ingest_client, clock, "core")
    first = await authed.get("/api/blocks/core")

    assert (
        await push_block(ingest_client, clock, "core", _mutated_core("维护通知"))
    ).status_code == 200
    again = await authed.get("/api/blocks/core", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 200
    assert again.headers["etag"] != first.headers["etag"]
    assert "维护通知" in again.json()["payload"]["notices"]
    assert (
        await authed.get("/api/blocks/core", headers={"If-None-Match": again.headers["etag"]})
    ).status_code == 304


async def test_block_requires_login_even_with_data(
    client: httpx.AsyncClient, ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    await push_block(ingest_client, clock, "core")
    assert (await client.get("/api/blocks/core")).status_code == 401


async def test_bad_signature_rejected(
    ingest_client: httpx.AsyncClient, clock: MutableClock, runtime: Runtime
) -> None:
    body = fixture_bytes("core")
    headers = signed_headers("core", body, clock.now_ms(), secret="wrong-secret")
    resp = await ingest_client.post("/ingest/blocks/core", content=body, headers=headers)
    assert resp.status_code == 401
    assert resp.json() == {"error": "bad_signature"}
    assert runtime.blocks.get("core") is None


async def test_signature_bound_to_block_name_and_body(
    ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    body = fixture_bytes("core")
    for_squeeze = signed_headers("squeeze", body, clock.now_ms())
    assert (
        await ingest_client.post("/ingest/blocks/core", content=body, headers=for_squeeze)
    ).status_code == 401
    headers = signed_headers("core", body, clock.now_ms())
    tampered = body.replace(b"binance.rest", b"binance.fake")
    assert (
        await ingest_client.post("/ingest/blocks/core", content=tampered, headers=headers)
    ).status_code == 401


@pytest.mark.parametrize("skew_s", [-61, 61, -3600])
async def test_stale_timestamp_rejected(
    ingest_client: httpx.AsyncClient, clock: MutableClock, skew_s: int
) -> None:
    body = fixture_bytes("core")
    headers = signed_headers("core", body, clock.now_ms(), skew_s=skew_s)
    resp = await ingest_client.post("/ingest/blocks/core", content=body, headers=headers)
    assert resp.status_code == 401
    assert resp.json() == {"error": "bad_signature"}


@pytest.mark.parametrize("skew_s", [-60, 60])
async def test_timestamp_at_window_edge_accepted(
    ingest_client: httpx.AsyncClient, clock: MutableClock, skew_s: int
) -> None:
    body = fixture_bytes("core")
    headers = signed_headers("core", body, clock.now_ms(), skew_s=skew_s)
    resp = await ingest_client.post("/ingest/blocks/core", content=body, headers=headers)
    assert resp.status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Timestamp": "abc", "X-Signature": "00"},
        {"X-Timestamp": "1800000000"},
        {"X-Signature": "00"},
        {"X-Timestamp": "1800000000", "X-Signature": "不是十六进制"},
    ],
)
async def test_missing_or_malformed_auth_headers(
    ingest_client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    encoded = [(k.encode(), v.encode("utf-8")) for k, v in headers.items()]
    resp = await ingest_client.post(
        "/ingest/blocks/core", content=fixture_bytes("core"), headers=encoded
    )
    assert resp.status_code == 401
    assert resp.json() == {"error": "bad_signature"}


async def test_content_hash_mismatch_rejected(
    ingest_client: httpx.AsyncClient, clock: MutableClock, runtime: Runtime
) -> None:
    doc = json.loads(fixture_bytes("core"))
    doc["payload"]["notices"] = [*doc["payload"]["notices"], "被篡改"]
    body = json.dumps(doc, ensure_ascii=False).encode()
    resp = await push_block(ingest_client, clock, "core", body)
    assert resp.status_code == 422
    assert resp.json() == {"error": "hash_mismatch"}
    assert runtime.blocks.get("core") is None


async def test_invalid_envelope_rejected(
    ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    for body in (b"not json", b"{}", fixture_bytes("squeeze")):  # 第三个：发错块
        resp = await push_block(ingest_client, clock, "core", body)
        assert resp.status_code == 422
        assert resp.json() == {"error": "invalid_envelope"}


async def test_unknown_block_push_rejected(
    ingest_client: httpx.AsyncClient, clock: MutableClock
) -> None:
    resp = await push_block(ingest_client, clock, "sentinel", fixture_bytes("core"))
    assert resp.status_code == 404
    assert resp.json() == {"error": "unknown_block"}


async def test_body_size_limit(make_settings: SettingsFactory, clock: MutableClock) -> None:
    rt = build_runtime(make_settings(ingest_max_body_bytes=1000), clock)
    try:
        transport = httpx.ASGITransport(app=create_ingest_app(rt), client=("127.0.0.1", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://i") as c:
            body = fixture_bytes("squeeze")
            assert len(body) > 1000
            declared = await c.post(
                "/ingest/blocks/squeeze",
                content=body,
                headers=signed_headers("squeeze", body, clock.now_ms()),
            )
            assert declared.status_code == 413
            assert declared.json() == {"error": "payload_too_large"}

            async def chunks() -> AsyncIterator[bytes]:  # 分块传输：没有 Content-Length
                for i in range(0, len(body), 300):
                    yield body[i : i + 300]

            streamed = await c.post(
                "/ingest/blocks/squeeze",
                content=chunks(),
                headers=signed_headers("squeeze", body, clock.now_ms()),
            )
            assert streamed.status_code == 413
            assert rt.blocks.get("squeeze") is None
    finally:
        rt.close()


async def test_ip_allowlist(make_settings: SettingsFactory, clock: MutableClock) -> None:
    rt = build_runtime(make_settings(ingest_allow_ips=("10.1.0.0/16", "127.0.0.1")), clock)
    try:
        app = create_ingest_app(rt)
        body = fixture_bytes("core")

        async def push_from(ip: str) -> httpx.Response:
            transport = httpx.ASGITransport(app=app, client=(ip, 1))
            async with httpx.AsyncClient(transport=transport, base_url="http://i") as c:
                return await c.post(
                    "/ingest/blocks/core",
                    content=body,
                    # 伪造 XFF 不能绕过白名单：只看直连对端
                    headers={
                        **signed_headers("core", body, clock.now_ms()),
                        "X-Forwarded-For": "127.0.0.1",
                    },
                )

        denied = await push_from("192.0.2.9")
        assert denied.status_code == 403
        assert denied.json() == {"error": "ip_not_allowed"}
        assert rt.blocks.get("core") is None
        assert (await push_from("10.1.2.3")).status_code == 200
        assert (await push_from("127.0.0.1")).status_code == 200
    finally:
        rt.close()


async def test_ingest_app_exposes_nothing_else(ingest_client: httpx.AsyncClient) -> None:
    assert (await ingest_client.get("/healthz")).json() == {"ok": True}
    for path in ("/api/me", "/api/blocks/core", "/docs", "/openapi.json"):
        assert (await ingest_client.get(path)).status_code == 404
    assert (await ingest_client.get("/ingest/blocks/core")).status_code == 405


async def test_restart_restores_blocks_from_disk(
    settings: object,
    ingest_client: httpx.AsyncClient,
    clock: MutableClock,
    runtime: Runtime,
) -> None:
    await push_block(ingest_client, clock, "squeeze")
    await push_block(ingest_client, clock, "core")
    issued = issue_code(runtime)

    restarted = build_runtime(runtime.settings, clock)  # 模拟进程重启：全新内存，同一数据目录
    try:
        assert restarted.blocks is not runtime.blocks
        transport = httpx.ASGITransport(app=create_public_app(restarted))
        async with httpx.AsyncClient(transport=transport, base_url="https://relay.test") as c:
            assert (await login(c, issued.plaintext)).status_code == 204
            for name in ("squeeze", "core"):
                resp = await c.get(f"/api/blocks/{name}")
                assert resp.status_code == 200
                expected = parse_envelope(name, fixture_bytes(name))
                assert resp.headers["etag"] == f'"{expected.content_hash}"'
    finally:
        restarted.close()


async def test_corrupt_file_on_disk_is_skipped_at_startup(
    make_settings: SettingsFactory, clock: MutableClock, tmp_path: Path
) -> None:
    blocks_dir = tmp_path / "data" / "blocks"
    blocks_dir.mkdir(parents=True)
    (blocks_dir / "core.json").write_bytes(b'{"block": "core", "trunc')
    (blocks_dir / "squeeze.json").write_bytes(fixture_bytes("squeeze"))
    (blocks_dir / "stray.tmp").write_bytes(b"x")
    rt = build_runtime(make_settings(), clock)
    try:
        assert rt.blocks.get("core") is None
        assert rt.blocks.get("squeeze") is not None
    finally:
        rt.close()
