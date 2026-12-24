"""管理后台登录：口令、Cookie 属性、限速、会话寿命、CSRF 防线、除登录外都要会话。"""

from __future__ import annotations

import logging

import httpx
import pytest

from relay.admin.limits import DEFAULT_LIMITS
from relay.counters import LoginEvent
from relay.runtime import Runtime
from relay.testing import MutableClock

LOGIN = "/admin/api/login"
GET_ROUTES = (
    "/admin/api/codes",
    "/admin/api/sessions",
    "/admin/api/audit/logins",
    "/admin/api/audit/admin",
    "/admin/api/health",
    "/admin/api/versions",
)
POST_ROUTES = (
    "/admin/api/codes",
    "/admin/api/codes/1/revoke",
    "/admin/api/codes/1/extend",
    "/admin/api/codes/1/edit",
    "/admin/api/codes/1/restore",
    "/admin/api/sessions/1/kick",
    "/admin/api/logout",
)


async def test_login_sets_strict_cookie(anon: httpx.AsyncClient, admin_token: str) -> None:
    response = await anon.post(LOGIN, json={"token": admin_token})
    assert response.status_code == 204
    cookie = response.headers["set-cookie"]
    parts = {part.strip().lower() for part in cookie.split(";")[1:]}
    assert cookie.startswith("asid=")
    assert {"httponly", "samesite=strict", "path=/admin", "max-age=43200"} <= parts
    assert response.headers["cache-control"] == "no-store"
    assert (await anon.get("/admin/api/codes")).status_code == 200


async def test_token_with_surrounding_whitespace_is_accepted(
    anon: httpx.AsyncClient, admin_token: str
) -> None:
    response = await anon.post(LOGIN, json={"token": f"  {admin_token}\n"})
    assert response.status_code == 204


@pytest.mark.parametrize("token", ["", "x", "错误的口令", "unit-test-admin-token-not-a-real-on"])
async def test_wrong_token_is_rejected(anon: httpx.AsyncClient, token: str) -> None:
    response = await anon.post(LOGIN, json={"token": token})
    assert response.status_code == 401
    assert response.json() == {"error": "invalid_token"}
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize(
    "body", [b"", b"[]", b"{}", b'{"token": 1}', b"\xff", b'{"token":"\\ud800"}']
)
async def test_malformed_login_body_counts_as_wrong_token(
    anon: httpx.AsyncClient, body: bytes
) -> None:
    response = await anon.post(LOGIN, content=body, headers={"Content-Type": "application/json"})
    assert response.status_code == 401
    assert response.json() == {"error": "invalid_token"}


async def test_login_is_rate_limited_per_ip(
    anon: httpx.AsyncClient, admin_token: str, clock: MutableClock
) -> None:
    for _ in range(DEFAULT_LIMITS.login_ip_limit):
        assert (await anon.post(LOGIN, json={"token": "x"})).status_code == 401
    blocked = await anon.post(LOGIN, json={"token": admin_token})  # 口令对了也不行
    assert blocked.status_code == 429
    assert blocked.json() == {"error": "rate_limited"}
    assert 0 < int(blocked.headers["retry-after"]) <= DEFAULT_LIMITS.login_window_s
    assert "set-cookie" not in blocked.headers
    clock.advance(s=DEFAULT_LIMITS.login_window_s)
    assert (await anon.post(LOGIN, json={"token": admin_token})).status_code == 204


async def test_failed_logins_are_counted_for_the_operator(
    anon: httpx.AsyncClient, admin_token: str, runtime: Runtime, clock: MutableClock
) -> None:
    """口令被试、被限速都要数得出来；登录成功不算。"""
    assert (await anon.post(LOGIN, json={"token": admin_token})).status_code == 204
    for _ in range(DEFAULT_LIMITS.login_ip_limit + 1):
        await anon.post(LOGIN, json={"token": "x"})
    counted = [
        runtime.login_stats.count(event, clock.now_ms(), minutes=1)
        for event in (LoginEvent.ADMIN_INVALID_TOKEN, LoginEvent.ADMIN_RATE_LIMITED)
    ]
    assert counted == [DEFAULT_LIMITS.login_ip_limit - 1, 2]


def test_default_rate_limit_matches_the_spec() -> None:
    assert (DEFAULT_LIMITS.login_ip_limit, DEFAULT_LIMITS.login_window_s) == (5, 600)


async def test_oversized_body_is_rejected(anon: httpx.AsyncClient) -> None:
    body = {"token": "x" * (DEFAULT_LIMITS.max_body_bytes + 1)}
    assert (await anon.post(LOGIN, json=body)).status_code == 413


