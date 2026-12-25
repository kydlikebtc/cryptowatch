"""RELAY_STATIC_DIR：托管前端产物，SPA 回退到 index.html。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from relay.public import create_public_app
from relay.runtime import build_runtime
from relay.testing import MutableClock, SettingsFactory


@pytest.fixture
async def spa(
    make_settings: SettingsFactory, clock: MutableClock, tmp_path: Path
) -> AsyncIterator[httpx.AsyncClient]:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>交易台</title>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("export {}", encoding="utf-8")
    (dist / "sw.js").write_text("// worker", encoding="utf-8")
    (dist / "manifest.json").write_text("{}", encoding="utf-8")
    rt = build_runtime(make_settings(static_dir=dist), clock)
    transport = httpx.ASGITransport(app=create_public_app(rt))
    async with httpx.AsyncClient(transport=transport, base_url="https://relay.test") as c:
        yield c
    rt.close()


async def test_serves_index_and_assets(spa: httpx.AsyncClient) -> None:
    index = await spa.get("/")
    assert index.status_code == 200
    assert "交易台" in index.text
    assert index.headers["x-frame-options"] == "DENY"
    assert index.headers["cache-control"] == "no-cache"
    asset = await spa.get("/assets/app.js")
    assert asset.status_code == 200
    assert "javascript" in asset.headers["content-type"]


@pytest.mark.parametrize(
    ("path", "media_type"), [("/sw.js", "javascript"), ("/manifest.json", "application/json")]
)
async def test_root_files_are_always_revalidated(
    spa: httpx.AsyncClient, path: str, media_type: str
) -> None:
    """根目录下的文件名不带内容哈希：被浏览器缓存住，发版后就一直用旧的。"""
    resp = await spa.get(path)
    assert resp.status_code == 200
    assert media_type in resp.headers["content-type"]
    assert resp.headers["cache-control"] == "no-cache"
    cached = await spa.get(path, headers={"If-None-Match": resp.headers["etag"]})
    assert cached.status_code == 304
    assert cached.headers["cache-control"] == "no-cache"
    assert "cache-control" not in (await spa.get("/assets/app.js")).headers


async def test_policy_allows_same_origin_worker_and_manifest(spa: httpx.AsyncClient) -> None:
    """通知用的 worker 与主屏幕清单都是同源文件：没单独写时按回退规则找上一级指令。"""
    policy = (await spa.get("/")).headers["content-security-policy"]
    parts = (part.split() for part in policy.split(";") if part.strip())
    directives = {name: sources for name, *sources in parts}
    fallback = directives["default-src"]
    worker = directives.get("worker-src", directives.get("script-src", fallback))
    assert "'self'" in worker
    assert "'self'" in directives.get("manifest-src", fallback)


@pytest.mark.parametrize("path", ["/squeeze", "/login", "/terminal", "/deep/link/x"])
async def test_spa_fallback(spa: httpx.AsyncClient, path: str) -> None:
    resp = await spa.get(path)
    assert resp.status_code == 200
    assert "交易台" in resp.text


async def test_api_and_missing_assets_do_not_fall_back(spa: httpx.AsyncClient) -> None:
    api = await spa.get("/api/nope")
    assert api.status_code == 404
    assert api.json() == {"error": "not_found"}
    assert (await spa.get("/api/me")).status_code == 401
    assert (await spa.get("/healthz")).json() == {"ok": True}
    assert (await spa.get("/assets/missing.js")).status_code == 404


async def test_path_traversal_blocked(spa: httpx.AsyncClient, tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("top secret", encoding="utf-8")
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/assets/../../secret.txt"):
        resp = await spa.get(path)
        assert "top secret" not in resp.text


async def test_without_static_dir_root_is_404(client: httpx.AsyncClient) -> None:
    resp = await client.get("/")
    assert resp.status_code == 404
    assert resp.json() == {"error": "not_found"}


def test_missing_static_dir_fails_at_startup(
    make_settings: SettingsFactory, clock: MutableClock, tmp_path: Path
) -> None:
    rt = build_runtime(make_settings(static_dir=tmp_path / "nope"), clock)
    try:
        with pytest.raises(RuntimeError, match="RELAY_STATIC_DIR"):
            create_public_app(rt)
    finally:
        rt.close()
