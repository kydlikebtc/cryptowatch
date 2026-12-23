"""登录 / 登出 / me：成功、失败、过期、吊销、审计、Cookie、last_seen 节流。"""

from __future__ import annotations

import hashlib

import httpx

from relay import admin_ops
from relay.models import LoginResult
from relay.runtime import Runtime
from relay.testing import DAY_MS, START_MS, ClientFactory, MutableClock, issue_code, login


def _audit_results(runtime: Runtime) -> list[str]:
    with runtime.db.read() as repo:
        return [entry.result for entry in repo.list_audit()]


async def test_healthz_needs_no_login(client: httpx.AsyncClient) -> None:
    resp = await client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


async def test_login_success_sets_cookie_and_me_works(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    issued = issue_code(runtime, label="张三", days=30, devices=3)
    resp = await login(client, issued.plaintext)
    assert resp.status_code == 204
    assert resp.content == b""

    cookie = resp.headers["set-cookie"]
    assert cookie.startswith("sid=")
    lowered = cookie.lower()
    for attr in ("httponly", "samesite=lax", "path=/", "secure"):
        assert attr in lowered

    me = await client.get("/api/me")
    assert me.status_code == 200
    assert me.json() == {
        "label": "张三",
        "expires_at": "2027-02-14T08:00:00Z",
        "max_devices": 3,
        "active_devices": 1,
    }
    assert issued.record.expires_at == START_MS + 30 * DAY_MS
    assert _audit_results(runtime) == [LoginResult.SUCCESS]


async def test_only_token_hash_is_stored(client: httpx.AsyncClient, runtime: Runtime) -> None:
    issued = issue_code(runtime)
    await login(client, issued.plaintext)
    token = client.cookies["sid"]
    with runtime.db.read() as repo:
        (session,) = repo.list_sessions()
        code = repo.get_code(issued.record.id)
    assert session.token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert token not in repr(session)
    assert code is not None
    assert issued.plaintext not in repr(code)
    assert session.ip == "203.0.113.10"
    assert session.user_agent == "pytest-device"


async def test_login_accepts_lowercase_and_whitespace(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    issued = issue_code(runtime)
    resp = await login(client, f"  {issued.plaintext.lower()} \n")
    assert resp.status_code == 204


async def test_cookie_not_secure_when_disabled_for_local_dev(
    runtime: Runtime, make_settings: object, clock: MutableClock
) -> None:
    from relay.public import create_public_app
    from relay.runtime import build_runtime

    rt = build_runtime(make_settings(cookie_secure=False), clock)  # type: ignore[operator]
    try:
        issued = issue_code(rt)
        transport = httpx.ASGITransport(app=create_public_app(rt))
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
            resp = await login(c, issued.plaintext)
            assert "secure" not in resp.headers["set-cookie"].lower()
            assert (await c.get("/api/me")).status_code == 200
    finally:
        rt.close()


async def test_login_invalid_code(client: httpx.AsyncClient, runtime: Runtime) -> None:
    issue_code(runtime)
    resp = await login(client, "TEST-AAAA-BBBB")
    assert resp.status_code == 401
    assert resp.json() == {"error": "invalid_code"}
    assert "set-cookie" not in resp.headers
    assert _audit_results(runtime) == [LoginResult.INVALID_CODE]


async def test_login_malformed_bodies_are_invalid_code(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    headers = {"Content-Type": "application/json"}
    for body in (b"", b"not json", b"[]", b'{"code": 123}', b'{"nope": "x"}', b'{"code": ""}'):
        resp = await client.post("/api/auth/login", content=body, headers=headers)
        assert resp.status_code == 401, body
        assert resp.json() == {"error": "invalid_code"}
    too_long = await login(client, "A" * 500)
    assert too_long.status_code == 401
    assert len(_audit_results(runtime)) == 7


async def test_login_body_too_large(client: httpx.AsyncClient) -> None:
    resp = await client.post(
        "/api/auth/login",
        content=b'{"code":"' + b"A" * 10_000 + b'"}',
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 413
    assert resp.json() == {"error": "payload_too_large"}


async def test_login_expired(
    client: httpx.AsyncClient, runtime: Runtime, clock: MutableClock
) -> None:
    issued = issue_code(runtime, days=1)
    clock.advance(s=86_400)
    resp = await login(client, issued.plaintext)
    assert resp.status_code == 401
    assert resp.json() == {"error": "expired"}
    assert _audit_results(runtime) == [LoginResult.EXPIRED]


async def test_login_revoked(client: httpx.AsyncClient, runtime: Runtime) -> None:
    issued = issue_code(runtime)
    admin_ops.revoke_code(runtime.db, runtime.clock, issued.record.id)
    resp = await login(client, issued.plaintext)
    assert resp.status_code == 401
    assert resp.json() == {"error": "revoked"}
    assert _audit_results(runtime) == [LoginResult.REVOKED]


async def test_audit_records_code_ip_and_user_agent(
    new_client: ClientFactory, runtime: Runtime
) -> None:
    issued = issue_code(runtime)
    device = new_client(ip="198.51.100.77", user_agent="Mozilla/Test")
    await login(device, issued.plaintext)
    await login(device, "TEST-ZZZZ-ZZZZ")
    with runtime.db.read() as repo:
        ok, bad = repo.list_audit()
    assert (ok.code_id, ok.ip, ok.user_agent, ok.result) == (
        issued.record.id,
        "198.51.100.77",
        "Mozilla/Test",
        "success",
    )
    assert bad.code_id is None
    assert bad.result == "invalid_code"
    assert ok.at == runtime.clock.now_ms()


async def test_unauthenticated_requests_get_401(client: httpx.AsyncClient) -> None:
    for path in ("/api/me", "/api/blocks/squeeze", "/api/stream"):
        resp = await client.get(path)
        assert resp.status_code == 401, path
        assert resp.json() == {"error": "unauthorized"}


async def test_garbage_cookie_is_401(client: httpx.AsyncClient) -> None:
    client.cookies.set("sid", "forged-token")
    resp = await client.get("/api/me")
    assert resp.status_code == 401
    assert resp.json() == {"error": "unauthorized"}


async def test_logout_deletes_session(client: httpx.AsyncClient, runtime: Runtime) -> None:
    issued = issue_code(runtime)
    await login(client, issued.plaintext)
    token = client.cookies["sid"]

    resp = await client.post("/api/auth/logout", headers={"Content-Type": "application/json"})
    assert resp.status_code == 204
    assert 'sid=""' in resp.headers["set-cookie"] or "sid=;" in resp.headers["set-cookie"]
    with runtime.db.read() as repo:
        assert repo.list_sessions() == ()

    # 即使客户端保留旧令牌也不能再用
    client.cookies.set("sid", token)
    assert (await client.get("/api/me")).status_code == 401


async def test_logout_without_session_is_still_204(client: httpx.AsyncClient) -> None:
    resp = await client.post("/api/auth/logout", headers={"Content-Type": "application/json"})
    assert resp.status_code == 204


async def test_session_dies_when_code_expires(
    client: httpx.AsyncClient, runtime: Runtime, clock: MutableClock
) -> None:
    issued = issue_code(runtime, days=1)
    await login(client, issued.plaintext)
    clock.advance(s=86_399)
    assert (await client.get("/api/me")).status_code == 200
    clock.advance(s=1)
    assert (await client.get("/api/me")).status_code == 401
    with runtime.db.read() as repo:
        assert repo.list_sessions() == ()


async def test_session_dies_when_code_revoked(client: httpx.AsyncClient, runtime: Runtime) -> None:
    issued = issue_code(runtime)
    await login(client, issued.plaintext)
    admin_ops.revoke_code(runtime.db, runtime.clock, issued.record.id)
    resp = await client.get("/api/me")
    assert resp.status_code == 401
    assert resp.json() == {"error": "unauthorized"}


async def test_extend_keeps_session_alive(
    client: httpx.AsyncClient, runtime: Runtime, clock: MutableClock
) -> None:
    issued = issue_code(runtime, days=1)
    await login(client, issued.plaintext)
    admin_ops.extend_code(runtime.db, runtime.clock, issued.record.id, days=5)
    clock.advance(s=3 * 86_400)
    assert (await client.get("/api/me")).status_code == 200


async def test_last_seen_is_throttled(
    client: httpx.AsyncClient, runtime: Runtime, clock: MutableClock
) -> None:
    issued = issue_code(runtime)
    await login(client, issued.plaintext)

    def last_seen() -> int:
        with runtime.db.read() as repo:
            return repo.list_sessions()[0].last_seen_at

    assert last_seen() == START_MS
    clock.advance(s=29)
    await client.get("/api/me")
    assert last_seen() == START_MS
    clock.advance(s=1)
    await client.get("/api/me")
    assert last_seen() == START_MS + 30_000
