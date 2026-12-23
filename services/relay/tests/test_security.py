"""安全头、Origin 同源、Content-Type、缓存头、错误响应格式。"""

from __future__ import annotations

import httpx
import pytest

from relay.runtime import Runtime
from relay.testing import issue_code, login

JSON = {"Content-Type": "application/json"}


async def test_security_headers_on_every_response(client: httpx.AsyncClient) -> None:
    for path in ("/healthz", "/api/me", "/api/does-not-exist"):
        h = (await client.get(path)).headers
        assert h["strict-transport-security"].startswith("max-age=31536000"), path
        assert h["x-content-type-options"] == "nosniff"
        assert h["x-frame-options"] == "DENY"
        assert h["referrer-policy"] == "no-referrer"
        csp = h["content-security-policy"]
        script_src = next(p for p in csp.split(";") if p.strip().startswith("script-src"))
        assert "'unsafe-inline'" not in script_src
        assert "'unsafe-eval'" not in script_src
        assert "frame-ancestors 'none'" in csp
        assert "server" not in h or "uvicorn" not in h["server"]


async def test_api_responses_are_no_store(client: httpx.AsyncClient, runtime: Runtime) -> None:
    assert (await client.get("/api/me")).headers["cache-control"] == "no-store"
    resp = await login(client, issue_code(runtime).plaintext)
    assert resp.headers["cache-control"] == "no-store"
    assert (await client.get("/api/me")).headers["cache-control"] == "no-store"
    assert (await client.get("/api/blocks/core")).headers["cache-control"] == "no-store"  # 503


@pytest.mark.parametrize("path", ["/api/auth/login", "/api/auth/logout"])
async def test_cross_origin_post_rejected(client: httpx.AsyncClient, path: str) -> None:
    resp = await client.post(path, json={"code": "x"}, headers={"Origin": "https://evil.example"})
    assert resp.status_code == 403
    assert resp.json() == {"error": "bad_origin"}


async def test_cross_origin_login_is_not_audited_or_rate_counted(
    client: httpx.AsyncClient, runtime: Runtime
) -> None:
    for _ in range(20):
        await client.post("/api/auth/login", json={"code": "x"}, headers={"Origin": "null"})
    with runtime.db.read() as repo:
        assert repo.list_audit() == ()


async def test_same_origin_post_allowed(client: httpx.AsyncClient, runtime: Runtime) -> None:
    issued = issue_code(runtime)
    resp = await client.post(
        "/api/auth/login", json={"code": issued.plaintext}, headers={"Origin": "https://relay.test"}
    )
    assert resp.status_code == 204


@pytest.mark.parametrize("path", ["/api/auth/login", "/api/auth/logout"])
@pytest.mark.parametrize(
    "content_type", ["text/plain", "application/x-www-form-urlencoded", "multipart/form-data"]
)
async def test_non_json_post_rejected(
    client: httpx.AsyncClient, path: str, content_type: str
) -> None:
    resp = await client.post(path, content=b'{"code":"x"}', headers={"Content-Type": content_type})
    assert resp.status_code == 415
    assert resp.json() == {"error": "unsupported_media_type"}


async def test_post_without_content_type_rejected(client: httpx.AsyncClient) -> None:
    resp = await client.post("/api/auth/logout")
    assert resp.status_code == 415


async def test_errors_use_error_envelope(client: httpx.AsyncClient) -> None:
    missing = await client.get("/api/nope")
    assert missing.status_code == 404
    assert missing.json() == {"error": "not_found"}
    wrong_method = await client.get("/api/auth/login")
    assert wrong_method.status_code == 405
    assert wrong_method.json() == {"error": "method_not_allowed"}


async def test_no_interactive_docs(client: httpx.AsyncClient) -> None:
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert (await client.get(path)).status_code == 404


async def test_unexpected_error_is_500_without_leaking(
    client: httpx.AsyncClient, runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_: object, **__: object) -> None:
        raise RuntimeError("内部细节不应外泄")

    monkeypatch.setattr(type(runtime.auth), "login", boom)
    transport = httpx.ASGITransport(app=client._transport.app, raise_app_exceptions=False)  # type: ignore[attr-defined]
    async with httpx.AsyncClient(transport=transport, base_url="https://relay.test") as c:
        resp = await c.post("/api/auth/login", json={"code": "x"})
    assert resp.status_code == 500
    assert resp.json() == {"error": "internal"}
    assert "内部细节" not in resp.text
    assert resp.headers["x-frame-options"] == "DENY"
