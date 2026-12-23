"""设备上限与两种淘汰策略、登录限速、可信代理下的客户端 IP。"""

from __future__ import annotations

from collections.abc import Callable, Iterator

import httpx
import pytest

from relay import admin_ops
from relay.public import create_public_app
from relay.runtime import Runtime, build_runtime
from relay.testing import ClientFactory, MutableClock, SettingsFactory, issue_code, login

RuntimeFactory = Callable[..., Runtime]


@pytest.fixture
def runtime_with(make_settings: SettingsFactory, clock: MutableClock) -> Iterator[RuntimeFactory]:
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


async def _three_devices(rt: Runtime, clock: MutableClock) -> tuple[httpx.AsyncClient, ...]:
    """A 先登录、B 后登录，随后 A 又活跃过；C 是第 N+1 台。"""
    issued = issue_code(rt, devices=2)
    a, b, c = _device(rt), _device(rt), _device(rt)
    assert (await login(a, issued.plaintext)).status_code == 204
    clock.advance(s=60)
    assert (await login(b, issued.plaintext)).status_code == 204
    clock.advance(s=60)
    assert (await a.get("/api/me")).status_code == 200  # A 的 last_seen 晚于 B
    clock.advance(s=60)
    assert (await login(c, issued.plaintext)).status_code == 204
    return a, b, c


async def test_least_recently_active_kicks_the_idle_device(
    runtime_with: RuntimeFactory, clock: MutableClock
) -> None:
    rt = runtime_with()
    a, b, c = await _three_devices(rt, clock)
    try:
        kicked = await b.get("/api/me")
        assert kicked.status_code == 401
        assert kicked.json() == {"error": "unauthorized"}
        assert (await a.get("/api/me")).status_code == 200
        me = await c.get("/api/me")
        assert me.json()["active_devices"] == 2
        assert me.json()["max_devices"] == 2
    finally:
        for d in (a, b, c):
            await d.aclose()


async def test_oldest_login_kicks_the_first_device(
    runtime_with: RuntimeFactory, clock: MutableClock
) -> None:
    rt = runtime_with(eviction_policy="oldest_login")
    a, b, c = await _three_devices(rt, clock)
    try:
        assert (await a.get("/api/me")).status_code == 401
        assert (await b.get("/api/me")).status_code == 200
        assert (await c.get("/api/me")).status_code == 200
    finally:
        for d in (a, b, c):
            await d.aclose()


async def test_within_limit_nobody_is_kicked(new_client: ClientFactory, runtime: Runtime) -> None:
    issued = issue_code(runtime, devices=3)
    devices = [new_client() for _ in range(3)]
    for d in devices:
        assert (await login(d, issued.plaintext)).status_code == 204
    for d in devices:
        assert (await d.get("/api/me")).json()["active_devices"] == 3


async def test_other_codes_sessions_are_never_evicted(
    new_client: ClientFactory, runtime: Runtime
) -> None:
    mine, theirs = issue_code(runtime, devices=1), issue_code(runtime, devices=1)
    other = new_client()
    await login(other, theirs.plaintext)
    first, second = new_client(), new_client()
    await login(first, mine.plaintext)
    await login(second, mine.plaintext)
    assert (await other.get("/api/me")).status_code == 200
    assert (await first.get("/api/me")).status_code == 401
    assert (await second.get("/api/me")).status_code == 200


async def test_lowered_device_limit_evicts_down_to_the_new_limit(
    new_client: ClientFactory, runtime: Runtime, clock: MutableClock
) -> None:
    issued = issue_code(runtime, devices=3)
    devices = [new_client() for _ in range(3)]
    for d in devices:
        await login(d, issued.plaintext)
        clock.advance(s=60)
    with runtime.db.write() as repo:
        repo.set_max_devices(issued.record.id, 1)
    newcomer = new_client()
    assert (await login(newcomer, issued.plaintext)).status_code == 204
    assert [(await d.get("/api/me")).status_code for d in devices] == [401, 401, 401]
    assert (await newcomer.get("/api/me")).json()["active_devices"] == 1


async def test_kicked_session_via_admin_gets_401(
    new_client: ClientFactory, runtime: Runtime
) -> None:
    issued = issue_code(runtime)
    device = new_client()
    await login(device, issued.plaintext)
    with runtime.db.read() as repo:
        (session,) = repo.list_sessions()
    assert admin_ops.kick_session(runtime.db, session.id) is True
    assert (await device.get("/api/me")).status_code == 401


async def test_login_rate_limit_per_ip(runtime_with: RuntimeFactory, clock: MutableClock) -> None:
    rt = runtime_with(login_ip_limit=3, login_window_s=600)
    issued = issue_code(rt)
    attacker, bystander = _device(rt, "198.51.100.1"), _device(rt, "198.51.100.2")
    try:
        for _ in range(3):
            assert (await login(attacker, "TEST-AAAA-AAAA")).status_code == 401
        blocked = await login(attacker, issued.plaintext)  # 即使码是对的也被限速
        assert blocked.status_code == 429
        assert blocked.json() == {"error": "rate_limited"}
        assert int(blocked.headers["retry-after"]) > 0
        assert "set-cookie" not in blocked.headers

        assert (await login(bystander, issued.plaintext)).status_code == 204

        with rt.db.read() as repo:
            results = [e.result for e in repo.list_audit()]
        assert results == ["invalid_code"] * 3 + ["rate_limited", "success"]

        clock.advance(s=600)
        assert (await login(attacker, issued.plaintext)).status_code == 204
    finally:
        await attacker.aclose()
        await bystander.aclose()


async def test_login_rate_limit_global(runtime_with: RuntimeFactory) -> None:
    rt = runtime_with(login_ip_limit=10, login_global_limit=4)
    devices = [_device(rt, f"198.51.100.{i}") for i in range(5)]
    try:
        codes = [(await login(d, "TEST-AAAA-AAAA")).status_code for d in devices]
        assert codes == [401, 401, 401, 401, 429]
    finally:
        for d in devices:
            await d.aclose()


async def test_forwarded_for_only_trusted_from_configured_proxies(
    runtime_with: RuntimeFactory,
) -> None:
    rt = runtime_with(trusted_proxies=("10.0.0.0/8",), login_ip_limit=1)
    via_proxy, direct = _device(rt, "10.0.0.2"), _device(rt, "203.0.113.50")
    try:
        # 经可信代理：按 XFF 里的真实 IP 分别限速
        h1 = {"X-Forwarded-For": "198.51.100.1"}
        h2 = {"X-Forwarded-For": "198.51.100.2"}
        assert (
            await via_proxy.post("/api/auth/login", json={"code": "x"}, headers=h1)
        ).status_code == 401
        assert (
            await via_proxy.post("/api/auth/login", json={"code": "x"}, headers=h2)
        ).status_code == 401
        assert (
            await via_proxy.post("/api/auth/login", json={"code": "x"}, headers=h1)
        ).status_code == 429
        # 直连对端不可信：伪造 XFF 换不来新的限速额度
        assert (
            await direct.post("/api/auth/login", json={"code": "x"}, headers=h1)
        ).status_code == 401
        spoof = {"X-Forwarded-For": "8.8.8.8"}
        assert (
            await direct.post("/api/auth/login", json={"code": "x"}, headers=spoof)
        ).status_code == 429
        with rt.db.read() as repo:
            ips = [e.ip for e in repo.list_audit()]
        assert ips == [
            "198.51.100.1",
            "198.51.100.2",
            "198.51.100.1",
            "203.0.113.50",
            "203.0.113.50",
        ]
    finally:
        await via_proxy.aclose()
        await direct.aclose()