async def test_session_expires_after_ttl(
    admin: httpx.AsyncClient, clock: MutableClock, runtime: Runtime
) -> None:
    clock.advance(s=runtime.settings.admin_session_ttl_s - 1)
    assert (await admin.get("/admin/api/codes")).status_code == 200
    clock.advance(s=1)
    assert (await admin.get("/admin/api/codes")).status_code == 401


async def test_logout_invalidates_the_session(admin: httpx.AsyncClient) -> None:
    stolen = admin.cookies["asid"]
    response = await admin.post("/admin/api/logout", json={})
    assert response.status_code == 204
    replay = await admin.get("/admin/api/codes", headers={"Cookie": f"asid={stolen}"})
    assert replay.status_code == 401


@pytest.mark.parametrize("path", GET_ROUTES)
async def test_get_routes_need_a_session(anon: httpx.AsyncClient, path: str) -> None:
    response = await anon.get(path)
    assert (response.status_code, response.json()) == (401, {"error": "unauthorized"})
    assert response.headers["cache-control"] == "no-store"
    forged = await anon.get(path, headers={"Cookie": "asid=forged"})
    assert forged.status_code == 401


@pytest.mark.parametrize("path", POST_ROUTES)
async def test_post_routes_need_a_session(anon: httpx.AsyncClient, path: str) -> None:
    response = await anon.post(path, json={})
    assert (response.status_code, response.json()) == (401, {"error": "unauthorized"})


@pytest.mark.parametrize("path", [LOGIN, *POST_ROUTES])
@pytest.mark.parametrize(
    "origin", ["https://evil.example", "http://127.0.0.1:3000", "null", "http://localhost:8082"]
)
async def test_cross_origin_posts_are_rejected(
    admin: httpx.AsyncClient, path: str, origin: str
) -> None:
    """同一台机器上别的端口也算「同站」，SameSite 拦不住，要靠 Origin 比对。"""
    response = await admin.post(path, json={}, headers={"Origin": origin})
    assert (response.status_code, response.json()) == (403, {"error": "bad_origin"})


@pytest.mark.parametrize("path", [LOGIN, *POST_ROUTES])
async def test_posts_must_be_json(admin: httpx.AsyncClient, path: str) -> None:
    response = await admin.post(path, data={"token": "x"})
    assert (response.status_code, response.json()) == (415, {"error": "unsupported_media_type"})


async def test_same_origin_through_a_tunnel_port_works(
    anon: httpx.AsyncClient, admin_token: str
) -> None:
    headers = {"Host": "127.0.0.1:9000", "Origin": "http://127.0.0.1:9000"}
    response = await anon.post(LOGIN, json={"token": admin_token}, headers=headers)
    assert response.status_code == 204


async def test_oldest_session_is_dropped_beyond_the_cap(
    admin: httpx.AsyncClient, anon: httpx.AsyncClient, admin_token: str, clock: MutableClock
) -> None:
    for _ in range(DEFAULT_LIMITS.max_sessions):
        clock.advance(s=DEFAULT_LIMITS.login_window_s)
        assert (await anon.post(LOGIN, json={"token": admin_token})).status_code == 204
        if (await admin.get("/admin/api/codes")).status_code == 401:
            break
    assert (await admin.get("/admin/api/codes")).status_code == 401
    assert (await anon.get("/admin/api/codes")).status_code == 200


async def test_token_never_reaches_logs_or_audit(
    anon: httpx.AsyncClient, admin_token: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    wrong = "wrong-token-that-must-not-be-logged"
    assert (await anon.post(LOGIN, json={"token": wrong})).status_code == 401
    assert (await anon.post(LOGIN, json={"token": admin_token})).status_code == 204
    audit = (await anon.get("/admin/api/audit/admin")).text
    logged = "\n".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    for secret in (wrong, admin_token, anon.cookies["asid"]):
        assert secret not in audit
        assert secret not in logged
    assert {"admin_login_ok", "admin_login_rejected"} <= {r.getMessage() for r in caplog.records}


async def test_logins_are_audited(anon: httpx.AsyncClient, admin_token: str) -> None:
    await anon.post(LOGIN, json={"token": "x"})
    await anon.post(LOGIN, json={"token": admin_token})
    entries = (await anon.get("/admin/api/audit/admin")).json()["entries"]
    assert [(e["action"], e["detail"]["outcome"], e["ip"]) for e in entries] == [
        ("login", "ok", "127.0.0.1"),
        ("login", "invalid_token", "127.0.0.1"),
    ]
